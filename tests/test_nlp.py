"""Interprete por reglas. 'Ahora' fijo: lunes 16/11/2026 12:00 (Buenos Aires)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.nlp import natural
from app.nlp.parser import RuleBasedInterpreter
from app.nlp.schemas import Intent

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=TZ)
TODAY = NOW.date()
H, D = 3600, 86400


def parse(text: str):
    return RuleBasedInterpreter().interpret(text, NOW)


# --- los ejemplos del pedido ---


def test_example_1_simple_reminder():
    cmd = parse("Recordame mañana a las 15 renovar el certificado SSL")
    assert cmd.intent is Intent.CREATE
    assert (cmd.title, cmd.day, cmd.at) == ("Renovar el certificado SSL", date(2026, 11, 17), time(15, 0))
    assert cmd.notify == [] and cmd.rrule is None


def test_example_1_follow_up_answer():
    cmd = parse("Sí, una hora antes")
    assert cmd.intent is Intent.ADD_REMINDER
    assert cmd.notify[0].include_self and cmd.notify[0].offsets == [H]


def test_example_2_event_with_recipient():
    cmd = parse(
        "El viernes a las 10 tengo una reunión con el cliente, "
        "avisame 30 minutos antes y avisale también a Juan"
    )
    assert (cmd.intent, cmd.title) == (Intent.CREATE, "Reunión con el cliente")
    assert (cmd.day, cmd.at) == (date(2026, 11, 20), time(10, 0))
    me, juan = cmd.notify
    assert me.include_self and me.offsets == [1800]
    assert juan.names == ["Juan"] and juan.offsets == [1800]  # hereda los 30 min


def test_example_3_weekly():
    cmd = parse("Todos los lunes a las 9 recordame revisar los backups")
    assert (cmd.intent, cmd.title, cmd.at) == (Intent.CREATE, "Revisar los backups", time(9, 0))
    assert cmd.rrule == "RRULE:FREQ=WEEKLY;BYDAY=MO"
    assert cmd.recurrence_label == "todos los lunes"
    assert cmd.day == date(2026, 11, 23)  # hoy es lunes pero las 9 ya pasaron


def test_example_4_query_week():
    cmd = parse("¿Qué tengo pendiente para esta semana?")
    assert cmd.intent is Intent.QUERY
    assert (cmd.range_start, cmd.range_end) == (TODAY, date(2026, 11, 23))


def test_example_5_reschedule_with_filter_day_and_new_time():
    cmd = parse("Pasá la renovación del certificado del jueves a las 16")
    assert cmd.intent is Intent.RESCHEDULE
    assert cmd.keywords == ["renovacion", "certificado"]
    assert cmd.filter_day == date(2026, 11, 19)
    assert (cmd.day, cmd.at) == (None, time(16, 0))


def test_example_6_all_day_with_three_notices():
    cmd = parse(
        "El 25 de noviembre vence la licencia de ESET. "
        "Avisame 7 días antes, 1 día antes y el mismo día"
    )
    assert (cmd.intent, cmd.title) == (Intent.CREATE, "Vence la licencia de ESET")
    assert cmd.day == date(2026, 11, 25) and cmd.at is None and cmd.all_day
    assert cmd.notify[0].offsets == [7 * D, D, 0]


def test_example_7_two_recipients():
    cmd = parse(
        "Agendá mantenimiento del servidor el viernes a las 22 "
        "y avisale a Juan y Pedro una hora antes"
    )
    assert (cmd.title, cmd.day, cmd.at) == ("Mantenimiento del servidor", date(2026, 11, 20), time(22, 0))
    (clause,) = cmd.notify
    assert clause.names == ["Juan", "Pedro"] and clause.offsets == [H]
    assert not clause.include_self


def test_context_example():
    assert parse("Agendame una reunión mañana a las 10").title == "Reunión"
    cmd = parse("Y avisale también a Juan 30 minutos antes")
    assert cmd.intent is Intent.ADD_REMINDER
    assert cmd.notify[0].names == ["Juan"] and cmd.notify[0].offsets == [1800]


def test_quick_creation_example():
    cmd = parse("Recordame pagar la licencia el viernes a las 15, avisame una hora antes")
    assert (cmd.title, cmd.day, cmd.at) == ("Pagar la licencia", date(2026, 11, 20), time(15, 0))
    assert cmd.notify[0].offsets == [H]


def test_incomplete_example_has_no_time():
    cmd = parse("Recordame renovar el certificado mañana")
    assert (cmd.title, cmd.day, cmd.at, cmd.all_day) == ("Renovar el certificado", date(2026, 11, 17), None, False)


def test_cancel_example():
    cmd = parse("Cancelá la reunión del viernes")
    assert (cmd.intent, cmd.keywords, cmd.filter_day) == (Intent.DELETE, ["reunion"], date(2026, 11, 20))


def test_change_time_refers_to_context():
    cmd = parse("Cambiá el horario a las 16")
    assert (cmd.intent, cmd.keywords, cmd.at, cmd.day) == (Intent.RESCHEDULE, [], time(16, 0), None)


# --- fechas ---


@pytest.mark.parametrize(
    "text, expected",
    [
        ("hoy", TODAY),
        ("mañana", date(2026, 11, 17)),
        ("manana", date(2026, 11, 17)),
        ("pasado mañana", date(2026, 11, 18)),
        ("el viernes", date(2026, 11, 20)),
        ("el próximo viernes", date(2026, 11, 20)),
        ("el lunes que viene", date(2026, 11, 23)),
        ("el lunes", date(2026, 11, 23)),  # hoy es lunes: el siguiente
        ("este lunes", TODAY),
        ("el miércoles", date(2026, 11, 18)),
        ("el sabado", date(2026, 11, 21)),
        ("el 25 de noviembre", date(2026, 11, 25)),
        ("25 de noviembre de 2027", date(2027, 11, 25)),
        ("el 3 de enero", date(2027, 1, 3)),  # ya paso este año
        ("25/11", date(2026, 11, 25)),
        ("05/01/2027", date(2027, 1, 5)),
        ("el 25", date(2026, 11, 25)),
        ("el día 10", date(2026, 12, 10)),  # el 10 de noviembre ya paso
    ],
)
def test_dates(text, expected):
    assert natural.find_date(f"algo {text} algo", TODAY).day == expected


@pytest.mark.parametrize("text", ["a las 9 de la mañana", "el 31 de febrero", "sin fecha", "30/02"])
def test_not_a_date(text):
    assert natural.find_date(text, TODAY) is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("a las 15", time(15, 0)),
        ("a las 15:30", time(15, 30)),
        ("a las 15.30", time(15, 30)),
        ("a las 9", time(9, 0)),
        ("a las 3 de la tarde", time(15, 0)),
        ("a las 9 de la mañana", time(9, 0)),
        ("a las 10 de la noche", time(22, 0)),
        ("a las 12 de la noche", time(0, 0)),
        ("a la 1 de la tarde", time(13, 0)),
        ("15hs", time(15, 0)),
        ("18:45 hs", time(18, 45)),
        ("a las 03:00", time(3, 0)),
        ("al mediodía", time(12, 0)),
        ("a las 22 hs", time(22, 0)),
    ],
)
def test_times(text, expected):
    assert natural.find_time(text).at == expected


@pytest.mark.parametrize("hour", [1, 3, 6])
def test_small_hours_without_am_pm_are_ambiguous(hour):
    hit = natural.find_time(f"a las {hour}")
    assert hit.at is None and hit.ambiguous_hour == hour
    assert parse(f"Recordame mañana a las {hour} algo").ambiguous_hour == hour


@pytest.mark.parametrize("text", ["sin hora", "a las 25", "el 25/11", "7 días antes"])
def test_not_a_time(text):
    assert natural.find_time(text) is None


def test_relative_moments():
    cmd = parse("Recordame dentro de dos horas llamar a Juan")
    assert (cmd.day, cmd.at, cmd.title) == (TODAY, time(14, 0), "Llamar a Juan")
    cmd = parse("En 30 minutos recordame sacar la pizza")
    assert (cmd.at, cmd.title) == (time(12, 30), "Sacar la pizza")
    cmd = parse("Recordame en 3 días revisar el router")
    assert (cmd.day, cmd.at) == (date(2026, 11, 19), None)
    assert parse("recordame en media hora tomar agua").at == time(12, 30)


# --- recurrencias ---


@pytest.mark.parametrize(
    "text, rrule, first",
    [
        ("todos los lunes a las 15", "RRULE:FREQ=WEEKLY;BYDAY=MO", TODAY),  # 15:00 no paso
        ("cada viernes a las 9", "RRULE:FREQ=WEEKLY;BYDAY=FR", date(2026, 11, 20)),
        ("todos los lunes y jueves a las 9", "RRULE:FREQ=WEEKLY;BYDAY=MO,TH", date(2026, 11, 19)),
        ("todos los días a las 8", "RRULE:FREQ=DAILY", date(2026, 11, 17)),
        ("cada día a las 20", "RRULE:FREQ=DAILY", TODAY),
        ("cada primer lunes del mes a las 9", "RRULE:FREQ=MONTHLY;BYDAY=1MO", date(2026, 12, 7)),
        ("el último viernes de cada mes a las 18", "RRULE:FREQ=MONTHLY;BYDAY=-1FR", date(2026, 11, 27)),
        ("el 5 de cada mes a las 10", "RRULE:FREQ=MONTHLY;BYMONTHDAY=5", date(2026, 12, 5)),
        ("todos los meses el 20 a las 10", "RRULE:FREQ=MONTHLY;BYMONTHDAY=20", date(2026, 11, 20)),
    ],
)
def test_recurrences(text, rrule, first):
    cmd = parse(f"Recordame {text} pagar algo")
    assert (cmd.rrule, cmd.day, cmd.title) == (rrule, first, "Pagar algo")


def test_yearly_needs_its_date():
    cmd = parse("Todos los años el 10 de marzo recordame el aniversario")
    assert cmd.rrule == "RRULE:FREQ=YEARLY" and cmd.day == date(2027, 3, 10)


# --- anticipaciones y destinatarios ---


@pytest.mark.parametrize(
    "text, offsets",
    [
        ("avisame dos días antes", [2 * D]),
        ("recordame una semana antes", [7 * D]),
        ("avisame media hora antes", [1800]),
        ("avisame 10 minutos antes y 1 hora antes", [600, H]),
        ("avisame el mismo día", [0]),
        ("avisame en el momento", [0]),
    ],
)
def test_offsets(text, offsets):
    cmd = parse(text)
    assert cmd.intent is Intent.ADD_REMINDER and cmd.notify[0].offsets == offsets


def test_recipient_forms():
    assert parse("Avisale también a Juan").notify[0].names == ["Juan"]
    assert parse("avisale a juan, pedro y marta 1 hora antes").notify[0].names == [
        "juan", "pedro", "marta",
    ]  # fmt: skip
    both = parse("Avisanos a los dos una hora antes").notify[0]
    assert both.both and both.include_self and both.offsets == [H]
    assert parse("avisales a todos").notify[0].everyone


def test_avisame_with_date_is_a_creation_not_a_rule():
    cmd = parse("Avisame mañana a las 10 que tengo que llamar al contador")
    assert (cmd.intent, cmd.title, cmd.at) == (Intent.CREATE, "Llamar al contador", time(10, 0))


# --- consultas, respuestas cortas y lo que no se entiende ---


@pytest.mark.parametrize(
    "text, start, end",
    [
        ("¿Qué tengo hoy?", TODAY, TODAY + timedelta(days=1)),
        ("que hay mañana", date(2026, 11, 17), date(2026, 11, 18)),
        ("qué tengo el viernes?", date(2026, 11, 20), date(2026, 11, 21)),
        ("¿Qué tengo la semana que viene?", date(2026, 11, 23), date(2026, 11, 30)),
        ("mostrame lo de este mes", TODAY, date(2026, 12, 1)),
        ("¿qué tengo pendiente?", TODAY, TODAY + timedelta(days=30)),
    ],
)
def test_queries(text, start, end):
    cmd = parse(text)
    assert (cmd.intent, cmd.range_start, cmd.range_end) == (Intent.QUERY, start, end)


@pytest.mark.parametrize("text", ["no", "No, gracias", "no hace falta", "así está bien"])
def test_decline(text):
    assert parse(text).intent is Intent.DECLINE


@pytest.mark.parametrize("text", ["sí", "Dale", "ok"])
def test_bare_affirmation(text):
    assert parse(text).intent is Intent.AFFIRM


@pytest.mark.parametrize("text", ["hola", "gracias!", "jajaja", "qué onda", "asdf qwer"])
def test_unknown_is_not_guessed(text):
    assert parse(text).intent is Intent.UNKNOWN


def test_verbs_inside_a_title_do_not_change_the_intent():
    cmd = parse("Recordame cancelar la suscripción mañana a las 10")
    assert (cmd.intent, cmd.title) == (Intent.CREATE, "Cancelar la suscripción")
    cmd = parse("Recordame mañana a las 9 pasar a buscar el auto")
    assert (cmd.intent, cmd.title) == (Intent.CREATE, "Pasar a buscar el auto")


@pytest.mark.parametrize(
    "text, title",
    [
        ("mañana 10:30 dentista", "Dentista"),
        ("Recordame pasado mañana al mediodía almorzar con Pedro", "Almorzar con Pedro"),
        ("El último viernes de cada mes a las 18 tengo after office", "After office"),
        ("El lunes que viene a las 9 tengo que entregar el informe", "Entregar el informe"),
        ("Recordame que el 20 a las 10 hay que pagar el seguro", "Pagar el seguro"),
        ("el 30/11 a las 20 cena con amigos en lo de Marta", "Cena con amigos en lo de Marta"),
        ("recordame llamar a Juan mañana a las 9", "Llamar a Juan"),
        ("Agendá para el 3 de diciembre a las 14:00 hs turno con el oculista", "Turno con el oculista"),
        ("Recordame mañana a las 9 de la mañana tomar la pastilla", "Tomar la pastilla"),
        ("Recordame el sábado a las 21 un asado, avisanos a todos una hora antes", "Asado"),
    ],
)
def test_titles_keep_their_words(text, title):
    cmd = parse(text)
    assert (cmd.intent, cmd.title) == (Intent.CREATE, title)


def test_name_inside_title_is_not_a_recipient():
    assert parse("recordame llamar a Juan mañana a las 9").notify == []


def test_reschedule_to_new_day():
    cmd = parse("Mové la reunión con el cliente al lunes que viene a las 11")
    assert (cmd.keywords, cmd.day, cmd.at, cmd.filter_day) == (
        ["reunion", "cliente"], date(2026, 11, 23), time(11, 0), None,
    )  # fmt: skip
    cmd = parse("Pasá la reunión del jueves al viernes")
    assert (cmd.filter_day, cmd.day, cmd.at) == (date(2026, 11, 19), date(2026, 11, 20), None)
