"""Chequeo de salud: python -m app.healthcheck

Sale con 0 si el motor de avisos dio una vuelta hace poco (data/heartbeat
reciente) y con 1 si no. Lo usa el timer de systemd para reiniciar el bot si
quedo colgado sin llegar a cerrarse.
"""

import sys
import time
from pathlib import Path

from app.config import get_settings

MIN_SECONDS = 180


def heartbeat_age(path: Path, now: float | None = None) -> float | None:
    try:
        return (now or time.time()) - path.stat().st_mtime
    except FileNotFoundError:
        return None


def is_healthy(age: float | None, tick_seconds: int) -> bool:
    limit = max(MIN_SECONDS, 3 * tick_seconds)
    return age is not None and age <= limit


def main() -> int:
    settings = get_settings()
    age = heartbeat_age(Path(settings.heartbeat_file))
    if is_healthy(age, settings.reminder_tick_seconds):
        print(f"ok: heartbeat de hace {age:.0f} s")
        return 0
    print("mal: sin heartbeat" if age is None else f"mal: heartbeat de hace {age:.0f} s")
    return 1


if __name__ == "__main__":
    sys.exit(main())
