"""Rol editor: un destinatario al que el administrador le permite crear,
cambiar y eliminar eventos. No gestiona usuarios."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.bot.commands import EDITOR_COMMANDS, RECIPIENT_COMMANDS
from app.bot.handlers import agenda, common
from app.bot.handlers import events as event_handlers
from app.bot.handlers import recipient as recipient_handlers
from app.bot.handlers import reminders as reminder_handlers
from app.bot.handlers import users as user_handlers
from app.database.models import (
    AuditLog,
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    ScheduledNotification,
    User,
)
from app.database.session import session_scope
from app.reminders.scheduler import tick
from tests.conftest import ADMIN_ID, edited_text, make_callback, make_update, reply_of
from tests.test_recipients import ctx, join, service, user_of  # noqa: F401  (fixtures)

LAURA = 444


async def grant(ctx, uid: int) -> None:
    ask = make_callback(ADMIN_ID, f"ue:{uid}")
    await user_handlers.on_user_callback(ask, ctx)
    assert "¿Permitir que Laura edite?" in edited_text(ask)
    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"ueok:{uid}"), ctx)


@pytest.fixture
async def laura(ctx, sessions) -> int:
    uid = await join(ctx, sessions, "Laura", LAURA)
    await grant(ctx, uid)
    assert user_of(sessions, LAURA).role == "editor"
    return uid


async def say(ctx, text: str, tg_id: int = LAURA) -> str:
    update = make_update(tg_id, text=text)
    await event_handlers.on_text(update, ctx)
    return reply_of(update)


# --- dar y quitar el permiso ---


async def test_grant_needs_confirmation_notifies_and_sets_menu(ctx, sessions):
    uid = await join(ctx, sessions, "Laura", LAURA)
    panel = make_update(ADMIN_ID)
    await user_handlers.users_command(panel, ctx)
    markup = panel.effective_message.reply_text.await_args.kwargs["reply_markup"]
    assert f"ue:{uid}" in [b.callback_data for row in markup.inline_keyboard for b in row]

    ask = make_callback(ADMIN_ID, f"ue:{uid}")
    await user_handlers.on_user_callback(ask, ctx)
    assert user_of(sessions, LAURA).role == "recipient"  # todavia no

    ctx.bot.send_message.reset_mock()
    ctx.bot.set_my_commands.reset_mock()
    done = make_callback(ADMIN_ID, f"ueok:{uid}")
    await user_handlers.on_user_callback(done, ctx)
    done.callback_query.answer.assert_awaited_once_with("Ahora puede editar.")
    assert user_of(sessions, LAURA).role == "editor"
    assert "Laura — activo · puede editar" in edited_text(done)
    told = ctx.bot.send_message.await_args.kwargs
    assert told["chat_id"] == LAURA and "Ahora podés crear" in told["text"]
    assert ctx.bot.set_my_commands.await_args.args[0] == EDITOR_COMMANDS
    with session_scope(sessions) as s:
        actions = [a.action for a in s.scalars(select(AuditLog))]
    assert "editor_grant" in actions


async def test_revoke_edition(ctx, sessions, service, laura):
    ctx.bot.set_my_commands.reset_mock()
    update = make_callback(ADMIN_ID, f"un:{laura}")
    await user_handlers.on_user_callback(update, ctx)
    assert user_of(sessions, LAURA).role == "recipient"
    assert ctx.bot.set_my_commands.await_args.args[0] == RECIPIENT_COMMANDS
    assert "Hoy no tenés nada agendado" in await say(ctx, "Recordame mañana a las 15 algo")
    assert service.store == {}


async def test_nobody_but_admin_can_grant(ctx, sessions):
    uid = await join(ctx, sessions, "Laura", LAURA)
    for tg_id in (LAURA, 999):
        update = make_callback(tg_id, f"ueok:{uid}")
        await user_handlers.on_user_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert user_of(sessions, LAURA).role == "recipient"


async def test_admin_row_cannot_be_turned_into_editor(ctx, sessions):
    admin = user_of(sessions, ADMIN_ID)
    for action in ("ue", "ueok", "un"):
        await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"{action}:{admin.id}"), ctx)
    assert user_of(sessions, ADMIN_ID).role == "admin"


async def test_editor_cannot_grant_to_others(ctx, sessions, laura):
    other = await join(ctx, sessions, "Juan", 222)
    update = make_callback(LAURA, f"ueok:{other}")
    await user_handlers.on_user_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert user_of(sessions, 222).role == "recipient"


# --- lo que puede hacer el editor ---


async def test_editor_creates_with_natural_language(ctx, sessions, service, laura):
    reply = await say(ctx, "Recordame mañana a las 15 llamar al banco")
    assert "Recordatorio creado" in reply and "Llamar al banco" in reply
    assert len(service.store) == 1
    with session_scope(sessions) as s:
        (rule,) = s.scalars(select(ReminderRule))
        assert rule.user_id == laura  # el aviso por defecto es para quien lo creo
    # Nadie se convirtio en administrador por el camino.
    assert user_of(sessions, LAURA).role == "editor"
    assert user_of(sessions, ADMIN_ID).role == "admin"


async def test_editor_creates_with_command_and_lists(ctx, sessions, service, laura):
    ctx.args = "mañana 10:00 Reunión con proveedores".split()
    created = make_update(LAURA)
    await event_handlers.new_command(created, ctx)
    assert "Recordatorio creado" in reply_of(created)

    for handler in (event_handlers.pending_command, agenda.tomorrow, agenda.week):
        update = make_update(LAURA)
        await handler(update, ctx)
        assert "Reunión con proveedores" in str(update.effective_message.reply_text.await_args)


async def test_editor_changes_and_deletes_with_confirmation(ctx, sessions, service, laura):
    await say(ctx, "Agendame una reunión mañana a las 10")
    assert "Recordatorio actualizado" in await say(ctx, "Cambiá el horario a las 16")
    (event,) = service.store.values()
    assert event["start"]["dateTime"].endswith("T16:00:00-03:00")

    reply = await say(ctx, "Cancelá la reunión")
    assert "¿Eliminar este recordatorio?" in reply and len(service.store) == 1
    with session_scope(sessions) as s:
        event_id = s.scalar(select(CalendarEvent.id))
    await event_handlers.on_event_callback(make_callback(LAURA, f"delok:{event_id}"), ctx)
    assert service.store == {}


async def test_editor_can_notify_others(ctx, sessions, service, laura):
    await join(ctx, sessions, "Juan", 222)
    reply = await say(ctx, "Mañana a las 10 reunión, avisale también a Juan una hora antes")
    assert "• Juan: 1 hora antes" in reply


async def test_editor_notice_has_edit_buttons_and_description(ctx, sessions, laura):
    await say(ctx, "Recordame mañana a las 15 llamar al banco")
    with session_scope(sessions) as s:
        event = s.scalar(select(CalendarEvent))
        event.description = "Cuenta 1234"
        due = s.scalar(select(ScheduledNotification.scheduled_utc))
    counter = iter(range(1000, 2000))
    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=next(counter)))
    )
    await tick(ctx.bot_data["deps"], bot, due)
    call = bot.send_message.await_args.kwargs
    assert call["chat_id"] == LAURA and "Descripción: Cuenta 1234" in call["text"]
    data = [b.callback_data for row in call["reply_markup"].inline_keyboard for b in row]
    assert any(d.startswith("ev:") for d in data) and any(d.startswith("del:") for d in data)


async def test_editor_help_and_own_commands(ctx, sessions, laura):
    help_ = make_update(LAURA)
    await common.help_command(help_, ctx)
    text = reply_of(help_)
    assert "/nuevo" in text and "/misrecordatorios" in text
    assert "/usuarios" not in text and "/invitar" not in text and "/estado" not in text

    pause = make_update(LAURA)
    await recipient_handlers.notifications_command(pause, ctx)
    assert "ACTIVOS" in reply_of(pause)


# --- lo que NO puede hacer ---


async def test_editor_cannot_manage_users_or_system(ctx, sessions, service, laura):
    await join(ctx, sessions, "Juan", 222)
    ctx.args = ["Marta"]
    for handler in (
        user_handlers.invite_command,
        user_handlers.users_command,
        common.status_command,
        common.sync_command,
    ):
        update = make_update(LAURA)
        await handler(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()
    juan = user_of(sessions, 222).id
    for data in (f"uxok:{juan}", f"ua:{juan}"):
        update = make_callback(LAURA, data)
        await user_handlers.on_user_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert user_of(sessions, 222).status == "active"


async def test_editor_who_leaves_loses_access(ctx, sessions, service, laura):
    await recipient_handlers.on_recipient_callback(make_callback(LAURA, "bye:1"), ctx)
    update = make_update(LAURA, text="Recordame mañana a las 15 algo")
    await event_handlers.on_text(update, ctx)
    update.effective_message.reply_text.assert_not_awaited()
    assert service.store == {}


async def test_revoked_editor_loses_access(ctx, sessions, service, laura):
    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"uxok:{laura}"), ctx)
    ctx.args = "mañana 10:00 Algo".split()
    update = make_update(LAURA)
    await event_handlers.new_command(update, ctx)
    update.effective_message.reply_text.assert_not_awaited()
    assert service.store == {}
