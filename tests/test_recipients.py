from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.bot.handlers import agenda, common
from app.bot.handlers import events as event_handlers
from app.bot.handlers import recipient as recipient_handlers
from app.bot.handlers import reminders as reminder_handlers
from app.bot.handlers import users as user_handlers
from app.database.models import (
    AuditLog,
    CalendarEvent,
    EventRecipient,
    Invitation,
    NotificationStatus as St,
    ReminderRule,
    ScheduledNotification,
    User,
    UserStatus,
    utcnow,
)
from app.database.session import session_scope
from app.reminders import rules
from app.reminders.scheduler import tick
from app.users import invitations
from app.users.invitations import InvitationError
from app.users.service import ensure_admin, find_by_alias
from tests.conftest import (
    ADMIN_ID,
    edited_text,
    make_callback,
    make_context,
    make_provider,
    make_update,
    reply_of,
)
from tests.fakes import FakeService

JUAN, PEDRO, STRANGER = 222, 333, 999
START = datetime(2099, 11, 25, 18, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
INVALID = "La invitación no es válida"


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


def make_bot():
    counter = iter(range(1000, 2000))
    return SimpleNamespace(
        send_message=AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=next(counter)))
    )


async def invite(ctx, alias: str) -> str:
    """Corre /invitar y devuelve el token que viaja en el enlace."""
    ctx.args = alias.split()
    update = make_update(ADMIN_ID)
    await user_handlers.invite_command(update, ctx)
    reply = reply_of(update)
    assert "https://t.me/testbot?start=" in reply
    return reply.split("start=")[1].split()[0]


async def start(ctx, tg_id: int, token: str | None = None, name: str = "Leo"):
    ctx.args = [token] if token else []
    update = make_update(tg_id, first_name=name)
    await common.start(update, ctx)
    return update


def user_of(sessions, tg_id: int) -> User | None:
    with session_scope(sessions) as s:
        return s.scalar(select(User).where(User.tg_user_id == tg_id))


async def join(ctx, sessions, alias: str, tg_id: int) -> int:
    """Invitar + registrarse + aprobar. Devuelve el ID interno."""
    token = await invite(ctx, alias)
    await start(ctx, tg_id, token, name=alias)
    uid = user_of(sessions, tg_id).id
    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"ua:{uid}"), ctx)
    assert user_of(sessions, tg_id).status == UserStatus.ACTIVE.value
    return uid


async def new_event(ctx, text="25/11/2099 15:00 Mantenimiento del servidor") -> int:
    ctx.args = text.split()
    await event_handlers.new_command(make_update(ADMIN_ID), ctx)
    with session_scope(ctx.bot_data["deps"].sessions) as s:
        return s.scalar(select(CalendarEvent.id).order_by(CalendarEvent.id.desc()))


def pending_for(sessions, user_id: int) -> list[ScheduledNotification]:
    with session_scope(sessions) as s:
        return list(
            s.scalars(
                select(ScheduledNotification).where(
                    ScheduledNotification.user_id == user_id,
                    ScheduledNotification.status == St.PENDING,
                )
            )
        )


# --- invitaciones ---


async def test_invitation_link_is_temporary_and_token_is_not_stored(ctx, sessions):
    token = await invite(ctx, "Juan")
    assert 20 <= len(token) <= 64
    with session_scope(sessions) as s:
        inv = s.scalar(select(Invitation))
        assert inv.token_hash == invitations.hash_token(token) and inv.token_hash != token
        assert timedelta(hours=23) < inv.expires_at - utcnow() <= timedelta(hours=24)
        assert token not in str([(a.action, a.detail) for a in s.scalars(select(AuditLog))])


@pytest.mark.parametrize("alias", ["", "123", "_x", "a" * 40, "Leo<script>"])
async def test_invite_rejects_bad_names(ctx, sessions, alias):
    ctx.args = alias.split()
    update = make_update(ADMIN_ID)
    await user_handlers.invite_command(update, ctx)
    assert "https://t.me" not in reply_of(update)
    with session_scope(sessions) as s:
        assert s.scalar(select(Invitation)) is None


async def test_invite_rejects_duplicates(ctx, sessions):
    await invite(ctx, "Juan")
    ctx.args = ["JÚAN"]  # mismo nombre sin importar tildes ni mayusculas
    update = make_update(ADMIN_ID)
    await user_handlers.invite_command(update, ctx)
    assert "Ya hay una invitación pendiente" in reply_of(update)


async def test_invite_denied_to_non_admin(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    for tg_id in (JUAN, STRANGER):
        ctx.args = ["Marta"]
        update = make_update(tg_id)
        await user_handlers.invite_command(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()


# --- registro ---


async def test_registration_waits_for_admin_approval(ctx, sessions):
    token = await invite(ctx, "Juan")
    update = await start(ctx, JUAN, token)
    assert "quedó pendiente" in reply_of(update)
    user = user_of(sessions, JUAN)
    assert (user.alias, user.status, user.tg_chat_id) == ("Juan", "pending", JUAN)

    # El admin recibe la solicitud con el ID numerico y botones.
    notice = ctx.bot.send_message.await_args.kwargs
    assert notice["chat_id"] == ADMIN_ID and str(JUAN) in notice["text"]
    data = [b.callback_data for b in notice["reply_markup"].inline_keyboard[0]]
    assert data == [f"ua:{user.id}", f"ur:{user.id}"]

    # Mientras este pendiente no puede hacer nada.
    blocked = make_update(JUAN)
    await recipient_handlers.my_reminders(blocked, ctx)
    blocked.effective_message.reply_text.assert_not_awaited()
    assert "espera la aprobación" in reply_of(await start(ctx, JUAN))


async def test_token_is_single_use(ctx, sessions):
    token = await invite(ctx, "Juan")
    await start(ctx, JUAN, token)
    again = await start(ctx, PEDRO, token)
    assert INVALID in reply_of(again)
    assert user_of(sessions, PEDRO) is None


async def test_expired_token_is_rejected(ctx, sessions):
    token = await invite(ctx, "Juan")
    with session_scope(sessions) as s:
        s.scalar(select(Invitation)).expires_at = utcnow() - timedelta(seconds=1)
    assert INVALID in reply_of(await start(ctx, JUAN, token))
    assert user_of(sessions, JUAN) is None
    with session_scope(sessions) as s:
        assert invitations.pending_invitations(s, utcnow()) == []
    with session_scope(sessions) as s:
        assert s.scalar(select(Invitation)).status == "expired"


@pytest.mark.parametrize("token", ["x", "a" * 30, "../../etc/passwd", "a" * 200, "DROP TABLE users;--xxxx"])
async def test_garbage_tokens_are_rejected_and_audited(ctx, sessions, token):
    assert INVALID in reply_of(await start(ctx, STRANGER, token))
    assert user_of(sessions, STRANGER) is None
    with session_scope(sessions) as s:
        entry = s.scalars(select(AuditLog).order_by(AuditLog.id.desc())).first()
        assert (entry.action, entry.result, entry.tg_user_id) == ("invite_redeem", "denied", STRANGER)


async def test_revoked_invitation_stops_working(ctx, sessions):
    token = await invite(ctx, "Juan")
    with session_scope(sessions) as s:
        inv_id = s.scalar(select(Invitation.id))
    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"ix:{inv_id}"), ctx)
    assert INVALID in reply_of(await start(ctx, JUAN, token))


async def test_approve_notifies_user_and_sets_menu(ctx, sessions):
    token = await invite(ctx, "Juan")
    await start(ctx, JUAN, token)
    ctx.bot.send_message.reset_mock()
    uid = user_of(sessions, JUAN).id
    update = make_callback(ADMIN_ID, f"ua:{uid}")
    await user_handlers.on_user_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("Aprobado.")
    assert user_of(sessions, JUAN).status == "active"
    told = ctx.bot.send_message.await_args.kwargs
    assert told["chat_id"] == JUAN and "Ya estás autorizado" in told["text"]
    ctx.bot.set_my_commands.assert_awaited_once()
    assert "Juan — activo" in edited_text(update)


async def test_reject(ctx, sessions):
    token = await invite(ctx, "Juan")
    await start(ctx, JUAN, token)
    uid = user_of(sessions, JUAN).id
    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"ur:{uid}"), ctx)
    assert user_of(sessions, JUAN).status == "disabled"
    assert "privado" in reply_of(await start(ctx, JUAN))


async def test_user_management_buttons_denied_to_others(ctx, sessions):
    token = await invite(ctx, "Juan")
    await start(ctx, JUAN, token)
    uid = user_of(sessions, JUAN).id
    for tg_id in (JUAN, STRANGER):  # ni el propio interesado puede aprobarse
        update = make_callback(tg_id, f"ua:{uid}")
        await user_handlers.on_user_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert user_of(sessions, JUAN).status == "pending"


async def test_admin_row_cannot_be_changed_from_user_buttons(ctx, sessions):
    admin = user_of(sessions, ADMIN_ID)
    for action in ("uxok", "ur", "ua", "uy"):
        await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"{action}:{admin.id}"), ctx)
    after = user_of(sessions, ADMIN_ID)
    assert (after.status, after.role) == ("active", "admin")


# --- permisos del destinatario ---


async def test_recipient_cannot_use_admin_features(ctx, sessions, service):
    await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    writes = service.writes()

    ctx.args = "25/11/2099 15:00 Intruso".split()
    for handler in (
        event_handlers.new_command, event_handlers.pending_command, agenda.week,
        agenda.today, common.status_command, user_handlers.users_command,
    ):  # fmt: skip
        update = make_update(JUAN)
        await handler(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()

    for data, handler in [
        (f"delok:{event_id}", event_handlers.on_event_callback),
        (f"ev:{event_id}", event_handlers.on_event_callback),
        (f"rl:{event_id}:600", reminder_handlers.on_rule_callback),
    ]:
        update = make_callback(JUAN, data)
        await handler(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)

    text = make_update(JUAN, text="borrá todo")
    await event_handlers.on_text(text, ctx)
    assert "Hoy no tenés nada agendado" in reply_of(text)  # le muestra lo de hoy, no ejecuta
    assert service.writes() == writes


async def test_help_for_recipient_hides_admin_commands(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    update = make_update(JUAN)
    await common.help_command(update, ctx)
    reply = reply_of(update)
    assert "/misrecordatorios" in reply and "/salir" in reply
    assert "/nuevo" not in reply and "/usuarios" not in reply and "/invitar" not in reply


# --- avisos a terceros ---


async def test_admin_assigns_individual_notices(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    pedro = await join(ctx, sessions, "Pedro", PEDRO)
    event_id = await new_event(ctx)
    admin = user_of(sessions, ADMIN_ID).id

    panel = make_callback(ADMIN_ID, f"rs:{event_id}:{juan}")
    await reminder_handlers.on_rule_callback(panel, ctx)
    assert "para Juan" in edited_text(panel)
    assert "Juan ve: título, fecha y hora." in edited_text(panel)

    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:86400:{juan}"), ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:3600:{juan}"), ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:1800:{pedro}"), ctx)

    assert sorted(n.scheduled_utc for n in pending_for(sessions, juan)) == [START - 24 * HOUR, START - HOUR]
    assert [n.scheduled_utc for n in pending_for(sessions, pedro)] == [START - timedelta(minutes=30)]
    assert [n.scheduled_utc for n in pending_for(sessions, admin)] == [START]  # el del admin no cambia

    deps, bot = ctx.bot_data["deps"], make_bot()
    for moment in (START - 24 * HOUR, START - HOUR, START - timedelta(minutes=30), START):
        await tick(deps, bot, moment)
    assert [c.kwargs["chat_id"] for c in bot.send_message.await_args_list] == [
        JUAN, JUAN, PEDRO, ADMIN_ID,
    ]  # fmt: skip


async def test_description_is_shared_only_when_authorized(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    with session_scope(sessions) as s:
        s.get(CalendarEvent, event_id).description = "Clave del servidor: en la caja fuerte"
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:7200:{juan}"), ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:3600:{juan}"), ctx)
    deps, bot = ctx.bot_data["deps"], make_bot()

    await tick(deps, bot, START - 2 * HOUR)
    first = bot.send_message.await_args.kwargs["text"]
    assert "Mantenimiento del servidor" in first and "caja fuerte" not in first

    toggle = make_callback(ADMIN_ID, f"rd:{event_id}:{juan}")
    await reminder_handlers.on_rule_callback(toggle, ctx)
    assert "y descripción" in edited_text(toggle)
    with session_scope(sessions) as s:
        assert s.scalar(select(EventRecipient.detail_level)) == "full"
        assert ("detail_full", "ok") in [(a.action, a.result) for a in s.scalars(select(AuditLog))]

    await tick(deps, bot, START - HOUR)
    assert "caja fuerte" in bot.send_message.await_args.kwargs["text"]


async def test_custom_offset_for_recipient(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"ro:{event_id}:{juan}"), ctx)
    update = make_update(ADMIN_ID, text="2 días")
    await event_handlers.on_text(update, ctx)
    assert "Le aviso a Juan 2 días antes" in reply_of(update)
    assert [n.scheduled_utc for n in pending_for(sessions, juan)] == [START - timedelta(days=2)]


async def test_rules_for_unknown_or_inactive_user_are_refused(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    with session_scope(sessions) as s:
        s.get(User, juan).status = UserStatus.DISABLED.value
    for target in (juan, 99999):
        update = make_callback(ADMIN_ID, f"rl:{event_id}:3600:{target}")
        await reminder_handlers.on_rule_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with(
            "Ese usuario ya no está activo.", show_alert=True
        )
    assert pending_for(sessions, juan) == []


async def test_alias_lookup_ignores_accents_and_inactive(ctx, sessions):
    pedro = await join(ctx, sessions, "Pedro", PEDRO)
    with session_scope(sessions) as s:
        assert find_by_alias(s, "pedro").id == pedro
        assert find_by_alias(s, "PEDRO ").id == pedro
        assert find_by_alias(s, "nadie") is None
        s.get(User, pedro).status = UserStatus.DISABLED.value
    with session_scope(sessions) as s:
        assert find_by_alias(s, "pedro") is None


# --- comandos del destinatario ---


async def test_my_reminders_shows_only_own_events(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    pedro = await join(ctx, sessions, "Pedro", PEDRO)
    shared = await new_event(ctx, "25/11/2099 15:00 Mantenimiento")
    private = await new_event(ctx, "26/11/2099 10:00 Reunión privada")
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{shared}:3600:{juan}"), ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{private}:3600:{pedro}"), ctx)

    update = make_update(JUAN)
    await recipient_handlers.my_reminders(update, ctx)
    reply = reply_of(update)
    assert "Mantenimiento" in reply and "1 hora antes" in reply
    assert "Reunión privada" not in reply

    with session_scope(sessions) as s:  # sin avisos: mensaje vacio, no error
        rules.disable_all_for_user(s, juan)
    empty = make_update(JUAN)
    await recipient_handlers.my_reminders(empty, ctx)
    assert "No tenés recordatorios" in reply_of(empty)


async def test_pause_and_resume(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    for offset in (7200, 3600):
        await reminder_handlers.on_rule_callback(
            make_callback(ADMIN_ID, f"rl:{event_id}:{offset}:{juan}"), ctx
        )
    deps, bot = ctx.bot_data["deps"], make_bot()

    show = make_update(JUAN)
    await recipient_handlers.notifications_command(show, ctx)
    assert "ACTIVOS" in reply_of(show)

    pause = make_callback(JUAN, "nm:1")
    await recipient_handlers.on_recipient_callback(pause, ctx)
    assert "PAUSADOS" in edited_text(pause)
    assert (await tick(deps, bot, START - 2 * HOUR)).cancelled == 1
    bot.send_message.assert_not_awaited()

    await recipient_handlers.on_recipient_callback(make_callback(JUAN, "nm:0"), ctx)
    assert (await tick(deps, bot, START - HOUR)).sent == 1
    assert bot.send_message.await_args.kwargs["chat_id"] == JUAN


async def test_leave_needs_confirmation_and_stops_everything(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:3600:{juan}"), ctx)

    ask = make_update(JUAN)
    await recipient_handlers.leave_command(ask, ctx)
    assert "¿Querés dejar de participar?" in reply_of(ask)
    stay = make_callback(JUAN, "bye:0")
    await recipient_handlers.on_recipient_callback(stay, ctx)
    assert user_of(sessions, JUAN).status == "active" and len(pending_for(sessions, juan)) == 1

    ctx.bot.send_message.reset_mock()
    await recipient_handlers.on_recipient_callback(make_callback(JUAN, "bye:1"), ctx)
    assert user_of(sessions, JUAN).status == "left"
    assert pending_for(sessions, juan) == []
    assert "Juan dejó de participar" in ctx.bot.send_message.await_args.kwargs["text"]

    after = make_update(JUAN)  # ya no tiene acceso
    await recipient_handlers.my_reminders(after, ctx)
    after.effective_message.reply_text.assert_not_awaited()


async def test_admin_cannot_leave_or_mute_via_recipient_commands(ctx, sessions):
    for handler in (recipient_handlers.leave_command, recipient_handlers.notifications_command):
        update = make_update(ADMIN_ID)
        await handler(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()
    await recipient_handlers.on_recipient_callback(make_callback(ADMIN_ID, "bye:1"), ctx)
    assert user_of(sessions, ADMIN_ID).status == "active"


# --- revocar y volver ---


async def test_revoke_needs_confirmation_and_cancels_notices(ctx, sessions):
    juan = await join(ctx, sessions, "Juan", JUAN)
    event_id = await new_event(ctx)
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{event_id}:3600:{juan}"), ctx)

    ask = make_callback(ADMIN_ID, f"ux:{juan}")
    await user_handlers.on_user_callback(ask, ctx)
    assert "¿Revocar a Juan?" in edited_text(ask)
    assert user_of(sessions, JUAN).status == "active"

    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"uxok:{juan}"), ctx)
    assert user_of(sessions, JUAN).status == "disabled"
    assert pending_for(sessions, juan) == []
    blocked = make_update(JUAN)
    await recipient_handlers.my_reminders(blocked, ctx)
    blocked.effective_message.reply_text.assert_not_awaited()

    await user_handlers.on_user_callback(make_callback(ADMIN_ID, f"uy:{juan}"), ctx)
    assert user_of(sessions, JUAN).status == "active"
    assert pending_for(sessions, juan) == []  # las reglas viejas no reviven solas


async def test_user_who_left_can_rejoin_with_new_invitation(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    await recipient_handlers.on_recipient_callback(make_callback(JUAN, "bye:1"), ctx)
    token = await invite(ctx, "Juan")  # el nombre quedo libre
    await start(ctx, JUAN, token)
    assert user_of(sessions, JUAN).status == "pending"
    with session_scope(sessions) as s:
        assert len(list(s.scalars(select(User).where(User.tg_user_id == JUAN)))) == 1


async def test_name_of_departed_user_can_go_to_someone_else(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    await recipient_handlers.on_recipient_callback(make_callback(JUAN, "bye:1"), ctx)
    token = await invite(ctx, "Juan")
    await start(ctx, PEDRO, token)
    assert user_of(sessions, PEDRO).alias == "Juan"
    assert user_of(sessions, JUAN).status == "left"


async def test_active_user_cannot_spend_an_invitation(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    token = await invite(ctx, "Marta")
    await start(ctx, JUAN, token)
    with session_scope(sessions) as s:
        assert s.scalar(select(Invitation).where(Invitation.alias == "Marta")).status == "pending"
    with session_scope(sessions) as s, pytest.raises(InvitationError):
        invitations.redeem_invitation(s, token, JUAN, JUAN, "Leo", utcnow())


async def test_users_panel(ctx, sessions):
    await join(ctx, sessions, "Juan", JUAN)
    await invite(ctx, "Marta")
    update = make_update(ADMIN_ID)
    await user_handlers.users_command(update, ctx)
    reply = reply_of(update)
    assert "Juan — activo" in reply and "Marta — vence" in reply
    data = [
        b.callback_data
        for row in update.effective_message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        for b in row
    ]
    assert any(d.startswith("ux:") for d in data) and any(d.startswith("ix:") for d in data)
