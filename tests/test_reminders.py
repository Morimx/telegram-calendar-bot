from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from telegram.error import Forbidden, NetworkError, RetryAfter

from app.bot.handlers import common
from app.bot.handlers import events as event_handlers
from app.bot.handlers import reminders as handlers
from app.database.models import (
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    UserStatus,
)
from app.database.session import session_scope
from app.reminders import rules
from app.reminders.rules import OffsetParseError, format_offset, humanize, parse_offset
from app.reminders.scheduler import recover_stuck, tick
from app.services import conversation
from app.users.service import ensure_admin
from tests.conftest import (
    ADMIN_ID,
    make_callback,
    make_context,
    make_provider,
    make_update,
    reply_of,
)
from tests.fakes import CAL_ID, FakeService
from tests.test_core import add_user

START = datetime(2099, 11, 25, 18, 0, tzinfo=timezone.utc)  # 15:00 en Buenos Aires
EARLY = START - timedelta(days=10)
MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def make_bot(side_effect=None):
    counter = iter(range(1000, 2000))
    send = AsyncMock(side_effect=side_effect or (lambda **kw: SimpleNamespace(message_id=next(counter))))
    return SimpleNamespace(send_message=send)


def sent_texts(bot) -> list[str]:
    return [call.kwargs["text"] for call in bot.send_message.await_args_list]


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    return make_context(settings, sessions, calendar=make_provider(settings, service))


@pytest.fixture
def deps(ctx):
    return ctx.bot_data["deps"]


@pytest.fixture
def admin_id(sessions):
    with session_scope(sessions) as s:
        return ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana").id


def add_event(sessions, start=START, all_day=False, title="Renovar SSL") -> int:
    with session_scope(sessions) as s:
        event = CalendarEvent(
            calendar_id=CAL_ID,
            google_event_id=f"g{start.timestamp()}{title}",
            kind="single",
            start_utc=start,
            end_utc=start + (DAY if all_day else timedelta(minutes=30)),
            all_day=all_day,
            title=title,
            description="Renovar el certificado del servidor.",
            status="confirmed",
            html_link="https://calendar.google.com/x",
        )
        s.add(event)
        s.flush()
        return event.id


def add_rules(deps, event_id, user_id, offsets, now=EARLY):
    with session_scope(deps.sessions) as s:
        event = s.get(CalendarEvent, event_id)
        return [
            getattr(rules.add_rule(s, event, user_id, off, deps.settings, now), "id", None)
            for off in offsets
        ]


def notifications(sessions) -> list[ScheduledNotification]:
    with session_scope(sessions) as s:
        return list(s.scalars(select(ScheduledNotification).order_by(ScheduledNotification.id)))


def statuses(sessions) -> list[str]:
    return [n.status for n in notifications(sessions)]


# --- anticipaciones ---


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("30 min", 1800), ("30m", 1800), ("1 hora", 3600), ("2 horas antes", 7200),
        ("1 día", 86400), ("7 dias", 604800), ("una semana", 604800), ("media hora", 1800),
        ("en el momento", 0), ("0", 0), ("  2   Días ", 172800),
    ],
)  # fmt: skip
def test_parse_offset(text, seconds):
    assert parse_offset(text) == seconds


@pytest.mark.parametrize("bad", ["", "pronto", "5 lunas", "-5 min", "9999 semanas", "min 5"])
def test_parse_offset_rejects(bad):
    with pytest.raises(OffsetParseError):
        parse_offset(bad)


def test_offset_texts():
    assert format_offset(0) == "en el momento del evento"
    assert format_offset(1800) == "30 minutos antes"
    assert format_offset(86400) == "1 día antes"
    assert humanize(5400) == "1 hora 30 minutos"


# --- reglas -> avisos ---


def test_rule_creates_one_pending_notification(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [1800])
    add_rules(deps, event_id, admin_id, [1800])  # repetir no duplica
    (notif,) = notifications(sessions)
    assert notif.status == St.PENDING
    assert notif.scheduled_utc == notif.due_utc == START - 30 * MIN


def test_rule_in_the_past_is_not_created(deps, sessions, admin_id):
    event_id = add_event(sessions)
    assert add_rules(deps, event_id, admin_id, [7 * 86400], now=START - DAY) == [None]
    assert notifications(sessions) == []
    with session_scope(sessions) as s:
        assert s.scalar(select(ReminderRule)) is None


def test_all_day_event_uses_configured_hour(deps, sessions, admin_id):
    midnight_local = datetime(2099, 11, 25, 3, 0, tzinfo=timezone.utc)
    event_id = add_event(sessions, start=midnight_local, all_day=True)
    add_rules(deps, event_id, admin_id, [0, 86400])
    times = sorted(n.scheduled_utc for n in notifications(sessions))
    nine_local = datetime(2099, 11, 25, 12, 0, tzinfo=timezone.utc)
    assert times == [nine_local - DAY, nine_local]


def test_moving_the_event_moves_the_same_notification(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [3600])
    (before,) = notifications(sessions)
    with session_scope(sessions) as s:
        event = s.get(CalendarEvent, event_id)
        event.start_utc = START + 2 * HOUR
        rules.sync_event_notifications(s, event, deps.settings, EARLY)
    (after,) = notifications(sessions)
    assert after.id == before.id
    assert after.scheduled_utc == START + HOUR


def test_cancelled_event_cancels_pending(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0, 3600])
    with session_scope(sessions) as s:
        event = s.get(CalendarEvent, event_id)
        event.status = "cancelled"
        rules.sync_event_notifications(s, event, deps.settings, EARLY)
    assert statuses(sessions) == [St.CANCELLED, St.CANCELLED]


# --- envio ---


async def test_tick_sends_once_at_the_right_time(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [1800])
    bot = make_bot()
    due = START - 30 * MIN

    assert (await tick(deps, bot, due - MIN)).sent == 0
    bot.send_message.assert_not_awaited()

    assert (await tick(deps, bot, due)).sent == 1
    await tick(deps, bot, due + MIN)  # no se repite
    assert bot.send_message.await_count == 1

    call = bot.send_message.await_args.kwargs
    assert call["chat_id"] == ADMIN_ID
    for piece in ["🔔 RECORDATORIO", "Evento: Renovar SSL", "Fecha: 25/11/2099",
                  "Hora: 15:00", "Faltan: 30 minutos", "Descripción: Renovar el certificado"]:
        assert piece in call["text"]
    assert "atrasado" not in call["text"]

    (notif,) = notifications(sessions)
    assert (notif.status, notif.tg_message_id, notif.attempts) == (St.SENT, 1000, 1)
    assert notif.sent_utc is not None


async def test_admin_keyboard_and_callback_sizes(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    bot = make_bot()
    await tick(deps, bot, START)
    buttons = [b for row in bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    data = [b.callback_data for b in buttons if b.callback_data]
    (nid,) = [n.id for n in notifications(sessions)]
    assert data == [f"ack:{nid}", f"sz:{nid}:10", f"sz:{nid}:30", f"sz:{nid}:60",
                    f"off:{nid}", f"ev:{event_id}", f"del:{event_id}"]
    assert all(len(d.encode()) <= 64 for d in data)
    assert any(b.url for b in buttons)
    assert "Es ahora" in bot.send_message.await_args.kwargs["text"]


async def test_recipient_gets_no_admin_buttons_nor_description(deps, sessions):
    with session_scope(sessions) as s:
        juan = add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan").id
    event_id = add_event(sessions)
    add_rules(deps, event_id, juan, [0])
    bot = make_bot()
    await tick(deps, bot, START)
    call = bot.send_message.await_args.kwargs
    assert call["chat_id"] == 222
    assert "Descripción" not in call["text"]
    data = [b.callback_data for row in call["reply_markup"].inline_keyboard for b in row]
    assert not any(d.startswith(("ev:", "del:")) for d in data)


async def test_each_user_gets_their_own_schedule(deps, sessions, admin_id):
    with session_scope(sessions) as s:
        juan = add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan").id
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [1800])
    add_rules(deps, event_id, juan, [3600])
    bot = make_bot()
    await tick(deps, bot, START - HOUR)
    assert [c.kwargs["chat_id"] for c in bot.send_message.await_args_list] == [222]
    await tick(deps, bot, START - 30 * MIN)
    assert [c.kwargs["chat_id"] for c in bot.send_message.await_args_list] == [222, ADMIN_ID]


# --- reintentos ---


async def test_network_error_retries_with_backoff(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    failing = make_bot(side_effect=NetworkError("sin red"))

    assert (await tick(deps, failing, START)).retried == 1
    (notif,) = notifications(sessions)
    assert (notif.status, notif.attempts) == (St.PENDING, 1)
    assert notif.due_utc == START + MIN
    assert notif.scheduled_utc == START  # la hora original no cambia

    await tick(deps, failing, START + timedelta(seconds=30))  # todavia en espera
    assert failing.send_message.await_count == 1

    ok = make_bot()
    assert (await tick(deps, ok, START + MIN)).sent == 1
    assert statuses(sessions) == [St.SENT]


async def test_gives_up_after_max_attempts(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    failing = make_bot(side_effect=NetworkError("sin red"))
    now = START
    for _ in range(deps.settings.max_send_attempts):
        await tick(deps, failing, now)
        now += timedelta(seconds=1)
        with session_scope(sessions) as s:  # salta la espera para no depender del reloj
            for n in s.scalars(select(ScheduledNotification)):
                n.due_utc = now
    (notif,) = notifications(sessions)
    assert notif.status == St.FAILED
    assert notif.attempts == deps.settings.max_send_attempts
    assert notif.last_error == "NetworkError"
    assert failing.send_message.await_count == deps.settings.max_send_attempts


async def test_blocked_user_fails_without_retry(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    bot = make_bot(side_effect=Forbidden("bot was blocked by the user"))
    assert (await tick(deps, bot, START)).failed == 1
    assert statuses(sessions) == [St.FAILED]


async def test_flood_limit_waits_what_telegram_asks(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    bot = make_bot(side_effect=RetryAfter(20))
    await tick(deps, bot, START)
    (notif,) = notifications(sessions)
    assert (notif.status, notif.attempts) == (St.PENDING, 0)
    assert notif.due_utc == START + timedelta(seconds=21)


# --- reinicios y caidas ---


async def test_interrupted_send_is_recovered_on_startup(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [0])
    with session_scope(sessions) as s:
        s.scalar(select(ScheduledNotification)).status = St.PROCESSING  # corte a mitad de envio
    bot = make_bot()
    await tick(deps, bot, START)
    bot.send_message.assert_not_awaited()  # 'en proceso' no se toca solo

    assert recover_stuck(deps) == 1
    assert (await tick(deps, bot, START)).sent == 1


async def test_pending_survive_a_new_process(settings, sessions, admin_id, service):
    """Simula reinicio: otro juego de dependencias sobre la misma base."""
    first = make_context(settings, sessions, calendar=make_provider(settings, service)).bot_data["deps"]
    event_id = add_event(sessions)
    add_rules(first, event_id, admin_id, [0, 3600])
    second = make_context(settings, sessions, calendar=make_provider(settings, service)).bot_data["deps"]
    recover_stuck(second)
    bot = make_bot()
    await tick(second, bot, START - HOUR)
    await tick(second, bot, START)
    assert bot.send_message.await_count == 2
    assert statuses(sessions) == [St.SENT, St.SENT]


async def test_small_delay_is_sent_normally(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [3600])
    bot = make_bot()
    await tick(deps, bot, START - HOUR + 10 * MIN)  # 10 min tarde, dentro de la gracia
    assert "atrasado" not in sent_texts(bot)[0]
    assert notifications(sessions)[0].late is False


async def test_outage_sends_only_latest_late_notice_per_event(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [7 * 86400, 86400, 3600])
    bot = make_bot()
    # El bot vuelve 20 min antes del evento: los tres avisos estan atrasados.
    result = await tick(deps, bot, START - 20 * MIN)
    assert result.sent == 1 and len(result.expired) == 2

    texts = sent_texts(bot)
    assert len(texts) == 2  # un aviso + un resumen, no tres avisos
    assert "⏰ Aviso atrasado" in texts[0] and "Faltan: 20 minutos" in texts[0]
    assert "2 aviso(s) vencieron" in texts[1]
    by_offset = {n.scheduled_utc: n for n in notifications(sessions)}
    assert by_offset[START - HOUR].status == St.SENT and by_offset[START - HOUR].late
    assert by_offset[START - DAY].status == St.EXPIRED
    assert by_offset[START - 7 * DAY].status == St.EXPIRED


async def test_long_outage_does_not_flood_with_old_notices(deps, sessions, admin_id):
    for i in range(30):
        event_id = add_event(sessions, start=START + i * MIN, title=f"Evento {i}")
        add_rules(deps, event_id, admin_id, [0, 3600])
    bot = make_bot()
    result = await tick(deps, bot, START + 5 * HOUR)  # todo paso hace horas
    assert result.sent == 0 and len(result.expired) == 50  # lote de 50
    await tick(deps, bot, START + 5 * HOUR)
    texts = sent_texts(bot)
    assert len(texts) == 2 and all("vencieron" in t for t in texts)  # solo resumenes
    assert set(statuses(sessions)) == {St.EXPIRED}


async def test_cancelled_event_or_inactive_user_is_not_notified(deps, sessions, admin_id):
    with session_scope(sessions) as s:
        gone = add_user(s, 333, Role.RECIPIENT, UserStatus.ACTIVE, "Pedro")
        gone_id = gone.id
    event_id = add_event(sessions)
    add_rules(deps, event_id, gone_id, [0])
    with session_scope(sessions) as s:
        s.get(type(gone), gone_id).status = UserStatus.LEFT.value
    bot = make_bot()
    assert (await tick(deps, bot, START)).cancelled == 1
    bot.send_message.assert_not_awaited()


# --- comandos y botones de reglas ---


async def new_event(ctx, text="25/11/2099 15:00 Renovar SSL"):
    ctx.args = text.split()
    update = make_update(ADMIN_ID)
    await event_handlers.new_command(update, ctx)
    with session_scope(ctx.bot_data["deps"].sessions) as s:
        return update, s.scalar(select(CalendarEvent.id))


async def test_new_event_gets_default_notice_and_offer(ctx, sessions):
    update, event_id = await new_event(ctx)
    reply = reply_of(update)
    assert "Avisos: en el momento del evento." in reply and "¿Querés agregar otro?" in reply
    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][1].callback_data == f"rl:{event_id}:1800"
    (notif,) = notifications(sessions)
    assert notif.scheduled_utc == START and notif.status == St.PENDING


async def test_rule_buttons_add_and_remove(ctx, sessions):
    _, event_id = await new_event(ctx)
    add = make_callback(ADMIN_ID, f"rl:{event_id}:3600")
    await handlers.on_rule_callback(add, ctx)
    add.callback_query.answer.assert_awaited_once_with("Listo: 1 hora antes.")
    panel = add.callback_query.edit_message_text.await_args.args[0]
    assert "1 hora antes — 25/11 14:00" in panel and "En el momento del evento — 25/11 15:00" in panel
    assert sorted(n.scheduled_utc for n in notifications(sessions)) == [START - HOUR, START]

    with session_scope(sessions) as s:
        rule_id = s.scalar(select(ReminderRule.id).where(ReminderRule.offset_seconds == 3600))
    remove = make_callback(ADMIN_ID, f"rx:{rule_id}")
    await handlers.on_rule_callback(remove, ctx)
    assert sorted(statuses(sessions)) == [St.CANCELLED, St.PENDING]

    again = make_callback(ADMIN_ID, f"rl:{event_id}:3600")  # volver a agregarla la rearma
    await handlers.on_rule_callback(again, ctx)
    assert statuses(sessions) == [St.PENDING, St.PENDING]
    assert len(notifications(sessions)) == 2


async def test_custom_offset_by_text(ctx, sessions):
    _, event_id = await new_event(ctx)
    await handlers.on_rule_callback(make_callback(ADMIN_ID, f"ro:{event_id}"), ctx)

    bad = make_update(ADMIN_ID, text="un rato")
    await event_handlers.on_text(bad, ctx)
    assert "No entendí la anticipación" in reply_of(bad)

    ok = make_update(ADMIN_ID, text="2 días")
    await event_handlers.on_text(ok, ctx)
    assert "Te aviso 2 días antes (23/11 15:00)" in reply_of(ok)
    assert START - 2 * DAY in [n.scheduled_utc for n in notifications(sessions)]
    with session_scope(sessions) as s:
        assert s.scalar(select(conversation.ConversationState)) is None


@pytest.mark.parametrize("data", ["rl:1", "rl:1:abc", "rx:", "rl:99999:600", "rx:99999", "rl:1:600:9"])
async def test_bad_rule_callbacks_change_nothing(ctx, sessions, data):
    await new_event(ctx)
    await handlers.on_rule_callback(make_callback(ADMIN_ID, data), ctx)
    assert len(notifications(sessions)) == 1


async def test_rule_buttons_denied_to_recipient(ctx, sessions):
    _, event_id = await new_event(ctx)
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    update = make_callback(222, f"rl:{event_id}:3600")
    await handlers.on_rule_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert len(notifications(sessions)) == 1


async def test_deleting_event_cancels_its_notifications(ctx, sessions):
    _, event_id = await new_event(ctx)
    await event_handlers.on_event_callback(make_callback(ADMIN_ID, f"delok:{event_id}"), ctx)
    assert statuses(sessions) == [St.CANCELLED]


async def test_rescheduling_event_moves_notifications(ctx, sessions):
    _, event_id = await new_event(ctx)
    await event_handlers.on_event_callback(make_callback(ADMIN_ID, f"mv:{event_id}"), ctx)
    await event_handlers.on_text(make_update(ADMIN_ID, text="26/11/2099 16:00"), ctx)
    (notif,) = notifications(sessions)
    assert notif.scheduled_utc == START + DAY + HOUR and notif.status == St.PENDING


# --- botones del aviso recibido ---


async def delivered(ctx, sessions):
    _, event_id = await new_event(ctx)
    deps = ctx.bot_data["deps"]
    with session_scope(sessions) as s:
        user_id = s.scalar(select(ScheduledNotification.user_id))
    add_rules(deps, event_id, user_id, [3600])
    await tick(deps, make_bot(), START - HOUR)
    sent = [n for n in notifications(sessions) if n.status == St.SENT]
    return event_id, sent[0].id


async def test_ack_only_marks_reception(ctx, sessions, service):
    event_id, nid = await delivered(ctx, sessions)
    writes = service.writes()
    update = make_callback(ADMIN_ID, f"ack:{nid}")
    await handlers.on_notification_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("Recibido ✔")
    with session_scope(sessions) as s:
        assert s.get(ScheduledNotification, nid).acked_utc is not None
        assert s.get(CalendarEvent, event_id).status == "confirmed"
    assert service.writes() == writes  # Google sin cambios


async def test_snooze_schedules_new_notice_without_touching_the_event(ctx, sessions, service):
    event_id, nid = await delivered(ctx, sessions)
    writes = service.writes()
    google_start = dict(next(iter(service.store.values()))["start"])

    for _ in range(2):  # doble toque: un solo aviso nuevo
        await handlers.on_notification_callback(make_callback(ADMIN_ID, f"sz:{nid}:10"), ctx)

    children = [n for n in notifications(sessions) if n.parent_id == nid]
    assert len(children) == 1 and children[0].status == St.PENDING
    with session_scope(sessions) as s:
        assert s.get(ScheduledNotification, nid).status == St.SNOOZED
        assert s.get(CalendarEvent, event_id).start_utc == START
    assert service.writes() == writes
    assert next(iter(service.store.values()))["start"] == google_start

    bot = make_bot()
    await tick(ctx.bot_data["deps"], bot, children[0].due_utc)
    assert bot.send_message.await_count == 1


async def test_snooze_rejects_unknown_durations(ctx, sessions):
    _, nid = await delivered(ctx, sessions)
    await handlers.on_notification_callback(make_callback(ADMIN_ID, f"sz:{nid}:99999"), ctx)
    assert [n for n in notifications(sessions) if n.parent_id == nid] == []


async def test_turning_off_my_notices(ctx, sessions):
    event_id, nid = await delivered(ctx, sessions)
    await handlers.on_notification_callback(make_callback(ADMIN_ID, f"off:{nid}"), ctx)
    assert St.PENDING not in statuses(sessions)
    with session_scope(sessions) as s:
        assert {r.status for r in s.scalars(select(ReminderRule))} == {"disabled"}
        assert s.get(CalendarEvent, event_id).status == "confirmed"  # el evento sigue


async def test_nobody_can_act_on_someone_elses_notice(ctx, sessions):
    _, nid = await delivered(ctx, sessions)
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    for intruder in (222, 999):
        update = make_callback(intruder, f"off:{nid}")
        await handlers.on_notification_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert St.PENDING in statuses(sessions)


async def test_status_shows_notification_counts(ctx, sessions):
    await new_event(ctx)
    update = make_update(ADMIN_ID)
    await common.status_command(update, ctx)
    assert "Avisos: 1 pendientes, 0 fallidos, 0 vencidos" in reply_of(update)


async def test_scheduler_loop_runs_survives_errors_and_stops(settings, sessions, tmp_path, admin_id):
    import asyncio

    from app.reminders.scheduler import run_scheduler

    heartbeat = tmp_path / "hb"
    custom = settings.model_copy(
        update={"heartbeat_file": str(heartbeat), "reminder_tick_seconds": 1}
    )
    deps = make_context(custom, sessions).bot_data["deps"]
    event_id = add_event(sessions, start=datetime.now(timezone.utc) + timedelta(seconds=1))
    add_rules(deps, event_id, admin_id, [0], now=datetime.now(timezone.utc))
    with session_scope(sessions) as s:
        s.scalar(select(ScheduledNotification)).status = St.PROCESSING  # resto de un corte

    bot = make_bot()
    task = asyncio.create_task(run_scheduler(deps, bot))
    await asyncio.sleep(2.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert heartbeat.exists()
    assert bot.send_message.await_count == 1  # recuperado y enviado una sola vez


async def test_late_notices_are_dropped_when_an_on_time_one_goes_out(deps, sessions, admin_id):
    event_id = add_event(sessions)
    add_rules(deps, event_id, admin_id, [7 * 86400, 86400, 3600])
    bot = make_bot()
    result = await tick(deps, bot, START - HOUR)  # el de 1 hora sale puntual
    assert result.sent == 1 and len(result.expired) == 2
    assert "atrasado" not in sent_texts(bot)[0]
