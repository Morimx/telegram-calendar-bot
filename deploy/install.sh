#!/usr/bin/env bash
# Instala el bot como servicio systemd en un server Linux.
#
#   cd ~/telegram-calendar-bot
#   sudo bash deploy/install.sh
#
# Se puede correr de nuevo cuando actualices el codigo: rehace el venv si
# hace falta, reinstala dependencias y reinicia el servicio. No toca data/,
# .env ni secrets/ (salvo ajustar permisos).
set -euo pipefail

SERVICE="telegram-calendar-bot"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-}"
PY="${PYTHON:-python3}"

fail() { echo "ERROR: $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || fail "Correlo con sudo: sudo bash deploy/install.sh"
[[ -n "$RUN_USER" && "$RUN_USER" != "root" ]] \
  || fail "Correlo con sudo desde tu usuario normal. El bot no debe correr como root."
RUN_GROUP="$(id -gn "$RUN_USER")"
command -v systemctl >/dev/null || fail "Este server no usa systemd."
command -v "$PY" >/dev/null || fail "No encuentro $PY. Instalalo (ej.: sudo apt install python3)."
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || fail "Hace falta Python 3.11 o superior. Tenes: $("$PY" --version 2>&1)"
[[ -f "$APP_DIR/.env" ]] || fail "Falta $APP_DIR/.env. Crealo con: cp .env.example .env (y completalo; ver INSTALACION.md)."
[[ -f "$APP_DIR/secrets/service_account.json" ]] \
  || echo "AVISO: falta secrets/service_account.json. Google Calendar no va a andar."
if grep -q '^ADMIN_TELEGRAM_ID=0\s*$' "$APP_DIR/.env"; then
  echo "AVISO: ADMIN_TELEGRAM_ID=0 en .env (modo configuracion)."
fi

echo "==> Carpeta: $APP_DIR  Usuario: $RUN_USER"

# Archivos a nombre del usuario del bot; credenciales solo legibles por el.
chown -R "$RUN_USER:$RUN_GROUP" "$APP_DIR"
install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 700 "$APP_DIR/data" "$APP_DIR/backups"
chmod 600 "$APP_DIR/.env"
if [[ -d "$APP_DIR/secrets" ]]; then
  chmod 700 "$APP_DIR/secrets"
  find "$APP_DIR/secrets" -type f -exec chmod 600 {} +
fi

# venv: si vino uno de Windows (tiene Scripts/ en vez de bin/) se rehace.
if [[ -d "$APP_DIR/.venv" && ! -x "$APP_DIR/.venv/bin/python" ]]; then
  echo "==> Borrando un .venv que no es de Linux"
  rm -rf "$APP_DIR/.venv"
fi
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  echo "==> Creando entorno de Python"
  sudo -u "$RUN_USER" "$PY" -m venv "$APP_DIR/.venv" \
    || fail "No se pudo crear el venv. En Debian/Ubuntu: sudo apt install python3-venv"
fi
echo "==> Instalando dependencias"
sudo -u "$RUN_USER" "$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
sudo -u "$RUN_USER" "$APP_DIR/.venv/bin/pip" install --quiet \
  -r "$APP_DIR/requirements.txt" -c "$APP_DIR/constraints.txt"

HARDENING="NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$APP_DIR/data $APP_DIR/backups
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
UMask=0077"

echo "==> Escribiendo servicios de systemd"
cat > "/etc/systemd/system/$SERVICE.service" <<EOF
[Unit]
Description=Bot de Telegram: recordatorios con Google Calendar
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=$RUN_USER
Group=$RUN_GROUP
WorkingDirectory=$APP_DIR
Environment=LOG_JSON=true
ExecStart=$APP_DIR/.venv/bin/python -m app.main
Restart=always
RestartSec=10
TimeoutStopSec=30
$HARDENING

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/$SERVICE-backup.service" <<EOF
[Unit]
Description=Respaldo diario del bot de Telegram

[Service]
Type=oneshot
User=$RUN_USER
Group=$RUN_GROUP
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -m scripts.backup
$HARDENING
EOF

cat > "/etc/systemd/system/$SERVICE-backup.timer" <<EOF
[Unit]
Description=Respaldo diario del bot de Telegram (03:30)

[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=10m
Persistent=true

[Install]
WantedBy=timers.target
EOF

cat > "/etc/systemd/system/$SERVICE-health.service" <<EOF
[Unit]
Description=Reinicia el bot de Telegram si queda colgado

[Service]
Type=oneshot
Environment=SERVICE=$SERVICE
Environment=APP_DIR=$APP_DIR
Environment=RUN_USER=$RUN_USER
ExecStart=/bin/bash $APP_DIR/scripts/healthcheck.sh
EOF

cat > "/etc/systemd/system/$SERVICE-health.timer" <<EOF
[Unit]
Description=Chequeo de salud del bot de Telegram (cada 5 minutos)

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF

# Comando para actualizar desde GitHub (ver scripts/update.sh).
chmod +x "$APP_DIR/scripts/update.sh"
ln -sf "$APP_DIR/scripts/update.sh" /usr/local/bin/bot-update

systemctl daemon-reload
systemctl enable --quiet "$SERVICE.service" "$SERVICE-backup.timer" "$SERVICE-health.timer"
systemctl restart "$SERVICE.service"
systemctl start "$SERVICE-backup.timer" "$SERVICE-health.timer"

sleep 5
echo
systemctl --no-pager --lines=15 status "$SERVICE.service" || true
echo
echo "Listo. Comandos utiles:"
echo "  Ver logs en vivo:  journalctl -u $SERVICE -f"
echo "  Reiniciar:         sudo systemctl restart $SERVICE"
echo "  Parar:             sudo systemctl stop $SERVICE"
echo "  Respaldo ahora:    sudo systemctl start $SERVICE-backup"
echo "  Actualizar:        bot-update"
