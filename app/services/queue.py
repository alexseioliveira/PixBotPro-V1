"""Fila de tarefas em Postgres (FOR UPDATE SKIP LOCKED)."""
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Job, utcnow


class Reschedule(Exception):
    """A tarefa precisa rodar mais tarde, sem contar como falha."""

    def __init__(self, at: datetime):
        self.at = at


def enqueue(db: Session, kind: str, payload: dict, *, account_id: int | None = None,
            run_at: datetime | None = None, dedupe: str | None = None) -> None:
    """Grava a tarefa na transação atual. Com dedupe, a mesma chave nunca entra duas vezes."""
    db.execute(
        insert(Job).values(kind=kind, payload=payload, account_id=account_id, run_at=run_at or utcnow(),
                           dedupe_key=dedupe, status="queued", attempts=0)
        .on_conflict_do_nothing(index_elements=[Job.dedupe_key])
    )
