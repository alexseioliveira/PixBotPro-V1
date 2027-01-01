"""Indicadores do painel. Reais (Pix) e Stars nunca são somados: são moedas diferentes."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Customer, Membership, Order, OrderGrant, OrderStatus, utcnow

PAID = (Order.status == OrderStatus.PAID) & (Order.method != "trial")


@dataclass
class Totals:
    count: int = 0
    gross: int = 0
    gateway: int = 0
    platform: int = 0
    unknown_fee: int = 0
    renewals: int = 0

    @property
    def fees(self) -> int:
        return self.gateway + self.platform

    @property
    def net(self) -> int:
        return self.gross - self.fees

    @property
    def ticket(self) -> int:
        return round(self.gross / self.count) if self.count else 0


def day_start(d: date) -> datetime:
    return datetime.combine(d, time.min, ZoneInfo(get_settings().timezone))


def today() -> date:
    return datetime.now(ZoneInfo(get_settings().timezone)).date()


def totals(db: Session, account_id: int | None, currency: str = "BRL", start: datetime | None = None, end: datetime | None = None) -> Totals:
    q = select(
        func.count(), func.coalesce(func.sum(Order.amount), 0), func.coalesce(func.sum(Order.gateway_fee), 0),
        func.coalesce(func.sum(Order.platform_fee), 0),
        func.count(case((Order.gateway_fee_estimated.is_(True), 1))), func.count(case((Order.is_renewal.is_(True), 1))),
    ).where(PAID, Order.currency == currency)
    if account_id is not None:
        q = q.where(Order.account_id == account_id)
    if start:
        q = q.where(Order.paid_at >= start)
    if end:
        q = q.where(Order.paid_at < end)
    return Totals(*db.execute(q).one())


def daily(db: Session, account_id: int, days: int = 30, currency: str = "BRL") -> list[tuple[date, int]]:
    first = today() - timedelta(days=days - 1)
    day = func.date(func.timezone(get_settings().timezone, Order.paid_at))
    rows = dict(db.execute(
        select(day, func.sum(Order.amount)).where(PAID, Order.currency == currency, Order.account_id == account_id, Order.paid_at >= day_start(first)).group_by(day)
    ).all())
    return [(d, int(rows.get(d, 0))) for d in (first + timedelta(days=i) for i in range(days))]


def latest(db: Session, account_id: int) -> list[Order]:
    return list(db.scalars(select(Order).where(PAID, Order.account_id == account_id).order_by(Order.paid_at.desc()).limit(6)))


def by_plan(db: Session, account_id: int, start: datetime) -> list:
    return list(db.execute(
        select(Order.plan_name, Order.currency, func.count(), func.sum(Order.amount))
        .where(PAID, Order.account_id == account_id, Order.paid_at >= start)
        .group_by(Order.plan_name, Order.currency).order_by(func.count().desc()).limit(10)))


def dashboard(db: Session, account_id: int) -> dict:
    t = today()
    now = utcnow()
    month = t.replace(day=1)
    last30 = now - timedelta(days=30)
    mine = Membership.account_id == account_id
    active = mine & (Membership.status == "active")
    count = lambda cond: db.scalar(select(func.count()).select_from(Membership).where(cond))  # noqa: E731
    customers = db.scalar(select(func.count()).select_from(Customer).where(Customer.account_id == account_id, Customer.reachable.is_(True)))
    buyers = db.scalar(select(func.count(func.distinct(Order.customer_id))).join(Customer, Customer.id == Order.customer_id)
                       .where(PAID, Order.account_id == account_id, Customer.reachable.is_(True)))
    ended = count(mine & (Membership.status != "active") & (Membership.expires_at >= last30))
    n_active = count(active)
    due_orders = select(Order.id, Order.amount).join(OrderGrant, OrderGrant.order_id == Order.id).join(Membership, Membership.id == OrderGrant.membership_id).where(
        PAID, Order.currency == "BRL", active, Membership.expires_at.between(now, now + timedelta(days=30)),
        # Só a compra mais recente de cada acesso conta na previsão.
        Order.id == select(func.max(OrderGrant.order_id)).where(OrderGrant.membership_id == Membership.id).correlate(Membership).scalar_subquery(),
    ).distinct().subquery()
    return {
        "today": totals(db, account_id, start=day_start(t)),
        "yesterday": totals(db, account_id, start=day_start(t - timedelta(days=1)), end=day_start(t)),
        "week": totals(db, account_id, start=day_start(t - timedelta(days=6))),
        "month": totals(db, account_id, start=day_start(month)),
        "last30": totals(db, account_id, start=day_start(t - timedelta(days=29))),
        "previous30": totals(db, account_id, start=day_start(t - timedelta(days=59)), end=day_start(t - timedelta(days=29))),
        "all": totals(db, account_id),
        "stars_month": totals(db, account_id, "XTR", start=day_start(month)),
        "stars_today": totals(db, account_id, "XTR", start=day_start(t)),
        "soon": count(active & Membership.expires_at.between(now, now + timedelta(days=3))),
        "stars_all": totals(db, account_id, "XTR"),
        "active": n_active,
        "lifetime": count(active & Membership.expires_at.is_(None)),
        "expired": count(mine & (Membership.status == "expired")),
        "new_customers": db.scalar(select(func.count()).select_from(Customer).where(Customer.account_id == account_id, Customer.created_at >= last30)),
        "pending": db.scalar(select(func.count()).select_from(Order).where(Order.account_id == account_id, Order.status == OrderStatus.PENDING, Order.expires_at > now)),
        "conversion": round(100 * buyers / customers, 1) if customers else None,
        "churn": round(100 * ended / (n_active + ended), 1) if n_active + ended else None,
        "forecast": int(db.scalar(select(func.coalesce(func.sum(due_orders.c.amount), 0)))),
        "daily": daily(db, account_id),
        "plans": by_plan(db, account_id, last30),
    }
