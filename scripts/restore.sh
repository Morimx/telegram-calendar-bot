#!/usr/bin/env bash
# Restaura un respaldo hecho por scripts/backup.py.
#
#   sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz          # solo la base
#   sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz todo     # base + .env + secrets
#
# Para el bot, guarda la base actual como data/bot.db.antes-<fecha> y la
# reemplaza. No borra nada sin guardarlo antes.
set -euo pipefail

SERVICE="telegram-calendar-bot"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARCHIVE="${1:-}"
MODE="${2:-base}"

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || fail "Correlo con sudo."
[[ -f "$ARCHIVE" ]] || fail "Uso: sudo bash scripts/restore.sh backups/respaldo-....tar.gz [todo]"
ARCHIVE="$(cd "$(dirname "$ARCHIVE")" && pwd)/$(basename "$ARCHIVE")"
OWNER="$(stat -c %U:%G "$APP_DIR")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

tar -xzf "$ARCHIVE" -C "$TMP"
[[ -f "$TMP/bot.db" ]] || fail "El archivo no tiene bot.db: no es un respaldo del bot."

echo "Vas a restaurar: $ARCHIVE"
[[ "$MODE" == "todo" ]] && echo "Tambien se reemplazan .env y secrets/."
echo "El bot se va a parar un momento. La base actual queda guardada aparte."
read -r -p "Escribi si para seguir: " answer
[[ "$answer" == "si" ]] || { echo "Cancelado."; exit 0; }

systemctl stop "$SERVICE"
stamp="$(date +%Y%m%d-%H%M%S)"
cd "$APP_DIR"
if [[ -f data/bot.db ]]; then
  mv data/bot.db "data/bot.db.antes-$stamp"
  for extra in data/bot.db-wal data/bot.db-shm; do
    [[ -f "$extra" ]] && mv "$extra" "$extra.antes-$stamp"
  done
fi
install -m 600 "$TMP/bot.db" data/bot.db

if [[ "$MODE" == "todo" ]]; then
  [[ -f .env ]] && cp -p .env ".env.antes-$stamp"
  [[ -f "$TMP/.env" ]] && install -m 600 "$TMP/.env" .env
  if [[ -d "$TMP/secrets" ]]; then
    [[ -d secrets ]] && mv secrets "secrets.antes-$stamp"
    cp -r "$TMP/secrets" secrets
    chmod 700 secrets
    find secrets -type f -exec chmod 600 {} +
  fi
fi
chown -R "$OWNER" "$APP_DIR"

systemctl start "$SERVICE"
echo "Restaurado. La base anterior quedo en data/bot.db.antes-$stamp"
echo "Mira los logs con: journalctl -u $SERVICE -f"
