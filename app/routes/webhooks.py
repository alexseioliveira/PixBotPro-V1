import json
import logging
import secrets
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.db import get_db, new_session
from app.models import Bot, Gateway, Job, Order, ProcessedUpdate, WebhookEvent, utcnow
from app.security import decrypt
from app.services import botflow
from app.services.queue import enqueue
from app.services.telegram import TelegramError

router = APIRouter(prefix="/webhooks")
log = logging.getLogger(__name__)
MAX_BODY = 1_000_000


async def read_body(request: Request) -> bytes:
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BODY:
            raise HTTPException(413)
    return data


def _telegram(key: str, secret: str, body: bytes) -> None:
    with new_session() as db:
        bot = db.scalars(select(Bot).where(Bot.webhook_key == key)).first()
        if not bot or not secrets.compare_digest(decrypt(bot.webhook_secret_enc).encode(), secret.encode()):
            raise HTTPException(404)
        update = json.loads(body)
        fresh = db.execute(insert(ProcessedUpdate).values(bot_id=bot.id, update_id=update["update_id"], at=utcnow())
                           .on_conflict_do_nothing().returning(ProcessedUpdate.update_id)).first()
        if not fresh or not bot.active:
            return
        try:
            botflow.handle_update(db, bot, update)
        except TelegramError as e:
            if not e.permanent:
                raise HTTPException(503) from None  # nada foi gravado: o Telegram reenvia
            # Ex.: usuário bloqueou o bot. Reenviar não muda nada, mas o que já foi registrado vale.
            log.warning("Bot %s: resposta recusada pelo Telegram: %s", bot.id, e)
        db.commit()


@router.post("/telegram/{key}")
async def telegram(key: str, request: Request):
    body = await read_body(request)
    await run_in_threadpool(_telegram, key, request.headers.get("x-telegram-bot-api-secret-token", ""), body)
    return {"ok": True}


def parse_payment(body: bytes) -> dict:
    """Aceita JSON ou formulário."""
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return dict(parse_qsl(body.decode(errors="ignore")))


@router.post("/{provider}/{key}")
def payment(provider: str, key: str, body: bytes = Depends(read_body), db: Session = Depends(get_db)):
    """Só agenda a conferência. A confirmação vem da consulta à API do provedor, nunca deste aviso."""
    gateway = db.scalars(select(Gateway).where(Gateway.webhook_key == key, Gateway.provider == provider)).first()
    if not gateway:
        raise HTTPException(404)
    data = parse_payment(body)
    ref, status = str(data.get("id", "")).lower()[:200], str(data.get("status", ""))[:30]
    order = db.scalars(select(Order).where(Order.method == provider, Order.provider_ref == ref, Order.account_id == gateway.account_id)).first()
    if not order:
        return {"ok": True}
    waiting = db.scalars(select(Job.id).where(Job.kind == "check_pix", Job.status == "queued", Job.payload["order_id"].as_integer() == order.id,
                                              Job.payload["expect"].as_string() == status)).first()
    if status in ("paid", "canceled") and not waiting:
        enqueue(db, "check_pix", {"order_id": order.id, "expect": status}, account_id=order.account_id)
    db.add(WebhookEvent(account_id=order.account_id, provider=provider, provider_ref=ref, status=status,
                        outcome="repetido" if waiting else "conferência agendada"))
    db.commit()
    return {"ok": True}
