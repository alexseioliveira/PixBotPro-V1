from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Account, User, utcnow
from app.security import audit, check_totp, hash_password, hit_limit, verify_password
from app.web import COOKIE, client_ip, go, page, read_session, start_session

router = APIRouter()
MIN_PASSWORD = 10


def create_account(db: Session, name: str, email: str, password: str, **account_values) -> User:
    account = Account(name=name.strip()[:120] or "Minha conta", **account_values)
    db.add(account)
    db.flush()
    user = User(account_id=account.id, email=email.strip().lower(), password_hash=hash_password(password))
    db.add(user)
    db.flush()
    return user


def bad_credentials_input(email: str, password: str) -> str | None:
    if "@" not in email or len(email) > 254:
        return "Informe um e-mail válido."
    if len(password) < MIN_PASSWORD or len(password) > 200:
        return f"A senha precisa ter pelo menos {MIN_PASSWORD} caracteres."
    return None


@router.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    return go("/painel") if read_session(request, db) else page(request, "home.html")


@router.get("/entrar")
def login_form(request: Request):
    return page(request, "login.html")


@router.post("/entrar")
def login(request: Request, email: str = Form(), password: str = Form(max_length=200), db: Session = Depends(get_db)):
    email, ip = email.strip().lower(), client_ip(request)
    if hit_limit(db, f"login-ip:{ip}", 30, 900) or hit_limit(db, f"login:{email}:{ip}", 8, 900):
        return go("/entrar", error="Muitas tentativas. Aguarde 15 minutos.")
    user = db.scalars(select(User).where(User.email == email)).first()
    if not verify_password(password, user.password_hash if user else None):
        if user:
            audit(db, "login_recusado", account_id=user.account_id, user_id=user.id, ip=ip)
            db.commit()
        return go("/entrar", error="E-mail ou senha incorretos.")
    r = go("/2fa" if user.totp_enabled else "/painel")
    start_session(db, r, user, mfa_ok=False)
    if not user.totp_enabled:
        audit(db, "login", account_id=user.account_id, user_id=user.id, ip=ip)
    db.commit()
    return r


@router.get("/2fa")
def mfa_form(request: Request, db: Session = Depends(get_db)):
    return page(request, "mfa.html") if read_session(request, db) else go("/entrar")


@router.post("/2fa")
def mfa(request: Request, code: str = Form(max_length=10), db: Session = Depends(get_db)):
    s = read_session(request, db)
    if not s:
        return go("/entrar")
    if hit_limit(db, f"mfa:{s.user_id}", 8, 900):
        return go("/entrar", error="Muitas tentativas. Aguarde 15 minutos.")
    if not check_totp(s.user, code):
        return go("/2fa", error="Código incorreto ou já utilizado.")
    s.mfa_ok = True
    audit(db, "login", "com 2FA", account_id=s.user.account_id, user_id=s.user_id, ip=client_ip(request))
    db.commit()
    return go("/painel")


@router.post("/sair")
def logout(request: Request, db: Session = Depends(get_db)):
    s = read_session(request, db)
    if s:
        db.delete(s)
        db.commit()
    r = go("/entrar")
    r.delete_cookie(COOKIE)
    return r


@router.get("/criar-conta")
def signup_form(request: Request):
    return page(request, "signup.html", enabled=get_settings().signup_enabled)


@router.post("/criar-conta")
def signup(request: Request, name: str = Form(), email: str = Form(), password: str = Form(), terms: str = Form(""), db: Session = Depends(get_db)):
    if not get_settings().signup_enabled:
        return go("/entrar", error="O cadastro ainda não está aberto.")
    ip = client_ip(request)
    if hit_limit(db, f"signup:{ip}", 5, 3600):
        return go("/criar-conta", error="Muitas tentativas. Tente mais tarde.")
    problem = bad_credentials_input(email, password) or (None if terms == "1" else "É preciso aceitar os termos.")
    if problem:
        return go("/criar-conta", error=problem)
    try:
        settings = get_settings()
        user = create_account(db, name, email, password, fee_fixed_cents=settings.signup_fee_fixed_cents,
                              fee_percent_bp=settings.signup_fee_percent_bp)
    except IntegrityError:
        db.rollback()
        return go("/criar-conta", error="Não foi possível criar a conta com esse e-mail. Se já tem cadastro, entre.")
    user.accepted_terms_at = utcnow()
    r = go("/painel", ok="Conta criada. Comece adicionando seu bot.")
    start_session(db, r, user, mfa_ok=False)
    audit(db, "conta_criada", account_id=user.account_id, user_id=user.id, ip=ip)
    db.commit()
    return r


@router.get("/termos")
def terms(request: Request):
    return page(request, "terms.html")


@router.get("/privacidade")
def privacy(request: Request):
    return page(request, "privacy.html")
