"""Regras de acesso: concessão, soma de prazo, estorno, remoção e vencimento."""
from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import AccessEvent, Chat, Customer, Membership, Order, OrderGrant, OrderStatus, utcnow
from app.services.queue import enqueue


def add_period(base: datetime, unit: str, amount: int) -> datetime:
    return base + relativedelta(**{unit: amount})


def log_event(db: Session, m: Membership, kind: str) -> None:
    db.add(AccessEvent(account_id=m.account_id, chat_id=m.chat_id, customer_id=m.customer_id,
                       telegram_user_id=m.customer.telegram_user_id, kind=kind))


def lock_membership(db: Session, customer: Customer, chat: Chat, source: str) -> tuple[Membership, bool]:
    """Devolve (acesso, é_novo) já travado para escrita."""
    created = db.execute(
        insert(Membership)
        .values(account_id=customer.account_id, customer_id=customer.id, chat_id=chat.id, status="expired",
                source=source, expires_at=utcnow(), created_at=utcnow(), renewed_at=utcnow())
        .on_conflict_do_nothing(index_elements=["customer_id", "chat_id"]).returning(Membership.id)
    ).scalar_one_or_none()
    m = db.scalars(
        select(Membership).where(Membership.customer_id == customer.id, Membership.chat_id == chat.id)
        .with_for_update().execution_options(populate_existing=True)
    ).one()
    return m, created is not None


def extend(db: Session, m: Membership, unit: str, amount: int) -> None:
    """Soma o período ao prazo restante; se já venceu, conta a partir de agora."""
    now = utcnow()
    lifetime_now = m.status == "active" and m.expires_at is None
    if unit == "lifetime" or lifetime_now:
        m.expires_at = None
    else:
        base = m.expires_at if m.status == "active" and m.expires_at and m.expires_at > now else now
        m.expires_at = add_period(base, unit, amount)
    m.status = "active"
    m.renewed_at = now


def grant_order(db: Session, order: Order) -> None:
    """Libera o que foi comprado. Chamada com o pedido travado; repetir não soma prazo de novo."""
    if order.granted_at or not order.customer:
        return
    for chat in order.plan.chats:
        m, new = lock_membership(db, order.customer, chat, "purchase")
        was_active = m.status == "active"
        previous = m.expires_at
        was_lifetime = was_active and previous is None
        now = utcnow()
        if not new:
            order.is_renewal = True
        extend(db, m, order.unit, order.duration)
        base = previous if was_active and previous and previous > now else now
        db.add(OrderGrant(
            order_id=order.id, membership_id=m.id,
            lifetime=order.unit == "lifetime" and not was_lifetime,
            seconds=0 if m.expires_at is None else int((m.expires_at - base).total_seconds()),
            previous_expires_at=previous,
        ))
        log_event(db, m, "renewed" if was_active else "granted")
    order.granted_at = utcnow()
    enqueue(db, "deliver_access", {"order_id": order.id}, account_id=order.account_id, dedupe=f"deliver:{order.id}")


def revoke_order(db: Session, order: Order) -> None:
    """Estorno: retira só o prazo que este pedido acrescentou."""
    for grant in db.scalars(select(OrderGrant).where(OrderGrant.order_id == order.id)):
        m = db.scalars(select(Membership).where(Membership.id == grant.membership_id).with_for_update()
                       .execution_options(populate_existing=True)).one()
        if grant.lifetime:
            other = db.scalars(
                select(Order.id).join(OrderGrant, OrderGrant.order_id == Order.id).where(
                    OrderGrant.membership_id == m.id, Order.id != order.id, Order.unit == "lifetime",
                    Order.status == OrderStatus.PAID)
            ).first()
            if other:
                continue  # outro pedido vitalício pago mantém o acesso
            m.expires_at = grant.previous_expires_at or utcnow()
        elif m.expires_at is not None:
            m.expires_at -= timedelta(seconds=grant.seconds)
        log_event(db, m, "refunded")
        if m.status == "active" and m.expires_at is not None and m.expires_at <= utcnow():
            end(db, m, "expired")


def end(db: Session, m: Membership, status: str) -> None:
    """Encerra o acesso e agenda a remoção do grupo."""
    m.status = status
    log_event(db, m, status)
    enqueue(db, "kick", {"membership_id": m.id}, account_id=m.account_id)


def chat_access(db: Session, chat_id: int, telegram_user_id: int) -> Membership | None:
    return db.scalars(
        select(Membership).join(Customer).where(
            Membership.chat_id == chat_id, Customer.telegram_user_id == telegram_user_id,
            Customer.blocked.is_(False), Membership.status == "active",
            (Membership.expires_at.is_(None)) | (Membership.expires_at > utcnow()),
        )
    ).first()
