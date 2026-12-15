"""Operacion en el server: chequeo de salud, respaldo y autoreinicio."""

import asyncio
import os
import sqlite3
import tarfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app import healthcheck
from app.database.migrate import run_migrations
from app.main import _stop_if_crashed
from scripts import backup


# --- chequeo de salud ---


def test_health_rules():
    assert healthcheck.is_healthy(10, 30)
    assert healthcheck.is_healthy(179, 30)
    assert not healthcheck.is_healthy(181, 30)
    assert not healthcheck.is_healthy(None, 30)  # sin heartbeat
    assert healthcheck.is_healthy(250, 90)  # tick largo: 3 vueltas de margen


def test_heartbeat_age(tmp_path):
    beat = tmp_path / "heartbeat"
    assert healthcheck.heartbeat_age(beat) is None
    beat.touch()
    os.utime(beat, (time.time() - 100, time.time() - 100))
    assert 99 <= healthcheck.heartbeat_age(beat) <= 102


def test_healthcheck_command(tmp_path, monkeypatch):
    beat = tmp_path / "hb"
    settings = SimpleNamespace(heartbeat_file=str(beat), reminder_tick_seconds=30)
    monkeypatch.setattr(healthcheck, "get_settings", lambda: settings)
    assert healthcheck.main() == 1
    beat.touch()
    assert healthcheck.main() == 0


# --- respaldo ---


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """Carpeta del bot simulada: base con datos, .env y secrets/."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    run_migrations("sqlite:///data/bot.db")
    with sqlite3.connect("data/bot.db") as db:
        db.execute(
            "insert into users (tg_user_id, tg_chat_id, name, alias, alias_norm, role, status,"
            " prefs, created_at) values (1, 1, 'Ana', 'Ana', 'ana', 'admin', 'active', '{}',"
            " '2026-01-01 00:00:00')"
        )
    (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=1:x\n", encoding="utf-8")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "service_account.json").write_text("{}", encoding="utf-8")
    settings = SimpleNamespace(database_url="sqlite:///data/bot.db", backup_dir="data/backups")
    monkeypatch.setattr(backup, "get_settings", lambda: settings)
    return tmp_path


def test_backup_contains_a_usable_database_and_config(workdir):
    path = backup.make_backup(workdir / "backups", keep=14)
    with tarfile.open(path) as tar:
        names = set(tar.getnames())
        assert {"bot.db", ".env", "secrets", "secrets/service_account.json"} <= names
        tar.extract("bot.db", workdir / "restored", filter="data")
    with sqlite3.connect(workdir / "restored" / "bot.db") as db:
        assert db.execute("select alias from users").fetchall() == [("Ana",)]
    if os.name == "posix":
        assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_backup_works_while_the_bot_is_writing(workdir):
    writer = sqlite3.connect("data/bot.db")
    writer.execute("pragma journal_mode=wal")
    writer.execute("begin")
    writer.execute("update users set alias = 'Ana sin confirmar'")
    try:
        path = backup.make_backup(workdir / "backups", keep=14)
    finally:
        writer.rollback()
        writer.close()
    with tarfile.open(path) as tar:
        tar.extract("bot.db", workdir / "r", filter="data")
    with sqlite3.connect(workdir / "r" / "bot.db") as db:
        assert db.execute("select alias from users").fetchall() == [("Ana",)]


def test_backup_rotation(workdir):
    out = workdir / "backups"
    out.mkdir()
    for day in range(1, 6):
        (out / f"respaldo-202611{day:02d}-030000.tar.gz").write_bytes(b"x")
    backup.make_backup(out, keep=3)
    kept = sorted(p.name for p in out.glob("respaldo-*.tar.gz"))
    assert len(kept) == 3 and kept[0] == "respaldo-20261104-030000.tar.gz"


def test_backup_refuses_non_sqlite():
    with pytest.raises(SystemExit):
        backup.sqlite_path("postgresql://x/y")


# --- autoreinicio ---


async def test_crashed_background_task_stops_the_bot():
    app = MagicMock()

    async def boom():
        raise RuntimeError("se rompio")

    task = asyncio.create_task(boom())
    task.add_done_callback(_stop_if_crashed(app, "scheduler_task"))
    with pytest.raises(RuntimeError):
        await task
    await asyncio.sleep(0)
    app.stop_running.assert_called_once()


async def test_normal_shutdown_does_not_stop_twice():
    app = MagicMock()
    task = asyncio.create_task(asyncio.sleep(10))
    task.add_done_callback(_stop_if_crashed(app, "sync_task"))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    app.stop_running.assert_not_called()
