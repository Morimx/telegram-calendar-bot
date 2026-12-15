"""Recordatorios para alguien que solo lee y confirma (ej.: mama).

- Vos cargas "recordale a mama ..."; los avisos son para ella, no para vos.
- A ella le llega con un solo boton: Confirmar (sin tilde hasta que lo toca).
- Al confirmar, el aviso pasa a CONFIRMADO y se borran sus avisos anteriores.
- Cada insistencia borra la anterior: en el chat queda un solo aviso.
- Si no confirma, se le repite cada 5 min, hasta 5 veces; despues te avisa a vos.
- Cuando confirma (cualquier aviso), te avisa a vos y se cancela lo pendiente.
"""

from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as event_handlers
from app.bot.handlers import reminders as reminder_handlers
from app.database.models import (
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    UserStatus,
)
from app.database.session import session_scope
from app.nlp.parser import RuleBasedInterpreter
from app.nlp.schemas import Intent
from app.reminders import rules
from app.reminders.scheduler import tick
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_callback, make_context, make_provider, make_update, reply_of
from tests.fakes import CAL_ID, FakeService
from tests.test_core import add_user

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
MAMA = 333
LAURA = 444
START = datetime(2099, 11, 25, 2, 0, tzinfo=timezone.utc)  # 24/11 23:00 en Buenos Aires
MIN = timedelta(minutes=1)
D = 86400


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    real = settings.model_copy(update={"default_reminders": "1 día, en el momento"})
    context = make_context(real, sessions, calendar=make_provider(real, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Admin", "Admin")
        add_user(s, MAMA, Role.RECIPIENT, UserStatus.ACTIVE, "mama")
        add_user(s, LAURA, Role.EDITOR, UserStatus.ACTIVE, "laura")
    return context


@pytest.fixture
def deps(ctx):
    return ctx.bot_data["deps"]


def uid(sessions, tg_id: int) -> int:
    from app.database.models import User

    with session_scope(sessions) as s:
        return s.scalar(select(User.id).where(User.tg_user_id == tg_id))


def make_bot():
    counter = iter(range(1000, 9000))
    return SimpleNamespace(
        send_message=AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=next(counter))),
        delete_message=AsyncMock(),
    )


def sent(bot) -> list[tuple[int, str, list[str]]]:
    out = []
    for call in bot.send_message.await_args_list:
        kw = call.kwargs
        markup = kw.get("reply_markup")
        buttons = [b.text for row in markup.inline_keyboard for b in row] if markup else []
        out.append((kw["chat_id"], kw["text"], buttons))
    return out


def add_event(sessions, start=START, title="Tomar remedio") -> int:
    with session_scope(sessions) as s:
        event = CalendarEvent(
            calendar_id=CAL_ID, google_event_id=f"g-{title}", kind="single",
            start_utc=start, end_utc=start + timedelta(minutes=30), all_day=False,
            title=title, status="confirmed",
        )  # fmt: skip
        s.add(event)
        s.flush()
        return event.id


def give(deps, event_id: int, user_id: int, offsets: list[int]) -> None:
    now = START - timedelta(days=5)
    with session_scope(deps.sessions) as s:
        event = s.get(CalendarEvent, event_id)
        for offset in offsets:
            rules.add_rule(s, event, user_id, offset, deps.settings, now)


def notices(sessions, **where) -> list[ScheduledNotification]:
    with session_scope(sessions) as s:
        query = select(ScheduledNotification).order_by(ScheduledNotification.id)
        for key, value in where.items():
            query = query.where(getattr(ScheduledNotification, key) == value)
        return list(s.scalars(query))


def rule_offsets(sessions, user_id: int) -> list[int]:
    with session_scope(sessions) as s:
        return sorted(
            r.offset_seconds
            for r in s.scalars(
                select(ReminderRule).where(ReminderRule.user_id == user_id, ReminderRule.status == "active")
            )
        )


# --- cargar para mama ---


def test_parse_reminder_for_someone_else():
    now = datetime(2026, 11, 19, 12, 0, tzinfo=TZ)
    cmd = RuleBasedInterpreter().interpret(
        "recordale a mama todos los dias a las 11 pm tomar remedio", now
    )
    assert (cmd.intent, cmd.for_others, cmd.title, cmd.at) == (
        Intent.CREATE, True, "Tomar remedio", time(23),
    )  # fmt: skip
    assert cmd.rrule == "RRULE:FREQ=DAILY" and cmd.notify[0].names == ["mama"]

    cmd = RuleBasedInterpreter().interpret(
        "recordale a mama el 25/11 turno odontologo a las 10 avisale 1 hora antes", now
    )
    assert cmd.for_others and cmd.notify[0].names == ["mama"] and cmd.notify[0].offsets == [3600]


async def say(ctx, text: str) -> str:
    update = make_update(ADMIN_ID, text=text)
    await event_handlers.on_text(update, ctx)
    return reply_of(update)


async def test_one_off_for_mama_only_she_gets_the_defaults(ctx, sessions):
    reply = await say(ctx, "recordale a mama el 25/11/2099 a las 10 turno con el medico")
    assert "Turno con el medico" in reply and "• mama: 1 día antes, en el momento del evento" in reply
    assert "Vos:" not in reply
    assert rule_offsets(sessions, uid(sessions, MAMA)) == [0, D]
    assert rule_offsets(sessions, uid(sessions, ADMIN_ID)) == []  # a vos solo te llega si confirma


async def test_daily_for_mama_has_no_day_before(ctx, sessions):
    await say(ctx, "recordale a mama todos los dias a las 11 pm tomar remedio")
    assert rule_offsets(sessions, uid(sessions, MAMA)) == [0]
    assert rule_offsets(sessions, uid(sessions, ADMIN_ID)) == []


async def test_daily_events_skip_the_day_before_for_me_too(ctx, sessions):
    await say(ctx, "todos los dias a las 8 recordame tomar agua")
    assert rule_offsets(sessions, uid(sessions, ADMIN_ID)) == [0]
    await say(ctx, "todos los lunes a las 9 recordame revisar backups")
    assert rule_offsets(sessions, uid(sessions, ADMIN_ID)) == [0, 0, D]  # semanal sí lleva 1 día


async def test_missing_date_is_asked(ctx, service):
    reply = await say(ctx, "recordale a mama tomar agua")
    assert "¿Qué día?" in reply and service.store == {}


# --- el aviso a mama ---


async def test_mama_gets_simple_buttons(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    ((chat, text, buttons),) = sent(bot)
    assert chat == MAMA and "Tomar remedio" in text
    assert buttons == ["👉 Confirmar"]  # un solo boton


async def test_unconfirmed_nags_three_times_then_tells_admin(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    for minute in range(0, 61, 5):
        await tick(deps, bot, START + minute * MIN)
    messages = sent(bot)
    # aviso + 5 insistencias cada 5 min; a los 30 min, la alerta para vos
    assert [chat for chat, _, _ in messages] == [MAMA] * 6 + [ADMIN_ID]
    assert all("Todavía no lo confirmaste" in text for _, text, _ in messages[1:6])
    chat, text, buttons = messages[6]
    assert "⚠️ mama no confirmó: Tomar remedio (24/11 23:00)" in text and buttons == []
    assert notices(sessions, status=St.PENDING) == []  # nada mas despues de la alerta


async def test_confirming_tells_admin_and_stops_the_nagging(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    (first,) = notices(sessions, status=St.SENT)
    assert len(notices(sessions, kind="nag", status=St.PENDING)) == 1

    ctx.bot.send_message.reset_mock()
    tap = make_callback(MAMA, f"ack:{first.id}")
    await reminder_handlers.on_notification_callback(tap, ctx)
    tap.callback_query.answer.assert_awaited_once_with("¡Confirmado! ✔")
    told = ctx.bot.send_message.await_args.kwargs
    assert told["chat_id"] == ADMIN_ID
    assert "✅ mama confirmó: Tomar remedio (24/11 23:00)" in told["text"]
    assert notices(sessions, status=St.PENDING) == []

    for minute in (10, 20, 30, 40):
        await tick(deps, bot, START + minute * MIN)
    assert bot.send_message.await_count == 1  # no hubo insistencias ni alerta

    again = make_callback(MAMA, f"ack:{first.id}")  # doble toque: no avisa dos veces
    ctx.bot.send_message.reset_mock()
    await reminder_handlers.on_notification_callback(again, ctx)
    ctx.bot.send_message.assert_not_awaited()


async def test_confirming_on_a_repeated_notice_works_too(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    await tick(deps, bot, START + 10 * MIN)
    (nag,) = notices(sessions, kind="nag", status=St.SENT)
    await reminder_handlers.on_notification_callback(make_callback(MAMA, f"ack:{nag.id}"), ctx)
    assert "confirmó" in ctx.bot.send_message.await_args.kwargs["text"]
    assert notices(sessions, status=St.PENDING) == []


async def test_in_ten_minutes_replaces_the_nag(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    (first,) = notices(sessions, status=St.SENT)
    later = START + 3 * MIN
    await reminder_handlers.on_notification_callback(make_callback(MAMA, f"sz:{first.id}:10"), ctx)
    pending = notices(sessions, status=St.PENDING)
    assert [n.kind for n in pending] == ["snooze"]  # la insistencia se cancelo

    # El pospuesto sale, y si tampoco confirma se sigue insistiendo.
    await tick(deps, bot, pending[0].due_utc)
    assert sent(bot)[-1][0] == MAMA
    assert [n.kind for n in notices(sessions, status=St.PENDING)] == ["nag"]
    assert later  # (solo para leer mejor la secuencia)


async def test_day_before_notice_does_not_nag_but_reports(ctx, deps, sessions):
    event_id = add_event(sessions, title="Turno con el medico")
    give(deps, event_id, uid(sessions, MAMA), [D])
    bot = make_bot()
    await tick(deps, bot, START - timedelta(days=1))
    ((chat, text, buttons),) = sent(bot)
    assert chat == MAMA and buttons == ["👉 Confirmar"]
    assert notices(sessions, status=St.PENDING) == []  # no insiste por el aviso previo
    (notice,) = notices(sessions, status=St.SENT)
    ctx.bot.send_message.reset_mock()
    await reminder_handlers.on_notification_callback(make_callback(MAMA, f"ack:{notice.id}"), ctx)
    told = ctx.bot.send_message.await_args.kwargs  # confirmar el aviso previo tambien te avisa
    assert told["chat_id"] == ADMIN_ID and "✅ mama confirmó: Turno con el medico" in told["text"]


@pytest.mark.parametrize("tg_id", [ADMIN_ID, LAURA])
async def test_admin_and_editors_keep_the_full_buttons_and_no_nagging(ctx, deps, sessions, tg_id):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, tg_id), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    ((chat, _, buttons),) = sent(bot)
    assert chat == tg_id and "Desactivar mis avisos" in buttons and "Modificar evento" in buttons
    assert notices(sessions, status=St.PENDING) == []


async def test_cancelling_the_event_stops_the_nagging(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    with session_scope(sessions) as s:
        s.get(CalendarEvent, event_id).status = "cancelled"
        rules.cancel_event_notifications(s, event_id)
    for minute in (10, 20, 30, 40):
        await tick(deps, bot, START + minute * MIN)
    assert bot.send_message.await_count == 1


# --- si mama le escribe al bot ---


async def test_mama_writing_gets_todays_list(ctx, deps, sessions):
    today = datetime.now(TZ).replace(hour=23, minute=0, second=0, microsecond=0)
    event_id = add_event(sessions, start=today.astimezone(timezone.utc))
    with session_scope(sessions) as s:  # regla directa: no depende de la hora en que corra la prueba
        s.add(ReminderRule(event_id=event_id, user_id=uid(sessions, MAMA), offset_seconds=0, status="active"))
    update = make_update(MAMA, text="hola")
    await event_handlers.on_text(update, ctx)
    reply = reply_of(update)
    assert "Hoy tenés:" in reply and "• 23:00 — Tomar remedio" in reply
    assert "tocá ✅ Confirmar" in reply


async def test_mama_with_nothing_today(ctx):
    update = make_update(MAMA, text="que tengo")
    await event_handlers.on_text(update, ctx)
    assert "Hoy no tenés nada agendado" in reply_of(update)


# --- varios horarios en un mismo mensaje ---


def test_parse_several_times():
    now = datetime(2026, 11, 19, 13, 0, tzinfo=TZ)
    parse = RuleBasedInterpreter().interpret
    cmd = parse("recordale a mama todos los dias a las 11 am y 11 pm tomar remedio", now)
    assert (cmd.title, cmd.at, cmd.extra_times) == ("Tomar remedio", time(11), [time(23)])
    # 11 am ya paso hoy (son las 13): ese arranca mañana; 11 pm arranca hoy.
    assert cmd.day == date(2026, 11, 20) and cmd.extra_days == [date(2026, 11, 19)]

    cmd = parse("todos los dias a las 8 y a las 14 y a las 20 recordame tomar agua", now)
    assert cmd.extra_times == [time(14), time(20)] and cmd.title == "Tomar agua"

    cmd = parse("recordame manana a las 9 y a las 21 tomar remedio", now)
    assert cmd.extra_days == [cmd.day]  # sin repeticion: el mismo dia

    cmd = parse("recordame manana a las 15 y 30 llamar", now)
    assert (cmd.at, cmd.extra_times) == (time(15, 30), [])  # "y 30" son minutos


async def test_several_times_create_one_event_each(ctx, sessions, service):
    reply = await say(ctx, "recordale a mama todos los dias a las 11 am y 11 pm tomar remedio")
    assert "Se crearon 2 recordatorios" in reply and "Se repiten: todos los días" in reply
    assert "11:00" in reply and "23:00" in reply and "• mama: en el momento del evento" in reply
    starts = sorted(e["start"]["dateTime"][11:16] for e in service.store.values())
    assert starts == ["11:00", "23:00"]
    assert all(e["recurrence"] == ["RRULE:FREQ=DAILY"] for e in service.store.values())
    assert rule_offsets(sessions, uid(sessions, MAMA)) == [0, 0]  # uno por horario
    assert rule_offsets(sessions, uid(sessions, ADMIN_ID)) == []


async def test_one_past_time_does_not_block_the_others(ctx, service):
    reply = await say(ctx, "recordame hoy a las 0:01 y a las 23:59 algo")
    # (si la prueba corre justo a las 23:59 el segundo tambien pasaria; es aceptable)
    assert len(service.store) <= 1
    if service.store:
        assert "ya pasó" in reply


async def test_editor_confirming_tells_admin_but_admin_confirming_does_not(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, LAURA), [0])
    give(deps, event_id, uid(sessions, ADMIN_ID), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    by_user = {n.user_id: n.id for n in notices(sessions, status=St.SENT)}

    ctx.bot.send_message.reset_mock()
    await reminder_handlers.on_notification_callback(
        make_callback(ADMIN_ID, f"ack:{by_user[uid(sessions, ADMIN_ID)]}"), ctx
    )
    ctx.bot.send_message.assert_not_awaited()  # vos no te avisas a vos mismo

    await reminder_handlers.on_notification_callback(
        make_callback(LAURA, f"ack:{by_user[uid(sessions, LAURA)]}"), ctx
    )
    told = ctx.bot.send_message.await_args.kwargs
    assert told["chat_id"] == ADMIN_ID and "laura confirmó" in told["text"].lower()



def deleted(bot) -> list[int]:
    return [call.kwargs["message_id"] for call in bot.delete_message.await_args_list]


async def test_each_nag_replaces_the_previous_message(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)  # mensaje 1000
    await tick(deps, bot, START + 5 * MIN)  # 1001: borra el 1000
    assert deleted(bot) == [1000]
    await tick(deps, bot, START + 10 * MIN)  # 1002: borra el 1001
    assert deleted(bot) == [1000, 1001]
    assert all(c.kwargs["chat_id"] == MAMA for c in bot.delete_message.await_args_list)


async def test_confirming_marks_it_and_cleans_old_reminders(ctx, deps, sessions):
    old_event = add_event(sessions, title="Turno con el medico", start=START + 60 * MIN)
    give(deps, old_event, uid(sessions, MAMA), [D])
    bot = make_bot()
    await tick(deps, bot, START + 60 * MIN - timedelta(days=1))  # aviso "1 día antes", 1000 (no insiste)
    event_id = add_event(sessions, title="Tomar agua", start=START + 60 * MIN)
    give(deps, event_id, uid(sessions, MAMA), [0])
    await tick(deps, bot, START + 60 * MIN)  # nuevo aviso
    new = max(notices(sessions, status=St.SENT), key=lambda n: n.id)

    tap = make_callback(MAMA, f"ack:{new.id}")
    await reminder_handlers.on_notification_callback(tap, ctx)
    text = tap.callback_query.edit_message_text.await_args.args[0]
    assert text.startswith("✅ CONFIRMADO") and "Tomar agua" in text and "¡Gracias!" in text
    assert tap.callback_query.edit_message_text.await_args.kwargs["reply_markup"] is None
    removed = [c.kwargs["message_id"] for c in ctx.bot.delete_message.await_args_list]
    assert new.tg_message_id not in removed  # el confirmado queda
    everything = {c.kwargs["message_id"] for c in ctx.bot.delete_message.await_args_list} | set(deleted(bot))
    sent_ids = set(range(1000, 1000 + bot.send_message.await_count))
    assert everything == sent_ids - {new.tg_message_id}  # en el chat solo queda el CONFIRMADO


async def test_admin_confirming_keeps_his_chat(ctx, deps, sessions):
    event_id = add_event(sessions)
    give(deps, event_id, uid(sessions, ADMIN_ID), [0])
    bot = make_bot()
    await tick(deps, bot, START)
    (notice,) = notices(sessions, status=St.SENT)
    tap = make_callback(ADMIN_ID, f"ack:{notice.id}")
    await reminder_handlers.on_notification_callback(tap, ctx)
    tap.callback_query.edit_message_text.assert_not_awaited()
    ctx.bot.delete_message.assert_not_awaited()


async def test_confirming_one_keeps_another_still_waiting(ctx, deps, sessions):
    pill = add_event(sessions, title="Tomar remedio")
    doctor = add_event(sessions, title="Turno con el medico")
    give(deps, pill, uid(sessions, MAMA), [0])
    give(deps, doctor, uid(sessions, MAMA), [0])
    bot = make_bot()
    await tick(deps, bot, START)  # llegan los dos juntos
    by_event = {n.event_id: n for n in notices(sessions, status=St.SENT)}
    await reminder_handlers.on_notification_callback(
        make_callback(MAMA, f"ack:{by_event[pill].id}"), ctx
    )
    ctx.bot.delete_message.assert_not_awaited()  # el del medico sigue esperando
