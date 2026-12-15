"""Motor de avisos.

Cada tick lee de SQLite los avisos vencidos y los envia. No guarda nada en
memoria: tras un reinicio sigue donde quedo.

Garantia de entrega: AL MENOS UNA VEZ. Telegram y SQLite no comparten
transaccion. Si el proceso muere entre "Telegram acepto el mensaje" y
"se guardo como enviado", ese aviso sale de nuevo al reiniciar. Se prefiere
un duplicado raro antes que un aviso perdido.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import structlog
from sqlalchemy import select, update
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from app.bot.deps import Deps
from app.database.models import (
    CalendarEvent,
    EventRecipient,
    NotificationStatus as St,
    Role,
    ScheduledNotification,
    User,
    UserStatus,
    utcnow,
)
from app.database.session import session_scope
from app.reminders import confirm
from app.reminders.notifications import Job, build_keyboard, build_text

log = structlog.get_logger(__name__)

BATCH = 50
BACKOFF_BASE = 60  # segundos: 1, 2, 4, 8, 16 min...
BACKOFF_MAX = 30 * 60
SUMMARY_MAX = 10


@dataclass
class TickResult:
    sent: int = 0
    retried: int = 0
    failed: int = 0
    cancelled: int = 0
    expired: list[str] = field(default_factory=list)


def recover_stuck(deps: Deps) -> int:
    """Al arrancar: lo que quedo 'en proceso' por un corte vuelve a pendiente."""
    with session_scope(deps.sessions) as session:
        count = session.execute(
            update(ScheduledNotification)
            .where(ScheduledNotification.status == St.PROCESSING)
            .values(status=St.PENDING)
        ).rowcount
    if count:
        log.warning("recovered_stuck_notifications", count=count)
    return count


def _claim_due(deps: Deps, now: datetime) -> list[Job]:
    """Reclama avisos vencidos (pendiente -> en proceso) y devuelve su foto.
    El UPDATE condicional evita que un aviso se tome dos veces."""
    jobs: list[Job] = []
    with session_scope(deps.sessions) as session:
        ids = session.scalars(
            select(ScheduledNotification.id)
            .where(
                ScheduledNotification.status == St.PENDING,
                ScheduledNotification.due_utc <= now,
            )
            .order_by(ScheduledNotification.due_utc)
            .limit(BATCH)
        ).all()
        for notif_id in ids:
            claimed = session.execute(
                update(ScheduledNotification)
                .where(
                    ScheduledNotification.id == notif_id,
                    ScheduledNotification.status == St.PENDING,
                )
                .values(status=St.PROCESSING)
            ).rowcount
            if claimed != 1:
                continue
            notif = session.get(ScheduledNotification, notif_id)
            session.refresh(notif)
            event = session.get(CalendarEvent, notif.event_id)
            user = session.get(User, notif.user_id)
            can_edit = (
                user.tg_user_id == deps.settings.admin_telegram_id
                or user.role == Role.EDITOR.value
            )
            detail = session.scalar(
                select(EventRecipient.detail_level).where(
                    EventRecipient.event_id == (event.series_id or event.id),
                    EventRecipient.user_id == user.id,
                )
            )
            muted = bool((user.prefs or {}).get("muted"))
            about = None
            if notif.kind == "missed" and notif.parent_id:
                root = session.get(ScheduledNotification, notif.parent_id)
                about = session.get(User, root.user_id).alias if root else None
            jobs.append(
                Job(
                    notification_id=notif.id,
                    event_id=event.id,
                    user_id=user.id,
                    chat_id=user.tg_chat_id,
                    can_edit=can_edit,
                    user_active=user.status == UserStatus.ACTIVE.value and not muted,
                    show_description=can_edit or detail == "full",
                    title=event.title,
                    description=event.description,
                    start_utc=event.start_utc,
                    end_utc=event.end_utc,
                    all_day=event.all_day,
                    event_cancelled=event.status == "cancelled",
                    html_link=event.html_link,
                    scheduled_utc=notif.scheduled_utc,
                    attempts=notif.attempts,
                    is_snooze=notif.parent_id is not None,
                    kind=notif.kind,
                    simple=user.role == Role.RECIPIENT.value,
                    about_alias=about,
                )
            )
    return jobs


def _set(deps: Deps, notification_id: int, **values) -> None:
    with session_scope(deps.sessions) as session:
        session.execute(
            update(ScheduledNotification)
            .where(ScheduledNotification.id == notification_id)
            .values(**values)
        )


def _classify(deps: Deps, jobs: list[Job], now: datetime) -> tuple[list[tuple[Job, bool]], list[Job]]:
    """Politica de avisos atrasados. Devuelve (a enviar con marca de atraso, vencidos).

    - Atraso <= gracia: sale normal.
    - Atraso mayor y el evento no paso el limite: sale UNO por evento y
      usuario (el mas reciente), marcado como atrasado. El resto vence.
    - El evento empezo hace mas del limite: vence, no se envia.
    """
    grace = timedelta(minutes=deps.settings.late_grace_minutes)
    limit = timedelta(minutes=deps.settings.late_event_limit_minutes)
    to_send: list[tuple[Job, bool]] = []
    expired: list[Job] = []
    late_groups: dict[tuple[int, int], list[Job]] = {}

    for job in jobs:
        if now - job.scheduled_utc <= grace:
            to_send.append((job, False))
        elif now > (job.end_utc if job.all_day else job.start_utc) + limit:
            expired.append(job)
        else:
            late_groups.setdefault((job.event_id, job.user_id), []).append(job)

    on_time = {(job.event_id, job.user_id) for job, _ in to_send}
    for key, group in late_groups.items():
        group.sort(key=lambda j: j.scheduled_utc)
        if key in on_time:
            # Ya sale un aviso puntual de ese evento: los atrasados sobran.
            expired.extend(group)
        else:
            to_send.append((group[-1], True))
            expired.extend(group[:-1])
    return to_send, expired


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(BACKOFF_BASE * 2 ** (attempts - 1), BACKOFF_MAX))


async def _send(deps: Deps, bot, job: Job, late: bool, now: datetime, result: TickResult) -> None:
    nid = job.notification_id
    if job.event_cancelled or not job.user_active:
        _set(deps, nid, status=St.CANCELLED)
        result.cancelled += 1
        return
    try:
        message = await bot.send_message(
            chat_id=job.chat_id,
            text=build_text(job, now, deps.settings.tz, late),
            reply_markup=build_keyboard(job),
        )
    except RetryAfter as exc:
        # Telegram pide esperar: no cuenta como intento fallido.
        wait = exc.retry_after
        seconds = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
        _set(
            deps, nid, status=St.PENDING,
            due_utc=now + timedelta(seconds=seconds + 1), last_error="RetryAfter",
        )
        result.retried += 1
    except (Forbidden, BadRequest) as exc:
        # El usuario bloqueo el bot o el chat no existe: reintentar no sirve.
        _set(deps, nid, status=St.FAILED, attempts=job.attempts + 1, last_error=type(exc).__name__)
        log.error("notification_failed_permanent", notification_id=nid, error=type(exc).__name__)
        result.failed += 1
    except (TelegramError, OSError) as exc:
        attempts = job.attempts + 1
        if attempts >= deps.settings.max_send_attempts:
            _set(deps, nid, status=St.FAILED, attempts=attempts, last_error=type(exc).__name__)
            log.error("notification_failed", notification_id=nid, attempts=attempts)
            result.failed += 1
        else:
            _set(
                deps, nid, status=St.PENDING, attempts=attempts,
                due_utc=now + _backoff(attempts), last_error=type(exc).__name__,
            )
            log.warning("notification_retry", notification_id=nid, attempts=attempts)
            result.retried += 1
    else:
        _set(
            deps, nid, status=St.SENT, attempts=job.attempts + 1, late=late,
            sent_utc=utcnow(), tg_message_id=message.message_id, last_error=None,
        )
        result.sent += 1
        # Avisos que piden confirmacion: programa la insistencia o la alerta.
        old: list[int] = []
        with session_scope(deps.sessions) as session:
            confirm.after_sent(session, nid, deps.settings, now)
            if job.simple and job.kind in ("nag", "snooze"):
                # Al repetir el aviso se borra el anterior: en el chat queda uno solo.
                notif = session.get(ScheduledNotification, nid)
                old = confirm.take_old_messages(
                    session, job.user_id, nid, utcnow(), root=confirm.root_id(notif)
                )
        for message_id in old:
            try:
                await bot.delete_message(chat_id=job.chat_id, message_id=message_id)
            except (TelegramError, OSError):
                log.info("old_message_not_deleted")


async def _report_expired(deps: Deps, bot, expired: list[Job]) -> None:
    """Un solo mensaje al administrador con lo que no se envio."""
    tz = deps.settings.tz
    lines = [f"⚠️ {len(expired)} aviso(s) vencieron sin enviarse (el bot estuvo sin servicio):"]
    for job in expired[:SUMMARY_MAX]:
        local = job.start_utc.astimezone(tz)
        lines.append(f"• {job.title} ({local:%d/%m %H:%M})")
    if len(expired) > SUMMARY_MAX:
        lines.append(f"… y {len(expired) - SUMMARY_MAX} más.")
    try:
        await bot.send_message(chat_id=deps.settings.admin_telegram_id, text="\n".join(lines))
    except (TelegramError, OSError):
        log.exception("expired_summary_failed")


async def tick(deps: Deps, bot, now: datetime | None = None) -> TickResult:
    now = now or utcnow()
    result = TickResult()
    jobs = _claim_due(deps, now)
    if not jobs:
        return result
    to_send, expired = _classify(deps, jobs, now)
    for job in expired:
        _set(deps, job.notification_id, status=St.EXPIRED)
        result.expired.append(job.title)
    for job, late in to_send:
        await _send(deps, bot, job, late, now, result)
    if expired and not deps.settings.setup_mode:
        await _report_expired(deps, bot, expired)
    log.info(
        "tick", sent=result.sent, retried=result.retried, failed=result.failed,
        expired=len(result.expired), cancelled=result.cancelled,
    )
    return result


def _heartbeat(path: str) -> None:
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    except OSError:
        log.warning("heartbeat_failed")


async def run_scheduler(deps: Deps, bot) -> None:
    """Bucle del motor. Un error en un tick no lo detiene."""
    recover_stuck(deps)
    interval = deps.settings.reminder_tick_seconds
    log.info("scheduler_started", interval=interval)
    while True:
        try:
            await tick(deps, bot)
            _heartbeat(deps.settings.heartbeat_file)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("tick_error")
        await asyncio.sleep(interval)
