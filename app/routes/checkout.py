"""Checkout web com Pix, para vendas que começam fora do Telegram (site, redes sociais, anúncios)."""
import io

import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Job, Order, OrderStatus, Plan, utcnow
from app.security import hit_limit, random_token
from app.services import payments, recovery
from app.services.gateways import PROVIDERS, GatewayError
from app.services.queue import enqueue
from app.web import client_ip, go, page

router = APIRouter()


def _plan(db: Session, slug: str) -> Plan:
    plan = db.scalars(select(Plan).where(Plan.slug == slug, Plan.active.is_(True), Plan.price_cents.is_not(None), Plan.is_trial.is_(False))).first()
    if not plan:
        raise HTTPException(404)
    return plan


def _order(db: Session, token: str) -> Order:
    order = db.scalars(select(Order).where(Order.public_token == token, Order.currency == "BRL", Order.method != "trial")).first()
    if not order:
        raise HTTPException(404)
    return order


@router.get("/c/{slug}")
def offer(slug: str, request: Request, r: str = "", db: Session = Depends(get_db)):
    plan = _plan(db, slug)
    gateway = payments.active_gateway(db, plan.account_id)
    try:
        payments.ensure_sellable(db, plan)
        available = bool(gateway)
    except payments.SaleBlocked:
        available = False
    return page(request, "checkout.html", plan=plan, available=available, nonce=random_token(), came_from=r[:48],
                disclaimer=PROVIDERS[gateway.provider].disclaimer if gateway else "")


@router.post("/c/{slug}")
def buy(slug: str, request: Request, nonce: str = Form(min_length=20, max_length=64), terms: str = Form(""), whatsapp: str = Form("", max_length=30), r: str = Form("", max_length=48), db: Session = Depends(get_db)):
    plan = _plan(db, slug)
    if terms != "1":
        return go(f"/c/{slug}", error="É preciso aceitar os termos para continuar.")
    if hit_limit(db, f"checkout:{client_ip(request)}", 15, 600):
        return go(f"/c/{slug}", error="Muitas tentativas. Aguarde alguns minutos.")
    phone = recovery.normalize_phone(whatsapp)
    if phone is None:
        return go(f"/c/{slug}", error="Confira o WhatsApp: informe o DDD e o número, ou deixe em branco.")
    try:
        order = payments.create_pix_order(db, plan, nonce, phone, r)
    except payments.SaleBlocked as e:
        return go(f"/c/{slug}", error=str(e))
    except GatewayError:
        return go(f"/c/{slug}", error="Não foi possível gerar o Pix agora. Tente novamente em instantes.")
    if order.status == OrderStatus.FAILED or not order.pix_code:
        return go(f"/c/{slug}", error="Não foi possível gerar o Pix. Tente novamente.")
    return go(f"/p/{order.public_token}")


@router.get("/p/{token}")
def pay(token: str, request: Request, db: Session = Depends(get_db)):
    order = _order(db, token)
    return page(request, "pay.html", order=order, disclaimer=PROVIDERS[order.method].disclaimer)


@router.get("/p/{token}/qr.svg")
def qr(token: str, db: Session = Depends(get_db)):
    order = _order(db, token)
    if order.status != OrderStatus.PENDING or not order.pix_code:
        raise HTTPException(404)
    out = io.BytesIO()
    segno.make(order.pix_code, error="m").save(out, kind="svg", scale=5, border=3, light="white")
    return Response(out.getvalue(), media_type="image/svg+xml")


@router.get("/p/{token}/status")
def status(token: str, db: Session = Depends(get_db)):
    return {"status": _order(db, token).status}


@router.post("/p/{token}/verificar")
def check(token: str, db: Session = Depends(get_db)):
    """"Já paguei": antecipa a conferência. O intervalo mínimo do provedor é respeitado na fila."""
    order = _order(db, token)
    if order.status in (OrderStatus.PENDING, OrderStatus.EXPIRED):
        soon = db.scalars(select(Job.id).where(Job.kind == "check_pix", Job.status == "queued", Job.payload["order_id"].as_integer() == order.id,
                                               Job.payload["expect"].as_string() == "manual")).first()
        if not soon:
            enqueue(db, "check_pix", {"order_id": order.id, "expect": "manual"}, account_id=order.account_id, run_at=utcnow())
            db.commit()
    return go(f"/p/{token}", ok="Estamos conferindo o pagamento. Isso pode levar até 1 minuto.")
