"""Errores de tipeo frecuentes y /borrartodo."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.database.models import (
    AuditLog,
    CalendarEvent,
    ConversationState,
    NotificationStatus as St,
    Role,
    ScheduledNotification,
    UserStatus,
    utcnow,
)
from app.database.session import session_scope
from app.nlp.parser import RuleBasedInterpreter
from app.nlp.schemas import Intent
from app.nlp.typos import fix_typos
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_context, make_provider, make_update, reply_of
from tests.fakes import FakeService
from tests.test_core import add_user

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=TZ)


def parse(text: str):
    return RuleBasedInterpreter().interpret(text, NOW)


# --- errores de tipeo ---


@pytest.mark.parametrize(
    "text, keywords",
    [
        ("borra el dentista", ["dentista"]),
        ("saca el dentista", ["dentista"]),
        ("sacá la reunión", ["reunion"]),
        ("quita la reunion", ["reunion"]),
        ("quitá el turno", ["turno"]),
        ("elimna la reunion", ["reunion"]),
        ("borar el dentista", ["dentista"]),
        ("canselá la reunión", ["reunion"]),
        ("eleminar el turno", ["turno"]),
        ("cancelá la reunion", ["reunion"]),
        ("por favor borra el dentista", ["dentista"]),
    ],
)
def test_delete_with_typos_and_new_verbs(text, keywords):
    cmd = parse(text)
    assert (cmd.intent, cmd.keywords) == (Intent.DELETE, keywords)


@pytest.mark.parametrize("text", ["sacalo", "Sacala", "quitalo", "borralo"])
def test_pronoun_forms(text):
    cmd = parse(text)
    assert cmd.intent is Intent.DELETE and cmd.pronoun


@pytest.mark.parametrize(
    "text, title, day, hour",
    [
        ("acordame mañana a las 10 llamar al banco", "Llamar al banco", 18, 10),
        ("recuerdame mañana a las 10 llamar al banco", "Llamar al banco", 18, 10),
        ("recordame maniana a las 10 llamar al banco", "Llamar al banco", 18, 10),
        ("recodame el juebes a las 10 pagar", "Pagar", 19, 10),
        ("el biernes a las 9 algo", "Algo", 20, 9),
        ("Agendá reunión mañana a las 10", "Reunión", 18, 10),
        ("Agenda dentista mañana a las 16", "Dentista", 18, 16),
    ],
)
def test_create_with_typos(text, title, day, hour):
    cmd = parse(text)
    assert (cmd.intent, cmd.title, cmd.day.day, cmd.at.hour) == (Intent.CREATE, title, day, hour)


@pytest.mark.parametrize(
    "text, title",
    [
        # Con hora, sacar/quitar/cancelar son algo para hacer, no borrar.
        ("Sacar la basura mañana a las 20", "Sacar la basura"),
        ("Sacá turno con el médico el viernes a las 10", "Sacá turno con el médico"),
        ("Cancelar la suscripción mañana a las 10", "Cancelar la suscripción"),
        # Los verbos de mover no se corrigen: son titulos comunes.
        ("Pasear al perro mañana a las 8", "Pasear al perro"),
        ("Pasar a buscar a Juan mañana a las 9", "Pasar a buscar a Juan"),
        ("Pasado mañana a las 10 dentista", "Dentista"),
        # Un nombre parecido a un mes no se toca.
        ("Cumpleaños de Julia mañana a las 20", "Cumpleaños de Julia"),
    ],
)
def test_no_false_corrections(text, title):
    cmd = parse(text)
    assert (cmd.intent, cmd.title) == (Intent.CREATE, title)


def test_fix_typos_keeps_the_rest_of_the_text():
    assert fix_typos("borar el dentista, porfa!") == "borrar el dentista, porfa!"
    assert fix_typos("Reunión el juebes con Bea") == "Reunión el jueves con Bea"
    assert fix_typos("llamar a Juan") == "llamar a Juan"


# --- /borrartodo ---


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def backups(tmp_path) -> Path:
    return tmp_path / "backups"


@pytest.fixture
def ctx(settings, sessions, service, backups):
    custom = settings.model_copy(update={"backup_dir": str(backups)})
    context = make_context(custom, sessions, calendar=make_provider(custom, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


async def say(ctx, text: str, tg_id: int = ADMIN_ID) -> str:
    update = make_update(tg_id, text=text)
    await handlers.on_text(update, ctx)
    return reply_of(update)


async def wipe(ctx, tg_id: int = ADMIN_ID):
    update = make_update(tg_id)
    await handlers.wipe_command(update, ctx)
    return update


async def three_events(ctx, service):
    await say(ctx, "Recordame el 25/11/2099 a las 15 renovar el certificado")
    await say(ctx, "Recordame el 26/11/2099 a las 10 dentista")
    await say(ctx, "Todos los lunes a las 9 recordame revisar backups")
    assert len(service.store) == 3


def pending_notices(sessions) -> int:
    with session_scope(sessions) as s:
        return len(list(s.scalars(
            select(ScheduledNotification).where(ScheduledNotification.status == St.PENDING)
        )))


async def test_wipe_asks_for_written_confirmation(ctx, service):
    await three_events(ctx, service)
    reply = reply_of(await wipe(ctx))
    assert "Vas a borrar TODOS los eventos" in reply and "3 en total" in reply
    assert "BORRAR TODO" in reply
    assert len(service.store) == 3  # todavia nada


@pytest.mark.parametrize("answer", ["si", "borrar todo", "BORRAR", "dale", "BORRAR TODO ya"])
async def test_anything_else_cancels(ctx, service, sessions, answer):
    await three_events(ctx, service)
    await wipe(ctx)
    assert "Cancelado. No borré nada." in await say(ctx, answer)
    assert len(service.store) == 3
    with session_scope(sessions) as s:
        assert s.scalar(select(ConversationState).where(ConversationState.kind == "await_wipe")) is None


async def test_confirmed_wipe_deletes_everything_and_keeps_a_copy(ctx, service, sessions, backups):
    await three_events(ctx, service)
    assert pending_notices(sessions) > 0
    await wipe(ctx)
    update = make_update(ADMIN_ID, text="BORRAR TODO")
    await handlers.on_text(update, ctx)
    replies = [c.args[0] for c in update.effective_message.reply_text.await_args_list]
    assert "Eventos borrados: 3" in replies[-1] and "Copia guardada" in replies[-1]

    assert service.store == {}
    with session_scope(sessions) as s:
        assert {r.status for r in s.scalars(select(CalendarEvent))} == {"cancelled"}
        entry = s.scalar(select(AuditLog).where(AuditLog.action == "calendar_wipe"))
        assert entry.result == "ok" and entry.detail["deleted"] == 3
    assert pending_notices(sessions) == 0

    (copy,) = list(backups.glob("calendario-*.json"))
    saved = json.loads(copy.read_text(encoding="utf-8"))
    titles = sorted(e["summary"] for e in saved["events"])
    assert titles == ["Dentista", "Renovar el certificado", "Revisar backups"]


async def test_wipe_on_empty_calendar(ctx):
    assert "ya está vacío" in reply_of(await wipe(ctx))


async def test_confirmation_expires(ctx, service, sessions):
    await three_events(ctx, service)
    await wipe(ctx)
    with session_scope(sessions) as s:
        s.scalar(select(ConversationState)).expires_at = utcnow() - timedelta(seconds=1)
    await say(ctx, "BORRAR TODO")
    assert len(service.store) == 3


async def test_only_the_admin_can_wipe(ctx, service, sessions):
    await three_events(ctx, service)
    with session_scope(sessions) as s:
        add_user(s, 444, Role.EDITOR, UserStatus.ACTIVE, "Laura")
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    for tg_id in (444, 222, 999):
        update = await wipe(ctx, tg_id)
        update.effective_message.reply_text.assert_not_awaited()
    # Escribir la frase sin haber pedido el borrado no hace nada.
    await say(ctx, "BORRAR TODO", tg_id=444)
    assert len(service.store) == 3
