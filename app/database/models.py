"""Modelos. Cada checkpoint agrega sus tablas con una migracion nueva."""

import enum
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Guarda instantes en UTC. Rechaza fechas sin zona; devuelve siempre UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Fecha sin zona horaria: usar instantes UTC")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:  # SQLite pierde la zona
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Role(str, enum.Enum):
    ADMIN = "admin"
    # Destinatario que ademas puede crear, cambiar y eliminar eventos.
    # No gestiona usuarios ni ve el estado del sistema.
    EDITOR = "editor"
    RECIPIENT = "recipient"


class UserStatus(str, enum.Enum):
    PENDING = "pending"  # registrado, espera aprobacion
    ACTIVE = "active"
    DISABLED = "disabled"  # revocado por el admin
    LEFT = "left"  # se fue con /salir


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tg_user_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    tg_chat_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(128))
    alias: Mapped[str] = mapped_column(String(64))
    alias_norm: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    prefs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Se guarda aparte: tambien se auditan intentos de desconocidos.
    tg_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class CalendarEvent(Base):
    """Espejo local de un evento de Google. Google es la fuente de verdad;
    esta fila da un ID corto y estable para botones, reglas y avisos."""

    __tablename__ = "calendar_events"
    __table_args__ = (
        UniqueConstraint(
            "calendar_id", "google_event_id", name="uq_calendar_events_calendar_google"
        ),
        Index("ix_calendar_events_start_utc", "start_utc"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    calendar_id: Mapped[str] = mapped_column(String(255))
    google_event_id: Mapped[str] = mapped_column(String(1024))
    kind: Mapped[str] = mapped_column(String(20))  # single | series | instance
    series_id: Mapped[int | None] = mapped_column(
        ForeignKey("calendar_events.id", ondelete="CASCADE"), nullable=True
    )
    original_start_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    start_utc: Mapped[datetime] = mapped_column(UTCDateTime)
    end_utc: Mapped[datetime] = mapped_column(UTCDateTime)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    rrule: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # confirmed | cancelled
    etag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    html_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ConversationState(Base):
    """Lo que el bot espera del usuario (ej.: la nueva fecha de un evento)."""

    __tablename__ = "conversation_state"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("calendar_events.id", ondelete="CASCADE"), nullable=True
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class NotificationStatus:
    PENDING = "pending"
    PROCESSING = "processing"  # reclamada por el motor, enviandose
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SNOOZED = "snoozed"  # enviada y luego pospuesta por el usuario
    EXPIRED = "expired"  # vencio durante una caida y no se envio


class ReminderRule(Base):
    """Avisar a un usuario N segundos antes de un evento. 0 = en el momento."""

    __tablename__ = "reminder_rules"
    __table_args__ = (
        UniqueConstraint(
            "event_id", "user_id", "offset_seconds", name="uq_reminder_rules_event_user_offset"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("calendar_events.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    offset_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | disabled
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ScheduledNotification(Base):
    """Un aviso concreto. Vive aca, no en memoria: sobrevive a reinicios."""

    __tablename__ = "scheduled_notifications"
    __table_args__ = (Index("ix_scheduled_notifications_status_due", "status", "due_utc"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("calendar_events.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("reminder_rules.id", ondelete="SET NULL"), nullable=True
    )
    # Aviso original, cuando este nace de "Posponer".
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("scheduled_notifications.id", ondelete="SET NULL"), nullable=True
    )
    scheduled_utc: Mapped[datetime] = mapped_column(UTCDateTime)  # cuando debia salir
    due_utc: Mapped[datetime] = mapped_column(UTCDateTime)  # proximo intento
    status: Mapped[str] = mapped_column(String(20), default=NotificationStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    late: Mapped[bool] = mapped_column(Boolean, default=False)
    sent_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    acked_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # notice = aviso de una regla; snooze = pospuesto por la persona;
    # nag = insistencia porque no confirmo; missed = alerta al administrador
    # de que alguien no confirmo.
    kind: Mapped[str] = mapped_column(String(20), default="notice", server_default="notice")
    # Clave de idempotencia: impide crear dos veces el mismo aviso.
    idem_key: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Invitation(Base):
    """Invitacion temporal y de un solo uso. Solo se guarda el hash del token."""

    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    alias: Mapped[str] = mapped_column(String(64))
    alias_norm: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))  # pending | used | revoked | expired
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    tg_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SyncState(Base):
    """Estado de la sincronizacion con Google Calendar (una fila por calendario)."""

    __tablename__ = "sync_state"

    calendar_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    # Token de Google para pedir solo los cambios desde la ultima vez.
    sync_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_ok_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Ultima vez que se renovo la ventana de fechas de los eventos repetidos.
    last_expand_utc: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="never")  # never | ok | error
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)


class EventRecipient(Base):
    """Un destinatario asignado a un evento y que detalles puede ver."""

    __tablename__ = "event_recipients"
    __table_args__ = (
        UniqueConstraint("event_id", "user_id", name="uq_event_recipients_event_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("calendar_events.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # basic = titulo, fecha y hora. full = ademas la descripcion.
    detail_level: Mapped[str] = mapped_column(String(20), default="basic")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
