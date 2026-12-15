"""Logging estructurado. Los secretos se tachan antes de escribir cualquier linea."""

import logging
import sys
from collections.abc import Sequence

import structlog

REDACTED = "***"


def _redact(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


class RedactFilter(logging.Filter):
    """Tacha secretos en mensajes y tracebacks de la libreria estandar.
    Hace falta: python-telegram-bot incluye el token en algunos errores."""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]
        self._formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact(record.getMessage(), self._secrets)
        record.args = ()
        if record.exc_info:
            trace = self._formatter.formatException(record.exc_info)
            record.exc_text = _redact(trace, self._secrets)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = _redact(record.exc_text, self._secrets)
        return True


def _redact_processor(secrets: Sequence[str]):
    def processor(_logger, _method, event_dict):
        for key, value in event_dict.items():
            if isinstance(value, str):
                event_dict[key] = _redact(value, secrets)
        return event_dict

    return processor


def configure_logging(
    level: str = "INFO", json_logs: bool = True, secrets: Sequence[str] = ()
) -> None:
    level_int = logging.getLevelName(level.upper())
    if not isinstance(level_int, int):
        level_int = logging.INFO
    secrets = [s for s in secrets if s]

    logging.basicConfig(
        level=level_int,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactFilter(secrets))
    # httpx registra en INFO la URL completa, que incluye el token del bot.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    renderer = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            _redact_processor(secrets),
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level_int),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )
