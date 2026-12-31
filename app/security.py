"""Criptografia, senhas, tokens, 2FA e limite de tentativas."""
import hashlib
import secrets
import time
from datetime import timedelta
from functools import lru_cache

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, MultiFernet
from sqlalchemy import case, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditLog, RateLimit, User, utcnow

_hasher = PasswordHasher()


@lru_cache
def _fernet() -> MultiFernet:
    return MultiFernet([Fernet(k.strip()) for k in get_settings().encryption_keys.split(",") if k.strip()])


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


_DUMMY_HASH = _hasher.hash("senha-inexistente")


def verify_password(password: str, hashed: str | None) -> bool:
    """Sem usuário, confere contra um hash falso: o tempo de resposta não revela quais e-mails existem."""
    try:
        return _hasher.verify(hashed or _DUMMY_HASH, password) and hashed is not None
    except (VerificationError, InvalidHashError):
        return False


def random_token(size: int = 24) -> str:
    return secrets.token_urlsafe(size)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_totp(user: User, code: str) -> bool:
    if not user.totp_secret_enc:
        return False
    totp = pyotp.TOTP(decrypt(user.totp_secret_enc))
    step = int(time.time()) // totp.interval
    for candidate in (step, step - 1, step + 1):
        valid = secrets.compare_digest(totp.at(candidate * totp.interval), code.strip())
        if valid and candidate > user.totp_last_step:
            user.totp_last_step = candidate
            return True
    return False


def hit_limit(db: Session, key: str, limit: int, seconds: int) -> bool:
    """Conta uma tentativa e devolve True se passou do limite. Grava na hora, valha o resto ou não."""
    now = utcnow()
    expired = RateLimit.window_start < now - timedelta(seconds=seconds)
    stmt = (
        insert(RateLimit)
        .values(key=key[:200], window_start=now, count=1)
        .on_conflict_do_update(
            index_elements=[RateLimit.key],
            set_={
                "count": case((expired, 1), else_=RateLimit.count + 1),
                "window_start": case((expired, now), else_=func.coalesce(RateLimit.window_start, now)),
            },
        )
        .returning(RateLimit.count)
    )
    count = db.execute(stmt).scalar_one()
    db.commit()
    return count > limit


def audit(db: Session, action: str, detail: str = "", *, account_id=None, user_id=None, ip: str = "") -> None:
    db.add(AuditLog(account_id=account_id, user_id=user_id, action=action, detail=detail[:500], ip=ip[:64]))
