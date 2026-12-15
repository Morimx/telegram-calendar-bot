"""Interprete por reglas: texto libre -> ParsedCommand.

No toca la base ni el calendario. Para sumar mas adelante un modelo local
(Ollama u otro) alcanza con otra clase que cumpla `Interpreter`.
"""

import re
import unicodedata
from datetime import datetime, timedelta
from typing import Protocol

from app.nlp import natural
from app.nlp.typos import fix_typos
from app.nlp.schemas import Intent, NotifyClause, ParsedCommand

I = re.IGNORECASE


class Interpreter(Protocol):
    def interpret(self, text: str, now: datetime) -> ParsedCommand: ...


NOTIFY_VERB = re.compile(
    r"\b(?:y\s+)?(?P<verb>avis[aá]me|record[aá]me|avis[aá]les|avis[aá]le|avis[aá]nos"
    r"|notific[aá]le|record[aá]le)\b",
    I,
)
SELF_VERBS = ("avisame", "recordame")
# "Recordale a mama manana a las 10 ...": crear un recordatorio para otra persona.
RE_FOR_OTHERS = re.compile(
    r"^\W*(?:por\s+favor\s+)?(?:record[aá]les?|avis[aá]les?|agend[aá]les?|anot[aá]les?)"
    r"\s+a\s+(?P<names>[^\W\d_]+(?:\s+(?:y|e)\s+[^\W\d_]+)*)\s+(?P<rest>.+)$",
    I,
)
START = r"^\W*(?:por\s+favor,?\s+)?(?:y\s+)?"
# Pedido cortes ("quiero / podes ...") + verbo en cualquier forma comun:
# elimina, eliminá, eliminame, eliminalo, elimínalo, eliminar, eliminarlo.
POLITE = r"(?:(?:quiero|quisiera|necesito|hay\s+que|me\s+pod[eé]s|pod[eé]s|pod[ií]as)\s+)?"
RE_DELETE = re.compile(
    START
    + POLITE
    + r"(?P<root>can[cs][eé]l|el[ie]m[ií]n|b[oó]rr|an[uú]l|s[aá]c|q[uü]?[ií]t)"
    + r"(?:(?P<inf>ar)|[aá])(?:me)?(?P<pron>l[oa]s?)?\b",
    I,
)
RE_MOVE = re.compile(
    START
    + POLITE
    + r"(pas[aá]|mov[eé]|mu[eé]v[ea]|cambi[aá]|reprogram[aá]|posterg[aá]|adelant[aá]|atras[aá])"
    + r"(?:me)?(?:l[oa]s?)?\b",
    I,
)
RE_QUERY = re.compile(
    START + r"(?:¿\s*)?(qu[eé]\s+(?:tengo|hay|tenemos|ten[eé]s)|mostr[aá]me|cu[aá]les\s+son|list[aá]me"
    r"|ver\s+(?:la\s+)?agenda|agenda\s+de)\b",
    I,
)
RE_BARE_QUERY = re.compile(
    r"\W*(?:mis\s+|ver\s+|ver\s+mis\s+|mostrame\s+|la\s+)?"
    r"(?:pendientes?|agenda|recordatorios|eventos)(?:\s+de\s+(?:hoy|ma[ñn]ana|esta\s+semana|la\s+semana))?\W*",
    I,
)
RE_DECLINE = re.compile(
    r"^\W*(no|nop|no[,\s]+gracias|no[,\s]+hace\s+falta|as[ií]\s+est[aá]\s+bien|est[aá]\s+bien\s+as[ií])\W*$", I
)
RE_AFFIRM_LEAD = re.compile(r"^\W*(s[ií]|dale|ok|bueno|claro|por\s+favor)\b[\s,.:;!]*", I)
CREATE_VERBS = re.compile(
    r"\b(acord[aá]me|recu[eé]rd[aá]me|record[aá]rme|record[aá]me|agend[aá]me|agend[aá]|anot[aá]me|anot[aá]|avis[aá]me|program[aá]me|program[aá])\b", I
)
FILLER = re.compile(r"\b(tengo|hay|por\s+favor)\b", I)
ALL_DAY_HINT = re.compile(r"\b(vence|vencen|vencimiento|cumplea[ñn]os|aniversario|feriado)\b", I)
LEADING = re.compile(r"^(?:(?:que|de|un|una|y|a)\b|[,.;:\-\s])+", I)
TRAILING = re.compile(r"(?:\s+(?:y|a|de|el|la|para|que)|[\s,.;:\-¿?¡!])+$", I)
STOPWORDS = {
    "el", "la", "los", "las", "de", "del", "al", "a", "un", "una", "y", "que", "para", "por",
    "con", "en", "mi", "me", "lo", "evento", "recordatorio", "horario", "hora", "fecha", "dia",
    "favor", "es", "se",
}  # fmt: skip
QUERY_WORDS = {
    "tengo", "hay", "tenemos", "tenes", "pendiente", "pendientes", "mostrame", "cuales",
    "son", "listame", "ver", "agenda", "agendado", "programado", "semana", "mes", "esta",
    "este", "viene", "proxima", "proximo",
}  # fmt: skip


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _keywords(text: str, extra_stop: set[str] = frozenset()) -> list[str]:
    words = re.findall(r"[a-z0-9]+", normalize(text))
    return [w for w in words if w not in STOPWORDS and w not in extra_stop and len(w) > 1]


def _clean_title(text: str) -> str | None:
    text = CREATE_VERBS.sub(" ", text)
    text = FILLER.sub(" ", text)
    text = " ".join(text.split())
    previous = None
    while previous != text:  # "que tengo que llamar" -> "llamar"
        previous = text
        text = LEADING.sub("", text)
        text = TRAILING.sub("", text)
    if not text:
        return None
    return text[0].upper() + text[1:]


def _cut(text: str, spans: list[natural.Span]) -> str:
    for span in spans:
        text = natural.blank(text, span)
    return text


def split_notifications(text: str) -> tuple[str, list[NotifyClause]]:
    """Separa las partes de aviso ('avisame 30 min antes y avisale a Leo')
    del resto de la frase."""
    starts = [(m.start(), m.end(), normalize(m.group("verb"))) for m in NOTIFY_VERB.finditer(text)]
    if not starts:
        return text, []
    main = text[: starts[0][0]]
    clauses: list[NotifyClause] = []
    for index, (begin, verb_end, verb) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
        body = text[verb_end:end]
        offsets, spans = natural.find_offsets(body)
        is_self = verb in SELF_VERBS
        also = re.search(r"\btambi[eé]n\b", body, I) is not None
        if is_self and not offsets and not also:
            # "Avisame mañana a las 10 que..." es crear, no una regla de aviso.
            main += " " + text[begin:end]
            continue
        clause = NotifyClause(include_self=is_self or verb == "avisanos", offsets=offsets)
        _read_names(_cut(body, spans), clause)
        clauses.append(clause)
    # Quien no trae anticipacion hereda la de la parte vecina:
    # "avisame 30 minutos antes y avisale también a Juan".
    for index, clause in enumerate(clauses):
        if not clause.offsets:
            donors = clauses[:index][::-1] + clauses[index + 1 :]
            clause.offsets = next((list(c.offsets) for c in donors if c.offsets), [])
    return main, clauses


def _read_names(body: str, clause: NotifyClause) -> None:
    body = re.sub(r"\b(tambi[eé]n|por\s+favor|antes)\b", " ", body, flags=I)
    match = re.search(r"\ba\s+(.+)", body, I | re.S)
    if not match:
        return
    for part in re.split(r"\s*,\s*|\s+y\s+|\s+e\s+", match[1]):
        name = re.sub(r"^(?:a\s+)+", "", part.strip(" .;:!?¿¡"), flags=I).strip()
        plain = normalize(name)
        if plain in ("todos", "todas", "todo el mundo"):
            clause.everyone = True
        elif plain in ("los dos", "ambos", "las dos"):
            clause.both = True
        elif plain in ("mi", "nosotros", ""):
            if plain:
                clause.include_self = True
        elif len(name) <= 32 and re.fullmatch(r"[^\W\d_][\w .'-]*", name):
            clause.names.append(name)


RE_MORE_TIME = re.compile(r"\s*(?:y|e)\s+(?:a\s+las?\s+)?(?=\d)", I)
MAX_TIMES = 6


def _more_times(work: str, end: int, cmd: ParsedCommand) -> str:
    """'a las 11 am y 11 pm', 'a las 9 y a las 21': horarios extra pegados al
    primero con 'y'. Una hora ambigua (1 a 6 sin am/pm) no se toma como extra."""
    while len(cmd.extra_times) < MAX_TIMES - 1:
        more = RE_MORE_TIME.match(work, end)
        if not more:
            break
        prefix = "a las "
        extra = natural.find_time(prefix + work[more.end():])
        if extra is None or extra.at is None or extra.span[0] != 0:
            break
        stop = more.end() + extra.span[1] - len(prefix)
        if extra.at != cmd.at and extra.at not in cmd.extra_times:
            cmd.extra_times.append(extra.at)
        work = natural.blank(work, (more.start(), stop))
        end = stop
    return work


def _is_new_reminder(text: str, now: datetime) -> bool:
    """Lo que sigue a "recordale a X" es algo para recordar (con o sin fecha),
    no solo una anticipacion para un evento anterior ("30 minutos antes")."""
    if _has_when(text, now):
        return True
    _offsets, spans = natural.find_offsets(text)
    rest = re.sub(r"\btambi[eé]n\b", " ", _cut(text, spans), flags=I)
    return bool(_keywords(rest))


def _has_when(text: str, now: datetime) -> bool:
    """Tiene fecha, hora o repeticion."""
    return any(
        (
            natural.find_date(text, now.date()),
            natural.find_time(text),
            natural.find_relative(text, now),
            natural.find_recurrence(text),
        )
    )


def _plain_root(root: str) -> str:
    return normalize(root).replace("u", "") if root.lower().startswith("q") else normalize(root)


class RuleBasedInterpreter:
    def interpret(self, text: str, now: datetime) -> ParsedCommand:
        text = fix_typos(" ".join(text.split()))
        today = now.date()
        if RE_DECLINE.match(text):
            return ParsedCommand(intent=Intent.DECLINE)

        others = RE_FOR_OTHERS.match(text)
        if others and _is_new_reminder(others.group("rest"), now):
            rest_main, rest_clauses = split_notifications(others.group("rest"))
            names = re.split(r"\s+(?:y|e)\s+", others.group("names"), flags=I)
            clause = NotifyClause(names=names)
            # "...avisale 1 hora antes" sin nombre: es para las mismas personas.
            for extra in list(rest_clauses):
                if not (extra.names or extra.include_self or extra.everyone or extra.both):
                    clause.offsets += [o for o in extra.offsets if o not in clause.offsets]
                    rest_clauses.remove(extra)
            cmd = self._create(rest_main, now, [clause] + rest_clauses)
            if cmd.intent is not Intent.CREATE:
                # Sin fecha: el asistente la pregunta ("¿Qué día?").
                cmd = ParsedCommand(
                    intent=Intent.CREATE,
                    title=_clean_title(rest_main),
                    notify=[clause] + rest_clauses,
                )
            if cmd.intent is Intent.CREATE:
                cmd.for_others = True
                return cmd

        main, clauses = split_notifications(text)

        if (
            RE_QUERY.search(main)
            or re.search(r"\bpendientes?\b.*\?", main, I)
            or RE_BARE_QUERY.fullmatch(main)
        ):
            return self._query(main, today)
        delete = RE_DELETE.search(main)
        # "Cancelar la suscripcion mañana a las 10" (infinitivo con hora) es un
        # recordatorio para hacer algo, no un pedido de borrar.
        # "Sacá turno el viernes a las 10" tambien: sacar/quitar con hora es crear.
        soft = _plain_root(delete.group("root")).startswith(("sac", "qit", "quit")) if delete else False
        if delete and not ((delete.group("inf") or soft) and natural.find_time(main)):
            cmd = self._target(Intent.DELETE, main[delete.end():], now, clauses)
            cmd.pronoun = bool(delete.group("pron"))
            return cmd
        if RE_MOVE.search(main):
            return self._target(Intent.RESCHEDULE, RE_MOVE.sub(" ", main, count=1), now, clauses)

        # Solo avisos, o "si, una hora antes": se refiere a un evento anterior.
        rest = RE_AFFIRM_LEAD.sub("", main)
        affirm = rest != main
        offsets, spans = natural.find_offsets(rest)
        if offsets and not _keywords(_cut(rest, spans)):
            clauses = [NotifyClause(include_self=True, offsets=offsets)] + clauses
            rest = ""
        if not _keywords(rest):
            if clauses:
                return ParsedCommand(intent=Intent.ADD_REMINDER, notify=clauses)
            return ParsedCommand(intent=Intent.AFFIRM if affirm else Intent.UNKNOWN)

        return self._create(main, now, clauses)

    # --- crear ---

    def _create(self, main: str, now: datetime, clauses: list[NotifyClause]) -> ParsedCommand:
        today = now.date()
        cmd = ParsedCommand(intent=Intent.CREATE, notify=clauses)
        work = main

        recurrence = natural.find_recurrence(work)
        if recurrence:
            work = natural.blank(work, recurrence.span)
            cmd.rrule, cmd.recurrence_label = recurrence.rrule, recurrence.label

        relative = natural.find_relative(work, now)
        if relative:
            work = natural.blank(work, relative.span)
            if relative.moment:
                cmd.moment = relative.moment
                cmd.day, cmd.at = relative.moment.date(), relative.moment.time()
            else:
                cmd.day = relative.day

        if cmd.day is None:
            hit = natural.find_date(work, today)
            if hit:
                work = natural.blank(work, hit.span)
                cmd.day = hit.day

        all_day = natural.ALL_DAY.search(work)
        if all_day:
            work = natural.blank(work, all_day.span())
            cmd.all_day = True
        elif cmd.at is None:
            hit = natural.find_time(work)
            if hit:
                work = natural.blank(work, hit.span)
                cmd.at = hit.at
                cmd.ambiguous_hour, cmd.ambiguous_minute = hit.ambiguous_hour, hit.minute
                if cmd.at is not None:
                    work = _more_times(work, hit.span[1], cmd)

        day_from_recurrence = bool(recurrence and recurrence.kind != "yearly" and cmd.day is None)
        if day_from_recurrence:
            cmd.day = natural.first_occurrence(recurrence, now, cmd.at)
        # Cada horario extra arranca en su primera fecha posible (11 am ya
        # paso hoy pero 11 pm no: uno empieza mañana y el otro hoy).
        cmd.extra_days = [
            natural.first_occurrence(recurrence, now, extra) if day_from_recurrence else cmd.day
            for extra in cmd.extra_times
        ]
        # "El 25 vence la licencia": sin hora es un evento de dia completo.
        if cmd.at is None and cmd.ambiguous_hour is None and ALL_DAY_HINT.search(main):
            cmd.all_day = True

        cmd.title = _clean_title(work)
        if not any([cmd.day, cmd.at, cmd.rrule, cmd.all_day, cmd.ambiguous_hour]) and not (
            CREATE_VERBS.search(main)
        ):
            return ParsedCommand(intent=Intent.UNKNOWN)
        return cmd

    # --- cambiar / cancelar ---

    def _target(
        self, intent: Intent, main: str, now: datetime, clauses: list[NotifyClause]
    ) -> ParsedCommand:
        cmd = ParsedCommand(intent=intent, notify=clauses)
        hits, work = natural.find_dates(main, now.date())
        for hit in hits:
            is_filter = hit.prefix in ("del", "de") or intent is Intent.DELETE
            if is_filter and cmd.filter_day is None:
                cmd.filter_day = hit.day
            elif cmd.day is None:
                cmd.day = hit.day
        if intent is Intent.RESCHEDULE:
            relative = natural.find_relative(work, now)
            if relative and relative.moment:
                work = natural.blank(work, relative.span)
                cmd.day, cmd.at = relative.moment.date(), relative.moment.time()
            all_day = natural.ALL_DAY.search(work)
            if all_day:
                work = natural.blank(work, all_day.span())
                cmd.all_day = True
            hit = natural.find_time(work)
            if hit and cmd.at is None:
                work = natural.blank(work, hit.span)
                cmd.at = hit.at
                cmd.ambiguous_hour, cmd.ambiguous_minute = hit.ambiguous_hour, hit.minute
        cmd.keywords = _keywords(work)
        return cmd

    # --- consultar ---

    def _query(self, main: str, today) -> ParsedCommand:
        cmd = ParsedCommand(intent=Intent.QUERY)
        plain = normalize(main)
        monday = today - timedelta(days=today.weekday())
        if re.search(r"\b(semana que viene|proxima semana|semana proxima)\b", plain):
            cmd.range_start = monday + timedelta(days=7)
            cmd.range_end = cmd.range_start + timedelta(days=7)
            cmd.range_label = "La semana que viene"
        elif re.search(r"\b(esta semana|la semana|semana)\b", plain):
            cmd.range_start, cmd.range_end = today, monday + timedelta(days=7)
            cmd.range_label = "Esta semana"
        elif re.search(r"\b(este mes|el mes)\b", plain):
            first_next = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            cmd.range_start, cmd.range_end, cmd.range_label = today, first_next, "Este mes"
        else:
            hit = natural.find_date(main, today)
            if hit:
                cmd.range_start, cmd.range_end = hit.day, hit.day + timedelta(days=1)
                label = {0: "Hoy", 1: "Mañana"}.get((hit.day - today).days)
                cmd.range_label = label or f"{hit.day:%d/%m}"
            else:
                cmd.range_start, cmd.range_end = today, today + timedelta(days=30)
                cmd.range_label = "Próximos 30 días"
        return cmd
