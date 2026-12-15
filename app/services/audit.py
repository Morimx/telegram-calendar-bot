"""Registro de auditoria."""

from typing import Any

from sqlalchemy.orm import Session

from app.database.models import AuditLog


def audit(
    session: Session,
    *,
    action: str,
    result: str,
    tg_user_id: int | None = None,
    user_id: int | None = None,
    event_id: int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            action=action,
            result=result,
            tg_user_id=tg_user_id,
            user_id=user_id,
            event_id=event_id,
            detail=detail,
        )
    )
