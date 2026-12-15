"""Configuracion central. Todo sale de variables de entorno o de .env."""

from datetime import time
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    telegram_bot_token: SecretStr
    # 0 = sin configurar: el bot solo informa el ID a quien hace /start.
    admin_telegram_id: int = Field(default=0, ge=0)
    # Vacio = Google Calendar sin configurar (el bot arranca igual).
    google_calendar_id: str = ""
    google_calendar_name: str = "Recordatorios"
    google_service_account_file: str = "secrets/service_account.json"
    database_url: str = "sqlite:///data/bot.db"
    timezone: str = "America/Argentina/Buenos_Aires"
    log_level: str = "INFO"
    log_json: bool = True
    # --- sincronizacion con Google Calendar ---
    sync_interval_seconds: int = Field(default=120, gt=0)
    # Cuantos dias hacia adelante se preparan las fechas de eventos repetidos.
    sync_horizon_days: int = Field(default=60, gt=0)
    # Fallas seguidas antes de avisarle al administrador.
    sync_fail_alert: int = Field(default=3, gt=0)
    # --- avisos ---
    reminder_tick_seconds: int = Field(default=30, gt=0)
    # Hasta este atraso el aviso sale normal.
    late_grace_minutes: int = Field(default=15, ge=0)
    # Si el evento empezo hace mas de esto, el aviso atrasado ya no se envia.
    late_event_limit_minutes: int = Field(default=60, ge=0)
    max_send_attempts: int = Field(default=6, gt=0)
    # Hora local que cuenta como "momento del evento" en los de dia completo.
    all_day_reminder_time: time = time(9, 0)
    # Avisos que recibe quien crea un evento (y vos, en los creados a mano en
    # Google). Separados por coma. Vacio = ninguno.
    default_reminders: str = "1 día, en el momento"
    heartbeat_file: str = "data/heartbeat"
    # Copias que se guardan antes de operaciones masivas (ej.: /borrartodo).
    backup_dir: str = "data/backups"
    # Mensajes por minuto aceptados por usuario.
    rate_limit_per_minute: int = Field(default=20, gt=0)
    # Telegram solo por IPv4 (por si la red IPv6 del server queda rota).
    telegram_force_ipv4: bool = True

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Zona horaria desconocida: {value}") from exc
        return value

    @field_validator("telegram_bot_token")
    @classmethod
    def _token_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("TELEGRAM_BOT_TOKEN esta vacio")
        return value

    @field_validator("default_reminders")
    @classmethod
    def _valid_defaults(cls, value: str) -> str:
        from app.reminders.rules import OffsetParseError, parse_offset

        for part in filter(None, (p.strip() for p in value.split(","))):
            try:
                parse_offset(part)
            except OffsetParseError as exc:
                raise ValueError(f"DEFAULT_REMINDERS: {exc}") from exc
        return value

    @property
    def default_offsets(self) -> list[int]:
        """Anticipaciones por defecto en segundos, sin repetir."""
        from app.reminders.rules import parse_offset

        parts = (p.strip() for p in self.default_reminders.split(","))
        return list(dict.fromkeys(parse_offset(p) for p in parts if p))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def setup_mode(self) -> bool:
        return self.admin_telegram_id == 0


@lru_cache
def get_settings() -> Settings:
    return Settings()
