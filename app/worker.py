"""Processo de segundo plano: executa a fila e agenda vencimentos, lembretes e remoções."""
import logging
import signal
import time
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import new_session
from app.models import (
    Bot,
    Chat,
    Customer,
    Job,
    LoginSession,
    Membership,
    Order,
    OrderStatus,
    ProcessedUpdate,
    RateLimit,
    WorkerHeartbeat,
    utcnow,
)
from app.services import access, payments, recovery, texts
from app.services.botflow import bot_plans, plan_buttons, tg
from app.services.gateways import GatewayError
from app.services.queue import Reschedule, enqueue
from app.services.telegram import TelegramError

log = logging.getLogger("worker")
MAX_ATTEMPTS = 8


# ---------- tarefas ----------
def _send_links(db: Session, customer: Customer, memberships: list[Membership]) -> None:
    api = tg(db.get(Bot, customer.bot_id))
    bot = db.get(Bot, customer.bot_id)
    buttons = []
    for m in memberships:
        member = {}
        try:
            member = api.call("getChatMember", chat_id=m.chat.telegram_chat_id, user_id=customer.telegram_user_id)
        except TelegramError as e:
            if e.code != 400:
                raise
        inside = member.get("status") in ("creator", "administrator", "member") or member.get("is_member")
        if member.get("status") == "kicked":
            api.call("unbanChatMember", chat_id=m.chat.telegram_chat_id, user_id=customer.telegram_user_id, only_if_banned=True)
        if not inside:
            link = api.call("createChatInviteLink", chat_id=m.chat.telegram_chat_id, creates_join_request=True,
                            name=f"PixBot {customer.id}", expire_date=int((utcnow() + timedelta(hours=24)).timestamp()))
            buttons.append([{"text": f"Entrar em {m.chat.title}"[:60], "url": link["invite_link"]}])
    expiries = [m.expires_at for m in memberships]
    until = None if None in expiries else min(expiries)
    api.send(customer.telegram_user_id,
             texts.render(bot, "access", nome=customer.name, vencimento=texts.when(until), grupo=", ".join(m.chat.title for m in memberships)),
             buttons)


def deliver_access(db: Session, p: dict) -> None:
    order = db.get(Order, p["order_id"])
    if order.status != OrderStatus.PAID or not order.customer:
        return
    send_links(db, {"customer_id": order.customer_id, "chat_ids": [c.id for c in order.plan.chats]})


def send_links(db: Session, p: dict) -> None:
    customer = db.get(Customer, p["customer_id"])
    q = select(Membership).where(Membership.customer_id == customer.id, Membership.status == "active")
    if p.get("chat_ids"):
        q = q.where(Membership.chat_id.in_(p["chat_ids"]))
    rows = list(db.scalars(q))
    if rows:
        _send_links(db, customer, rows)


def kick(db: Session, p: dict) -> None:
    m = db.scalars(select(Membership).where(Membership.id == p["membership_id"]).with_for_update()).one()
    if m.status == "active":
        return  # renovou antes da remoção
    api = tg(m.chat.bot)
    who = {"chat_id": m.chat.telegram_chat_id, "user_id": m.customer.telegram_user_id}
    api.call("banChatMember", **who)
    if not m.customer.blocked:
        api.call("unbanChatMember", only_if_banned=True, **who)  # remove sem impedir uma volta futura
    access.log_event(db, m, "kicked")
    if m.status == "expired" and m.customer.reachable:
        enqueue(db, "send_expired", {"membership_id": m.id}, account_id=m.account_id)


def _offer(db: Session, m: Membership, key: str) -> None:
    bot = m.chat.bot
    text = texts.render(bot, key, nome=m.customer.name, grupo=m.chat.title, vencimento=texts.when(m.expires_at))
    plans = [p for p in bot_plans(db, bot, m.customer) if not p.is_trial and m.chat_id in [c.id for c in p.chats]]
    tg(bot).send(m.customer.telegram_user_id, text, plan_buttons(plans))


def send_expired(db: Session, p: dict) -> None:
    m = db.get(Membership, p["membership_id"])
    if m.status == "expired":
        _offer(db, m, "expired")


def send_reminder(db: Session, p: dict) -> None:
    m = db.get(Membership, p["membership_id"])
    if m.status == "active" and m.expires_at and m.expires_at.isoformat() == p["expires_at"]:
        _offer(db, m, "reminder")


def check_pix(db: Session, p: dict) -> None:
    order = db.get(Order, p["order_id"])
    if order.status == OrderStatus.PENDING or p.get("expect"):
        payments.confirm_pix(db, order.id, expect_paid=p.get("expect") == "paid")


def recover_stars(db: Session, p: dict) -> None:
    """Um único lembrete para quem abriu a cobrança em Stars e não pagou."""
    order = db.get(Order, p["order_id"])
    if not recovery.should_remind(db, order):
        return
    wake = recovery.quiet_until(utcnow())
    if wake:
        raise Reschedule(wake)
    plan, customer = order.plan, order.customer
    if plan.id not in [x.id for x in bot_plans(db, order.bot, customer)]:
        return
    order.contacted_at = utcnow()
    tg(order.bot).send(customer.telegram_user_id, texts.render(order.bot, "recovery", nome=customer.name, plano=plan.name),
                       [*plan_buttons([plan]), [{"text": "Não quero lembretes", "callback_data": "nooffers:"}]])


def notify_owner(db: Session, p: dict) -> None:
    bot = db.get(Bot, p["bot_id"])
    if bot.owner_chat_id:
        tg(bot).send(bot.owner_chat_id, texts.to_html(p["text"]))


def notify_sale(db: Session, p: dict) -> None:
    o = db.get(Order, p["order_id"])
    fees = texts.money((o.gateway_fee or 0) + o.platform_fee, o.currency) + (" (estimada)" if o.gateway_fee_estimated else "")
    who = o.customer.name if o.customer else "aguardando abrir o bot"
    kind = "RENOVAÇÃO APROVADA" if o.is_renewal else "NOVA VENDA APROVADA"
    text = (f"🟢 **{kind}**\n\nPlano: {o.plan_name}\nValor bruto: {texts.money(o.amount, o.currency)}\nTaxas: {fees}\n"
            f"Valor líquido: {texts.money(o.net, o.currency)}\nCliente: {who}\n"
            f"Pagamento: {'Telegram Stars' if o.method == 'stars' else 'Pix'}\nStatus: Aprovado")
    notify_owner(db, {"bot_id": o.bot_id, "text": text})


def notify_refund(db: Session, p: dict) -> None:
    o = db.get(Order, p["order_id"])
    notify_owner(db, {"bot_id": o.bot_id, "text": f"↩️ **VENDA ESTORNADA**\n\nPlano: {o.plan_name}\nValor: {texts.money(o.amount, o.currency)}\nO prazo comprado foi retirado."})


HANDLERS = {f.__name__: f for f in (
    deliver_access, send_links, kick, send_expired, send_reminder, check_pix, recover_stars, notify_owner, notify_sale, notify_refund)}


# ---------- execução ----------
def _mark_unreachable(db: Session, job: Job) -> None:
    ref = job.payload.get("membership_id")
    m = db.get(Membership, ref) if ref else None
    if m and job.kind in ("send_reminder", "send_expired"):
        m.customer.reachable = False
    if job.kind == "recover_stars":
        db.get(Order, job.payload["order_id"]).customer.reachable = False


def run_one(db: Session) -> bool:
    """Executa uma tarefa vencida. Devolve False se não havia nenhuma."""
    job = db.scalars(
        select(Job).where(Job.status == "queued", Job.run_at <= utcnow()).order_by(Job.run_at, Job.id).limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if not job:
        db.rollback()
        return False
    job_id, kind, payload = job.id, job.kind, job.payload
    # Reserva por 5 minutos: se o processo cair no meio, a tarefa volta sozinha para a fila.
    job.run_at = utcnow() + timedelta(minutes=5)
    job.attempts += 1
    attempts = job.attempts
    db.commit()
    try:
        HANDLERS[kind](db, payload)
        job = db.get(Job, job_id)
        job.status, job.last_error = "done", None
        db.commit()
        return True
    except Reschedule as r:
        db.rollback()
        job = db.get(Job, job_id)
        job.run_at, job.attempts = r.at, attempts - 1
    except Exception as e:
        db.rollback()
        job = db.get(Job, job_id)
        known = isinstance(e, TelegramError | GatewayError)
        job.last_error = str(e)[:500] if known else f"{type(e).__name__}: {e}"[:500]
        retry_after = getattr(e, "retry_after", None)
        if retry_after:
            job.run_at, job.attempts = utcnow() + timedelta(seconds=retry_after + 1), attempts - 1
        elif getattr(e, "permanent", False) or attempts >= MAX_ATTEMPTS:
            job.status = "failed"
            if getattr(e, "code", 0) == 403:
                _mark_unreachable(db, job)
            log.error("Tarefa %s (%s) falhou de vez: %s", job_id, kind, job.last_error)
        else:
            delay = 65 if kind == "check_pix" else min(3600, 10 * 3 ** (attempts - 1))
            job.run_at = utcnow() + timedelta(seconds=delay)
            log.warning("Tarefa %s (%s) falhou, nova tentativa em %ss: %s", job_id, kind, delay, job.last_error)
    db.commit()
    return True


def schedule(db: Session) -> None:
    """Procura vencimentos e lembretes. Tudo sai do banco: reiniciar o servidor não perde nada."""
    now = utcnow()
    due = db.scalars(select(Membership).where(Membership.status == "active", Membership.expires_at <= now)
                     .with_for_update(skip_locked=True).limit(500)).all()
    for m in due:
        access.end(db, m, "expired")
    db.commit()

    for bot in db.scalars(select(Bot).where(Bot.active.is_(True))):
        for days in bot.reminder_days or []:
            edge = timedelta(days=days)
            rows = db.scalars(
                select(Membership).join(Chat).join(Customer, Customer.id == Membership.customer_id).where(
                    Chat.bot_id == bot.id, Membership.status == "active", Customer.reachable.is_(True), Customer.blocked.is_(False),
                    Membership.expires_at > now, Membership.expires_at <= now + edge,
                    # Não manda aviso de "3 dias" logo depois de comprar um plano mais curto que isso.
                    Membership.expires_at - edge > Membership.renewed_at,
                    # Depois de uma queda longa, envia só o lembrete mais próximo do vencimento.
                    Membership.expires_at > now + timedelta(days=max([d for d in bot.reminder_days if d < days], default=0)),
                ))
            for m in rows:
                stamp = m.expires_at.isoformat()
                enqueue(db, "send_reminder", {"membership_id": m.id, "expires_at": stamp}, account_id=m.account_id,
                        dedupe=f"reminder:{m.id}:{stamp}:{days}")
    db.execute(insert(WorkerHeartbeat).values(id=1, at=now).on_conflict_do_update(index_elements=["id"], set_={"at": now}))
    db.commit()


def cleanup(db: Session) -> None:
    now = utcnow()
    db.execute(delete(ProcessedUpdate).where(ProcessedUpdate.at < now - timedelta(days=3)))
    db.execute(delete(LoginSession).where(LoginSession.expires_at < now))
    db.execute(delete(RateLimit).where(RateLimit.window_start < now - timedelta(days=1)))
    recovery.purge(db)
    # Avisos ao dono podem conter mensagens de compradores: não ficam guardados.
    db.execute(delete(Job).where(Job.kind == "notify_owner", Job.status != "queued", Job.run_at < now - timedelta(days=7)))
    # Tarefas com dedupe de lembrete e entrega são mantidas por 90 dias para não repetir envios.
    db.execute(delete(Job).where(Job.status == "done", Job.run_at < now - timedelta(days=90)))
    db.commit()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # o log do httpx mostraria URLs com o token do bot
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("Worker iniciado")
    next_schedule = next_cleanup = 0.0
    while running:
        try:
            with new_session() as db:
                if time.monotonic() >= next_schedule:
                    schedule(db)
                    next_schedule = time.monotonic() + 20
                if time.monotonic() >= next_cleanup:
                    cleanup(db)
                    next_cleanup = time.monotonic() + 3600
                busy = run_one(db)
            if not busy:
                time.sleep(1)
        except Exception:
            log.exception("Erro no ciclo do worker; tentando de novo em 5s")
            time.sleep(5)


if __name__ == "__main__":
    main()
