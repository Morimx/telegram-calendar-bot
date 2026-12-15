#!/usr/bin/env bash
# Actualiza el bot desde GitHub y lo reinstala.
#
#   bot-update            baja lo nuevo e instala (si no hay nada nuevo, no hace nada)
#   bot-update --force    reinstala aunque no haya cambios
#
# Correlo con tu usuario normal (no con sudo): git usa tu clave de GitHub y
# el script pide sudo solo para instalar. No toca .env, secrets/ ni data/
# (estan fuera de git). Cualquier cambio hecho a mano en los archivos del
# repo en el server se pisa con la version de GitHub.
set -euo pipefail

SERVICE="telegram-calendar-bot"
BRANCH="${BOT_BRANCH:-main}"
APP_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $EUID -ne 0 ]] || fail "Correlo sin sudo: bot-update"
cd "$APP_DIR"
[[ -d .git ]] || fail "$APP_DIR no esta conectado a GitHub (falta la configuracion inicial)."

echo "==> Buscando cambios en GitHub"
git fetch --quiet origin "$BRANCH" || fail "No pude conectarme a GitHub (revisa internet o la clave)."
LOCAL="$(git rev-parse HEAD 2>/dev/null || echo none)"
REMOTE="$(git rev-parse "origin/$BRANCH")"
version() { sed -n 's/^__version__ = "\(.*\)"/\1/p' app/__init__.py; }

if [[ "$LOCAL" == "$REMOTE" && $FORCE -eq 0 ]]; then
  echo "Ya esta al dia (version $(version)). Nada que hacer."
  exit 0
fi
if [[ "$LOCAL" != "none" && "$LOCAL" != "$REMOTE" ]]; then
  echo "==> Cambios nuevos:"
  git --no-pager log --oneline "$LOCAL..$REMOTE" | head -20
fi

echo "==> Respaldo de la base antes de actualizar"
sudo systemctl start "$SERVICE-backup" || echo "AVISO: no se pudo hacer el respaldo, sigo igual."

echo "==> Bajando la version nueva"
git reset --quiet --hard "$REMOTE"

STARTED="$(date '+%Y-%m-%d %H:%M:%S')"
echo "==> Instalando (version $(version))"
sudo bash deploy/install.sh

echo "==> Esperando que arranque"
for _ in $(seq 1 20); do
  if journalctl -u "$SERVICE" --since "$STARTED" -o cat 2>/dev/null | grep -q '"bot_ready"'; then
    echo "OK: bot en linea, version $(version)."
    exit 0
  fi
  sleep 1
done
echo "AVISO: no vi 'bot_ready' en 20 s. Revisa: journalctl -u $SERVICE -n 50"
exit 1
