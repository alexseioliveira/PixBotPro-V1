"""Pedidos e pagamentos. Toda confirmação passa por mark_paid, que é idempotente."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Account, Customer, Gateway, Order, OrderStatus, Plan, utcnow
from app.security import decrypt, random_token
from app.services import access, recovery
from app.services.fees import platform_fee
from app.services.gateways import GatewayError, client_for
from app.services.queue import Reschedule, enqueue
from app.services.telegram import Telegram


class SaleBlocked(Exception):
    """Venda recusada por regra de negócio; a mensagem pode ser mostrada ao comprador."""


def lock_order(db: Session, order_id: int) -> Order:
    return db.scalars(select(Order).where(Order.id == order_id).with_for_update()
                      .execution_options(populate_existing=True)).one()


def ensure_sellable(db: Session, plan: Plan) -> Account:
    account = db.get(Account, plan.account_id)
    if account.status != "active" or not plan.active or not plan.bot.active:
        raise SaleBlocked("Este plano não está disponível no momento.")
    if not plan.chats or not all(c.ready for c in plan.chats):
        raise SaleBlocked("Este plano está temporariamente indisponível.")
    return account


def _new_order(plan: Plan, **values) -> Order:
    return Order(
        public_token=random_token(), account_id=plan.account_id, bot_id=plan.bot_id, plan_id=plan.id, plan=plan,
        plan_name=plan.name, unit=plan.unit, duration=plan.amount, status=OrderStatus.PENDING, platform_fee=0, **values,
    )


def active_gateway(db: Session, account_id: int) -> Gateway | None:
    return db.scalars(select(Gateway).where(Gateway.account_id == account_id, Gateway.active.is_(True))).first()


def create_pix_order(db: Session, plan: Plan, idempotency_key: str, phone: str = "", came_from: str = "") -> Order:
    """Venda do checkout web. O pedido é salvo antes da chamada externa para nunca perder uma cobrança."""
    existing = db.scalars(select(Order).where(Order.idempotency_key == idempotency_key)).first()
    if existing:
        if existing.plan_id != plan.id:
            raise SaleBlocked("Recarregue a página e tente novamente.")
        return existing
    account = ensure_sellable(db, plan)
    gateway = active_gateway(db, account.id)
    if not gateway or plan.price_cents is None or plan.is_trial:
        raise SaleBlocked("Pagamento por Pix indisponível para este plano.")
    settings = get_settings()
    order = _new_order(
        plan, idempotency_key=idempotency_key, method=gateway.provider, currency="BRL", amount=plan.price_cents,
        expires_at=utcnow() + timedelta(minutes=settings.pix_window_minutes),
    )
    order.platform_fee = platform_fee(account, order.amount, "BRL")
    # A PushinPay limita o split a 50% da cobrança; acima disso a taxa fica só registrada.
    order.platform_fee_split = bool(
        settings.platform_pushinpay_account_id and order.platform_fee and order.platform_fee * 2 <= order.amount
    )
    recovery.attach(db, order, phone, came_from)
    db.add(order)
    db.commit()
    split = (settings.platform_pushinpay_account_id, order.platform_fee) if order.platform_fee_split else None
    try:
        charge = client_for(gateway).create_charge(
            order.amount, f"{settings.public_url}/webhooks/{gateway.provider}/{gateway.webhook_key}", split)
    except GatewayError:
        order.status = OrderStatus.FAILED
        db.commit()
        raise
    order.provider_ref, order.pix_code = charge.ref, charge.pix_code
    # Rede de segurança caso o webhook se perca.
    for minutes in (5, 30, settings.pix_window_minutes + 2):
        enqueue(db, "check_pix", {"order_id": order.id}, account_id=order.account_id,
                run_at=utcnow() + timedelta(minutes=minutes), dedupe=f"check:{order.id}:{minutes}")
    db.commit()
    return order


def create_stars_order(db: Session, plan: Plan, customer: Customer) -> Order:
    account = ensure_sellable(db, plan)
    if customer.blocked or plan.price_stars is None or plan.is_trial or plan.bot_id != customer.bot_id:
        raise SaleBlocked("Este plano não está disponível para você.")
    order = _new_order(plan, customer_id=customer.id, customer=customer, method="stars", currency="XTR",
                       amount=plan.price_stars, expires_at=utcnow() + timedelta(hours=24))
    order.platform_fee = platform_fee(account, order.amount, "XTR")
    recovery.attach_stars(db, order)
    db.add(order)
    db.flush()
    recovery.schedule_reminder(db, order)
    return order


def grant_trial(db: Session, plan: Plan, customer: Customer) -> Order:
    ensure_sellable(db, plan)
    db.execute(select(Customer.id).where(Customer.id == customer.id).with_for_update())
    used = db.scalars(select(Order.id).where(Order.customer_id == customer.id, Order.method == "trial")).first()
    if used or customer.blocked or not plan.is_trial or plan.bot_id != customer.bot_id:
        raise SaleBlocked("O teste gratuito só pode ser usado uma vez.")
    order = _new_order(plan, customer_id=customer.id, customer=customer, method="trial", currency="BRL", amount=0)
    db.add(order)
    db.flush()
    mark_paid(db, order, fee=0)
    return order


def mark_paid(db: Session, order: Order, *, fee: int | None, estimated: bool = False) -> bool:
    """Confirma o pagamento. Com o pedido travado, uma segunda confirmação não tem efeito."""
    if order.status in (OrderStatus.PAID, OrderStatus.REFUNDED):
        return False
    order.status = OrderStatus.PAID
    order.paid_at = utcnow()
    order.gateway_fee, order.gateway_fee_estimated = fee, estimated
    recovery.forget_contact(db, order)
    access.grant_order(db, order)
    if order.method != "trial":
        enqueue(db, "notify_sale", {"order_id": order.id}, account_id=order.account_id, dedupe=f"sale:{order.id}")
    return True


def mark_refunded(db: Session, order: Order) -> bool:
    if order.status != OrderStatus.PAID:
        return False
    order.status = OrderStatus.REFUNDED
    order.refunded_at = utcnow()
    access.revoke_order(db, order)
    enqueue(db, "notify_refund", {"order_id": order.id}, account_id=order.account_id, dedupe=f"refund:{order.id}")
    return True


def claim(db: Session, token: str, customer: Customer) -> Order | None:
    """Vincula uma compra do site à conta do Telegram que abriu o link. Só a primeira conta consegue."""
    found = db.scalars(select(Order.id).where(Order.public_token == token, Order.bot_id == customer.bot_id)).first()
    if not found:
        return None
    order = lock_order(db, found)
    if order.status != OrderStatus.PAID or customer.blocked:
        return None
    if order.customer_id is None:
        order.customer_id, order.customer = customer.id, customer
        access.grant_order(db, order)
    elif order.customer_id != customer.id:
        return None
    return order


def confirm_pix(db: Session, order_id: int, expect_paid: bool = False) -> str:
    """Consulta o provedor: o aviso do webhook sozinho nunca libera acesso."""
    order = lock_order(db, order_id)
    if order.status in (OrderStatus.REFUNDED, OrderStatus.FAILED) or not order.provider_ref:
        return order.status
    gateway = db.scalars(select(Gateway).where(Gateway.account_id == order.account_id, Gateway.provider == order.method)).one()
    client = client_for(gateway)
    if order.last_checked_at:
        allowed = order.last_checked_at + timedelta(seconds=client.min_check_interval)
        if allowed > utcnow():
            raise Reschedule(allowed)
    order.last_checked_at = utcnow()
    db.commit()  # registra a consulta mesmo que ela falhe, para respeitar o limite do provedor
    info = client.get_payment(order.provider_ref)
    order = lock_order(db, order_id)
    if info.ref != order.provider_ref or info.amount != order.amount:
        raise GatewayError("Valor ou identificador diferente do pedido: acesso não liberado", permanent=True)
    if info.status == "paid":
        mark_paid(db, order, fee=gateway.estimated_fee_cents if info.fee is None else info.fee, estimated=info.fee is None)
    elif info.status == "canceled":
        if order.status == OrderStatus.PAID:
            mark_refunded(db, order)
        else:
            order.status = OrderStatus.EXPIRED
    elif expect_paid:
        raise GatewayError("Webhook informou pagamento, mas a consulta ainda não confirma")
    elif order.status == OrderStatus.PENDING and order.expires_at and order.expires_at <= utcnow():
        order.status = OrderStatus.EXPIRED
    return order.status


def refund(db: Session, order_id: int) -> None:
    order = lock_order(db, order_id)
    if order.status != OrderStatus.PAID or order.method == "trial":
        raise SaleBlocked("Só é possível estornar vendas pagas.")
    if order.method == "stars":
        Telegram(decrypt(order.bot.token_enc)).call(
            "refundStarPayment", user_id=order.customer.telegram_user_id, telegram_payment_charge_id=order.provider_ref)
    else:
        gateway = db.scalars(select(Gateway).where(Gateway.account_id == order.account_id, Gateway.provider == order.method)).one()
        client_for(gateway).refund(order.provider_ref)
    mark_refunded(db, order)
