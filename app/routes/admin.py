"""Painel do dono da plataforma."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import (
    Account,
    AuditLog,
    Bot,
    Chat,
    Gateway,
    Job,
    Membership,
    Order,
    User,
    WorkerHeartbeat,
    utcnow,
)
from app.routes.auth import bad_credentials_input, create_account
from app.routes.panel import parse_cents
from app.security import audit
from app.services import metrics
from app.web import client_ip, go, page, superadmin

router = APIRouter(prefix="/admin")


@router.get("")
def index(request: Request, user: User = Depends(superadmin), db: Session = Depends(get_db)):
    def total(model, *where):
        return db.scalar(select(func.count()).select_from(model).where(*where))

    volume = dict(db.execute(select(Order.account_id, func.sum(Order.amount)).where(metrics.PAID, Order.currency == "BRL").group_by(Order.account_id)).all())
    bots = dict(db.execute(select(Bot.account_id, func.count()).group_by(Bot.account_id)).all())
    members = dict(db.execute(select(Membership.account_id, func.count()).where(Membership.status == "active").group_by(Membership.account_id)).all())
    beat = db.get(WorkerHeartbeat, 1)
    split = db.scalar(select(func.coalesce(func.sum(Order.platform_fee), 0)).where(metrics.PAID, Order.currency == "BRL", Order.platform_fee_split.is_(True)))
    return page(
        request, "admin.html", user=user, accounts=db.scalars(select(Account).order_by(Account.id)).all(),
        emails=dict(db.execute(select(User.account_id, User.email)).all()), volume=volume, bots=bots, members=members,
        n_active=total(Account, Account.status == "active"), n_suspended=total(Account, Account.status != "active"),
        n_bots=total(Bot), n_bots_on=total(Bot, Bot.active.is_(True)), n_chats=total(Chat), n_gateways=total(Gateway, Gateway.active.is_(True)),
        n_members=total(Membership, Membership.status == "active"), brl=metrics.totals(db, None), split=split,
        month=metrics.totals(db, None, start=metrics.day_start(metrics.today().replace(day=1))), stars=metrics.totals(db, None, "XTR"),
        worker_ok=bool(beat and beat.at > utcnow() - timedelta(minutes=6)), queued=total(Job, Job.status == "queued"),
        failed=db.scalars(select(Job).where(Job.status == "failed").order_by(Job.id.desc()).limit(20)).all(),
        logs=db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(30)).all(),
    )


@router.post("/contas")
def create(request: Request, name: str = Form(), email: str = Form(), password: str = Form(), user: User = Depends(superadmin), db: Session = Depends(get_db)):
    problem = bad_credentials_input(email, password)
    if problem:
        return go("/admin", error=problem)
    try:
        new = create_account(db, name, email, password)
    except IntegrityError:
        db.rollback()
        return go("/admin", error="Já existe uma conta com esse e-mail.")
    audit(db, "conta_criada_admin", new.email, account_id=new.account_id, user_id=user.id, ip=client_ip(request))
    db.commit()
    return go("/admin", ok="Conta criada. Envie a senha por um canal seguro e peça a troca no primeiro acesso.")


@router.post("/contas/{account_id}")
def update(
    account_id: int, request: Request, status: str = Form(pattern="^(active|suspended)$"), fee_fixed: str = Form("0"), fee_percent: str = Form("0"),
    exempt: str = Form(""), max_bots: int = Form(ge=0, le=1000), max_chats: int = Form(ge=0, le=5000),
    user: User = Depends(superadmin), db: Session = Depends(get_db),
):
    account = db.get(Account, account_id)
    if not account:
        raise HTTPException(404)
    if account.id == user.account_id and status != "active":
        return go("/admin", error="Você não pode suspender a própria conta.")
    fixed, percent = parse_cents(fee_fixed), parse_cents(fee_percent)
    if fixed is None or percent is None or percent > 5000:
        return go("/admin", error="Taxa inválida. O percentual máximo é 50%.")
    account.status, account.fee_fixed_cents, account.fee_percent_bp = status, fixed, percent
    account.fee_exempt, account.max_bots, account.max_chats = exempt == "1", max_bots, max_chats
    audit(db, "conta_alterada", f"status={status} fixo={fixed} percentual_bp={percent} isenta={account.fee_exempt} bots={max_bots} grupos={max_chats}",
          account_id=account.id, user_id=user.id, ip=client_ip(request))
    db.commit()
    return go("/admin", ok=f"Conta {account.name} atualizada.")
