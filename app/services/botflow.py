"""Conversa do bot com o comprador.

Regra do Telegram (Bot Developer Terms, 6.2): dentro do bot, produto digital só pode ser vendido em
Telegram Stars. Por isso este arquivo não oferece Pix nem aponta para o checkout web.
"""
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AccessEvent, Account, Bot, Chat, Customer, Membership, Order, OrderStatus, Plan, utcnow
from app.security import decrypt
from app.services import payments, texts
from app.services.access import chat_access
from app.services.queue import enqueue
from app.services.telegram import ALLOWED_UPDATES, Telegram, TelegramError

log = logging.getLogger(__name__)
COMMANDS = [
    {"command": "start", "description": "Ver planos"},
    {"command": "meuacesso", "description": "Ver validade e links de acesso"},
    {"command": "suporte", "description": "Falar com o suporte"},
    {"command": "termos", "description": "Termos de compra"},
    {"command": "privacidade", "description": "Política de privacidade"},
    {"command": "paysupport", "description": "Problemas com pagamento"},
]


def tg(bot: Bot) -> Telegram:
    return Telegram(decrypt(bot.token_enc))


def activate(bot: Bot) -> None:
    api = tg(bot)
    api.call("setWebhook", url=f"{get_settings().public_url}/webhooks/telegram/{bot.webhook_key}",
             secret_token=decrypt(bot.webhook_secret_enc), allowed_updates=ALLOWED_UPDATES, max_connections=20)
    api.call("setMyCommands", commands=COMMANDS)
    bot.active, bot.last_error = True, None


def deactivate(bot: Bot) -> None:
    tg(bot).call("deleteWebhook")
    bot.active = False


def upsert_customer(db: Session, bot: Bot, user: dict, reachable: bool = False) -> Customer:
    name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))[:200]
    values = {"name": name, "username": user.get("username")}
    if reachable:
        values["reachable"] = True
    db.execute(
        insert(Customer).values(account_id=bot.account_id, bot_id=bot.id, telegram_user_id=user["id"],
                                blocked=False, created_at=utcnow(), **{"reachable": reachable, **values})
        .on_conflict_do_update(index_elements=["bot_id", "telegram_user_id"], set_=values)
    )
    return db.scalars(select(Customer).where(Customer.bot_id == bot.id, Customer.telegram_user_id == user["id"])
                      .execution_options(populate_existing=True)).one()


def bot_plans(db: Session, bot: Bot, customer: Customer | None = None) -> list[Plan]:
    plans = db.scalars(select(Plan).where(Plan.bot_id == bot.id, Plan.active.is_(True)).order_by(Plan.price_stars.nulls_first(), Plan.id)).all()
    used_trial = customer and db.scalars(select(Order.id).where(Order.customer_id == customer.id, Order.method == "trial")).first()
    return [p for p in plans if p.chats and all(c.ready for c in p.chats)
            and ((p.is_trial and not used_trial) or (not p.is_trial and p.price_stars))]


def plan_buttons(plans: list[Plan]) -> list[list[dict]]:
    return [[{"text": f"{p.name} — {'grátis' if p.is_trial else texts.money(p.price_stars, 'XTR')}", "callback_data": f"plan:{p.id}"}]
            for p in plans]


def show_menu(db: Session, bot: Bot, customer: Customer, chat_id: int) -> None:
    plans = bot_plans(db, bot, customer)
    text = texts.render(bot, "welcome", nome=customer.name)
    if not plans:
        text = texts.render(bot, "no_plans", nome=customer.name)
    tg(bot).send(chat_id, text, plan_buttons(plans), photo=bot.welcome_image_url)


def handle_update(db: Session, bot: Bot, update: dict) -> None:
    if "pre_checkout_query" in update:
        return _pre_checkout(db, bot, update["pre_checkout_query"])
    if "message" in update:
        return _message(db, bot, update["message"])
    if "callback_query" in update:
        return _callback(db, bot, update["callback_query"])
    if "my_chat_member" in update:
        return _bot_membership(db, bot, update["my_chat_member"])
    if "chat_member" in update:
        return _user_membership(db, bot, update["chat_member"])
    if "chat_join_request" in update:
        return _join_request(db, bot, update["chat_join_request"])


def _message(db: Session, bot: Bot, msg: dict) -> None:
    chat = msg["chat"]
    if chat["type"] != "private":
        if "migrate_to_chat_id" in msg:
            row = db.scalars(select(Chat).where(Chat.bot_id == bot.id, Chat.telegram_chat_id == chat["id"])).first()
            taken = db.scalars(select(Chat).where(Chat.bot_id == bot.id, Chat.telegram_chat_id == msg["migrate_to_chat_id"])).first()
            if row and not taken:
                row.telegram_chat_id, row.kind = msg["migrate_to_chat_id"], "supergroup"
        return
    if not msg.get("from") or msg["from"].get("is_bot"):
        return
    customer = upsert_customer(db, bot, msg["from"], reachable=True)
    if "successful_payment" in msg:
        return _stars_paid(db, bot, customer, msg["successful_payment"])
    if "refunded_payment" in msg:
        order = db.scalars(select(Order).where(
            Order.method == "stars", Order.bot_id == bot.id,
            Order.provider_ref == msg["refunded_payment"]["telegram_payment_charge_id"])).first()
        if order:
            payments.mark_refunded(db, payments.lock_order(db, order.id))
        return
    text = (msg.get("text") or "").strip()
    command, _, arg = text.partition(" ")
    command = command.split("@")[0].lower()
    api = tg(bot)
    if command == "/start" and arg.startswith("dono_"):
        if arg[5:] == bot.owner_link_code:
            bot.owner_chat_id = chat["id"]
            api.send(chat["id"], "✅ Pronto! Os avisos de venda deste bot chegarão aqui.")
        return
    if db.get(Account, bot.account_id).status != "active":
        api.send(chat["id"], "Este bot está temporariamente indisponível.")
        return
    if command == "/start" and arg.startswith("c_"):
        order = payments.claim(db, arg[2:], customer)
        if not order:
            api.send(chat["id"], "Este link de compra não é válido, ainda não foi pago ou já foi usado em outra conta do Telegram.")
        else:
            api.send(chat["id"], texts.render(bot, "approved", nome=customer.name, plano=order.plan_name))
            enqueue(db, "deliver_access", {"order_id": order.id}, account_id=bot.account_id, dedupe=f"deliver:{order.id}")
        return
    if command == "/meuacesso":
        return _my_access(db, bot, customer, chat["id"])
    if command in ("/suporte", "/paysupport"):
        api.send(chat["id"], texts.render(bot, "support", nome=customer.name))
        if bot.owner_chat_id and command == "/paysupport":
            who = f"@{customer.username}" if customer.username else f"ID {customer.telegram_user_id}"
            enqueue(db, "notify_owner", {"bot_id": bot.id, "text": f"🆘 Pedido de ajuda com pagamento: {customer.name} ({who})"}, account_id=bot.account_id)
        return
    if command in ("/termos", "/terms"):
        api.send(chat["id"], texts.render(bot, "terms"))
        return
    if command in ("/privacidade", "/privacy"):
        api.send(chat["id"], f"Política de privacidade: {get_settings().public_url}/privacidade")
        return
    if not command.startswith("/") and bot.owner_chat_id and chat["id"] != bot.owner_chat_id and text:
        who = f"@{customer.username}" if customer.username else f"ID {customer.telegram_user_id}"
        enqueue(db, "notify_owner", {"bot_id": bot.id, "text": f"💬 {customer.name} ({who}): {text[:1000]}"}, account_id=bot.account_id)
        api.send(chat["id"], "Mensagem enviada ao administrador. Para ver os planos, use /start.")
        return
    show_menu(db, bot, customer, chat["id"])


def _my_access(db: Session, bot: Bot, customer: Customer, chat_id: int) -> None:
    rows = db.scalars(select(Membership).where(Membership.customer_id == customer.id, Membership.status == "active")).all()
    if not rows:
        tg(bot).send(chat_id, "Você não tem acesso ativo no momento. Use /start para ver os planos.")
        return
    enqueue(db, "send_links", {"customer_id": customer.id}, account_id=bot.account_id)


def _callback(db: Session, bot: Bot, cb: dict) -> None:
    api = tg(bot)
    try:
        api.call("answerCallbackQuery", callback_query_id=cb["id"])
    except TelegramError:
        pass  # só remove o "carregando" do botão
    customer = upsert_customer(db, bot, cb["from"], reachable=True)
    chat_id = cb["from"]["id"]
    action, _, arg = cb.get("data", "").partition(":")
    if action == "menu":
        return show_menu(db, bot, customer, chat_id)
    if action == "nooffers":
        customer.no_offers = True
        api.send(chat_id, "Certo, você não receberá mais lembretes de compra. Avisos sobre o seu acesso continuam.")
        return
    if action not in ("plan", "buy") or not arg.isdigit():
        return
    plan = db.scalars(select(Plan).where(Plan.id == int(arg), Plan.bot_id == bot.id)).first()
    if not plan or plan.id not in [p.id for p in bot_plans(db, bot, customer)]:
        api.send(chat_id, "Este plano não está mais disponível. Use /start para ver as opções.")
        return
    if action == "plan":
        # O Telegram exige que o comprador aceite os termos antes de pagar.
        price = "grátis" if plan.is_trial else texts.money(plan.price_stars, "XTR")
        body = f"**{plan.name}**\n{plan.description}\n\nDuração: {texts.duration(plan.unit, plan.amount)}\nValor: {price}\n\n{texts.raw(bot, 'terms')}"
        api.send(chat_id, texts.to_html(body, nome=customer.name, plano=plan.name),
                 [[{"text": "✅ Li e aceito os termos — continuar", "callback_data": f"buy:{plan.id}"}], [{"text": "‹ Voltar", "callback_data": "menu:"}]])
        return
    try:
        if plan.is_trial:
            payments.grant_trial(db, plan, customer)
            return
        order = payments.create_stars_order(db, plan, customer)
    except payments.SaleBlocked as e:
        api.send(chat_id, texts.to_html(str(e)))
        return
    api.call("sendInvoice", chat_id=chat_id, title=plan.name[:32], description=(plan.description or f"Acesso: {plan.name}")[:255],
             payload=order.public_token, provider_token="", currency="XTR", prices=[{"label": plan.name, "amount": order.amount}])


def _pre_checkout(db: Session, bot: Bot, q: dict) -> None:
    """O Telegram espera resposta em até 10 segundos."""
    order = db.scalars(select(Order).where(Order.public_token == q["invoice_payload"], Order.bot_id == bot.id)).first()
    ok = bool(
        order and order.method == "stars" and order.status == OrderStatus.PENDING and order.expires_at > utcnow()
        and q["currency"] == "XTR" and q["total_amount"] == order.amount
        and order.customer.telegram_user_id == q["from"]["id"] and not order.customer.blocked
    )
    if ok:
        try:
            payments.ensure_sellable(db, order.plan)
        except payments.SaleBlocked:
            ok = False
    tg(bot).call("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=ok,
                 error_message=None if ok else "Esta cobrança não é mais válida. Use /start para gerar outra.")


def _stars_paid(db: Session, bot: Bot, customer: Customer, p: dict) -> None:
    found = db.scalars(select(Order).where(Order.public_token == p["invoice_payload"], Order.bot_id == bot.id, Order.method == "stars")).first()
    if not found or found.customer_id != customer.id or p["currency"] != "XTR" or p["total_amount"] != found.amount:
        log.error("Pagamento em Stars sem pedido correspondente no bot %s", bot.id)
        enqueue(db, "notify_owner", {"bot_id": bot.id, "text": "⚠️ Pagamento em Stars recebido sem pedido correspondente. Confira no Telegram: " + p["telegram_payment_charge_id"]}, account_id=bot.account_id)
        return
    order = payments.lock_order(db, found.id)
    order.provider_ref = p["telegram_payment_charge_id"]
    payments.mark_paid(db, order, fee=0)


def _bot_membership(db: Session, bot: Bot, ev: dict) -> None:
    """O grupo aparece no painel sozinho quando o bot vira administrador."""
    chat, member = ev["chat"], ev["new_chat_member"]
    if chat["type"] == "private":
        customer = db.scalars(select(Customer).where(Customer.bot_id == bot.id, Customer.telegram_user_id == chat["id"])).first()
        if customer:
            customer.reachable = member["status"] == "member"
        return
    row = db.scalars(select(Chat).where(Chat.bot_id == bot.id, Chat.telegram_chat_id == chat["id"])).first()
    admin = member["status"] == "administrator"
    if not row:
        if not admin:
            return
        account = db.get(Account, bot.account_id, with_for_update=True)
        total = len(db.scalars(select(Chat.id).where(Chat.account_id == account.id)).all())
        if total >= account.max_chats:
            enqueue(db, "notify_owner", {"bot_id": bot.id, "text": f"⚠️ {chat.get('title')} não foi vinculado: seu plano permite {account.max_chats} grupo(s)."}, account_id=account.id)
            return
        row = Chat(account_id=bot.account_id, bot_id=bot.id, telegram_chat_id=chat["id"], title="", kind="")
        db.add(row)
    row.title, row.kind = chat.get("title", "")[:255], chat["type"]
    row.is_admin = admin
    row.can_invite = admin and bool(member.get("can_invite_users"))
    row.can_restrict = admin and bool(member.get("can_restrict_members"))


def _user_membership(db: Session, bot: Bot, ev: dict) -> None:
    chat = db.scalars(select(Chat).where(Chat.bot_id == bot.id, Chat.telegram_chat_id == ev["chat"]["id"])).first()
    user = ev["new_chat_member"]["user"]
    if not chat or user.get("is_bot"):
        return
    inside = {"creator", "administrator", "member"}

    def is_in(m: dict) -> bool:
        return m["status"] in inside or (m["status"] == "restricted" and m.get("is_member", False))

    before, after = is_in(ev["old_chat_member"]), is_in(ev["new_chat_member"])
    if before == after:
        return
    customer = db.scalars(select(Customer).where(Customer.bot_id == bot.id, Customer.telegram_user_id == user["id"])).first()
    db.add(AccessEvent(account_id=bot.account_id, chat_id=chat.id, customer_id=customer.id if customer else None,
                       telegram_user_id=user["id"], kind="joined" if after else "left"))


def _join_request(db: Session, bot: Bot, req: dict) -> None:
    """O convite pode vazar: quem decide a entrada é o ID do Telegram, não a posse do link."""
    chat = db.scalars(select(Chat).where(Chat.bot_id == bot.id, Chat.telegram_chat_id == req["chat"]["id"])).first()
    if not chat:
        return
    user_id = req["from"]["id"]
    ours = ((req.get("invite_link") or {}).get("creator") or {}).get("id") == bot.telegram_id
    allowed = chat_access(db, chat.id, user_id)
    if not allowed and not ours:
        return  # pedido por outro convite do grupo: a decisão é do administrador
    try:
        tg(bot).call("approveChatJoinRequest" if allowed else "declineChatJoinRequest", chat_id=chat.telegram_chat_id, user_id=user_id)
    except TelegramError as e:
        if not e.permanent:
            raise
        log.warning("Pedido de entrada já tratado no chat %s: %s", chat.id, e)
    if not allowed:
        db.add(AccessEvent(account_id=bot.account_id, chat_id=chat.id, telegram_user_id=user_id, kind="blocked_entry"))
