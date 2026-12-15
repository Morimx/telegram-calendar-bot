# Bot de recordatorios para Telegram + Google Calendar

Un bot de Telegram que entiende recordatorios escritos como hablamos en Argentina (sin tildes, sin comas, con errores de tipeo), los guarda en un calendario de Google y avisa por Telegram a vos y a quien quieras. Pensado para cuidar a alguien: un familiar mayor recibe el aviso con un solo botón **Confirmar**, y si no lo toca el bot le insiste y te avisa.

**Costo: USD 0.** Telegram Bot API y Google Calendar API son gratis, y el español se interpreta con reglas propias, sin servicios de IA. Corre en cualquier Linux con systemd (una Raspberry Pi alcanza).

```
recordame manana a las 9 llamar al banco
recordale a mama todos los dias a las 11 am y 11 pm tomar el remedio
todos los lunes a las 9 revisar backups avisame 1 hora antes
que tengo esta semana
pasa la reunion del jueves a las 16
borra el dentista
```

## Qué hace

- **Lenguaje natural en español rioplatense:** fechas ("pasado mañana", "el 25/11", "en 20 minutos"), horas ("11 pm", "y media"), repeticiones ("todos los días", "cada lunes"), varios horarios en un mensaje y tolerancia a errores ("borra", "elimna", "recordarme").
- **Google Calendar como fuente:** los eventos van a un calendario secundario; lo que cambies en Google llega al bot en 2 minutos.
- **Avisos para varias personas:** cada una con sus propias anticipaciones ("1 día antes", "en el momento").
- **Modo simple para quien solo lee:** un botón Confirmar, insistencia cada 5 minutos (hasta 5 veces), aviso al administrador cuando confirma o cuando no, y chat limpio (borra los avisos viejos).
- **Roles:** administrador, editores que cargan eventos y destinatarios que solo reciben avisos. Invitaciones de un solo uso.
- **Confiable:** los avisos viven en SQLite y sobreviven a reinicios; reintentos, política para avisos atrasados, respaldo diario, chequeo de salud y vigilante de la conexión con Telegram.

## Empezar

**Guía de instalación paso a paso (para dejarlo andando en un server): [INSTALACION.md](INSTALACION.md).**

O por partes:

1. [Puesta en marcha](#puesta-en-marcha) en tu PC para probarlo.
2. [Google Calendar](#google-calendar): crear el calendario y la cuenta de servicio (gratis, sin tarjeta).
3. [Instalar en un servidor Linux](#instalar-en-un-servidor-linux-servicio-systemd) para dejarlo andando todo el día.

Referencia completa (archivos, `.env`, servicios, usuarios, respaldos, problemas comunes): [docs/CONFIGURACION.md](docs/CONFIGURACION.md).

> El intérprete está hecho para el español de Argentina (voseo: "recordame", "avisale", "borrá"). Otros dialectos funcionan en parte.

## Sincronización con Google Calendar

Lo que cambies directamente en Google Calendar llega al bot solo.

- **Cada 2 minutos** (`SYNC_INTERVAL_SECONDS`) el bot le pide a Google solo lo que cambió desde la vez anterior. Son unas 720 consultas por día, muy por debajo de la cuota gratuita.
- **Evento movido:** sus avisos se mueven. Son los mismos avisos con nueva hora, no copias.
- **Evento eliminado:** sus avisos se cancelan.
- **Evento creado a mano en Google:** recibe un aviso para vos en el momento del evento. Si después lo quitás, no vuelve.
- **Reglas y destinatarios** viven solo en el bot. La sincronización nunca los pisa.
- `/sincronizar` fuerza una pasada. `/estado` muestra la última sincronización buena.

No hay avisos instantáneos de Google (eso exigiría una dirección pública). El retraso máximo es el intervalo: 2 minutos.

### Eventos que se repiten

Google informa la serie y sus excepciones, no cada fecha. El bot pide las fechas concretas de los próximos **60 días** (`SYNC_HORIZON_DAYS`) y le programa los avisos a cada una. Esa ventana se renueva sola cada 6 horas.

- Los avisos son **de la serie**: agregás "1 hora antes" en cualquier fecha y vale para todas.
- Mover o borrar **una** fecha en Google afecta solo el aviso de esa fecha.
- Cambiar la hora de toda la serie mueve todos los avisos.
- "Desactivar mis avisos" apaga la serie completa para esa persona.

### Fallas

| Situación | Qué hace |
|---|---|
| Google no responde | Reintenta en la próxima pasada. No pierde cambios: el token se guarda recién cuando todo se aplicó. |
| Token vencido (Google lo descarta tras un tiempo sin uso) | Trae todo de nuevo y compara. Lo que falta se marca eliminado. |
| 3 fallas seguidas (`SYNC_FAIL_ALERT`) | Te avisa una vez por Telegram, y otra vez cuando se recupera. |
| Un evento mal formado | Se saltea; el resto se sincroniza. |

Mientras la sincronización falla, los avisos ya programados siguen saliendo.

## Lenguaje natural

Se le escribe al bot como a un asistente. Todo se interpreta en el servidor, por reglas, sin servicios de IA.

| Para | Ejemplos |
|---|---|
| Crear | `Recordame mañana a las 15 renovar el certificado` · `El viernes a las 10 tengo reunión con el cliente` · `El 25 de noviembre vence la licencia` |
| Avisos | `...avisame 30 minutos antes` · `Avisame 7 días antes, 1 día antes y el mismo día` |
| Terceros | `...y avisale también a Juan` · `avisale a Juan y Pedro una hora antes` · `avisanos a los dos` |
| Repetir | `Todos los lunes a las 9...` · `Todos los días...` · `Cada primer lunes del mes...` · `El último viernes de cada mes...` · `El 5 de cada mes...` |
| Consultar | `¿Qué tengo hoy?` · `¿Qué tengo esta semana?` · `¿Qué hay el viernes?` |
| Cambiar | `Pasá la renovación del certificado del jueves a las 16` · `Mové la reunión al lunes` · `Cambiá el horario a las 16` |
| Eliminar | `Cancelá la reunión del viernes` · `Eliminar el dentista` · `Borralo` · `Quiero eliminar un evento` (muestra la lista) · comando `/eliminar` |
| Seguir hablando | `Sí, una hora antes` · `Y avisale también a Juan 30 minutos antes` |

Fechas que entiende: hoy, mañana, pasado mañana, días de la semana (`el viernes`, `el lunes que viene`), `el 25`, `25 de noviembre`, `25/11`, `en 30 minutos`, `dentro de dos horas`, `en 3 días`. Horas: `a las 15`, `15:30`, `a las 3 de la tarde`, `al mediodía`, `18hs`.

### Errores de tipeo

Corrige los más comunes antes de interpretar: verbos de borrar o crear mal escritos (`elimna`, `borar`, `canselá`, `recodame`), `maniana`, días y meses con b/v o una letra de más o de menos (`juebes`, `biernes`, `novienbre`). También entiende `saca`, `quita`, `acordame` y `recuerdame`.

Es conservador a propósito: no corrige verbos de mover (`pasar`, `pasear` son títulos comunes) ni nombres propios. Y `sacar` o `cancelar` con hora (`Sacar la basura mañana a las 20`) es un recordatorio, no un borrado.

### Cuándo pregunta en vez de actuar

- Falta la hora, el día o el título.
- Hora entre la 1 y las 6 sin "de la mañana" o "de la tarde".
- Varias coincidencias al cambiar o cancelar: muestra la lista y elegís.
- Coincidencia parcial del nombre: pide confirmación.
- Eliminar: siempre pide confirmación.
- Frase que no encaja en las reglas: muestra ejemplos. No adivina.

### Contexto

Después de crear o cambiar un evento, durante 10 minutos "avisale también a..." o "cambiá el horario..." se refieren a ese evento. La respuesta siempre lo nombra. Pasado ese tiempo, pregunta.

### Límites conocidos

- Es un intérprete por reglas: entiende las formas de la tabla, no cualquier frase.
- La búsqueda por nombre mira los próximos 120 días.
- No usa `dateparser`: un juego de reglas propio es determinista y más fácil de probar. La interfaz `Interpreter` (`app/nlp/parser.py`) permite sumar después un modelo local con Ollama sin tocar el resto.

## Destinatarios

Personas que reciben avisos por Telegram. No necesitan Google Calendar y nunca ven tu calendario.

### Sumar a alguien

1. `/invitar Juan` genera un enlace. Vence en 24 horas y sirve una sola vez.
2. Mandale el enlace solo a esa persona. Al abrirlo y tocar "Iniciar" queda **pendiente**.
3. Te llega la solicitud con su nombre e ID de Telegram. Tocá **Aprobar** o **Rechazar**.

Telegram no deja que un bot le escriba a quien nunca lo inició: por eso el enlace. La identidad es el ID numérico; el nombre de usuario no se usa. En la base queda solo el hash del token.

### Al crear un evento

Si hay otros participantes, el bot pregunta **¿A quién más le aviso?** con un botón por persona. Tocar a alguien le copia tus mismos avisos (tocar de nuevo los quita). **Listo** cierra la pregunta.

### Asignarle avisos

`/pendientes` > evento > **Avisos** > **Avisos de Juan**. Cada persona tiene sus propias anticipaciones.

Por defecto el destinatario ve título, fecha y hora. La descripción se comparte solo si tocás "Mostrarle también la descripción" en ese evento.

### Gestionar

`/usuarios` lista destinatarios e invitaciones sin usar, con botones para aprobar, revocar (pide confirmación), reactivar o anular una invitación. Al revocar se apagan sus reglas y avisos; al reactivar hay que asignarlos de nuevo.

### Permitir editar

En `/usuarios`, junto a cada destinatario activo, está **Permitir editar** (pide confirmación). Esa persona pasa a **editor**:

- Puede: crear, cambiar y eliminar eventos (comandos y lenguaje natural), ver todo el calendario Recordatorios (`/pendientes`, `/hoy`, `/semana`) y asignar avisos.
- No puede: invitar, aprobar ni revocar usuarios, ver `/estado` ni usar `/sincronizar`.
- Sus avisos traen descripción y botones de modificar o cancelar.

**Quitar edición** la devuelve a destinataria. Revocarla o que use `/salir` le quita todo acceso.

### Comandos del destinatario

| Comando | Qué hace |
|---|---|
| `/misrecordatorios` | Sus eventos asignados y sus avisos. |
| `/notificaciones` | Pausar o reanudar todos sus avisos. |
| `/salir` | Dejar de participar (pide confirmación). Para volver necesita otra invitación. |

Un destinatario no puede crear, cambiar ni borrar eventos, ni ver datos de otros. Se valida en el backend en cada comando y en cada botón, no solo ocultando el menú.

## Avisos

- Cada evento nuevo trae dos avisos para quien lo crea: **1 día antes** y **en el momento**. Se cambian con `DEFAULT_REMINDERS` en `.env` (ej.: `1 día, 1 hora, en el momento`). Si el evento es para dentro de menos de un día, el de 1 día se saltea.
- Los de día completo usan las 09:00 (`ALL_DAY_REMINDER_TIME`): el día anterior y ese día.
- Los eventos creados a mano en Google reciben los mismos avisos, para vos.
- Más avisos: botones al crear el evento, o `/pendientes` > evento > **Avisos**. "Otra anticipación" acepta texto: `45 min`, `2 horas`, `3 días`, `1 semana`.
- Cada aviso llega con botones: confirmar recepción, posponer 10 min / 30 min / 1 hora, desactivar mis avisos. Posponer **no** cambia el evento en Google Calendar.
- Si el evento cambia de fecha, sus avisos se mueven solos. Si se elimina, se cancelan.

### Persistencia

Los avisos viven en SQLite (`scheduled_notifications`), no en memoria. Un motor los revisa cada 30 segundos. Tras un reinicio sigue donde quedó.

### Reintentos

| Falla | Qué hace |
|---|---|
| Red o Telegram caído | Reintenta a 1, 2, 4, 8 y 16 min. Al sexto intento queda `fallida`. |
| Telegram pide esperar (flood) | Espera lo que Telegram indica. No cuenta como intento. |
| Usuario bloqueó el bot | `fallida` de inmediato. |

### Avisos atrasados (tras una caída)

| Situación | Resultado |
|---|---|
| Atraso de hasta 15 min | Sale normal. |
| Más atraso, y el evento empezó hace menos de 60 min (o no empezó) | Sale **uno solo** por evento, marcado "atrasado". Los demás vencen. |
| El evento empezó hace más de 60 min | No sale. Queda `vencida`. |

Los vencidos se informan al administrador en un único mensaje resumen. Los límites se cambian con `LATE_GRACE_MINUTES` y `LATE_EVENT_LIMIT_MINUTES`.

### Garantía de entrega

**Al menos una vez.** Telegram y SQLite no comparten transacción: si el proceso muere justo después de que Telegram acepta un mensaje y antes de guardarlo como enviado, ese aviso sale otra vez al reiniciar. Es raro, y se prefiere a perder un aviso. Entrega "exactamente una vez" no se puede garantizar.

`/estado` muestra cuántos avisos hay pendientes, fallidos y vencidos.

## Comandos (administrador)

`/borrartodo` borra **todos** los eventos del calendario Recordatorios. Solo el administrador. Pide escribir exactamente `BORRAR TODO` (cualquier otra respuesta cancela; vence en 10 minutos). Antes guarda una copia de los eventos en `data/backups/` (`BACKUP_DIR`). El bot no restaura esa copia solo.

| Comando | Qué hace |
|---|---|
| `/nuevo DD/MM HH:MM Título` | Crea un recordatorio. Sin hora: día completo. Acepta `hoy` y `mañana`. Dura 30 minutos. |
| `/pendientes` | Lista los próximos 30 días. Tocar uno permite cambiar fecha, cambiar título o eliminar. |
| `/hoy`, `/manana`, `/semana` | Agenda de solo lectura. |
| `/estado` | Estado del bot, la base y Google Calendar. |

Eliminar siempre pide confirmación. En eventos que se repiten, los cambios afectan solo a la fecha elegida.

## Requisitos

- Python 3.11 o superior.
- Una cuenta de Telegram.

## Puesta en marcha

1. Crear el bot: en Telegram, hablarle a `@BotFather`, enviar `/newbot` y seguir los pasos. Guardar el token.
2. Preparar el entorno (PowerShell en Windows):

   ```
   py -3.13 -m venv .venv
   .\.venv\Scripts\python -m pip install -r requirements-dev.txt
   Copy-Item .env.example .env
   ```

   En Linux: `python3 -m venv .venv`, `.venv/bin/python -m pip install -r requirements-dev.txt`, `cp .env.example .env`.
3. Editar `.env`: pegar el token en `TELEGRAM_BOT_TOKEN`. Dejar `ADMIN_TELEGRAM_ID=0`.
4. Arrancar: `.\.venv\Scripts\python -m app.main`
5. Enviarle `/start` al bot. Responde con tu Telegram User ID.
6. Frenar con Ctrl+C. Poner ese número en `ADMIN_TELEGRAM_ID`. Arrancar de nuevo.
7. Enviar `/start` otra vez: ahora te reconoce como administrador.

## Google Calendar

Se hace una sola vez. No pide tarjeta ni facturación. Nada vence.

El bot usa una **cuenta de servicio**: una identidad propia del proyecto de Google Cloud. Solo puede ver los calendarios que le compartas. Tu calendario principal queda fuera de su alcance porque Google se lo niega, no solo por el código.

1. **Calendario.** En calendar.google.com: Otros calendarios > `+` > Crear calendario > nombre `Recordatorios`.
2. **Proyecto y API.** En console.cloud.google.com: crear un proyecto y habilitar "Google Calendar API".
3. **Cuenta de servicio.** IAM y administración > Cuentas de servicio > Crear cuenta de servicio. Poner un nombre (por ejemplo `bot-recordatorios`). No asignar roles ni accesos: saltear esos pasos.
4. **Clave.** Abrir la cuenta creada > pestaña Claves > Agregar clave > Crear clave nueva > JSON. Guardar el archivo como `secrets/service_account.json`.
5. **Compartir.** Ver el correo de la cuenta: `.\.venv\Scripts\python -m scripts.gcal email`. En Google Calendar: Configuración del calendario "Recordatorios" > Compartir con personas específicas > agregar ese correo con permiso **Hacer cambios en eventos**.
6. **ID.** En la misma pantalla de configuración, sección "Integrar el calendario", copiar el "ID de calendario" (termina en `@group.calendar.google.com`) a `GOOGLE_CALENDAR_ID` en `.env`.
7. **Probar.** `.\.venv\Scripts\python -m scripts.gcal check` (solo lectura).

Permiso pedido: solo `calendar.events`.

El archivo `secrets/service_account.json` es una credencial: quien lo tenga puede leer y escribir en "Recordatorios". No subirlo a git ni compartirlo. Si se filtra: borrar esa clave en Google Cloud (pestaña Claves) y crear otra.

Nunca compartas tu calendario principal con la cuenta de servicio. Aunque lo hicieras, el bot rechaza cualquier ID que no sea de calendario secundario.

Los eventos que cree el bot figuran como creados por la cuenta de servicio.

## Pruebas

```
.\.venv\Scripts\python -m pytest -q
```

## Estructura

```
app/
  main.py            arranque, registro de handlers
  config.py          variables de entorno
  logging_config.py  logs y tachado de secretos
  bot/               capa de Telegram (handlers, permisos, límite de mensajes)
  auth/              credenciales de la cuenta de servicio
  gcal/              gateway de Google Calendar (único acceso, calendarId fijo)
  users/             usuarios
  services/          auditoría
  database/          modelos, sesión y migraciones Alembic
tests/
```

## Seguridad

- El administrador es únicamente el ID de `ADMIN_TELEGRAM_ID`. Una fila en la base nunca da permisos de administrador.
- Los comandos restringidos no responden a desconocidos; el intento queda en `audit_log`.
- El token no aparece en logs: se tacha con `***`.
- Si el token se filtra: `/revoke` en `@BotFather` y actualizar `.env`.

## Errores comunes

| Síntoma | Causa | Solución |
|---|---|---|
| `Configuracion invalida: telegram_bot_token` | Falta `.env` o el token | Completar `.env` y correr desde la carpeta del proyecto |
| `invalid_token` y el bot se cierra | Token mal copiado o revocado | Copiarlo de nuevo desde BotFather |
| `Conflict: terminated by other getUpdates request` | Hay otra instancia con el mismo token | Dejar una sola corriendo |
| El bot no responde nada | Chat de grupo, o usuario no autorizado | Escribirle en privado; revisar `ADMIN_TELEGRAM_ID` |
| `Falta la clave de la cuenta de servicio` | No está `secrets/service_account.json` | Paso 4 |
| `no es una clave de cuenta de servicio` | Se bajó un cliente OAuth en vez de la clave | Crear la clave desde la cuenta de servicio (paso 4) |
| `Google no encuentra el calendario` | ID mal copiado o calendario sin compartir | Pasos 5 y 6 |
| `compartido solo para lectura` | Permiso insuficiente al compartir | Cambiar a "Hacer cambios en eventos" |
| `no es un calendario secundario` | Se copió el ID del calendario principal | Usar el que termina en `@group.calendar.google.com` |
| No deja crear la clave ("key creation is not allowed") | Política de una organización de Google Workspace | Usar un proyecto de una cuenta personal, o pedir la excepción al administrador |
| `admin_menu_not_set` en el log | El admin todavía no le escribió al bot | Enviar `/start` y reiniciar |

## Base de datos

SQLite en `data/bot.db`. Las migraciones se aplican solas al arrancar. Para crear una nueva revisión:

```
.\.venv\Scripts\python -m alembic revision --autogenerate -m "descripcion"
```

## Instalar en un servidor Linux (servicio systemd)

Requisitos: Linux con systemd, Python 3.11 o superior, `python3-venv` (Debian/Ubuntu: `sudo apt install python3-venv`) y la hora sincronizada (`timedatectl` tiene que decir `System clock synchronized: yes`).

**Importante:** una sola copia del bot puede estar andando. Si corren dos con el mismo token, Telegram las corta (`Conflict`) y los avisos pueden salir dobles.

### Primera vez

1. Si lo estuviste probando en la PC, **frená el bot** (Ctrl+C).
2. En el server, bajá el código:
   ```
   git clone https://github.com/TU_USUARIO/telegram-calendar-bot.git ~/telegram-calendar-bot
   cd ~/telegram-calendar-bot
   ```
   (Si usás tu propio fork privado, cloná con una *deploy key* de solo lectura: ver [docs/CONFIGURACION.md](docs/CONFIGURACION.md), sección "Actualizar el código".)
3. Copiá desde la PC lo que **no** está en git: `.env` y la clave de Google.
   ```
   scp .env usuario@server:~/telegram-calendar-bot/
   scp -r secrets usuario@server:~/telegram-calendar-bot/
   ```
   Si querés conservar los eventos y avisos de la prueba, copiá también `data/bot.db`.
4. Instalá:
   ```
   sudo bash deploy/install.sh
   ```
   Crea el entorno de Python, instala dependencias y deja en systemd:
   - `telegram-calendar-bot`: el bot. Arranca con el server y se levanta solo si se cae.
   - `telegram-calendar-bot-backup.timer`: respaldo diario a las 03:30 en `backups/` (guarda 14).
   - `telegram-calendar-bot-health.timer`: cada 5 minutos revisa que el motor de avisos ande; si quedó colgado, reinicia el bot.
   - El comando `bot-update` para actualizar.
5. Mandale `/estado` al bot.

### Día a día

| Para | Comando |
|---|---|
| Ver logs en vivo | `journalctl -u telegram-calendar-bot -f` |
| Estado | `systemctl status telegram-calendar-bot` |
| Reiniciar | `sudo systemctl restart telegram-calendar-bot` |
| Parar | `sudo systemctl stop telegram-calendar-bot` |
| Respaldo ahora | `sudo systemctl start telegram-calendar-bot-backup` |
| Próximos timers | `systemctl list-timers 'telegram-calendar-bot*'` |

### Actualizar el código

En el server, con tu usuario (sin sudo):
```
bot-update
```
Baja lo nuevo de GitHub, hace un respaldo de la base, reinstala y espera a que el bot arranque. Si no hay cambios, no hace nada. Las migraciones de la base corren solas. No toca `.env`, `secrets/` ni `data/`.

### Respaldos y restauración

Cada respaldo (`backups/respaldo-AAAAMMDD-HHMMSS.tar.gz`) tiene una copia consistente de la base, `.env`, `secrets/` y las copias de `/borrartodo`. Permisos 600: solo tu usuario. Conviene copiarlos también fuera del server de vez en cuando.

```
sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz          # solo la base
sudo bash scripts/restore.sh backups/respaldo-AAAAMMDD-HHMMSS.tar.gz todo     # base, .env y secrets
```
Pide confirmación, para el bot, guarda la base actual como `data/bot.db.antes-<fecha>` y vuelve a arrancarlo.

## Contribuir

Issues y pull requests son bienvenidos. Antes de mandar un cambio, corré las pruebas (`python -m pytest`); las corre también GitHub Actions en cada push. Si encontrás una falla de seguridad, no abras un issue público: mirá [SECURITY.md](SECURITY.md).

## Licencia

[MIT](LICENSE).
