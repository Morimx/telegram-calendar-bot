"""Lenguaje natural de punta a punta: texto -> Google (simulado) + avisos."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.database.models import (
    CalendarEvent,
    ConversationState,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    User,
    UserStatus,
    utcnow,
)
from app.database.session import session_scope
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, edited_text, make_callback, make_context, make_provider, make_update
from tests.fakes import FakeService
from tests.test_core import add_user

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
H, D = 3600, 86400


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


@pytest.fixture
def juan(sessions) -> int:
    with session_scope(sessions) as s:
        return add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan").id


def tomorrow(hour: int, minute: int = 0) -> str:
    day = datetime.now(TZ).date() + timedelta(days=1)
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}:00-03:00"


async def say(ctx, text: str, tg_id: int = ADMIN_ID):
    update = make_update(tg_id, text=text)
    await handlers.on_text(update, ctx)
    call = update.effective_message.reply_text.await_args
    return call.args[0], call.kwargs.get("reply_markup")


def events_in(service) -> list[dict]:
    return sorted(service.store.values(), key=lambda e: str(e["start"]))


def offsets_of(sessions, alias_or_admin: str) -> list[int]:
    with session_scope(sessions) as s:
        user = s.scalar(select(User).where(User.alias == alias_or_admin))
        return sorted(
            r.offset_seconds
            for r in s.scalars(
                select(ReminderRule).where(ReminderRule.user_id == user.id, ReminderRule.status == "active")
            )
        )


def pending_count(sessions) -> int:
    with session_scope(sessions) as s:
        return len(
            list(s.scalars(select(ScheduledNotification).where(ScheduledNotification.status == St.PENDING)))
        )


def buttons(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


# --- los ejemplos del pedido ---


async def test_example_1_create_then_add_notice(ctx, service, sessions):
    text, markup = await say(ctx, "Recordame mañana a las 15 renovar el certificado SSL")
    assert "Recordatorio creado" in text and "Renovar el certificado SSL" in text
    assert "15:00" in text and "Calendario: Recordatorios" in text
    assert "¿Querés agregar otro aviso?" in text and markup is not None
    (event,) = events_in(service)
    assert event["start"]["dateTime"] == tomorrow(15)

    text, _ = await say(ctx, "Sí, una hora antes")
    assert "Avisos de «Renovar el certificado SSL»" in text and "1 hora antes" in text
    assert offsets_of(sessions, "Ana") == [0, H]
    assert len(service.store) == 1  # no se creo otro evento


async def test_example_2_notifies_admin_and_recipient(ctx, service, sessions, juan):
    text, markup = await say(
        ctx, "Mañana a las 10 tengo una reunión con el cliente, avisame 30 minutos antes y avisale también a Juan"
    )
    assert "Reunión con el cliente" in text
    assert "• Vos: 30 minutos antes, en el momento del evento" in text
    assert "• Juan: 30 minutos antes" in text
    # Ya dijo sus avisos: no se ofrecen los propios, solo a quién más avisar.
    assert [b.split(":")[0] for b in buttons(markup)] == ["nw", "nd"]
    assert buttons(markup)[0].endswith(f":{juan}")
    assert offsets_of(sessions, "Ana") == [0, 1800]
    assert offsets_of(sessions, "Juan") == [1800]
    assert events_in(service)[0]["start"]["dateTime"] == tomorrow(10)


async def test_example_3_weekly_series(ctx, service):
    text, _ = await say(ctx, "Todos los lunes a las 9 recordame revisar los backups")
    assert "Revisar los backups" in text and "Se repite: todos los lunes" in text
    (event,) = events_in(service)
    assert event["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=MO"]
    assert datetime.fromisoformat(event["start"]["dateTime"]).weekday() == 0
    assert event["start"]["dateTime"].endswith("T09:00:00-03:00")


async def test_example_4_query(ctx, service):
    await say(ctx, "Recordame mañana a las 15 renovar el certificado SSL")
    text, _ = await say(ctx, "¿Qué tengo mañana?")
    assert "Mañana" in text and "15:00 — Renovar el certificado SSL" in text
    text, _ = await say(ctx, "¿Qué tengo pendiente para esta semana?")
    assert "Esta semana" in text


async def test_example_5_reschedule_by_name_and_day(ctx, service, sessions):
    await say(ctx, "Agendá renovación del certificado el 25/11/2099 a las 10")
    await say(ctx, "Agendá reunión de equipo el 26/11/2099 a las 10")
    text, _ = await say(ctx, "Pasá la renovación del certificado del 25/11/2099 a las 16")
    assert "Recordatorio actualizado" in text and "25/11/2099, 16:00" in text
    assert "Antes:" in text and "10:00" in text
    moved, other = events_in(service)
    assert moved["start"]["dateTime"] == "2099-11-25T16:00:00-03:00"
    assert moved["end"]["dateTime"] == "2099-11-25T16:30:00-03:00"
    assert other["start"]["dateTime"] == "2099-11-26T10:00:00-03:00"


async def test_example_6_all_day_with_three_notices(ctx, service, sessions):
    text, markup = await say(
        ctx, "El 25 de noviembre de 2099 vence la licencia de ESET. Avisame 7 días antes, 1 día antes y el mismo día"
    )
    assert "Vence la licencia de ESET" in text and "(todo el día)" in text
    assert "7 días antes, 1 día antes, ese día a las 09:00" in text and markup is None
    assert events_in(service)[0]["start"] == {"date": "2099-11-25"}
    assert offsets_of(sessions, "Ana") == [0, D, 7 * D]
    assert pending_count(sessions) == 3


async def test_example_7_unregistered_recipient_is_reported(ctx, service, sessions, juan):
    text, _ = await say(
        ctx, "Agendá mantenimiento del servidor el 27/11/2099 a las 22 y avisale a Juan y Pedro una hora antes"
    )
    assert "Mantenimiento del servidor" in text and "• Juan: 1 hora antes" in text
    assert "«Pedro» no está registrado. Para sumarlo: /invitar Pedro" in text
    assert len(service.store) == 1  # el evento se crea igual
    assert offsets_of(sessions, "Juan") == [H]
    assert offsets_of(sessions, "Ana") == [0]


# --- informacion incompleta o ambigua ---


async def test_missing_time_is_asked_before_creating(ctx, service):
    text, _ = await say(ctx, "Recordame renovar el certificado mañana")
    assert "¿A qué hora querés que te avise?" in text
    assert service.store == {}
    text, _ = await say(ctx, "a las 15")
    assert "Recordatorio creado" in text and "Renovar el certificado" in text
    assert events_in(service)[0]["start"]["dateTime"] == tomorrow(15)


@pytest.mark.parametrize("answer, expected", [("15", "15:00"), ("9:30", "09:30"), ("18hs", "18:00")])
async def test_time_answers(ctx, service, answer, expected):
    await say(ctx, "Recordame renovar el certificado mañana")
    text, _ = await say(ctx, answer)
    assert expected in text and len(service.store) == 1


async def test_all_day_answer(ctx, service):
    await say(ctx, "Recordame renovar el certificado mañana")
    text, _ = await say(ctx, "todo el día")
    assert "(todo el día)" in text and "date" in events_in(service)[0]["start"]


async def test_ambiguous_hour_is_asked(ctx, service):
    text, _ = await say(ctx, "Recordame mañana a las 3 llamar al contador")
    assert "¿A las 3:00 de la mañana o a las 15:00?" in text and service.store == {}
    text, _ = await say(ctx, "no sé")
    assert "No entendí" in text and service.store == {}
    text, _ = await say(ctx, "de la tarde")
    assert "Llamar al contador" in text
    assert events_in(service)[0]["start"]["dateTime"] == tomorrow(15)


async def test_missing_date_then_missing_title(ctx, service):
    text, _ = await say(ctx, "Recordame a las 15 llamar a Juan")
    assert "¿Qué día?" in text
    text, _ = await say(ctx, "mañana")
    assert "Llamar a Juan" in text and events_in(service)[0]["start"]["dateTime"] == tomorrow(15)

    text, _ = await say(ctx, "Recordame mañana a las 11")
    assert "¿Qué querés que te recuerde?" in text
    text, _ = await say(ctx, "comprar pan")
    assert "Comprar pan" in text and len(service.store) == 2


async def test_draft_can_be_cancelled_and_expires(ctx, service, sessions):
    await say(ctx, "Recordame renovar el certificado mañana")
    text, _ = await say(ctx, "cancelar")
    assert "no agendé nada" in text and service.store == {}

    await say(ctx, "Recordame renovar el certificado mañana")
    with session_scope(sessions) as s:
        s.scalar(select(ConversationState)).expires_at = utcnow() - timedelta(seconds=1)
    text, _ = await say(ctx, "a las 15")  # el borrador vencio: es un mensaje nuevo
    assert "Renovar el certificado" not in text and service.store == {}


async def test_past_date_is_rejected(ctx, service):
    text, _ = await say(ctx, "Recordame el 01/01/2020 a las 10 algo viejo")
    assert "ya pasó" in text and service.store == {}


async def test_relative_time(ctx, service):
    before = datetime.now(TZ)
    text, _ = await say(ctx, "Recordame en 30 minutos sacar la pizza")
    assert "Sacar la pizza" in text
    start = datetime.fromisoformat(events_in(service)[0]["start"]["dateTime"])
    assert timedelta(minutes=28) <= start - before <= timedelta(minutes=31)


# --- contexto ---


async def test_context_refers_to_previous_event(ctx, service, sessions, juan):
    await say(ctx, "Agendame una reunión mañana a las 10")
    text, _ = await say(ctx, "Y avisale también a Juan 30 minutos antes")
    assert "Avisos de «Reunión»" in text and "• Juan: 30 minutos antes" in text
    assert offsets_of(sessions, "Juan") == [1800]
    assert len(service.store) == 1


async def test_recipient_without_offset_copies_admin_notices(ctx, sessions, juan):
    await say(ctx, "Agendame una reunión mañana a las 10, avisame una hora antes")
    await say(ctx, "avisale también a Juan")
    assert offsets_of(sessions, "Juan") == [0, H]


async def test_expired_context_is_not_used(ctx, service, sessions, juan):
    await say(ctx, "Agendame una reunión mañana a las 10")
    with session_scope(sessions) as s:
        s.scalar(select(ConversationState)).expires_at = utcnow() - timedelta(seconds=1)
    text, _ = await say(ctx, "Y avisale también a Juan 30 minutos antes")
    assert "¿Para qué evento?" in text
    assert offsets_of(sessions, "Juan") == []


async def test_context_change_time(ctx, service):
    await say(ctx, "Agendame una reunión mañana a las 10")
    text, _ = await say(ctx, "Cambiá el horario a las 16")
    assert "Recordatorio actualizado" in text
    assert events_in(service)[0]["start"]["dateTime"] == tomorrow(16)


async def test_no_context_no_guessing(ctx, service):
    text, _ = await say(ctx, "Cambiá el horario a las 16")
    assert "¿De qué recordatorio hablamos?" in text
    text, _ = await say(ctx, "Sí, una hora antes")
    assert "¿Para qué evento?" in text
    assert service.writes() == []


async def test_both_means_admin_and_the_only_recipient(ctx, sessions, juan):
    await say(ctx, "Agendame una reunión mañana a las 10")
    await say(ctx, "Avisanos a los dos una hora antes")
    assert H in offsets_of(sessions, "Ana") and offsets_of(sessions, "Juan") == [H]


# --- cambiar y cancelar con varias coincidencias ---


def in_days(n: int):
    """Fecha cercana (la busqueda por nombre mira 120 dias): (DD/MM/AAAA, AAAA-MM-DD)."""
    day = datetime.now(TZ).date() + timedelta(days=n)
    return f"{day:%d/%m/%Y}", day.isoformat()


async def test_reschedule_with_several_matches_asks_which(ctx, service, sessions):
    (d10, iso10), (d11, iso11), (d20, iso20) = in_days(10), in_days(11), in_days(20)
    await say(ctx, f"Agendá reunión con el cliente el {d10} a las 10")
    await say(ctx, f"Agendá reunión de equipo el {d11} a las 10")
    text, markup = await say(ctx, f"Mové la reunión al {d20} a las 11")
    assert "Encontré varios" in text
    picks = buttons(markup)
    assert len(picks) == 2 and all(p.startswith("pk:") for p in picks)
    assert [e["start"]["dateTime"][:10] for e in events_in(service)] == [iso10, iso11]  # nada cambio

    with session_scope(sessions) as s:
        team = s.scalar(select(CalendarEvent.id).where(CalendarEvent.title == "Reunión de equipo"))
    update = make_callback(ADMIN_ID, f"pk:{team}")
    await handlers.on_pick_callback(update, ctx)
    assert "Reunión de equipo" in edited_text(update) and f"{d20}, 11:00" in edited_text(update)
    starts = sorted(e["start"]["dateTime"] for e in service.store.values())
    assert starts == [f"{iso10}T10:00:00-03:00", f"{iso20}T11:00:00-03:00"]


async def test_partial_match_needs_confirmation(ctx, service):
    (d10, iso10), (d20, _) = in_days(10), in_days(20)
    await say(ctx, f"Agendá reunión con el cliente el {d10} a las 10")
    text, markup = await say(ctx, f"Pasá la reunión con el proveedor al {d20}")
    assert "¿Es este el que querés cambiar?" in text and len(buttons(markup)) == 1
    assert events_in(service)[0]["start"]["dateTime"].startswith(iso10)


async def test_reschedule_by_name_keeps_time_when_only_day_changes(ctx, service):
    (d10, _), (d20, iso20) = in_days(10), in_days(20)
    await say(ctx, f"Agendá reunión con el cliente el {d10} a las 10")
    text, _ = await say(ctx, f"Mové la reunión con el cliente al {d20}")
    assert "Recordatorio actualizado" in text
    assert events_in(service)[0]["start"]["dateTime"] == f"{iso20}T10:00:00-03:00"


async def test_stale_pick_button_does_nothing(ctx, service, sessions):
    await say(ctx, "Agendá reunión con el cliente el 25/11/2099 a las 10")
    with session_scope(sessions) as s:
        event_id = s.scalar(select(CalendarEvent.id))
    update = make_callback(ADMIN_ID, f"pk:{event_id}")  # sin pedido pendiente
    await handlers.on_pick_callback(update, ctx)
    assert "ya venció" in edited_text(update)
    assert events_in(service)[0]["start"]["dateTime"].startswith("2099-11-25T10:00")


async def test_reschedule_not_found(ctx, service):
    await say(ctx, "Agendá reunión con el cliente el 25/11/2099 a las 10")
    text, _ = await say(ctx, "Pasá el dentista a las 16")
    assert "No encontré ningún recordatorio" in text


async def test_delete_always_asks_confirmation(ctx, service, sessions):
    await say(ctx, "Agendá reunión con el cliente el 25/11/2099 a las 10")
    text, markup = await say(ctx, "Cancelá la reunión del 25/11/2099")
    assert "¿Eliminar este recordatorio?" in text and "Reunión con el cliente" in text
    assert len(service.store) == 1  # todavia existe
    confirm = [b for b in buttons(markup) if b.startswith("delok:")]
    await handlers.on_event_callback(make_callback(ADMIN_ID, confirm[0]), ctx)
    assert service.store == {}


async def test_delete_with_several_matches_lists_them(ctx, service):
    await say(ctx, "Agendá reunión con el cliente el 25/11/2099 a las 10")
    await say(ctx, "Agendá reunión de equipo el 25/11/2099 a las 15")
    text, markup = await say(ctx, "Cancelá la reunión del 25/11/2099")
    assert "Encontré varios" in text
    assert len(buttons(markup)) == 2 and all(b.startswith("del:") for b in buttons(markup))
    assert len(service.store) == 2


# --- limites ---


@pytest.mark.parametrize("text", ["hola", "gracias", "contame un chiste", "🙂"])
async def test_unknown_text_gets_help_and_writes_nothing(ctx, service, text):
    reply, _ = await say(ctx, text)
    assert "No entendí" in reply and service.writes() == []


async def test_recipient_text_is_explained_but_never_executed(ctx, service, juan):
    reply, _ = await say(ctx, "Recordame mañana a las 15 algo", tg_id=222)
    assert "Hoy no tenés nada agendado" in reply  # le muestra lo de hoy, no ejecuta
    assert service.calls == []  # ni siquiera se consulta el calendario

    stranger = make_update(999, text="Recordame mañana a las 15 algo")
    await handlers.on_text(stranger, ctx)
    stranger.effective_message.reply_text.assert_not_awaited()  # a desconocidos, silencio


async def test_decline_after_offer(ctx, service):
    await say(ctx, "Recordame mañana a las 15 renovar el certificado SSL")
    text, _ = await say(ctx, "No, gracias")
    assert text == "Listo." and len(service.store) == 1
