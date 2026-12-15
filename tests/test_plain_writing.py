"""El usuario escribe sin tildes, sin comas y sin signos. Todo tiene que
entenderse igual."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.database.models import ReminderRule, Role, User, UserStatus
from app.database.session import session_scope
from app.nlp.parser import RuleBasedInterpreter
from app.nlp.schemas import Intent
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_context, make_provider, make_update, reply_of
from tests.fakes import FakeService
from tests.test_core import add_user

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=TZ)  # martes
H, D = 3600, 86400


def parse(text: str):
    return RuleBasedInterpreter().interpret(text, NOW)


@pytest.mark.parametrize(
    "text, title, day, at",
    [
        ("recordame manana a las 15 renovar el certificado ssl", "Renovar el certificado ssl", 18, time(15)),
        ("agendame una reunion manana a las 10", "Reunion", 18, time(10)),
        ("recordame el miercoles a las 18 hs ir al gimnasio", "Ir al gimnasio", 18, time(18)),
        ("recordame el sabado al mediodia almorzar con mama", "Almorzar con mama", 21, time(12)),
        ("recordame el proximo martes a las 20 cena con amigos", "Cena con amigos", 24, time(20)),
        ("el lunes que viene a las 9 entregar el informe", "Entregar el informe", 23, time(9)),
        ("recordame manana a las 9 y media ir al medico", "Ir al medico", 18, time(9, 30)),
        ("recordame manana a las 15 y 30 llamar a juan", "Llamar a juan", 18, time(15, 30)),
        ("recordame manana a las 8 y cuarto sacar al perro", "Sacar al perro", 18, time(8, 15)),
        ("recordame manana a las 9 menos cuarto salir", "Salir", 18, time(8, 45)),
        ("recordame el 5 de diciembre a las 10 turno medico", "Turno medico", 5, time(10)),
    ],
)
def test_create_without_accents_or_punctuation(text, title, day, at):
    cmd = parse(text)
    assert (cmd.intent, cmd.title, cmd.day.day, cmd.at) == (Intent.CREATE, title, day, at)


def test_small_hour_with_half_is_still_asked():
    cmd = parse("recordame manana a las 3 y media llamar")
    assert (cmd.at, cmd.ambiguous_hour, cmd.ambiguous_minute) == (None, 3, 30)


def test_y_before_another_clause_is_not_minutes():
    cmd = parse("recordame manana a las 10 y avisale a juan")
    assert cmd.at == time(10) and cmd.notify[0].names == ["juan"]


def test_spec_examples_without_punctuation():
    cmd = parse(
        "el viernes a las 10 tengo una reunion con el cliente "
        "avisame 30 minutos antes y avisale tambien a juan"
    )
    assert (cmd.title, cmd.day, cmd.at) == ("Reunion con el cliente", date(2026, 11, 20), time(10))
    assert cmd.notify[0].offsets == [1800] and cmd.notify[1].names == ["juan"]

    cmd = parse("el 25 de noviembre vence la licencia de eset avisame 7 dias antes 1 dia antes y el mismo dia")
    assert cmd.all_day and cmd.notify[0].offsets == [7 * D, D, 0]


@pytest.mark.parametrize(
    "text, intent",
    [
        ("que tengo esta semana", Intent.QUERY),
        ("que tengo pendiente para esta semana", Intent.QUERY),
        ("que hay manana", Intent.QUERY),
        ("pendientes", Intent.QUERY),
        ("mis pendientes", Intent.QUERY),
        ("agenda", Intent.QUERY),
        ("si una hora antes", Intent.ADD_REMINDER),
        ("no gracias", Intent.DECLINE),
        ("cancela la reunion del viernes", Intent.DELETE),
        ("eliminalo", Intent.DELETE),
        ("pasa la renovacion del certificado del jueves a las 16", Intent.RESCHEDULE),
        ("cambia el horario a las 16", Intent.RESCHEDULE),
        ("mueve la reunion al lunes a las 11", Intent.RESCHEDULE),
        ("pasalo a las 16", Intent.RESCHEDULE),
        ("movela al viernes", Intent.RESCHEDULE),
    ],
)
def test_intents_without_accents_or_punctuation(text, intent):
    assert parse(text).intent is intent


@pytest.mark.parametrize(
    "text, title",
    [
        ("Pasar a buscar a Juan manana a las 9", "Pasar a buscar a Juan"),
        ("Cambiar el aceite del auto manana a las 10", "Cambiar el aceite del auto"),
    ],
)
def test_move_infinitives_stay_reminders(text, title):
    cmd = parse(text)
    assert (cmd.intent, cmd.title) == (Intent.CREATE, title)


# --- nombres sin coma ---


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
        add_user(s, 333, Role.RECIPIENT, UserStatus.ACTIVE, "Pedro")
        add_user(s, 444, Role.RECIPIENT, UserStatus.ACTIVE, "Juan Pablo")
    return context


def notified(sessions) -> set[str]:
    with session_scope(sessions) as s:
        return set(
            s.scalars(
                select(User.alias)
                .join(ReminderRule, ReminderRule.user_id == User.id)
                .where(User.tg_user_id != ADMIN_ID)
            )
        )


async def test_names_without_commas(ctx, sessions):
    update = make_update(
        ADMIN_ID, text="manana a las 10 reunion avisale a juan pedro y juan pablo una hora antes"
    )
    await handlers.on_text(update, ctx)
    assert notified(sessions) == {"Juan", "Pedro", "Juan Pablo"}
    assert "no está registrado" not in reply_of(update)


async def test_unknown_name_among_known_ones(ctx, sessions):
    update = make_update(ADMIN_ID, text="manana a las 10 reunion avisale a juan marta una hora antes")
    await handlers.on_text(update, ctx)
    assert notified(sessions) == {"Juan"}
    assert "«marta» no está registrado" in reply_of(update)


# --- am / pm ---


@pytest.mark.parametrize(
    "text, at",
    [
        ("recordame manana a las 11 pm algo", time(23)),
        ("recordame manana a las 11pm algo", time(23)),
        ("recordame manana a las 11 PM algo", time(23)),
        ("recordame manana a las 11 p.m. algo", time(23)),
        ("recordame manana a las 11 p m algo", time(23)),
        ("recordame manana 11pm algo", time(23)),
        ("recordame manana a las 9:30 pm algo", time(21, 30)),
        ("recordame manana a las 3 pm algo", time(15)),  # con pm no se pregunta
        ("recordame manana a las 11 am algo", time(11)),
        ("recordame manana a las 12 am algo", time(0)),
        ("recordame manana a las 12 pm algo", time(12)),
        ("recordame manana a las 15 pm algo", time(15)),
    ],
)
def test_am_pm(text, at):
    cmd = parse(text)
    assert (cmd.intent, cmd.at, cmd.title) == (Intent.CREATE, at, "Algo")


def test_pm_daily_series_from_the_bug_report():
    cmd = parse('todos los dias a las 11 pm recordame "MAMA: Tomar Remedio"')
    assert cmd.at == time(23) and cmd.rrule == "RRULE:FREQ=DAILY"
    assert cmd.title == '"MAMA: Tomar Remedio"'  # sin "Pm" pegado


def test_words_starting_with_am_or_pm_are_not_times():
    cmd = parse("recordame manana a las 10 amasar pan")
    assert (cmd.at, cmd.title) == (time(10), "Amasar pan")
