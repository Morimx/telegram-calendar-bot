"""Vista de un evento de Google Calendar, con instantes en UTC."""

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class EventView:
    google_event_id: str
    title: str
    start_utc: datetime
    end_utc: datetime
    all_day: bool
    recurring_event_id: str | None
    html_link: str | None
    status: str
    description: str | None = None
    etag: str | None = None
    rrule: str | None = None  # solo en la serie (evento maestro)


def _parse_when(when: dict[str, Any], tz: ZoneInfo) -> tuple[datetime, bool]:
    if "dateTime" in when:
        moment = datetime.fromisoformat(when["dateTime"].replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZoneInfo(when.get("timeZone") or tz.key))
        return moment.astimezone(timezone.utc), False
    # Dia completo: Google manda solo la fecha. Se ancla a la medianoche local.
    day = date.fromisoformat(when["date"])
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc), True


def parse_event(raw: dict[str, Any], tz: ZoneInfo) -> EventView:
    start_utc, all_day = _parse_when(raw["start"], tz)
    end_utc, _ = _parse_when(raw.get("end") or raw["start"], tz)
    return EventView(
        google_event_id=raw["id"],
        title=(raw.get("summary") or "").strip() or "(sin título)",
        start_utc=start_utc,
        end_utc=end_utc,
        all_day=all_day,
        recurring_event_id=raw.get("recurringEventId"),
        html_link=raw.get("htmlLink"),
        status=raw.get("status", "confirmed"),
        description=raw.get("description"),
        etag=raw.get("etag"),
        rrule=next((r for r in raw.get("recurrence") or [] if r.startswith("RRULE:")), None),
    )
