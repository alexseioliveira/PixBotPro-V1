"""Estrutura do banco. Toda tabela de negócio tem account_id: é o que separa um cliente do outro."""
import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


TS = DateTime(timezone=True)


class OrderStatus(enum.StrEnum):
    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"
    REFUNDED = "refunded"
    FAILED = "failed"


class Account(Base):
    """Cliente do SaaS (dono de grupos)."""

    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | suspended
    fee_exempt: Mapped[bool] = mapped_column(Boolean, default=False)
    fee_fixed_cents: Mapped[int] = mapped_column(Integer, default=0)
    fee_percent_bp: Mapped[int] = mapped_column(Integer, default=0)  # 100 = 1%
    max_bots: Mapped[int] = mapped_column(Integer, default=1)
    max_chats: Mapped[int] = mapped_column(Integer, default=3)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    totp_secret_enc: Mapped[str | None] = mapped_column(Text)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[int] = mapped_column(BigInteger, default=0)  # impede reuso do mesmo código
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    accepted_terms_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    account: Mapped[Account] = relationship()


class LoginSession(Base):
    __tablename__ = "login_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    mfa_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(TS)
    user: Mapped[User] = relationship()


class RateLimit(Base):
    __tablename__ = "rate_limits"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(TS)
    count: Mapped[int] = mapped_column(Integer)


class Bot(Base):
    __tablename__ = "bots"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    username: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))
    token_enc: Mapped[str] = mapped_column(Text)
    webhook_key: Mapped[str] = mapped_column(String(64), unique=True)
    webhook_secret_enc: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    # Código que o dono envia ao bot para receber os avisos de venda no próprio Telegram.
    owner_link_code: Mapped[str] = mapped_column(String(40))
    owner_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    texts: Mapped[dict] = mapped_column(JSONB, default=dict)
    welcome_image_url: Mapped[str | None] = mapped_column(String(500))
    reminder_days: Mapped[list] = mapped_column(JSONB, default=lambda: [3, 1])
    # Minutos até lembrar quem abriu a cobrança em Stars e não pagou. 0 = desligado.
    recovery_minutes: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


plan_chats = Table(
    "plan_chats",
    Base.metadata,
    Column("plan_id", ForeignKey("plans.id", ondelete="CASCADE"), primary_key=True),
    Column("chat_id", ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True),
)


class Chat(Base):
    """Grupo ou canal onde o bot é administrador."""

    __tablename__ = "chats"
    __table_args__ = (UniqueConstraint("bot_id", "telegram_chat_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    bot_id: Mapped[int] = mapped_column(ForeignKey("bots.id", ondelete="CASCADE"))
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(20))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    can_invite: Mapped[bool] = mapped_column(Boolean, default=False)
    can_restrict: Mapped[bool] = mapped_column(Boolean, default=False)
    bot: Mapped[Bot] = relationship()

    @property
    def ready(self) -> bool:
        return self.is_admin and self.can_invite and self.can_restrict and self.kind in ("supergroup", "channel")


class Plan(Base):
    __tablename__ = "plans"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    bot_id: Mapped[int] = mapped_column(ForeignKey("bots.id"))
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(400), default="")
    unit: Mapped[str] = mapped_column(String(10))  # minutes..years | lifetime
    amount: Mapped[int] = mapped_column(Integer, default=1)
    is_trial: Mapped[bool] = mapped_column(Boolean, default=False)
    price_cents: Mapped[int | None] = mapped_column(Integer)  # Pix, checkout web
    price_stars: Mapped[int | None] = mapped_column(Integer)  # Telegram Stars, dentro do bot
    slug: Mapped[str] = mapped_column(String(32), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    bot: Mapped[Bot] = relationship()
    chats: Mapped[list[Chat]] = relationship(secondary=plan_chats)


class Gateway(Base):
    __tablename__ = "gateways"
    __table_args__ = (UniqueConstraint("account_id", "provider"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    provider: Mapped[str] = mapped_column(String(30))
    token_enc: Mapped[str] = mapped_column(Text)
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    webhook_key: Mapped[str] = mapped_column(String(64), unique=True)
    # Taxa usada só quando a API não informa a taxa real; aparece marcada como estimada.
    estimated_fee_cents: Mapped[int] = mapped_column(Integer, default=35)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Customer(Base):
    """Comprador. A identidade é o ID numérico do Telegram, não o @username (que pode mudar)."""

    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("bot_id", "telegram_user_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    bot_id: Mapped[int] = mapped_column(ForeignKey("bots.id"))
    telegram_user_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[str | None] = mapped_column(String(64))
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    reachable: Mapped[bool] = mapped_column(Boolean, default=False)  # iniciou o bot e não o bloqueou
    no_offers: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # pediu para não receber ofertas
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("method", "provider_ref"),
        Index("ix_orders_account_paid", "account_id", "paid_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    public_token: Mapped[str] = mapped_column(String(48), unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    bot_id: Mapped[int] = mapped_column(ForeignKey("bots.id"))
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id"))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), index=True)
    method: Mapped[str] = mapped_column(String(20))  # pushinpay | stars | trial
    currency: Mapped[str] = mapped_column(String(3))  # BRL (centavos) | XTR (Stars)
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default=OrderStatus.PENDING, index=True)
    # Cópia do que foi vendido: mudar o plano depois não altera compras antigas.
    plan_name: Mapped[str] = mapped_column(String(80))
    unit: Mapped[str] = mapped_column(String(10))
    duration: Mapped[int] = mapped_column(Integer)
    provider_ref: Mapped[str | None] = mapped_column(String(200))
    pix_code: Mapped[str | None] = mapped_column(Text)
    gateway_fee: Mapped[int | None] = mapped_column(Integer)
    gateway_fee_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    platform_fee: Mapped[int] = mapped_column(Integer, default=0)
    platform_fee_split: Mapped[bool] = mapped_column(Boolean, default=False)
    is_renewal: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(TS)
    last_checked_at: Mapped[datetime | None] = mapped_column(TS)
    paid_at: Mapped[datetime | None] = mapped_column(TS)
    granted_at: Mapped[datetime | None] = mapped_column(TS)
    refunded_at: Mapped[datetime | None] = mapped_column(TS)
    # Recuperação: WhatsApp que o comprador deixou (cifrado e apagado depois do uso) e a compra que trouxe esta de volta.
    contact_enc: Mapped[str | None] = mapped_column(Text)
    contact_key: Mapped[str | None] = mapped_column(String(64), index=True)
    contacted_at: Mapped[datetime | None] = mapped_column(TS)
    recovered_from_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    plan: Mapped[Plan] = relationship()
    bot: Mapped[Bot] = relationship()
    customer: Mapped[Customer | None] = relationship()

    @property
    def net(self) -> int:
        return self.amount - (self.gateway_fee or 0) - self.platform_fee


class Membership(Base):
    """Acesso de um comprador a um grupo. expires_at vazio = vitalício."""

    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("customer_id", "chat_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | expired | removed
    expires_at: Mapped[datetime | None] = mapped_column(TS, index=True)
    source: Mapped[str] = mapped_column(String(20), default="purchase")  # purchase | gift | import
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    renewed_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    customer: Mapped[Customer] = relationship()
    chat: Mapped[Chat] = relationship()


class OrderGrant(Base):
    """O que cada compra acrescentou, para um estorno desfazer exatamente isso."""

    __tablename__ = "order_grants"
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), primary_key=True)
    membership_id: Mapped[int] = mapped_column(ForeignKey("memberships.id"), primary_key=True)
    lifetime: Mapped[bool] = mapped_column(Boolean, default=False)
    seconds: Mapped[int] = mapped_column(BigInteger, default=0)
    previous_expires_at: Mapped[datetime | None] = mapped_column(TS)


class AccessEvent(Base):
    __tablename__ = "access_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(30))
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Job(Base):
    """Fila de tarefas no próprio Postgres: a tarefa é gravada junto com o dado que a originou."""

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_due", "status", "run_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | done | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    last_error: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), index=True)


class ProcessedUpdate(Base):
    """Telegram reenvia updates em caso de falha; isto evita processar o mesmo duas vezes."""

    __tablename__ = "processed_updates"
    bot_id: Mapped[int] = mapped_column(ForeignKey("bots.id", ondelete="CASCADE"), primary_key=True)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    provider: Mapped[str] = mapped_column(String(30))
    provider_ref: Mapped[str] = mapped_column(String(200), index=True)
    status: Mapped[str] = mapped_column(String(30))
    outcome: Mapped[str] = mapped_column(String(60))
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(String(500), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(TS)
