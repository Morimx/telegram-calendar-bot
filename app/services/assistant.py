"""Asistente: ejecuta lo que el interprete entendio.

Flujo: texto -> ParsedCommand (interprete, sin efectos) -> validacion ->
resolucion de evento y destinatarios -> aclaracion o confirmacion si hace
falta -> servicio de eventos / reglas. El interprete nunca ejecuta nada.

Reglas para no tocar el evento equivocado:
- El contexto ("el evento anterior") vence a los 10 minutos.
- Cambiar o cancelar por nombre exige coincidencia completa y unica; si no,
  se muestran las opciones y decide el usuario.
- Eliminar siempre pide confirmacion.
- Toda respuesta nombra el evento y su fecha absoluta.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import structlog
from telegram import InlineKeyboardMarkup

from app.bot.deps import Deps
from app.bot.formatting import choice_labels, event_card, format_agenda, when_text
from app.bot.keyboards import (
    confirm_delete_keyboard,
    creation_keyboard,
    event_list_keyboard,
    reminder_offer_keyboard,
)
from app.database.models import CalendarEvent, User, utcnow
from app.database.session import session_scope
from app.gcal.errors import CalendarError, EventNotFound
from app.gcal.events import EventView
from app.nlp import natural
from app.nlp.parser import Interpreter, RuleBasedInterpreter, normalize
from app.nlp.schemas import Intent, NotifyClause, ParsedCommand
from app.reminders import rules
from app.reminders.rules import format_offset
from app.services import conversation
from app.services import events as event_service
from app.services.events import EventInputError
from app.users.service import active_users, find_by_alias

log = structlog.get_logger(__name__)

SEARCH_DAYS = 120
MAX_OPTIONS = 8
MAX_LIST = 20
CANCEL_HINT = "Para dejarlo: cancelar"
HELP = (
    "No entendí. Probá con algo así:\n"
    "• Recordame mañana a las 15 renovar el certificado\n"
    "• El viernes a las 10 tengo reunión, avisame 30 minutos antes\n"
    "• Todos los lunes a las 9 recordame revisar los backups\n"
    "• ¿Qué tengo esta semana?\n"
    "• Pasá la reunión del viernes a las 16\n"
    "• Cancelá la reunión del viernes\n\n"
    "También están los comandos: /help"
)


@dataclass
class Reply:
    text: str
    markup: InlineKeyboardMarkup | None = None


@dataclass
class Who:
    tg_user_id: int
    user_id: int


def _interpreter() -> Interpreter:
    return RuleBasedInterpreter()


# ----------------------------- entrada -----------------------------


async def handle_message(deps: Deps, who: Who, text: str) -> Reply:
    now = datetime.now(deps.settings.tz)
    with session_scope(deps.sessions) as session:
        state = conversation.get_state(session, who.user_id)
        kind = state.kind if state else None
        event_id = state.event_id if state else None
        payload = dict(state.payload or {}) if state else {}

    if kind == conversation.AWAIT_NLP:
        if normalize(text.strip()) in ("cancelar", "cancela", "cancelalo"):
            _clear(deps, who)
            return Reply("Listo, no agendé nada.")
        cmd = ParsedCommand.model_validate(payload["cmd"])
        problem = _fill_draft(cmd, payload.get("ask", ""), text, now)
        if problem:
            return Reply(f"{problem}\n{CANCEL_HINT}")
        return await _create(deps, who, cmd, now)

    cmd = _interpreter().interpret(text, now)
    context_id = event_id if kind == conversation.CONTEXT else None
    log.info("nlp_intent", intent=cmd.intent.value)

    if cmd.intent is Intent.CREATE:
        return await _create(deps, who, cmd, now)
    if cmd.intent is Intent.QUERY:
        return await _query(deps, cmd)
    if cmd.intent is Intent.ADD_REMINDER:
        return _add_reminders(deps, who, cmd, context_id)
    if cmd.intent is Intent.RESCHEDULE:
        return await _reschedule(deps, who, cmd, context_id, now)
    if cmd.intent is Intent.DELETE:
        return await _delete(deps, cmd, context_id, now)
    if cmd.intent is Intent.DECLINE:
        return Reply("Listo.")
    if cmd.intent is Intent.AFFIRM and context_id is not None:
        return Reply(
            "¿Con cuánta anticipación? Por ejemplo: «una hora antes».",
            reminder_offer_keyboard(context_id),
        )
    return Reply(HELP)


def _clear(deps: Deps, who: Who) -> None:
    with session_scope(deps.sessions) as session:
        conversation.clear_state(session, who.user_id)


def _remember(deps: Deps, who: Who, event_id: int) -> None:
    with session_scope(deps.sessions) as session:
        conversation.set_state(session, who.user_id, conversation.CONTEXT, event_id)


# ----------------------------- crear -----------------------------


def _ask(deps: Deps, who: Who, cmd: ParsedCommand, ask: str, question: str) -> Reply:
    with session_scope(deps.sessions) as session:
        conversation.set_state(
            session,
            who.user_id,
            conversation.AWAIT_NLP,
            payload={"cmd": cmd.model_dump(mode="json"), "ask": ask},
        )
    return Reply(question)


def _hour_question(cmd: ParsedCommand) -> str:
    hour, minute = cmd.ambiguous_hour, cmd.ambiguous_minute
    return f"¿A las {hour}:{minute:02d} de la mañana o a las {hour + 12}:{minute:02d}?"


async def _create(deps: Deps, who: Who, cmd: ParsedCommand, now: datetime) -> Reply:
    # Datos ambiguos o faltantes: se pregunta antes de crear.
    if cmd.ambiguous_hour is not None:
        return _ask(deps, who, cmd, "hour", _hour_question(cmd))
    if not cmd.title:
        return _ask(deps, who, cmd, "title", "¿Qué querés que te recuerde?")
    if cmd.day is None:
        return _ask(deps, who, cmd, "date", "¿Qué día?")
    if cmd.at is None and not cmd.all_day:
        return _ask(
            deps, who, cmd, "time",
            "¿A qué hora querés que te avise?\nSi es para todo el día, decime «todo el día».",
        )  # fmt: skip

    _clear(deps, who)
    # Un evento por horario: "a las 11 am y 11 pm" son dos recordatorios.
    slots = [(cmd.day, None if cmd.all_day else cmd.at)]
    if not cmd.all_day:
        slots += [(day or cmd.day, at) for day, at in zip(cmd.extra_days, cmd.extra_times)]
    created: list[tuple[int, EventView]] = []
    problems: list[str] = []
    google_failed = False
    for day, at in slots:
        label = f"El de las {at:%H:%M}: " if len(slots) > 1 and at else ""
        try:
            new_id, new_view = await event_service.create_event(
                deps,
                who.tg_user_id,
                cmd.title,
                day,
                at,
                owner_user_id=None if cmd.for_others else who.user_id,
                rrule=cmd.rrule,
            )
        except EventInputError as exc:
            problems.append(f"{label}{exc}")
            continue
        except CalendarError as exc:
            log.warning("nlp_create_failed", error=type(exc).__name__)
            google_failed = True
            problems.append(f"{label}{exc}")
            continue
        problems += _apply_notify(deps, who, new_id, cmd.notify, inherit=False)
        created.append((new_id, new_view))
    problems = list(dict.fromkeys(problems))
    if not created:
        header = "No pude crear el recordatorio.\n" if google_failed else ""
        return Reply(header + "\n".join(problems))
    event_id, view = created[0]
    _remember(deps, who, event_id)

    if len(created) > 1:
        tz = deps.settings.tz
        lines = [f"✅ Se crearon {len(created)} recordatorios", view.title]
        lines += [f"• {when_text(v, tz)}" for _, v in created]
        if cmd.recurrence_label:
            lines.append(f"Se repiten: {cmd.recurrence_label}")
        lines.append(f"Calendario: {deps.settings.google_calendar_name}")
        lines += ["", "Avisos (en cada horario)"] + _notice_lines(deps, who, event_id)
        lines += [f"⚠️ {p}" for p in problems]
        return Reply("\n".join(lines))

    lines = ["✅ Recordatorio creado", view.title, f"Fecha: {when_text(view, deps.settings.tz)}"]
    if cmd.recurrence_label:
        lines.append(f"Se repite: {cmd.recurrence_label}")
    lines.append(f"Calendario: {deps.settings.google_calendar_name}")
    lines += ["", "Avisos"] + _notice_lines(deps, who, event_id)
    lines += [f"⚠️ {p}" for p in problems]
    asked_for_self = any(c.include_self and c.offsets for c in cmd.notify)
    with session_scope(deps.sessions) as session:
        people = rules.participant_choices(session, event_id, who.user_id)
    if people:
        lines += ["", "¿A quién más le aviso?"]
        return Reply("\n".join(lines), creation_keyboard(event_id, people, not asked_for_self))
    if asked_for_self:
        return Reply("\n".join(lines))
    lines += ["", "¿Querés agregar otro aviso?"]
    return Reply("\n".join(lines), reminder_offer_keyboard(event_id))


def _fill_draft(cmd: ParsedCommand, ask: str, answer: str, now: datetime) -> str | None:
    """Completa el borrador con la respuesta. Devuelve un texto si no se entendio."""
    answer = " ".join(answer.split())
    plain = normalize(answer)
    if ask == "title":
        if not answer or len(answer) > event_service.MAX_TITLE:
            return "Decime en pocas palabras qué querés que te recuerde."
        cmd.title = answer[0].upper() + answer[1:]
        return None
    if ask == "date":
        relative = natural.find_relative(answer, now)
        hit = natural.find_date(answer, now.date())
        if relative and relative.day:
            cmd.day = relative.day
        elif hit:
            cmd.day = hit.day
        else:
            return "No entendí el día. Por ejemplo: «mañana», «el viernes», «25/11»."
        _take_time(cmd, natural.blank(answer, hit.span) if hit else answer)
        return None
    if ask == "hour":
        hour = cmd.ambiguous_hour
        number = re.fullmatch(r"(?:a\s+las?\s+)?(\d{1,2})(?:[:.]\d{2})?(?:\s*hs?)?", plain)
        if re.search(r"\b(tarde|noche|pm)\b", plain) or (number and int(number[1]) == hour + 12):
            hour += 12
        elif not (
            re.search(r"\b(manana|madrugada|am)\b", plain) or (number and int(number[1]) == hour)
        ):
            return f"No entendí. {_hour_question(cmd)}"
        cmd.at, cmd.ambiguous_hour = time(hour, cmd.ambiguous_minute), None
        return None
    # ask == "time"
    if natural.ALL_DAY.search(answer):
        cmd.all_day = True
        return None
    if not _take_time(cmd, answer):
        bare = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?", plain)
        if not bare or int(bare[1]) > 23 or int(bare[2] or 0) > 59:
            return "No entendí la hora. Por ejemplo: «a las 15», «9:30» o «todo el día»."
        hour, minute = int(bare[1]), int(bare[2] or 0)
        if 1 <= hour <= 6 and not bare[1].startswith("0"):
            cmd.ambiguous_hour, cmd.ambiguous_minute = hour, minute
        else:
            cmd.at = time(hour, minute)
    return None


def _take_time(cmd: ParsedCommand, text: str) -> bool:
    hit = natural.find_time(text)
    if hit is None:
        return False
    cmd.at, cmd.ambiguous_hour, cmd.ambiguous_minute = hit.at, hit.ambiguous_hour, hit.minute
    return True


# ----------------------------- avisos -----------------------------


def _offset_label(deps: Deps, offset: int, all_day: bool) -> str:
    return rules.describe_offset(offset, all_day, deps.settings)


def _notice_lines(deps: Deps, who: Who, event_id: int) -> list[str]:
    """'• Vos: 30 minutos antes, en el momento del evento' por cada usuario."""
    lines = []
    with session_scope(deps.sessions) as session:
        event = session.get(CalendarEvent, event_id)
        for user in active_users(session):
            offsets = [r.offset_seconds for r in rules.list_rules(session, event_id, user.id)]
            if not offsets:
                continue
            name = "Vos" if user.id == who.user_id else user.alias
            labels = ", ".join(
                _offset_label(deps, o, event.all_day) for o in sorted(offsets, reverse=True)
            )
            lines.append(f"• {name}: {labels}")
    return lines or ["• Ninguno"]


def _split_names(session, text: str) -> tuple[list[User], list[str]]:
    """Nombres escritos sin coma: 'juan pedro' -> Juan y Pedro.
    Prueba primero los nombres mas largos ('Juan Pablo') y despues palabra por palabra."""
    words = text.split()
    found: list[User] = []
    missing: list[str] = []
    start = 0
    while start < len(words):
        for end in range(len(words), start, -1):
            user = find_by_alias(session, " ".join(words[start:end]))
            if user is not None:
                found.append(user)
                start = end
                break
        else:
            missing.append(words[start])
            start += 1
    if missing and not found:
        missing = [text]  # nada coincidio: se informa tal como se escribio
    return found, missing


def _apply_notify(
    deps: Deps, who: Who, event_id: int, clauses: list[NotifyClause], inherit: bool
) -> list[str]:
    """Crea las reglas pedidas. Devuelve los problemas para informar.
    inherit: si no se dijo anticipacion, copiar las del administrador."""
    problems: list[str] = []
    now = utcnow()
    with session_scope(deps.sessions) as session:
        event = session.get(CalendarEvent, event_id)
        own = [r.offset_seconds for r in rules.list_rules(session, event_id, who.user_id)]
        for clause in clauses:
            targets: dict[int, User] = {}
            if clause.include_self:
                targets[who.user_id] = session.get(User, who.user_id)
            others = [u for u in active_users(session) if u.id != who.user_id]
            if clause.everyone:
                targets.update({u.id: u for u in others})
                targets.setdefault(who.user_id, session.get(User, who.user_id))
            if clause.both:
                if len(others) == 1:
                    targets[others[0].id] = others[0]
                else:
                    problems.append("No sé a quiénes te referís con «los dos»: nombralos.")
            for name in clause.names:
                found, missing = _split_names(session, name)
                for user in found:
                    targets[user.id] = user
                for word in missing:
                    problems.append(
                        f"«{word}» no está registrado. Para sumarlo: /invitar {word}"
                    )
            offsets = clause.offsets or (
                own if inherit and own else rules.defaults_for(session, event, deps.settings) or [0]
            )
            for user in targets.values():
                for offset in offsets:
                    rule = rules.add_rule(session, event, user.id, offset, deps.settings, now)
                    if rule is None:
                        problems.append(
                            f"El aviso «{format_offset(offset)}» ya quedaría en el pasado."
                        )
                    elif user.id != who.user_id:
                        rules.ensure_recipient(session, event_id, user.id)
    return list(dict.fromkeys(problems))


def _add_reminders(deps: Deps, who: Who, cmd: ParsedCommand, context_id: int | None) -> Reply:
    if context_id is None:
        return Reply(
            "¿Para qué evento? Abrilo desde /pendientes y tocá «Avisos», "
            "o decímelo junto con el recordatorio nuevo."
        )
    try:
        row = event_service.load_row(deps, context_id)
    except EventNotFound:
        _clear(deps, who)
        return Reply("Ese evento ya no existe en el calendario.")
    problems = _apply_notify(deps, who, context_id, cmd.notify, inherit=True)
    _remember(deps, who, context_id)
    lines = [f"✅ Avisos de «{row.title}»"] + _notice_lines(deps, who, context_id)
    lines += [f"⚠️ {p}" for p in problems]
    return Reply("\n".join(lines))


# ----------------------------- consultar -----------------------------


async def _query(deps: Deps, cmd: ParsedCommand) -> Reply:
    tz = deps.settings.tz
    start = datetime.combine(cmd.range_start, time.min, tzinfo=tz)
    end = datetime.combine(cmd.range_end, time.min, tzinfo=tz)
    try:
        items = await event_service.list_events(deps, start, end)
    except CalendarError as exc:
        return Reply(f"No pude consultar el calendario.\n{exc}")
    text = format_agenda(cmd.range_label or "Agenda", [view for _, view in items], tz)
    return Reply(text[:4000])


# ----------------------------- buscar un evento -----------------------------


def _matches(keyword: str, token: str) -> bool:
    """'renovacion' coincide con 'renovar' (misma raiz de 5 letras)."""
    if len(keyword) < 5 or len(token) < 5:
        return keyword == token
    return keyword[:5] == token[:5]


async def _find(
    deps: Deps, keywords: list[str], filter_day: date | None, now: datetime
) -> list[tuple[int, EventView, float]]:
    tz = deps.settings.tz
    if filter_day is not None:
        start = datetime.combine(filter_day, time.min, tzinfo=tz)
        end = start + timedelta(days=1)
    else:
        start, end = now, now + timedelta(days=SEARCH_DAYS)
    items = await event_service.list_events(deps, start, end)

    scored: list[tuple[int, EventView, float]] = []
    seen_series: set[str] = set()
    for event_id, view in items:
        if view.recurring_event_id:  # una sola fecha por serie: la mas cercana
            if view.recurring_event_id in seen_series:
                continue
            seen_series.add(view.recurring_event_id)
        if keywords:
            tokens = re.findall(r"[a-z0-9]+", normalize(view.title))
            hits = sum(any(_matches(k, t) for t in tokens) for k in keywords)
            score = hits / len(keywords)
        else:
            score = 1.0
        if score > 0:
            scored.append((event_id, view, score))
    if not scored:
        return []
    best = max(score for _, _, score in scored)
    return [item for item in scored if item[2] == best][:MAX_OPTIONS]


async def _candidates(
    deps: Deps, cmd: ParsedCommand, context_id: int | None, now: datetime
) -> list[tuple[int, EventView, float]] | Reply:
    """Eventos a los que se refiere el pedido, o una respuesta si no hay."""
    if cmd.keywords or cmd.filter_day:
        found = await _find(deps, cmd.keywords, cmd.filter_day, now)
        if not found:
            what = " ".join(cmd.keywords) or f"el {cmd.filter_day:%d/%m}"
            return Reply(f"No encontré ningún recordatorio que coincida con «{what}».")
        return found
    if context_id is None:
        return Reply("¿De qué recordatorio hablamos? Nombralo, o elegilo en /pendientes.")
    return [(context_id, await event_service.fetch_event(deps, context_id), 1.0)]


def _options(deps: Deps, found: list, action: str) -> InlineKeyboardMarkup:
    tz = deps.settings.tz
    labels = []
    for event_id, view, _score in found:
        local = view.start_utc.astimezone(tz)
        when = f"{local:%d/%m}" if view.all_day else f"{local:%d/%m %H:%M}"
        label = f"{when} {view.title}"
        if view.recurring_event_id:
            label = label[:32] + " (serie)"
        labels.append((event_id, label))
    return event_list_keyboard(labels, action)


# ----------------------------- cambiar -----------------------------


async def _reschedule(
    deps: Deps, who: Who, cmd: ParsedCommand, context_id: int | None, now: datetime
) -> Reply:
    if cmd.ambiguous_hour is not None:
        return Reply(f"{_hour_question(cmd)}\nRepetime el pedido con la hora completa.")
    if cmd.day is None and cmd.at is None and not cmd.all_day:
        return Reply("¿Para cuándo lo paso? Decime la nueva fecha u hora.")
    try:
        found = await _candidates(deps, cmd, context_id, now)
        if isinstance(found, Reply):
            return found
        if len(found) == 1 and found[0][2] == 1.0:
            return await _move(deps, who, found[0][0], found[0][1], cmd.day, cmd.at, cmd.all_day)
    except EventNotFound:
        return Reply("Ese evento ya no existe en el calendario.")
    except CalendarError as exc:
        return Reply(f"No pude consultar el calendario.\n{exc}")

    # Varias coincidencias, o una dudosa: decide el usuario.
    with session_scope(deps.sessions) as session:
        conversation.set_state(
            session,
            who.user_id,
            conversation.AWAIT_PICK,
            payload={
                "day": cmd.day.isoformat() if cmd.day else None,
                "at": cmd.at.isoformat() if cmd.at else None,
                "all_day": cmd.all_day,
            },
        )
    question = "¿Es este el que querés cambiar?" if len(found) == 1 else "Encontré varios. ¿Cuál cambio?"
    return Reply(question, _options(deps, found, "pk"))


async def _move(
    deps: Deps,
    who: Who,
    event_id: int,
    current: EventView,
    day: date | None,
    at: time | None,
    all_day: bool,
) -> Reply:
    """Aplica el cambio. Lo que no se dijo (dia u hora) se conserva."""
    tz = deps.settings.tz
    local = current.start_utc.astimezone(tz)
    new_day = day or local.date()
    if all_day or (at is None and current.all_day):
        new_at = None
    else:
        new_at = at or local.time().replace(second=0, microsecond=0)
    try:
        view = await event_service.reschedule_event(deps, who.tg_user_id, event_id, new_day, new_at)
    except EventInputError as exc:
        return Reply(str(exc))
    except EventNotFound:
        return Reply("Ese evento ya no existe en el calendario.")
    except CalendarError as exc:
        return Reply(f"No pude guardar el cambio.\n{exc}")
    _remember(deps, who, event_id)
    return Reply(
        "✅ Recordatorio actualizado\n"
        + event_card(view, tz, deps.settings.google_calendar_name)
        + f"\nAntes: {when_text(current, tz)}"
    )


async def apply_pick(deps: Deps, who: Who, event_id: int) -> Reply:
    """El usuario eligio un evento de la lista para aplicar el cambio pendiente."""
    with session_scope(deps.sessions) as session:
        state = conversation.get_state(session, who.user_id)
        payload = dict(state.payload or {}) if state and state.kind == conversation.AWAIT_PICK else None
    if payload is None:
        return Reply("Ese pedido ya venció. Decímelo de nuevo.")
    try:
        current = await event_service.fetch_event(deps, event_id)
    except EventNotFound:
        return Reply("Ese evento ya no existe en el calendario.")
    except CalendarError as exc:
        return Reply(f"No pude consultar el calendario.\n{exc}")
    return await _move(
        deps,
        who,
        event_id,
        current,
        date.fromisoformat(payload["day"]) if payload.get("day") else None,
        time.fromisoformat(payload["at"]) if payload.get("at") else None,
        bool(payload.get("all_day")),
    )


# ----------------------------- cancelar -----------------------------


async def _delete(deps: Deps, cmd: ParsedCommand, context_id: int | None, now: datetime) -> Reply:
    if not cmd.keywords and cmd.filter_day is None and not (cmd.pronoun and context_id):
        # "Quiero eliminar un evento": se muestra la lista para elegir.
        try:
            items = await event_service.upcoming(deps, 30)
        except CalendarError as exc:
            return Reply(f"No pude consultar el calendario.\n{exc}")
        if not items:
            return Reply("No hay recordatorios próximos para eliminar.")
        labels = choice_labels(items[:MAX_LIST], deps.settings.tz)
        return Reply("¿Cuál querés eliminar?", event_list_keyboard(labels, "del"))
    try:
        found = await _candidates(deps, cmd, context_id, now)
    except EventNotFound:
        return Reply("Ese evento ya no existe en el calendario.")
    except CalendarError as exc:
        return Reply(f"No pude consultar el calendario.\n{exc}")
    if isinstance(found, Reply):
        return found
    if len(found) == 1:
        event_id, view, _score = found[0]
        card = event_card(view, deps.settings.tz, deps.settings.google_calendar_name)
        recurring = bool(view.recurring_event_id or view.rrule)
        question = (
            "Este recordatorio se repite. ¿Qué elimino?"
            if recurring
            else "¿Eliminar este recordatorio?"
        )
        return Reply(
            f"{question}\n\n{card}\n\nNo se puede deshacer.",
            confirm_delete_keyboard(event_id, recurring),
        )
    return Reply("Encontré varios. ¿Cuál querés eliminar?", _options(deps, found, "del"))
