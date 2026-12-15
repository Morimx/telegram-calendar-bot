#!/usr/bin/env bash
# Lo corre el timer telegram-calendar-bot-health cada 5 minutos (como root).
# Si el bot esta andando pero el motor de avisos no da vueltas hace rato
# (quedo colgado), lo reinicia. Si esta parado a proposito, no hace nada.
set -euo pipefail
: "${SERVICE:?}" "${APP_DIR:?}" "${RUN_USER:?}"

systemctl is-active --quiet "$SERVICE" || exit 0

# Recien arrancado: todavia no tuvo tiempo de escribir el heartbeat.
since="$(systemctl show "$SERVICE" -p ActiveEnterTimestamp --value)"
[[ -n "$since" ]] || exit 0
age=$(( $(date +%s) - $(date -d "$since" +%s) ))
(( age >= 180 )) || exit 0

cd "$APP_DIR"
if ! runuser -u "$RUN_USER" -- "$APP_DIR/.venv/bin/python" -m app.healthcheck; then
  logger -t "$SERVICE" "Sin heartbeat reciente: reiniciando el bot"
  systemctl restart "$SERVICE"
fi
