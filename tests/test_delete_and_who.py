"""Eliminar con cualquier forma comun del verbo, /eliminar, y la pregunta
'¿a quien mas le aviso?' al crear."""

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.bot.handlers import reminders as reminder_handlers
from app.database.models import CalendarEvent, EventRecipient, ReminderRule, Role, UserStatus
from app.database.session import session_scope
from app.nlp.parser import RuleBasedInterpreter
from app.nlp.schemas import Intent
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_callback, make_context, make_provider, make_update
from tests.fakes import FakeService
from tests.test_core import add_user

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=TZ)


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


async def say(ctx, text: str, tg_id: int = ADMIN_ID):
    update = make_update(tg_id, text=text)
    await handlers.on_text(update, ctx)
    call = update.effective_message.reply_text.await_args
    return call.args[0], call.kwargs.get("reply_markup")


def data(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


def texts(markup) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


def offsets_for(sessions, user_id: int) -> list[int]:
    with session_scope(sessions) as s:
        return sorted(
            r.offset_seconds
            for r in s.scalars(
                select(ReminderRule).where(
                    ReminderRule.user_id == user_id, ReminderRule.status == "active"
                )
            )
        )


# --- eliminar: interprete ---


@pytest.mark.parametrize(
    "text, keywords, pronoun",
    [
        ("Eliminar la reunión del viernes", ["reunion"], False),
        ("eliminá la reunión", ["reunion"], False),
        ("elimina el turno", ["turno"], False),
        ("borrar el dentista", ["dentista"], False),
        ("Borrá el dentista", ["dentista"], False),
        ("anular el turno del oculista", ["turno", "oculista"], False),
        ("Podés borrar la reunión?", ["reunion"], False),
        ("Quiero eliminar un evento", [], False),
        ("Eliminalo", [], True),
        ("Borrala", [], True),
        ("elimínalo", [], True),
        ("Cancelalo por favor", [], True),
        ("eliminarlo", [], True),
    ],
)
def test_delete_phrases(text, keywords, pronoun):
    cmd = RuleBasedInterpreter().interpret(text, NOW)
    assert (cmd.intent, cmd.keywords, cmd.pronoun) == (Intent.DELETE, keywords, pronoun)


def test_infinitive_with_time_is_still_a_reminder():
    cmd = RuleBasedInterpreter().interpret("Cancelar la suscripción mañana a las 10", NOW)
    assert (cmd.intent, cmd.title) == (Intent.CREATE, "Cancelar la suscripción")


# --- eliminar: de punta a punta ---


async def test_infinitive_delete_no_longer_creates_an_event(ctx, service):
    await say(ctx, "Agendá reunión con el cliente mañana a las 10")
    text, markup = await say(ctx, "Eliminar la reunión con el cliente")
    assert "¿Eliminar este recordatorio?" in text
    assert len(service.store) == 1  # no se creo un evento "Eliminar la reunión..."
    confirm = [d for d in data(markup) if d.startswith("delok:")][0]
    await handlers.on_event_callback(make_callback(ADMIN_ID, confirm), ctx)
    assert service.store == {}


async def test_generic_delete_shows_a_list(ctx, service):
    await say(ctx, "Agendá reunión con el cliente mañana a las 10")
    await say(ctx, "Agendá dentista pasado mañana a las 16")
    text, markup = await say(ctx, "Quiero eliminar un evento")
    assert "¿Cuál querés eliminar?" in text
    assert len(data(markup)) == 2 and all(d.startswith("del:") for d in data(markup))
    assert len(service.store) == 2


async def test_pronoun_uses_the_previous_event(ctx, service):
    await say(ctx, "Agendá reunión con el cliente mañana a las 10")
    await say(ctx, "Agendá dentista pasado mañana a las 16")
    text, _ = await say(ctx, "Eliminalo")
    assert "¿Eliminar este recordatorio?" in text and "Dentista" in text


async def test_delete_command_lists_and_confirms(ctx, service):
    await say(ctx, "Agendá reunión con el cliente mañana a las 10")
    update = make_update(ADMIN_ID)
    await handlers.delete_command(update, ctx)
    call = update.effective_message.reply_text.await_args
    assert "¿Cuál querés eliminar?" in call.args[0]
    (choice,) = data(call.kwargs["reply_markup"])
    assert choice.startswith("del:")
    ask = make_callback(ADMIN_ID, choice)
    await handlers.on_event_callback(ask, ctx)
    assert "¿Eliminar este recordatorio?" in ask.callback_query.edit_message_text.await_args.args[0]
    assert len(service.store) == 1  # recien al confirmar


async def test_delete_command_denied_to_recipient(ctx, sessions, service):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    update = make_update(222)
    await handlers.delete_command(update, ctx)
    update.effective_message.reply_text.assert_not_awaited()
    assert service.calls == []


# --- ¿a quien mas le aviso? ---


@pytest.fixture
def people(sessions) -> dict[str, int]:
    with session_scope(sessions) as s:
        return {
            "Juan": add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan").id,
            "Laura": add_user(s, 444, Role.EDITOR, UserStatus.ACTIVE, "Laura").id,
            "Ex": add_user(s, 555, Role.RECIPIENT, UserStatus.DISABLED, "Ex").id,
        }


async def created(ctx, sessions):
    text, markup = await say(ctx, "Recordame el 25/11/2099 a las 15 renovar el certificado")
    with session_scope(sessions) as s:
        event_id = s.scalar(select(CalendarEvent.id))
    return text, markup, event_id


async def test_creation_asks_who_else(ctx, sessions, people):
    text, markup, event_id = await created(ctx, sessions)
    assert "¿A quién más le aviso?" in text
    assert texts(markup)[:2] == ["Avisar a Juan", "Avisar a Laura"]  # sin inactivos ni uno mismo
    assert f"nw:{event_id}:{people['Juan']}" in data(markup)
    assert f"rl:{event_id}:3600" in data(markup)  # siguen los avisos propios
    assert f"nd:{event_id}" in data(markup)


async def test_tapping_a_person_copies_my_notices_and_toggles(ctx, sessions, people):
    _, markup, event_id = await created(ctx, sessions)
    # Me agrego tambien 1 hora antes: Juan recibe lo mismo que yo.
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:3600"), ctx)

    tap = make_callback(ADMIN_ID, f"nw:{event_id}:{people['Juan']}")
    tap.callback_query.message = SimpleNamespace(reply_markup=markup)
    await reminder_handlers.on_who_callback(tap, ctx)
    tap.callback_query.answer.assert_awaited_once_with(
        "Le aviso a Juan: 1 hora antes, en el momento del evento."
    )
    assert offsets_for(sessions, people["Juan"]) == [0, 3600]
    new_markup = tap.callback_query.edit_message_reply_markup.await_args.kwargs["reply_markup"]
    assert "✅ Juan" in texts(new_markup) and f"rl:{event_id}:3600" in data(new_markup)
    with session_scope(sessions) as s:
        link = s.scalar(select(EventRecipient))
        assert (link.user_id, link.detail_level) == (people["Juan"], "basic")

    again = make_callback(ADMIN_ID, f"nw:{event_id}:{people['Juan']}")
    again.callback_query.message = None
    await reminder_handlers.on_who_callback(again, ctx)
    assert offsets_for(sessions, people["Juan"]) == []
    again_markup = again.callback_query.edit_message_reply_markup.await_args.kwargs["reply_markup"]
    assert "Avisar a Juan" in texts(again_markup)


async def test_done_removes_buttons(ctx, sessions, people):
    _, _, event_id = await created(ctx, sessions)
    done = make_callback(ADMIN_ID, f"nd:{event_id}")
    await reminder_handlers.on_who_callback(done, ctx)
    done.callback_query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)


async def test_named_recipient_already_checked(ctx, sessions, people):
    _, markup = await say(ctx, "El 25/11/2099 a las 10 reunión, avisale también a Juan")
    assert "✅ Juan" in texts(markup) and "Avisar a Laura" in texts(markup)


async def test_editor_sees_the_admin_as_an_option(ctx, sessions, people):
    text, markup = await say(ctx, "Recordame el 25/11/2099 a las 15 algo", tg_id=444)
    assert "¿A quién más le aviso?" in text
    assert set(texts(markup)[:2]) == {"Avisar a Ana", "Avisar a Juan"}


async def test_who_buttons_are_validated(ctx, sessions, people):
    _, _, event_id = await created(ctx, sessions)
    for tg_id, target in ((222, people["Laura"]), (999, people["Juan"])):
        update = make_callback(tg_id, f"nw:{event_id}:{target}")
        await reminder_handlers.on_who_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    for target in (people["Ex"], 99999):
        update = make_callback(ADMIN_ID, f"nw:{event_id}:{target}")
        await reminder_handlers.on_who_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with(
            "Ese usuario ya no está activo.", show_alert=True
        )
    assert offsets_for(sessions, people["Ex"]) == [] and offsets_for(sessions, people["Laura"]) == []


async def test_no_other_participants_keeps_the_old_question(ctx, sessions):
    text, markup, _ = await created(ctx, sessions)
    assert "¿Querés agregar otro aviso?" in text
    assert not any(d.startswith("nw:") for d in data(markup))
