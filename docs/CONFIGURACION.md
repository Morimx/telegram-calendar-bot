# Bot de recordatorios — configuración completa

Referencia de cómo está armado y configurado todo. Sin secretos: los valores reales están en `.env` y `secrets/`, nunca acá.

Los datos de tu instalación (nombre del bot, server, repo) conviene anotarlos en `docs/MI_INSTALACION.md`, que está en `.gitignore` y no se sube.

---

## 1. Resumen

| Qué | Dónde / cuál |
|---|---|
| Bot de Telegram | `@TuBot` (creado con @BotFather) |
| Server | cualquier Linux con systemd (en los ejemplos, `mi-server`) |
| Carpeta en el server | donde descomprimiste el paquete; con la guía: `~/telegram-calendar-bot` |
| Corre como | servicio systemd `telegram-calendar-bot`, con tu usuario (no root) |
| Python | entorno propio en `.venv/` dentro de la carpeta |
| Calendario | Google Calendar, calendario secundario **Recordatorios** |
| Base de datos | SQLite en `data/bot.db` |
| Copia de desarrollo | tu PC (no correr el bot ahí mientras corre en el server: solo una copia puede estar andando con el mismo token) |

Costo: USD 0. Telegram Bot API y Google Calendar API son gratis; el bot interpreta el español con reglas propias, sin servicios de IA.

---

## 2. Archivos importantes

| Archivo / carpeta | Qué es | ¿Secreto? |
|---|---|---|
| `.env` | Configuración (token, IDs, ajustes). Ver sección 4 | **Sí** |
| `secrets/service_account.json` | Clave de la cuenta de servicio de Google | **Sí** |
| `data/bot.db` | Base: usuarios, reglas de aviso, avisos, historial | Datos personales |
| `data/heartbeat` | Lo toca el motor de avisos en cada vuelta (chequeo de salud) | No |
| `data/backups/` | Copias JSON que deja `/borrartodo` antes de borrar | Datos |
| `backups/` | Respaldos diarios `respaldo-AAAAMMDD-HHMMSS.tar.gz` | **Sí** (traen `.env` y la clave) |
| `.venv/` | Entorno de Python del server | No |
| `requirements.txt` / `constraints.txt` | Librerías y sus versiones exactas | No |
| `deploy/install.sh` | Instalador / actualizador del servicio | No |
| `scripts/` | Respaldo, restauración, chequeo de salud, herramientas de Google | No |

Permisos que deja el instalador: `.env` y `secrets/*` en 600, `secrets/`, `data/` y `backups/` en 700, todo a nombre de tu usuario.

---

## 3. Cuentas y servicios externos

### Telegram
- Bot creado con **@BotFather**. Su token va en `TELEGRAM_BOT_TOKEN`.
- Se conecta con *long polling*: el server sale a Telegram, no hace falta IP pública, dominio ni puertos abiertos.
- **Una sola instancia** puede usar el token. Dos a la vez dan `Conflict: terminated by other getUpdates request` y avisos duplicados.

### Google Calendar
- **Proyecto de Google Cloud** con **Google Calendar API** habilitada.
- **Cuenta de servicio** (identidad propia del proyecto, no tu usuario). Su clave JSON es `secrets/service_account.json`. No vence.
- Permiso pedido: solo `calendar.events`.
- El calendario **Recordatorios** está **compartido con el correo de la cuenta de servicio** con permiso *Hacer cambios en eventos*. Ver ese correo (desde la carpeta del bot):
  ```
  .venv/bin/python -m scripts.gcal email
  ```
- `GOOGLE_CALENDAR_ID` es el ID real del calendario (termina en `@group.calendar.google.com`). Está en Google Calendar → configuración de Recordatorios → *Integrar el calendario*.
- **Aislamiento:** la cuenta de servicio solo ve lo que le compartiste. Además el código rechaza cualquier ID que no sea de calendario secundario y ningún método acepta otro calendario. Tu calendario principal no se toca. **Nunca lo compartas con la cuenta de servicio.**
- Los eventos que crea el bot figuran como creados por la cuenta de servicio.
- Probar acceso (solo lectura):
  ```
  .venv/bin/python -m scripts.gcal check
  ```

---

## 4. Variables de `.env`

En el server, el servicio fuerza `LOG_JSON=true` (logs en JSON para journalctl), aunque `.env` diga otra cosa.

### Obligatorias

| Variable | Qué es |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Token de @BotFather |
| `ADMIN_TELEGRAM_ID` | Tu Telegram User ID numérico. **Único** administrador. Con `0` el bot arranca en modo configuración y `/start` te muestra tu ID |
| `GOOGLE_CALENDAR_ID` | ID del calendario Recordatorios. Vacío = Google sin configurar (el bot arranca igual) |

### Opcionales (valor por defecto)

| Variable | Defecto | Qué hace |
|---|---|---|
| `GOOGLE_SERVICE_ACCOUNT_FILE` | `secrets/service_account.json` | Ruta de la clave de Google |
| `DATABASE_URL` | `sqlite:///data/bot.db` | Base de datos |
| `TIMEZONE` | `America/Argentina/Buenos_Aires` | Zona para interpretar y mostrar fechas. En la base todo va en UTC |
| `LOG_LEVEL` | `INFO` | Detalle de logs |
| `LOG_JSON` | `true` | Logs JSON (`false` = legibles, para la PC) |
| `DEFAULT_REMINDERS` | `1 día, en el momento` | Avisos que se agregan solos al crear un evento. Separados por coma (`1 día, 1 hora, en el momento`). Vacío = ninguno |
| `ALL_DAY_REMINDER_TIME` | `09:00` | Hora que cuenta como "momento" en eventos de día completo |
| `REMINDER_TICK_SECONDS` | `30` | Cada cuánto el motor busca avisos para mandar |
| `LATE_GRACE_MINUTES` | `15` | Atraso tolerado: hasta acá el aviso sale normal |
| `LATE_EVENT_LIMIT_MINUTES` | `60` | Si el evento empezó hace más que esto, el aviso atrasado ya no sale |
| `MAX_SEND_ATTEMPTS` | `6` | Intentos de envío antes de marcar un aviso como fallido |
| `SYNC_INTERVAL_SECONDS` | `120` | Cada cuánto se le piden los cambios a Google |
| `SYNC_HORIZON_DAYS` | `60` | Días hacia adelante que se preparan de los eventos que se repiten |
| `SYNC_FAIL_ALERT` | `3` | Fallas seguidas de sincronización antes de avisarte por Telegram |
| `BACKUP_DIR` | `data/backups` | Dónde guarda `/borrartodo` la copia JSON |
| `RATE_LIMIT_PER_MINUTE` | `20` | Mensajes por minuto aceptados por usuario |
| `TELEGRAM_FORCE_IPV4` | `true` | Conectarse a Telegram solo por IPv4 y reintentar si falla la conexión. Evita que el bot conteste a medias cuando la red IPv6 del server queda rota (pasa después de un corte de luz). Prueba: `curl -6 https://api.telegram.org` |

Después de cambiar `.env`: `sudo systemctl restart telegram-calendar-bot`. Si un valor es inválido, el bot no arranca y el log dice cuál.

Variables de los respaldos (no van en `.env`, se pasan al comando si hiciera falta): `BACKUP_KEEP` (cuántos guardar, 14) y `BACKUP_OUT` (carpeta, `backups`).

---

## 5. Servicios de systemd

Los crea `deploy/install.sh` en `/etc/systemd/system/`.

| Unidad | Qué hace | Cuándo |
|---|---|---|
| `telegram-calendar-bot.service` | El bot (`.venv/bin/python -m app.main`) | Siempre. Arranca con el server; si se cae, vuelve a los 10 s, sin límite de reintentos |
| `telegram-calendar-bot-backup.service` + `.timer` | Respaldo (`python -m scripts.backup`) | Todos los días 03:30 (+ hasta 10 min al azar). Si el server estaba apagado, corre al prender |
| `telegram-calendar-bot-health.service` + `.timer` | `scripts/healthcheck.sh` | Cada 5 min (primera vez a los 5 min del arranque) |

**Chequeo de salud:** si el bot lleva al menos 3 minutos activo y `data/heartbeat` tiene más de 3 minutos (o 3 vueltas del motor, lo que sea mayor), lo reinicia y deja una línea en el log del sistema. Si el bot está parado a propósito, no hace nada.

**Vigilante de Telegram (`app/bot/watchdog.py`):** el chequeo de salud no ve si Telegram deja de entregar mensajes (los avisos siguen saliendo pero el bot no contesta). Para eso, dentro del bot, si pasan 5 minutos sin una respuesta de Telegram a la consulta de mensajes, o hay mensajes en cola sin procesar hace 5 minutos, deja `telegram_stalled` en el log y se cierra; systemd lo levanta a los 10 s. Cada mensaje o botón recibido deja `update_received` (sin el texto).

**Autoreinicio interno:** si el motor de avisos o la sincronización mueren solos, el bot se cierra y systemd lo levanta limpio.

**Endurecimiento del servicio:** sin privilegios nuevos, `/tmp` privado, sistema de archivos en solo lectura salvo `data/` y `backups/`, home en solo lectura, `umask 077`.

### Comandos

| Para | Comando |
|---|---|
| Logs en vivo | `journalctl -u telegram-calendar-bot -f` |
| Logs de hoy | `journalctl -u telegram-calendar-bot --since today` |
| Solo errores | `journalctl -u telegram-calendar-bot -p warning` |
| Estado | `systemctl status telegram-calendar-bot` |
| Reiniciar | `sudo systemctl restart telegram-calendar-bot` |
| Parar | `sudo systemctl stop telegram-calendar-bot` |
| Arrancar | `sudo systemctl start telegram-calendar-bot` |
| Timers | `systemctl list-timers 'telegram-calendar-bot*'` |
| Respaldo ahora | `sudo systemctl start telegram-calendar-bot-backup` |
| Chequeo ahora | `cd ~/telegram-calendar-bot && .venv/bin/python -m app.healthcheck` |
| Ver la unidad instalada | `systemctl cat telegram-calendar-bot` |

Para ver todos los mensajes del sistema en journalctl sin `sudo`: `sudo usermod -aG systemd-journal $USER` y volver a entrar.

---

## 6. Respaldos y restauración

- **Qué trae cada respaldo:** `bot.db` (copia consistente, se puede hacer con el bot andando), `.env`, `secrets/` y `calendario/` (copias de `/borrartodo`).
- **Dónde:** `backups/`, permisos 600. Se guardan los últimos 14.
- **No respalda los eventos de Google Calendar:** esos viven en Google. Lo que guarda es todo lo propio del bot (usuarios, reglas, avisos, historial).
- Conviene copiar algún respaldo fuera del server cada tanto:
  ```
  scp usuario@mi-server:~/telegram-calendar-bot/backups/respaldo-AAAAMMDD-HHMMSS.tar.gz .
  ```

### Restaurar

```
sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz          # solo la base
sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz todo     # base + .env + secrets
```

Pide escribir `si`, para el bot, guarda la base actual como `data/bot.db.antes-<fecha>` (y `.env`/`secrets` como `.antes-<fecha>` si elegiste `todo`), restaura y vuelve a arrancar.

### Server nuevo desde un respaldo

1. Copiar el código (paquete sin datos) y el respaldo al server nuevo.
2. Extraer el respaldo en una carpeta aparte: `tar -xzf respaldo-....tar.gz`.
3. Poner `bot.db` en `data/`, `.env` en la raíz y `secrets/` en su lugar.
4. `sudo bash deploy/install.sh`.
5. Apagar el bot del server viejo.

---

## 7. Usuarios y permisos

| Rol | Quién | Puede |
|---|---|---|
| **Administrador** | Solo el ID de `ADMIN_TELEGRAM_ID` (nunca se toma de la base) | Todo: eventos, avisos, usuarios, `/estado`, `/sincronizar`, `/borrartodo` |
| **Editor** | Destinatario al que le diste *Permitir editar* en `/usuarios` | Crear, cambiar y borrar eventos; ver todo el calendario; asignar avisos. **No** gestiona usuarios ni ve el estado del sistema |
| **Destinatario** | Invitado y aprobado (ej.: mama) | Recibir sus avisos y tocar **✅ Confirmar**. Si escribe algo, el bot le muestra lo que tiene hoy. No ve tu calendario |

- La identidad es el **ID numérico** de Telegram, nunca el @usuario.
- Los permisos se validan en el servidor en cada comando y cada botón, no solo ocultando menús.
- Los destinatarios ven título, fecha y hora. La descripción solo si la habilitás por evento (Avisos → *Mostrarle también la descripción*). Editores y vos ven todo.

### Recordatorios para otra persona (mamá)

- Se cargan con `recordale a mama ...` (también `avisale a`, `agendale a`, `anotale a`). Ej.: `recordale a mama todos los dias a las 11 pm tomar el remedio` o `recordale a mama el 25/11 a las 10 turno con el medico`.
- Los avisos son para ella; quien lo carga no recibe avisos de ese evento.
- Varios horarios en un mensaje: `recordale a mama todos los dias a las 11 am y 11 pm tomar el remedio` crea **un recordatorio por horario** (Google no admite dos horas en un evento). Unir con `y`: `a las 8 y a las 14 y a las 20`. Una hora de 1 a 6 sin `am`/`pm` no se toma como horario extra.
- A un destinatario le llega un solo botón: **👉 Confirmar** (sin tilde verde: el tilde aparece recién cuando confirma). No tiene "Posponer" ni "Desactivar mis avisos" para no apagar una pastilla sin querer.
- **El aviso del momento pide confirmación:**
  - Cuando toca Confirmar, al administrador le llega `✅ mama confirmó: … Tocó Confirmar a las …`.
  - Si no lo toca, se le repite cada 5 minutos, hasta 5 veces (`🔁 Todavía no lo confirmaste.`).
  - Si igual no confirma, al administrador le llega `⚠️ mama no confirmó: …`.
- **Chat limpio:** cuando confirma, el aviso se transforma en `✅ CONFIRMADO … Lo confirmaste a las …` y el bot borra sus avisos anteriores (menos los que todavía esperan confirmación). Cada insistencia borra la anterior, así en el chat queda un solo aviso. Telegram solo deja borrar mensajes de menos de 48 h; los más viejos quedan. Sus propios mensajes y las respuestas "Hoy tenés" no se borran.
- Los avisos previos (por ejemplo, 1 día antes) no insisten, pero si los confirma también te avisa.
- Cualquiera que no seas vos (destinatario o editor) que toque Confirmar te genera el mensaje `✅ … confirmó`. En el log queda `notification_acked` con `notify_admin`.
- Administrador y editores no tienen insistencias: reciben sus avisos como siempre.

### Sumar a alguien
1. `/invitar Nombre` → enlace `t.me/TuBot?start=...`. Vence en 24 h, sirve una vez, en la base queda solo su hash.
2. La persona lo abre y toca Iniciar → queda pendiente.
3. Te llega la solicitud con su nombre e ID → **Aprobar** o **Rechazar**.

`/usuarios`: aprobar, revocar (pide confirmación; apaga sus avisos), reactivar, permitir/quitar edición, anular invitaciones.

---

## 8. Comandos del bot

| Comando | Admin | Editor | Destinatario |
|---|:-:|:-:|:-:|
| `/start`, `/help` | ✔ | ✔ | ✔ |
| `/nuevo DD/MM HH:MM Título` | ✔ | ✔ | |
| `/pendientes` (ver, cambiar, borrar; series en una línea) | ✔ | ✔ | |
| `/eliminar` | ✔ | ✔ | |
| `/hoy`, `/manana`, `/semana` | ✔ | ✔ | |
| `/misrecordatorios` | ✔ | ✔ | ✔ |
| `/notificaciones` (pausar/reanudar) | | ✔ | ✔ |
| `/salir` | | ✔ | ✔ |
| `/invitar`, `/usuarios` | ✔ | | |
| `/estado` | ✔ | | |
| `/sincronizar` | ✔ | | |
| `/borrartodo` (pide escribir `BORRAR TODO`) | ✔ | | |

Además se le puede escribir en lenguaje natural (admin y editores), sin tildes ni signos:
`recordame manana a las 15 renovar el certificado` · `todos los lunes a las 9 revisar backups` · `avisame 1 dia antes y avisale a juan` · `que tengo esta semana` · `pasa la reunion del jueves a las 16` · `borra el dentista` · `eliminalo`.

---

## 9. Cómo funciona por dentro

### Al crear un evento
Mensaje → identificación y permisos → intérprete (solo describe, no ejecuta) → validación → se pregunta lo que falte → Google Calendar → base local → avisos.

- Avisos por defecto para quien lo crea: `DEFAULT_REMINDERS` (1 día antes y en el momento). Los que ya quedarían en el pasado se saltean. En eventos que se repiten **todos los días** no se agrega "1 día antes" (saldría junto con el aviso del día anterior). Con `recordale a <persona> ...` los avisos por defecto van a esa persona, no a quien lo carga.
- Si hay otros participantes, pregunta **¿A quién más le aviso?**: tocar a alguien le copia tus avisos.
- Duración por defecto: 30 minutos. Eliminar siempre pide confirmación.

### Motor de avisos
- Cada aviso es una fila en la base (`scheduled_notifications`); nada vive en memoria. Revisa cada 30 s.
- Reintentos ante fallas de red: espera 1, 2, 4, 8, 16 min; al 6º intento queda fallido. Si la persona bloqueó el bot, falla de inmediato.
- **Avisos atrasados** (bot caído): hasta 15 min de atraso salen normal; con más atraso sale **uno solo** por evento y persona, marcado "atrasado"; si el evento empezó hace más de 60 min no sale. Los descartados te llegan en un único resumen.
- Entrega **al menos una vez**: si el proceso muere justo después de mandar y antes de guardarlo, ese aviso puede repetirse una vez.
- Posponer crea un aviso nuevo; no cambia el evento en Google. Confirmar recepción no borra nada.

### Sincronización con Google
- Cada 2 min pide solo los cambios (token de sincronización). Unas 720 consultas por día, muy debajo de la cuota gratis.
- Evento movido en Google → sus avisos se mueven (los mismos, no copias). Eliminado → avisos cancelados. Creado a mano → recibe los avisos por defecto para vos.
- Reglas y destinatarios viven solo en la base: la sincronización nunca los pisa.
- Si Google descarta el token, trae todo de nuevo y compara.
- **Eventos que se repiten:** los avisos son de la serie; el bot prepara cada fecha de los próximos 60 días y renueva esa ventana cada 6 h.
- Si falla 3 veces seguidas te avisa una vez, y otra cuando se recupera. Mientras tanto los avisos ya programados siguen saliendo.

---

## 10. Base de datos

SQLite en modo WAL. Las migraciones (Alembic, `app/database/migrations/versions/0001…0006`) corren solas al arrancar.

| Tabla | Guarda |
|---|---|
| `users` | Usuarios: ID de Telegram, chat, nombre, alias, rol, estado, preferencias (pausa) |
| `invitations` | Invitaciones: hash del token, alias, vencimiento, estado |
| `calendar_events` | Espejo de los eventos de Google (simple, serie o fecha de una serie) |
| `event_recipients` | Quién recibe avisos de qué evento y si ve la descripción |
| `reminder_rules` | "Avisar a X, N segundos antes de tal evento" |
| `scheduled_notifications` | Cada aviso concreto: hora, estado, intentos, mensaje enviado |
| `conversation_state` | Lo que el bot espera de cada usuario (vence a los 10 min) |
| `sync_state` | Token de sincronización, última sincronización buena, errores |
| `audit_log` | Historial de acciones y accesos denegados |

Estados de un aviso: `pending`, `processing`, `sent`, `failed`, `cancelled`, `snoozed`, `expired`.

Tipos de aviso (`kind`): `notice` (de una regla), `snooze` (pospuesto), `nag` (insistencia porque no confirmó), `missed` (alerta al administrador). Todos los de una misma vuelta cuelgan del aviso original (`parent_id`).

---

## 11. Actualizar el código

El código vive en un repo de GitHub, rama `main` (si es tu fork, `TU_USUARIO/telegram-calendar-bot`). `.env`, `secrets/` y `data/` no están en git (`.gitignore`); quedan solo en la PC y en el server.

**Actualizar el server** (con tu usuario, sin sudo):
```
bot-update
```
Busca cambios en GitHub; si no hay, no hace nada. Si hay, muestra la lista, hace un respaldo de la base, baja la versión nueva, corre `deploy/install.sh` y espera a ver `bot_ready`. `bot-update --force` reinstala aunque no haya cambios. Script: `scripts/update.sh`; `install.sh` crea el atajo `/usr/local/bin/bot-update`.

**Cómo baja el código el server:** con una clave SSH de solo lectura (deploy key) que es solo de este repo: `~/.ssh/bot_github`, con el alias `github-bot` en `~/.ssh/config`. Se ve y se borra en GitHub → repo → Settings → Deploy keys. El remoto del server es `git@github-bot:TU_USUARIO/telegram-calendar-bot.git`. Si el repo es público, no hace falta clave: alcanza con `https://github.com/TU_USUARIO/telegram-calendar-bot.git`.

**Ojo:** cualquier cambio hecho a mano en los archivos del repo en el server se pisa al actualizar. La configuración va siempre en `.env`.

**Volver a una versión anterior:** en el server, `cd ~/telegram-calendar-bot && git log --oneline` para ver las versiones, `git reset --hard <id>` y `sudo bash deploy/install.sh`. El próximo `bot-update` vuelve a la última.

---

## 12. Si se filtra algo

| Qué | Qué hacer |
|---|---|
| Token del bot | @BotFather → `/revoke` → token nuevo en `.env` → reiniciar |
| Clave de Google | Google Cloud → IAM → Cuentas de servicio → la cuenta → Claves → borrar la vieja y crear otra JSON → reemplazar `secrets/service_account.json` → reiniciar |
| Un respaldo | Trae `.env` y la clave: rotar las dos cosas de arriba |
| Alguien que no debería | `/usuarios` → Revocar. Las invitaciones sin usar se anulan desde ahí |

---

## 13. Problemas comunes

| Síntoma | Causa probable | Solución |
|---|---|---|
| `Conflict: terminated by other getUpdates request` | Hay otra copia del bot andando (¿la PC?) | Dejar una sola |
| `invalid_token` y se reinicia cada 10 s | Token mal copiado o revocado | Corregir `.env` y reiniciar |
| `Configuracion invalida: ...` | Variable inválida en `.env` | El mensaje dice cuál |
| `/estado`: Google Calendar ERROR | Calendario sin compartir, ID mal, API deshabilitada o clave borrada | `.venv/bin/python -m scripts.gcal check` |
| `/estado`: Sincronización ERROR | Sin red o problema de Google | Esperar; si sigue, revisar logs |
| Avisos fallidos en `/estado` | Alguien bloqueó el bot | Que lo desbloquee y haga `/start` |
| Avisos corridos de hora | Reloj del server | `timedatectl` → *System clock synchronized: yes* |
| Un cambio en Google no aparece | Todavía no pasó la sincronización | Esperar 2 min o `/sincronizar` |
| No entiende una frase | Fuera de las reglas | Usar comandos; pasar la frase para sumarla |
| Avisos raros o repetidos | Reglas viejas o eventos mal cargados | `.venv/bin/python -m scripts.diagnose 2` (solo lectura) muestra reglas y avisos |

---

## 14. Código

```
app/
  main.py               arranque, comandos, tareas de fondo
  config.py             variables de entorno
  healthcheck.py        chequeo de salud
  bot/                  capa de Telegram: handlers, permisos, botones, formatos
  gcal/                 Google Calendar: cliente (calendarId fijo), sincronización
  auth/                 credenciales de la cuenta de servicio
  nlp/                  intérprete de español: fechas, intenciones, errores de tipeo
  reminders/            reglas, motor de avisos, textos de aviso, confirmaciones (confirm.py)
  services/             eventos, asistente, conversación, auditoría
  users/                usuarios e invitaciones
  database/             modelos, sesión, migraciones
scripts/                gcal.py, backup.py, restore.sh, healthcheck.sh, diagnose.py
deploy/install.sh       instalador systemd
tests/                  pruebas automáticas
```

Pruebas (en la PC): `.\.venv\Scripts\python -m pytest -q`. Necesitan `requirements-dev.txt` (no se instala en el server).
