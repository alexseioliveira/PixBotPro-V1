from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def engine():
    return create_engine(get_settings().database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)


@lru_cache
def _maker():
    return sessionmaker(engine(), expire_on_commit=False)


def new_session() -> Session:
    return _maker()()


def get_db() -> Iterator[Session]:
    with new_session() as db:
        yield db
