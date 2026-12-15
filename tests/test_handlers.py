from sqlalchemy import select

from app.bot.handlers import common
from app.database.models import AuditLog, Role, User, UserStatus
from app.database.session import session_scope
from tests.conftest import ADMIN_ID, make_context, make_settings, make_update, reply_of
from tests.test_core import add_user

STRANGER = 999


async def test_start_admin_registers_and_greets(context, sessions):
    update = make_update(ADMIN_ID)
    await common.start(update, context)
    assert "administrador" in reply_of(update)
    with session_scope(sessions) as s:
        user = s.scalar(select(User))
        assert user.tg_user_id == ADMIN_ID
        assert user.role == Role.ADMIN.value


async def test_start_stranger_is_rejected_and_not_stored(context, sessions):
    update = make_update(STRANGER)
    await common.start(update, context)
    reply = reply_of(update)
    assert "privado" in reply
    assert str(STRANGER) not in reply
    with session_scope(sessions) as s:
        assert s.scalar(select(User)) is None
        entry = s.scalar(select(AuditLog))
        assert (entry.action, entry.result, entry.tg_user_id) == ("start", "denied", STRANGER)


async def test_start_setup_mode_shows_id(sessions, db_url):
    context = make_context(make_settings(db_url, admin_id=0), sessions)
    update = make_update(STRANGER)
    await common.start(update, context)
    assert str(STRANGER) in reply_of(update)
    with session_scope(sessions) as s:
        assert s.scalar(select(User)) is None


async def test_start_ignored_in_groups(context):
    update = make_update(ADMIN_ID, chat_type="group")
    await common.start(update, context)
    update.effective_message.reply_text.assert_not_awaited()


async def test_admin_command_denied_to_stranger(context, sessions):
    update = make_update(STRANGER)
    await common.status_command(update, context)
    update.effective_message.reply_text.assert_not_awaited()
    with session_scope(sessions) as s:
        entry = s.scalar(select(AuditLog))
        assert (entry.action, entry.result) == ("status_command", "denied")


async def test_admin_command_denied_to_recipient(context, sessions):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    update = make_update(222)
    await common.status_command(update, context)
    update.effective_message.reply_text.assert_not_awaited()


async def test_status_for_admin(context):
    update = make_update(ADMIN_ID)
    await common.status_command(update, context)
    reply = reply_of(update)
    assert "Base de datos: OK" in reply
    assert "America/Argentina/Buenos_Aires" in reply


async def test_help_differs_by_role(context, sessions):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    admin, recipient = make_update(ADMIN_ID), make_update(222)
    await common.help_command(admin, context)
    await common.help_command(recipient, context)
    assert "/estado" in reply_of(admin)
    assert "/estado" not in reply_of(recipient)


async def test_free_text_admin_only(context):
    admin = make_update(ADMIN_ID, text="hola bot")
    await common.free_text(admin, context)
    assert "hola bot" in reply_of(admin)

    stranger = make_update(STRANGER, text="hola bot")
    await common.free_text(stranger, context)
    stranger.effective_message.reply_text.assert_not_awaited()


async def test_rate_limit_silences_flood(settings, sessions):
    context = make_context(settings, sessions, limit=2)
    updates = [make_update(ADMIN_ID, text=f"m{i}") for i in range(3)]
    for update in updates:
        await common.free_text(update, context)
    assert updates[1].effective_message.reply_text.await_count == 1
    updates[2].effective_message.reply_text.assert_not_awaited()
