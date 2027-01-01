"""Recuperação de compras não concluídas.

Stars: o bot manda um único lembrete, com opção de parar. Ele não cita Pix nem o site (regra 6.2 do Telegram).
Pix: a compra acontece fora do Telegram, então o vendedor chama pelo WhatsApp que o comprador decidiu informar.
"""
import hashlib
import hmac
import re
from datetime import datetime, timedelta
from urllib.parse import quote

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.config import get_settings
from app.models import Account, Order, OrderStatus, utcnow
from app.security import decrypt, encrypt
from app.services import texts
from app.services.queue import enqueue

UNPAID = (OrderStatus.PENDING, OrderStatus.EXPIRED)
WAIT = timedelta(minutes=10)  # tempo para a pessoa pagar antes de aparecer como não concluída
SHOW = timedelta(days=7)
KEEP = timedelta(days=30)
CREDIT = timedelta(hours=72)  # compra feita até este prazo depois do contato conta como recuperada
NIGHT_START, NIGHT_END = 22, 8


def normalize_phone(text: str) -> str | None:
    """'' se vazio, None se inválido, ou o número brasileiro com 55 na frente."""
    digits = re.sub(r"[^0-9]", "", text).lstrip("0")
    if not text.strip():
        return ""
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    return "55" + digits if re.fullmatch(r"[1-9]{2}(9\d{8}|[2-5]\d{7})", digits) else None


def _key(phone: str) -> str:
    """Identifica o mesmo telefone sem decifrar; sem a chave do servidor não dá para testar números."""
    secret = get_settings().encryption_keys.split(",")[0].strip().encode()
    return hmac.new(secret, phone.encode(), hashlib.sha256).hexdigest()


def attach(db: Session, order: Order, phone: str, came_from: str) -> None:
    """Liga a nova compra à que foi abandonada, pelo link enviado ou pelo mesmo telefone."""
    since = utcnow() - CREDIT
    match = [Order.public_token == came_from] if came_from else []
    if phone:
        order.contact_enc, order.contact_key = encrypt(phone), _key(phone)
        match.append(Order.contact_key == order.contact_key)
    if not match:
        return
    order.recovered_from_id = db.scalars(
        select(Order.id).where(Order.account_id == order.account_id, Order.currency == "BRL", Order.status.in_(UNPAID),
                               Order.contacted_at >= since, or_(*match)).order_by(Order.id.desc())).first()
    if phone:  # a tentativa nova substitui as antigas na lista
        db.execute(update(Order).where(Order.account_id == order.account_id, Order.contact_key == order.contact_key, Order.status.in_(UNPAID))
                   .values(contact_enc=None, contact_key=None))


def attach_stars(db: Session, order: Order) -> None:
    order.recovered_from_id = db.scalars(
        select(Order.id).where(Order.customer_id == order.customer_id, Order.method == "stars", Order.status.in_(UNPAID),
                               Order.contacted_at >= utcnow() - CREDIT).order_by(Order.id.desc())).first()


def forget_contact(db: Session, order: Order) -> None:
    """Pagou: o telefone não é mais necessário, nem nas tentativas anteriores."""
    if order.recovered_from_id:
        db.execute(update(Order).where(Order.id == order.recovered_from_id).values(contact_enc=None, contact_key=None))
    if order.contact_key:
        db.execute(update(Order).where(Order.account_id == order.account_id, Order.contact_key == order.contact_key)
                   .values(contact_enc=None, contact_key=None))
    order.contact_enc = order.contact_key = None


def purge(db: Session) -> None:
    db.execute(update(Order).where(Order.contact_enc.is_not(None), Order.created_at < utcnow() - KEEP)
               .values(contact_enc=None, contact_key=None))


# ---------- Stars ----------
def schedule_reminder(db: Session, order: Order) -> None:
    if order.bot.recovery_minutes:
        enqueue(db, "recover_stars", {"order_id": order.id}, account_id=order.account_id,
                run_at=utcnow() + timedelta(minutes=order.bot.recovery_minutes), dedupe=f"recover:{order.id}")


def should_remind(db: Session, order: Order) -> bool:
    c, bot = order.customer, order.bot
    if (order.status != OrderStatus.PENDING or order.contacted_at or not bot.recovery_minutes or not bot.active
            or not c.reachable or c.blocked or c.no_offers or db.get(Account, order.account_id).status != "active"):
        return False
    other = db.scalars(select(Order.id).where(Order.customer_id == c.id, Order.id != order.id, or_(
        Order.id > order.id,  # só a tentativa mais recente gera lembrete
        Order.paid_at >= order.created_at,
        Order.contacted_at > utcnow() - timedelta(hours=24),
    )).limit(1)).first()
    return other is None


def quiet_until(now: datetime) -> datetime | None:
    """De noite ninguém recebe lembrete: devolve a hora em que pode ser enviado."""
    t = texts.local(now)
    if NIGHT_END <= t.hour < NIGHT_START:
        return None
    morning = t.replace(hour=NIGHT_END, minute=0, second=0, microsecond=0)
    return morning + timedelta(days=1) if t.hour >= NIGHT_START else morning


# ---------- Pix ----------
def waiting(db: Session, account_id: int) -> list[Order]:
    now = utcnow()
    return list(db.scalars(select(Order).where(
        Order.account_id == account_id, Order.status.in_(UNPAID), Order.contact_enc.is_not(None),
        Order.created_at < now - WAIT, Order.created_at > now - SHOW,
    ).order_by(Order.contacted_at.is_not(None), Order.id.desc()).limit(200)))


def whatsapp_url(order: Order) -> str | None:
    if order.status not in UNPAID or not order.contact_enc:
        return None
    link = f"{get_settings().public_url}/c/{order.plan.slug}?r={order.public_token}"
    text = (f"Oi! Vi que o Pix de {texts.money(order.amount)} do plano {order.plan_name} não foi concluído. "
            f"Precisa de ajuda? Se ainda quiser, é só gerar outro aqui: {link}")
    return f"https://wa.me/{decrypt(order.contact_enc)}?text={quote(text)}"


def results(db: Session, account_id: int, since: datetime) -> dict[str, tuple[int, int]]:
    """Vendas pagas depois de um contato, por moeda: (quantidade, valor bruto)."""
    first = aliased(Order)
    rows = db.execute(
        select(Order.currency, func.count(), func.sum(Order.amount)).outerjoin(first, first.id == Order.recovered_from_id)
        .where(Order.account_id == account_id, Order.status == OrderStatus.PAID, Order.paid_at >= since,
               or_(Order.paid_at.between(Order.contacted_at, Order.contacted_at + CREDIT), first.id.is_not(None))).group_by(Order.currency)).all()
    return {c: (n, int(total)) for c, n, total in rows}
