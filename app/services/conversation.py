"""Estado de conversacion: que espera el bot de cada usuario. Vence solo."""

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import ConversationState, utcnow

TTL = timedelta(minutes=10)

AWAIT_DATETIME = "await_datetime"
AWAIT_TITLE = "await_title"
AWAIT_OFFSET = "await_offset"
# Lenguaje natural:
AWAIT_NLP = "await_nlp"  # falta un dato para crear (payload: borrador)
AWAIT_PICK = "await_pick"  # falta elegir a que evento aplicar un cambio
AWAIT_WIPE = "await_wipe"  # confirmacion escrita de /borrartodo
CONTEXT = "context"  # ultimo evento del que se hablo ("avisale tambien a...")


def set_state(
    session: Session,
    user_id: int,
    kind: str,
    event_id: int | None = None,
    now: datetime | None = None,
    payload: dict | None = None,
) -> None:
    now = now or utcnow()
    state = session.get(ConversationState, user_id)
    if state is None:
        state = ConversationState(user_id=user_id)
        session.add(state)
    state.kind = kind
    state.event_id = event_id
    state.payload = payload
    state.expires_at = now + TTL


def get_state(
    session: Session, user_id: int, now: datetime | None = None
) -> ConversationState | None:
    """Devuelve el estado vigente. Si vencio, lo borra y devuelve None."""
    now = now or utcnow()
    state = session.get(ConversationState, user_id)
    if state is None:
        return None
    if state.expires_at <= now:
        session.delete(state)
        return None
    return state


def clear_state(session: Session, user_id: int) -> None:
    state = session.get(ConversationState, user_id)
    if state is not None:
        session.delete(state)
