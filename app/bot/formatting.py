"""Textos para mostrar al usuario. Sin depender del locale del sistema."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.gcal.events import EventView

WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def day_label(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()].capitalize()} {day:%d/%m}"


def event_line(event: EventView, tz: ZoneInfo) -> str:
    if event.all_day:
        return f"• Todo el día — {event.title}"
    local: datetime = event.start_utc.astimezone(tz)
    return f"• {local:%H:%M} — {event.title}"


def format_agenda(title: str, events: list[EventView], tz: ZoneInfo) -> str:
    if not events:
        return f"📅 {title}\nNo hay nada agendado."
    lines = [f"📅 {title}"]
    current: date | None = None
    for event in events:
        day = event.start_utc.astimezone(tz).date()
        if day != current:
            current = day
            lines.append(f"\n{day_label(day)}")
        lines.append(event_line(event, tz))
    return "\n".join(lines)


def when_text(event: EventView, tz: ZoneInfo) -> str:
    local = event.start_utc.astimezone(tz)
    day = f"{WEEKDAYS[local.weekday()]} {local:%d/%m/%Y}"
    return f"{day} (todo el día)" if event.all_day else f"{day}, {local:%H:%M}"


def event_card(event: EventView, tz: ZoneInfo, calendar_name: str) -> str:
    lines = [event.title, f"Fecha: {when_text(event, tz)}", f"Calendario: {calendar_name}"]
    if event.recurring_event_id:
        lines.append(
            "Se repite. Cambiar fecha o título afecta solo a esta fecha; "
            "los avisos valen para toda la serie."
        )
    return "\n".join(lines)


SERIES_TAG = " (serie)"


def choice_labels(items, tz: ZoneInfo, max_label: int = 40) -> list[tuple[int, str]]:
    """Etiquetas de botones: '25/11 15:00 — Titulo', con '(serie)' si se repite."""
    labels = []
    for event_id, view in items:
        local = view.start_utc.astimezone(tz)
        label = f"{local:%d/%m} {event_line(view, tz)[2:]}"
        if view.recurring_event_id:
            label = label[: max_label - len(SERIES_TAG)] + SERIES_TAG
        labels.append((event_id, label[:max_label]))
    return labels
