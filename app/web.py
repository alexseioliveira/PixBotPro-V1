"""Peças comuns das páginas: templates, sessão de login, mensagens e proteções."""
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import LoginSession, User, utcnow
from app.security import random_token, token_hash
from app.services import texts

COOKIE = "pbp_session"
BASE = Path(__file__).parent
templates = Jinja2Templates(BASE / "templates")
templates.env.filters.update(
    money=texts.money, when=texts.when, dt=lambda d: texts.local(d).strftime("%d/%m/%Y %H:%M") if d else "—",
    pct=lambda v: "—" if v is None else f"{v}%".replace(".", ","))
templates.env.globals.update(duration=texts.duration, settings=get_settings)


class LoginRequired(Exception):
    def __init__(self, to: str = "/entrar"):
        self.to = to


def page(request: Request, name: str, status_code: int = 200, **ctx):
    flash = request.cookies.get("pbp_flash")
    kind, _, text = unquote(flash).partition("|") if flash else ("", "", "")
    r = templates.TemplateResponse(request, name, {"flash_kind": kind, "flash": text, "path": request.url.path, **ctx}, status_code=status_code)
    if flash:
        r.delete_cookie("pbp_flash")
    return r


def go(url: str, ok: str = "", error: str = "") -> RedirectResponse:
    r = RedirectResponse(url, status_code=303)
    if ok or error:
        r.set_cookie("pbp_flash", quote(f"{'error' if error else 'ok'}|{error or ok}"), max_age=30, httponly=True,
                     samesite="lax", secure=get_settings().secure_cookies)
    return r


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def start_session(db: Session, response, user: User, mfa_ok: bool) -> None:
    token = random_token(32)
    hours = get_settings().session_hours
    db.add(LoginSession(token_hash=token_hash(token), user_id=user.id, mfa_ok=mfa_ok, expires_at=utcnow() + timedelta(hours=hours)))
    response.set_cookie(COOKIE, token, max_age=hours * 3600, httponly=True, samesite="lax", secure=get_settings().secure_cookies)


def read_session(request: Request, db: Session) -> LoginSession | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    return db.scalars(select(LoginSession).where(LoginSession.token_hash == token_hash(token), LoginSession.expires_at > utcnow())).first()


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    s = read_session(request, db)
    if not s:
        raise LoginRequired()
    if s.user.totp_enabled and not s.mfa_ok:
        raise LoginRequired("/2fa")
    if s.user.account.status != "active" and not s.user.is_superadmin:
        raise HTTPException(403, "Conta suspensa. Fale com o suporte.")
    return s.user


def superadmin(user: User = Depends(current_user)) -> User:
    if not user.is_superadmin:
        raise HTTPException(404)
    if not user.totp_enabled:
        raise LoginRequired("/painel/configuracoes?exige2fa=1")
    return user


def owned(db: Session, model, id_: int, user: User):
    """Única porta para abrir um registro pelo ID: de outra conta, responde 404."""
    row = db.scalars(select(model).where(model.id == id_, model.account_id == user.account_id)).first()
    if not row:
        raise HTTPException(404)
    return row


def same_origin(request: Request) -> bool:
    """Proteção CSRF: formulários só são aceitos se vierem do próprio site."""
    site = request.headers.get("sec-fetch-site")
    if site:
        return site == "same-origin"
    origin = request.headers.get("origin") or request.headers.get("referer")
    return bool(origin) and urlsplit(origin).netloc == urlsplit(get_settings().public_url).netloc


