"""Painel do cliente. Todo registro é aberto por owned() ou filtrado por account_id."""
import csv
import io
import re
import secrets
from datetime import datetime, timedelta

import pyotp
import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import (
    AccessEvent,
    Account,
    AuditLog,
    Bot,
    Chat,
    Customer,
    Gateway,
    Job,
    LoginSession,
    Membership,
    Order,
    OrderStatus,
    Plan,
    User,
    utcnow,
)
from app.security import (
    audit,
    check_totp,
    decrypt,
    encrypt,
    hash_password,
    hit_limit,
    random_token,
    verify_password,
)
from app.services import access, botflow, metrics, payments, recovery, texts
from app.services.gateways import PROVIDERS, GatewayError
from app.services.queue import enqueue
from app.services.telegram import Telegram, TelegramError
from app.web import client_ip, current_user, go, owned, page, read_session

router = APIRouter(prefix="/painel")
Me = Depends(current_user)
Db = Depends(get_db)
PAGE = 50
MAX_AMOUNT = {"minutes": 525_600, "hours": 8_760, "days": 3_650, "weeks": 520, "months": 120, "years": 10}


def parse_cents(value: str) -> int | None:
    """'1.234,56', '19,99' ou '20' -> centavos. Inválido ou negativo -> None."""
    v = value.strip().replace("R$", "").replace(" ", "")
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    if not re.fullmatch(r"\d{1,8}(\.\d{1,2})?", v):
        return None
    whole, _, frac = v.partition(".")
    return int(whole) * 100 + int(frac.ljust(2, "0") or 0)


def period(unit: str, amount: int) -> int | None:
    """Quantidade válida para a unidade, ou None. Vitalício ignora a quantidade digitada."""
    if unit == "lifetime":
        return 1
    return amount if unit in MAX_AMOUNT and 1 <= amount <= MAX_AMOUNT[unit] else None


def note(db: Session, request: Request, user: User, action: str, detail: str = "") -> None:
    audit(db, action, detail, account_id=user.account_id, user_id=user.id, ip=client_ip(request))


def mine(db: Session, model, user: User):
    return db.scalars(select(model).where(model.account_id == user.account_id).order_by(model.id)).all()


# ---------- visão geral ----------
@router.get("")
def overview(request: Request, user: User = Me, db: Session = Db):
    bots, chats, plans = mine(db, Bot, user), mine(db, Chat, user), mine(db, Plan, user)
    steps = [
        ("Adicionar seu bot do BotFather", bool(bots), "/painel/bots", "O @BotFather, no Telegram, cria o bot de graça e dá o token para colar aqui."),
        ("Ativar o bot", any(b.active for b in bots), "/painel/bots", "Assim ele começa a responder aos compradores."),
        ("Tornar o bot administrador do grupo ou canal", any(c.ready for c in chats), "/painel/grupos", "É o que permite aprovar quem pagou e retirar quem venceu."),
        ("Criar um plano", bool(plans), "/painel/planos", "Escolha a duração, o preço e quais grupos ele libera."),
        ("Conectar a PushinPay (para vender por Pix no site)", bool(payments.active_gateway(db, user.account_id)), "/painel/integracoes", "O dinheiro cai direto na sua conta."),
        ("Receber avisos de venda no seu Telegram", any(b.owner_chat_id for b in bots), "/painel/bots", "Cada venda vira uma mensagem para você."),
    ]
    failed = db.scalars(select(Job).where(Job.account_id == user.account_id, Job.status == "failed").order_by(Job.id.desc()).limit(10)).all()
    m = metrics.dashboard(db, user.account_id)
    return page(request, "overview.html", user=user, steps=steps, setup_done=all(s[1] for s in steps[:4]), failed=failed, m=m, latest=metrics.latest(db, user.account_id), peak=max(v for _, v in m["daily"]))


@router.post("/tarefas/{job_id}/repetir")
def retry_job(job_id: int, user: User = Me, db: Session = Db):
    job = owned(db, Job, job_id, user)
    if job.status == "failed":
        job.status, job.attempts, job.run_at = "queued", 0, utcnow()
        db.commit()
    return go("/painel", ok="Tarefa colocada de volta na fila.")


# ---------- bots ----------
@router.get("/bots")
def bots_page(request: Request, user: User = Me, db: Session = Db):
    return page(request, "bots.html", user=user, bots=mine(db, Bot, user), account=user.account)


@router.post("/bots")
def add_bot(request: Request, token: str = Form(max_length=100), user: User = Me, db: Session = Db):
    token = token.strip()
    if not re.fullmatch(r"\d{6,14}:[A-Za-z0-9_-]{30,60}", token):
        return go("/painel/bots", error="Isso não parece um token do BotFather. Ele tem o formato 123456789:AAE...")
    try:
        me = Telegram(token).call("getMe")
    except TelegramError as e:
        return go("/painel/bots", error="O Telegram recusou este token. Gere um novo no BotFather." if e.permanent else "O Telegram não respondeu. Tente de novo.")
    bot = db.scalars(select(Bot).where(Bot.telegram_id == me["id"])).first()
    if bot and bot.account_id != user.account_id:
        return go("/painel/bots", error="Este bot já está vinculado a outra conta.")
    if bot:
        bot.token_enc, bot.username, bot.name = encrypt(token), me["username"], me["first_name"]
        message = "Token atualizado."
        if bot.active:
            try:
                botflow.activate(bot)
            except TelegramError as e:
                return go("/painel/bots", error=f"O token é válido, mas a reativação falhou: {e}")
    else:
        account = db.get(Account, user.account_id, with_for_update=True)
        if len(mine(db, Bot, user)) >= account.max_bots:
            return go("/painel/bots", error=f"Seu plano permite {account.max_bots} bot(s).")
        bot = Bot(account_id=user.account_id, telegram_id=me["id"], username=me["username"], name=me["first_name"], token_enc=encrypt(token),
                  webhook_key=random_token(), webhook_secret_enc=encrypt(random_token()), owner_link_code=secrets.token_hex(12), texts={}, active=False)
        db.add(bot)
        message = f"Bot @{me['username']} adicionado. Agora ative-o."
    note(db, request, user, "bot_token_salvo", f"@{me['username']}")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return go("/painel/bots", error="Este bot já está cadastrado.")
    return go("/painel/bots", ok=message)


@router.post("/bots/{bot_id}/estado")
def toggle_bot(bot_id: int, request: Request, active: str = Form(), user: User = Me, db: Session = Db):
    bot = owned(db, Bot, bot_id, user)
    try:
        botflow.activate(bot) if active == "1" else botflow.deactivate(bot)
    except TelegramError as e:
        db.rollback()
        bot = owned(db, Bot, bot_id, user)
        bot.last_error = str(e)
        db.commit()
        return go("/painel/bots", error=f"O Telegram respondeu: {e}")
    note(db, request, user, "bot_ativado" if bot.active else "bot_desativado", f"@{bot.username}")
    db.commit()
    return go("/painel/bots", ok="Bot ativado." if bot.active else "Bot desativado.")


@router.get("/bots/{bot_id}/mensagens")
def messages_page(bot_id: int, request: Request, user: User = Me, db: Session = Db):
    bot = owned(db, Bot, bot_id, user)
    items = [(k, label, texts.raw(bot, k)) for k, (label, _) in texts.DEFAULTS.items()]
    return page(request, "messages.html", user=user, bot=bot, items=items, variables=texts.VARIABLES)


@router.post("/bots/{bot_id}/mensagens")
async def save_messages(bot_id: int, request: Request, user: User = Me, db: Session = Db):
    bot = owned(db, Bot, bot_id, user)
    form = await request.form()
    new = {}
    for key, (label, default) in texts.DEFAULTS.items():
        value = str(form.get(key, "")).replace("\r\n", "\n").strip()
        if len(value) > 1500:
            return go(f"/painel/bots/{bot_id}/mensagens", error=f"A mensagem “{label}” passou de 1.500 caracteres.")
        if value and value != default:
            new[key] = value
    image = str(form.get("image", "")).strip()
    if image and (not image.startswith("https://") or len(image) > 500):
        return go(f"/painel/bots/{bot_id}/mensagens", error="O endereço da imagem precisa começar com https://")
    days = {int(d) for d in re.findall(r"\d+", str(form.get("days", "")))[:5]}
    if any(d < 1 or d > 60 for d in days):
        return go(f"/painel/bots/{bot_id}/mensagens", error="Os lembretes devem ficar entre 1 e 60 dias antes.")
    minutes = str(form.get("recovery_minutes", bot.recovery_minutes)).strip()
    if not minutes.isdecimal() or int(minutes) > 1380 or 0 < int(minutes) < 5:
        return go(f"/painel/bots/{bot_id}/mensagens", error="O lembrete de compra deve ficar entre 5 e 1.380 minutos, ou 0 para desligar.")
    bot.recovery_minutes = int(minutes)
    bot.texts, bot.welcome_image_url, bot.reminder_days = new, image or None, sorted(days, reverse=True)
    note(db, request, user, "mensagens_alteradas", f"@{bot.username}")
    db.commit()
    return go(f"/painel/bots/{bot_id}/mensagens", ok="Mensagens salvas.")


# ---------- grupos ----------
@router.get("/grupos")
def chats_page(request: Request, user: User = Me, db: Session = Db):
    counts = dict(db.execute(select(Membership.chat_id, func.count()).where(Membership.account_id == user.account_id, Membership.status == "active").group_by(Membership.chat_id)).all())
    now = utcnow()
    soon = dict(db.execute(select(Membership.chat_id, func.count()).where(Membership.account_id == user.account_id, Membership.status == "active", Membership.expires_at.between(now, now + timedelta(days=7))).group_by(Membership.chat_id)).all())
    events = db.execute(select(AccessEvent, Chat.title, Customer.name).join(Chat).outerjoin(Customer, Customer.id == AccessEvent.customer_id)
                        .where(AccessEvent.account_id == user.account_id).order_by(AccessEvent.id.desc()).limit(40)).all()
    return page(request, "chats.html", user=user, chats=mine(db, Chat, user), counts=counts, soon=soon, events=events, account=user.account)


@router.post("/grupos/{chat_id}/conferir")
def recheck_chat(chat_id: int, user: User = Me, db: Session = Db):
    chat = owned(db, Chat, chat_id, user)
    api = botflow.tg(chat.bot)
    try:
        info = api.call("getChat", chat_id=chat.telegram_chat_id)
        member = api.call("getChatMember", chat_id=chat.telegram_chat_id, user_id=chat.bot.telegram_id)
    except TelegramError as e:
        if e.permanent:
            chat.is_admin = chat.can_invite = chat.can_restrict = False
        db.commit()
        return go("/painel/grupos", error=f"O Telegram respondeu: {e}")
    chat.title, chat.kind = info.get("title", "")[:255], info["type"]
    chat.is_admin = member["status"] == "administrator"
    chat.can_invite = chat.is_admin and bool(member.get("can_invite_users"))
    chat.can_restrict = chat.is_admin and bool(member.get("can_restrict_members"))
    db.commit()
    return go("/painel/grupos", ok="Permissões atualizadas.")


# ---------- planos ----------
@router.get("/planos")
def plans_page(request: Request, editar: int | None = None, user: User = Me, db: Session = Db):
    edit = owned(db, Plan, editar, user) if editar else None
    return page(request, "plans.html", user=user, plans=mine(db, Plan, user), chats=mine(db, Chat, user), bots=mine(db, Bot, user), edit=edit, units=texts.UNITS)


@router.post("/planos")
def save_plan(
    request: Request, plan_id: int | None = Form(None), bot_id: int = Form(), name: str = Form(max_length=80), description: str = Form("", max_length=400),
    unit: str = Form(), amount: int = Form(1), price: str = Form(""), stars: str = Form(""), trial: str = Form(""), chat_ids: list[int] = Form([]),
    user: User = Me, db: Session = Db,
):
    back = f"/painel/planos?editar={plan_id}" if plan_id else "/painel/planos"
    bot = owned(db, Bot, bot_id, user)
    chats = db.scalars(select(Chat).where(Chat.id.in_(chat_ids), Chat.account_id == user.account_id, Chat.bot_id == bot.id)).all()
    if (amount := period(unit, amount)) is None:
        return go(back, error="Duração inválida.")
    if not name.strip():
        return go(back, error="Dê um nome ao plano.")
    if not chats:
        return go(back, error="Escolha pelo menos um grupo ou canal deste bot.")
    is_trial = trial == "1"
    cents = parse_cents(price) if price.strip() and not is_trial else None
    n_stars = int(stars) if stars.strip().isdigit() and not is_trial else None
    if not is_trial:
        if price.strip() and (cents is None or not 50 <= cents <= 10_000_000):
            return go(back, error="Preço em reais inválido. O mínimo é R$ 0,50.")
        if stars.strip() and (n_stars is None or not 1 <= n_stars <= 10_000):
            return go(back, error="O preço em Stars deve ficar entre 1 e 10.000.")
        if cents is None and n_stars is None:
            return go(back, error="Informe o preço em Pix, em Stars ou nos dois.")
    elif unit == "lifetime":
        return go(back, error="O teste gratuito precisa ter prazo.")
    plan = owned(db, Plan, plan_id, user) if plan_id else Plan(account_id=user.account_id, slug=secrets.token_hex(6), active=True)
    plan.bot_id, plan.name, plan.description, plan.unit = bot.id, name.strip(), description.strip(), unit
    plan.amount, plan.price_cents, plan.price_stars, plan.is_trial, plan.chats = amount, cents, n_stars, is_trial, list(chats)
    db.add(plan)
    note(db, request, user, "plano_salvo", f"{plan.name} pix={cents} stars={n_stars}")
    db.commit()
    return go("/painel/planos", ok="Plano salvo.")


@router.post("/planos/{plan_id}/estado")
def toggle_plan(plan_id: int, request: Request, user: User = Me, db: Session = Db):
    plan = owned(db, Plan, plan_id, user)
    plan.active = not plan.active
    note(db, request, user, "plano_ativado" if plan.active else "plano_desativado", plan.name)
    db.commit()
    return go("/painel/planos", ok="Plano ativado." if plan.active else "Plano desativado. Quem já comprou continua com acesso.")


# ---------- assinantes ----------
def _members(user: User, q: str, status: str):
    stmt = select(Membership).join(Customer).join(Chat, Chat.id == Membership.chat_id).where(Membership.account_id == user.account_id)
    if q:
        like = "%" + re.sub(r"([%_\\])", r"\\\1", q.lstrip("@")) + "%"
        cond = [Customer.name.ilike(like), Customer.username.ilike(like)]
        if q.isdigit() and len(q) < 19:
            cond.append(Customer.telegram_user_id == int(q))
        stmt = stmt.where(or_(*cond))
    now = utcnow()
    if status == "active":
        stmt = stmt.where(Membership.status == "active")
    elif status == "soon":
        stmt = stmt.where(Membership.status == "active", Membership.expires_at.between(now, now + timedelta(days=3)))
    elif status == "lifetime":
        stmt = stmt.where(Membership.status == "active", Membership.expires_at.is_(None))
    elif status == "ended":
        stmt = stmt.where(Membership.status != "active")
    elif status == "blocked":
        stmt = stmt.where(Customer.blocked.is_(True))
    return stmt.order_by(Membership.id.desc())


@router.get("/assinantes")
def members_page(request: Request, q: str = "", status: str = "", p: int = 1, user: User = Me, db: Session = Db):
    p = max(1, min(p, 100_000))
    rows = db.scalars(_members(user, q[:80], status).offset((p - 1) * PAGE).limit(PAGE + 1)).all()
    return page(request, "members.html", user=user, rows=rows[:PAGE], more=len(rows) > PAGE, p=p, q=q, status=status, chats=mine(db, Chat, user), units=texts.UNITS)


@router.get("/assinantes.csv")
def export_members(request: Request, q: str = "", status: str = "", user: User = Me, db: Session = Db):
    def safe(v) -> str:  # nome iniciado por = + - @ viraria fórmula ao abrir no Excel
        v = "" if v is None else str(v)
        return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["telegram_id", "nome", "usuario", "grupo", "situacao", "vencimento", "origem"])
    for m in db.scalars(_members(user, q[:80], status)):
        w.writerow([m.customer.telegram_user_id, safe(m.customer.name), safe(m.customer.username), safe(m.chat.title), m.status,
                    texts.local(m.expires_at).strftime("%d/%m/%Y %H:%M") if m.expires_at else "vitalicio", m.source])
    note(db, request, user, "assinantes_exportados")
    db.commit()
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=assinantes.csv"})


@router.post("/assinantes")
def gift(request: Request, telegram_id: str = Form(), chat_id: int = Form(), unit: str = Form(), amount: int = Form(1), user: User = Me, db: Session = Db):
    chat = owned(db, Chat, chat_id, user)
    if not re.fullmatch(r"\d{3,16}", telegram_id.strip()):
        return go("/painel/assinantes", error="Informe o ID numérico do Telegram, não o @usuário.")
    if (amount := period(unit, amount)) is None:
        return go("/painel/assinantes", error="Duração inválida.")
    customer = _customer(db, chat, int(telegram_id), "")
    if customer.blocked:
        return go("/painel/assinantes", error="Este usuário está bloqueado. Desbloqueie antes.")
    m, _ = access.lock_membership(db, customer, chat, "gift")
    access.extend(db, m, unit, amount)
    access.log_event(db, m, "gift")
    if customer.reachable:
        enqueue(db, "send_links", {"customer_id": customer.id, "chat_ids": [chat.id]}, account_id=user.account_id)
    note(db, request, user, "acesso_concedido", f"{telegram_id} em {chat.title}: {texts.duration(unit, amount)}")
    db.commit()
    tip = "O convite foi enviado pelo bot." if customer.reachable else f"Peça para a pessoa abrir @{chat.bot.username} e enviar /meuacesso para receber o convite."
    return go("/painel/assinantes", ok=f"Acesso concedido até: {texts.when(m.expires_at)}. {tip}")


def _customer(db: Session, chat: Chat, telegram_id: int, name: str) -> Customer:
    c = db.scalars(select(Customer).where(Customer.bot_id == chat.bot_id, Customer.telegram_user_id == telegram_id)).first()
    if not c:
        c = Customer(account_id=chat.account_id, bot_id=chat.bot_id, telegram_user_id=telegram_id, name=name[:200], blocked=False, reachable=False)
        db.add(c)
        db.flush()
    return c


@router.post("/assinantes/importar")
def import_members(request: Request, file: UploadFile, chat_id: int = Form(), user: User = Me, db: Session = Db):
    """Linhas: telegram_id;nome;vencimento (DD/MM/AAAA, ou vazio/vitalicio)."""
    chat = owned(db, Chat, chat_id, user)
    raw = file.file.read(5_000_001)
    if len(raw) > 5_000_000:
        return go("/painel/assinantes", error="Arquivo maior que 5 MB.")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("latin-1")
    added = skipped = 0
    errors: list[int] = []
    for n, line in enumerate(csv.reader(io.StringIO(content), delimiter=";" if ";" in content.split("\n")[0] else ","), 1):
        if not line or not "".join(line).strip() or (n == 1 and not line[0].strip().isdigit()):
            continue
        due = line[2].strip().lower() if len(line) > 2 else ""
        try:
            tid = int(line[0].strip())
            if not 0 < tid < 10**16:
                raise ValueError
            expires = None if due in ("", "vitalicio", "vitalício") else metrics.day_start(datetime.strptime(due[:10], "%d/%m/%Y").date()) + timedelta(hours=23, minutes=59)
            if expires and expires <= utcnow():
                raise ValueError
        except ValueError:
            errors.append(n)
            continue
        customer = _customer(db, chat, tid, line[1].strip() if len(line) > 1 else "")
        m, new = access.lock_membership(db, customer, chat, "import")
        if customer.blocked or (not new and m.status == "active"):
            skipped += 1
            continue
        m.status, m.expires_at, m.renewed_at = "active", expires, utcnow()
        access.log_event(db, m, "imported")
        added += 1
    note(db, request, user, "assinantes_importados", f"{chat.title}: {added} incluídos, {skipped} ignorados, {len(errors)} com erro")
    db.commit()
    text = f"{added} importado(s), {skipped} já ativo(s) ou bloqueado(s)."
    if errors:
        text += f" Linhas com erro ou data vencida: {', '.join(map(str, errors[:15]))}{'…' if len(errors) > 15 else ''}."
    return go("/painel/assinantes", ok=text)


@router.post("/assinantes/{member_id}/{action}")
def member_action(member_id: int, action: str, request: Request, unit: str = Form("days"), amount: int = Form(1), user: User = Me, db: Session = Db):
    m = owned(db, Membership, member_id, user)
    db.execute(select(Membership.id).where(Membership.id == m.id).with_for_update())
    db.refresh(m)
    if action == "prorrogar":
        if (amount := period(unit, amount)) is None:
            return go("/painel/assinantes", error="Duração inválida.")
        if m.customer.blocked:
            return go("/painel/assinantes", error="Desbloqueie o assinante antes de prorrogar.")
        access.extend(db, m, unit, amount)
        access.log_event(db, m, "extended")
        if m.customer.reachable:
            enqueue(db, "send_links", {"customer_id": m.customer_id, "chat_ids": [m.chat_id]}, account_id=user.account_id)
        ok = f"Acesso prorrogado até: {texts.when(m.expires_at)}."
    elif action == "remover":
        if m.status != "active":
            return go("/painel/assinantes", error="Este acesso já está encerrado.")
        m.expires_at = utcnow()
        access.end(db, m, "removed")
        ok = "Remoção agendada. O assinante sai do grupo em instantes."
    elif action == "bloquear":
        m.customer.blocked = True
        for other in db.scalars(select(Membership).where(Membership.customer_id == m.customer_id).with_for_update()):
            other.expires_at = utcnow() if other.status == "active" else other.expires_at
            access.end(db, other, "removed")
        ok = "Assinante bloqueado e removido de todos os grupos deste bot."
    elif action == "desbloquear":
        m.customer.blocked = False
        ok = "Assinante desbloqueado. Ele pode comprar novamente."
    else:
        raise HTTPException(404)
    note(db, request, user, f"assinante_{action}", f"{m.customer.telegram_user_id} em {m.chat.title}")
    db.commit()
    return go("/painel/assinantes", ok=ok)


# ---------- vendas e financeiro ----------
@router.get("/vendas")
def sales_page(request: Request, status: str = "", p: int = 1, user: User = Me, db: Session = Db):
    p = max(1, min(p, 100_000))
    stmt = select(Order).where(Order.account_id == user.account_id).order_by(Order.id.desc())
    if status in [s.value for s in OrderStatus]:
        stmt = stmt.where(Order.status == status)
    rows = db.scalars(stmt.offset((p - 1) * PAGE).limit(PAGE + 1)).all()
    return page(request, "sales.html", user=user, rows=rows[:PAGE], more=len(rows) > PAGE, p=p, status=status)


@router.post("/vendas/{order_id}/estornar")
def refund_sale(order_id: int, request: Request, user: User = Me, db: Session = Db):
    owned(db, Order, order_id, user)
    try:
        payments.refund(db, order_id)
    except (payments.SaleBlocked, GatewayError, TelegramError) as e:
        db.rollback()
        return go("/painel/vendas", error=f"Estorno não realizado: {e}")
    note(db, request, user, "venda_estornada", f"pedido {order_id}")
    db.commit()
    return go("/painel/vendas", ok="Venda estornada e prazo retirado do assinante.")


# ---------- recuperação ----------
@router.get("/recuperacao")
def recovery_page(request: Request, user: User = Me, db: Session = Db):
    return page(request, "recovery.html", user=user, rows=recovery.waiting(db, user.account_id), bots=mine(db, Bot, user),
                done=recovery.results(db, user.account_id, utcnow() - timedelta(days=30)))


@router.get("/recuperacao/{order_id}/whatsapp")
def recovery_call(order_id: int, user: User = Me, db: Session = Db):
    order = owned(db, Order, order_id, user)
    url = recovery.whatsapp_url(order)
    if not url:
        return go("/painel/recuperacao", error="Esta compra já foi paga ou o contato foi apagado.")
    order.contacted_at = utcnow()
    db.commit()
    return go(url)


@router.post("/recuperacao/{order_id}/dispensar")
def recovery_dismiss(order_id: int, user: User = Me, db: Session = Db):
    order = owned(db, Order, order_id, user)
    order.contact_enc = order.contact_key = None
    db.commit()
    return go("/painel/recuperacao", ok="Contato apagado.")


@router.get("/financeiro")
def finance_page(request: Request, de: str = "", ate: str = "", user: User = Me, db: Session = Db):
    t = metrics.today()
    try:
        start = datetime.strptime(de, "%Y-%m-%d").date() if de else t.replace(day=1)
        end = datetime.strptime(ate, "%Y-%m-%d").date() if ate else t
    except ValueError:
        return go("/painel/financeiro", error="Período inválido.")
    a, b = metrics.day_start(start), metrics.day_start(end + timedelta(days=1))
    refunds = db.execute(select(Order.currency, func.count(), func.sum(Order.amount)).where(
        Order.account_id == user.account_id, Order.status == OrderStatus.REFUNDED, Order.refunded_at >= a, Order.refunded_at < b).group_by(Order.currency)).all()
    return page(request, "finance.html", user=user, start=start, end=end, brl=metrics.totals(db, user.account_id, "BRL", a, b),
                stars=metrics.totals(db, user.account_id, "XTR", a, b), refunds=refunds, account=user.account)


# ---------- integrações ----------
@router.get("/integracoes")
def integrations_page(request: Request, user: User = Me, db: Session = Db):
    gateway = db.scalars(select(Gateway).where(Gateway.account_id == user.account_id, Gateway.provider == "pushinpay")).first()
    return page(request, "integrations.html", user=user, gateway=gateway)


@router.post("/integracoes/pushinpay")
def save_gateway(request: Request, token: str = Form("", max_length=300), sandbox: str = Form(""), fee: str = Form("0,35"), active: str = Form(""), user: User = Me, db: Session = Db):
    url = "/painel/integracoes"
    gateway = db.scalars(select(Gateway).where(Gateway.account_id == user.account_id, Gateway.provider == "pushinpay")).first()
    cents, token = parse_cents(fee), token.strip()
    if cents is None:
        return go(url, error="Taxa estimada inválida.")
    if not token and not gateway:
        return go(url, error="Informe o token da PushinPay.")
    if gateway and not token and gateway.sandbox != (sandbox == "1"):
        return go(url, error="Para trocar entre teste e produção, informe também o token daquele ambiente.")
    if token:
        try:
            PROVIDERS["pushinpay"](token, sandbox == "1").check_credentials()
        except GatewayError as e:
            return go(url, error=f"Token não aceito. {e}")
        if not gateway:
            gateway = Gateway(account_id=user.account_id, provider="pushinpay", webhook_key=random_token())
            db.add(gateway)
        gateway.token_enc, gateway.sandbox = encrypt(token), sandbox == "1"
    gateway.estimated_fee_cents, gateway.active = cents, active == "1"
    note(db, request, user, "pushinpay_salva", f"{'token trocado, ' if token else ''}ativa={gateway.active} teste={gateway.sandbox}")
    db.commit()
    return go(url, ok="Integração salva e token conferido na PushinPay." if token else "Integração salva.")


# ---------- configurações ----------
@router.get("/configuracoes")
def settings_page(request: Request, exige2fa: str = "", user: User = Me, db: Session = Db):
    qr = secret = None
    if not user.totp_enabled:
        if not user.totp_secret_enc:
            user.totp_secret_enc = encrypt(pyotp.random_base32())
            db.commit()
        secret = decrypt(user.totp_secret_enc)
        qr = segno.make(pyotp.TOTP(secret).provisioning_uri(user.email, issuer_name="PixBot Pro")).svg_data_uri(scale=4, light="white")
    logs = db.scalars(select(AuditLog).where(AuditLog.account_id == user.account_id).order_by(AuditLog.id.desc()).limit(50)).all()
    return page(request, "settings.html", user=user, qr=qr, secret=secret, logs=logs, need_mfa=bool(exige2fa))


@router.post("/configuracoes/2fa")
def set_mfa(request: Request, code: str = Form(max_length=10), password: str = Form(max_length=200), enable: str = Form(), user: User = Me, db: Session = Db):
    url = "/painel/configuracoes"
    if hit_limit(db, f"mfa:{user.id}", 8, 900):
        return go(url, error="Muitas tentativas. Aguarde 15 minutos.")
    if not verify_password(password, user.password_hash) or not check_totp(user, code):
        return go(url, error="Senha ou código incorreto.")
    user.totp_enabled = enable == "1"
    if user.totp_enabled:
        read_session(request, db).mfa_ok = True
    else:
        user.totp_secret_enc = None
    note(db, request, user, "2fa_ativado" if user.totp_enabled else "2fa_desativado")
    db.commit()
    return go(url, ok="Verificação em duas etapas ativada." if user.totp_enabled else "Verificação em duas etapas desativada.")


@router.post("/configuracoes/senha")
def change_password(request: Request, current: str = Form(max_length=200), new: str = Form(max_length=200), user: User = Me, db: Session = Db):
    url = "/painel/configuracoes"
    if hit_limit(db, f"senha:{user.id}", 8, 900):
        return go(url, error="Muitas tentativas. Aguarde 15 minutos.")
    if not verify_password(current, user.password_hash):
        return go(url, error="A senha atual está incorreta.")
    if len(new) < 10:
        return go(url, error="A nova senha precisa ter pelo menos 10 caracteres.")
    user.password_hash = hash_password(new)
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id, LoginSession.id != read_session(request, db).id))
    note(db, request, user, "senha_alterada")
    db.commit()
    return go(url, ok="Senha alterada. Os outros aparelhos foram desconectados.")


@router.get("/ajuda")
def help_page(request: Request, user: User = Me):
    return page(request, "help.html", user=user, public_url=get_settings().public_url)
