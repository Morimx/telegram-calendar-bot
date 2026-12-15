"""Respaldo completo: python -m scripts.backup

Genera backups/respaldo-AAAAMMDD-HHMMSS.tar.gz con:
- bot.db: copia consistente de la base (API de backup de SQLite; se puede
  hacer con el bot andando).
- .env y secrets/: configuracion y clave de Google.
- calendario/: copias JSON que deja /borrartodo, si hay.

El archivo contiene credenciales: queda con permisos 600 (solo tu usuario).
Se conservan los ultimos BACKUP_KEEP respaldos (14 por defecto).
"""

import os
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import get_settings

KEEP = int(os.environ.get("BACKUP_KEEP", "14"))
OUT_DIR = Path(os.environ.get("BACKUP_OUT", "backups"))


def sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise SystemExit("Este respaldo solo sabe copiar bases SQLite.")
    return Path(url.database)


def snapshot(db: Path, target: Path) -> None:
    """Copia consistente aunque el bot este escribiendo."""
    source = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dest = sqlite3.connect(target)
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()


def make_backup(out_dir: Path = OUT_DIR, keep: int = KEEP) -> Path:
    settings = get_settings()
    db = sqlite_path(settings.database_url)
    if not db.is_file():
        raise SystemExit(f"No existe la base {db}.")
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out_dir / f"respaldo-{stamp}.tar.gz"

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "bot.db"
        snapshot(db, copy)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar:
            tar.add(copy, arcname="bot.db")
            for extra in (Path(".env"), Path("secrets")):
                if extra.exists():
                    tar.add(extra, arcname=extra.name)
            calendar_copies = Path(settings.backup_dir)
            if calendar_copies.is_dir():
                tar.add(calendar_copies, arcname="calendario")

    old = sorted(out_dir.glob("respaldo-*.tar.gz"))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
    return target


def main() -> int:
    path = make_backup()
    print(f"Respaldo listo: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
