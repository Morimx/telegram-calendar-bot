"""Informe de diagnostico (solo lectura): python -m scripts.diagnose [dias]

Muestra usuarios, eventos, reglas de aviso y los avisos de los ultimos y
proximos dias, con las horas en la zona del bot. No muestra tokens, claves ni
IDs de Telegram. No modifica nada.
"""

import sqlite3
import sys
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from scripts.backup import sqlite_path


def local(value: str | None, tz) -> str:
    if not value:
        return "-"
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).strftime("%d/%m %H:%M")


def offset_text(seconds: int) -> str:
    if seconds == 0:
        return "en el momento"
    if seconds % 86400 == 0:
        return f"{seconds // 86400} d antes"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h antes"
    return f"{seconds // 60} min antes"


def main() -> int:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    settings = get_settings()
    tz = settings.tz
    db = sqlite3.connect(f"file:{sqlite_path(settings.database_url)}?mode=ro", uri=True)
    q = db.execute

    print(f"== Configuracion\nDEFAULT_REMINDERS={settings.default_reminders!r}  zona={settings.timezone}")

    print("\n== Usuarios (id interno, nombre, rol, estado)")
    for row in q("select id, alias, role, status from users order by id"):
        print("  ", row)

    print("\n== Eventos vigentes (sin cada fecha de las series)")
    for id_, kind, title, rrule, start in q(
        "select id, kind, title, rrule, start_utc from calendar_events "
        "where status != 'cancelled' and kind != 'instance' order by start_utc"
    ):
        print(f"   #{id_} [{kind}] {title} | inicio {local(start, tz)} | {rrule or ''}")

    print("\n== Reglas de aviso activas (evento -> quien -> anticipacion)")
    for event_id, title, alias, offset in q(
        "select r.event_id, e.title, u.alias, r.offset_seconds from reminder_rules r "
        "join calendar_events e on e.id = r.event_id join users u on u.id = r.user_id "
        "where r.status = 'active' order by r.event_id, u.alias, r.offset_seconds desc"
    ):
        print(f"   #{event_id} {title} -> {alias}: {offset_text(offset)}")

    now = datetime.now(timezone.utc)
    low = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    high = (now + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n== Avisos entre -{days} y +{days} dias (hora programada, para quien, evento y su fecha, estado)")
    for notif_id, sched, alias, title, start, status, rule_id, parent, attempts, err in q(
        "select n.id, n.scheduled_utc, u.alias, e.title, e.start_utc, n.status, n.rule_id, "
        "n.parent_id, n.attempts, n.last_error from scheduled_notifications n "
        "join users u on u.id = n.user_id join calendar_events e on e.id = n.event_id "
        "where n.scheduled_utc between ? and ? order by n.scheduled_utc, n.id",
        (low, high),
    ):
        extra = f" pospuesto-de=#{parent}" if parent else ""
        extra += f" intentos={attempts}" if attempts > 1 else ""
        extra += f" error={err}" if err else ""
        print(
            f"   #{notif_id} {local(sched, tz)} -> {alias}: {title} "
            f"(evento {local(start, tz)}) [{status}] regla={rule_id}{extra}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
