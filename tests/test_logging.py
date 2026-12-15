import logging

import pytest
import structlog

from app.logging_config import configure_logging

SECRET = "123456:SUPERSECRETO"


@pytest.fixture
def restore_logging():
    """configure_logging ata la salida al stdout capturado de esta prueba;
    hay que deshacerlo para no romper las pruebas siguientes."""
    yield
    structlog.reset_defaults()
    logging.getLogger().handlers.clear()


def test_secret_is_redacted_everywhere(capsys, restore_logging):
    configure_logging("INFO", json_logs=True, secrets=[SECRET])

    logging.getLogger("lib").error("token %s rechazado", SECRET)
    try:
        raise RuntimeError(f"The token `{SECRET}` was rejected")
    except RuntimeError:
        logging.getLogger("lib").exception("fallo")
        structlog.get_logger("app").error("fallo", exc_info=True, detalle=SECRET)

    out = capsys.readouterr().out
    assert "rechazado" in out and "was rejected" in out
    assert SECRET not in out
    assert "***" in out
