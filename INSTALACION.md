# Instalación paso a paso

Guía para dejar el bot andando las 24 horas en un server Linux. No hace falta saber programar: son comandos para copiar y pegar. Tiempo estimado: 30 a 45 minutos.

Todo es gratis: Telegram, Google Calendar y el bot. Lo único que necesitás es una máquina con Linux prendida todo el día (una Raspberry Pi, una PC vieja o un VPS).

---

## 0. Qué necesitás

- Un server **Linux con systemd** (Debian, Ubuntu, Raspberry Pi OS, etc.) con internet y acceso por terminal.
- **Python 3.11 o superior.** Para ver cuál tenés: `python3 --version`.
- Una cuenta de **Telegram** y una de **Google**.

En el server, instalá lo necesario (Debian/Ubuntu/Raspberry Pi OS):

```bash
sudo apt update && sudo apt install -y git python3 python3-venv
```

Revisá que la hora esté sincronizada (Google rechaza la conexión si el reloj está mal):

```bash
timedatectl | grep synchronized
```

Tiene que decir `System clock synchronized: yes`. Si dice `no`: `sudo timedatectl set-ntp true`.

---

## 1. Crear el bot en Telegram

1. En Telegram, abrí un chat con **@BotFather**.
2. Mandale `/newbot`.
3. Elegí un nombre (lo que se ve, ej. `Recordatorios`) y un usuario que termine en `bot` (ej. `mis_recordatorios_bot`).
4. BotFather te da un **token** parecido a `123456789:AAH...`. Guardalo: es la contraseña del bot. No lo compartas ni lo subas a ningún lado.

---

## 2. Bajar el bot al server

```bash
git clone https://github.com/Morimx/telegram-calendar-bot.git ~/telegram-calendar-bot
cd ~/telegram-calendar-bot
cp .env.example .env
mkdir -p secrets
```

---

## 3. Preparar Google Calendar

Se hace una sola vez. No pide tarjeta ni facturación.

El bot usa una **cuenta de servicio**: una identidad propia que solo puede ver los calendarios que le compartas. Tu calendario principal queda fuera de su alcance.

1. **Crear el calendario.** En [calendar.google.com](https://calendar.google.com): a la izquierda, *Otros calendarios* → `+` → *Crear calendario* → nombre `Recordatorios` → *Crear calendario*.
2. **Crear un proyecto.** En [console.cloud.google.com](https://console.cloud.google.com): arriba, selector de proyectos → *Proyecto nuevo* → cualquier nombre → *Crear*.
3. **Habilitar la API.** Con el proyecto elegido: buscá "Google Calendar API" en la barra de arriba → *Habilitar*.
4. **Crear la cuenta de servicio.** Menú → *IAM y administración* → *Cuentas de servicio* → *Crear cuenta de servicio*. Nombre: `bot-recordatorios`. En los pasos de roles y accesos no elijas nada: tocá *Continuar* y *Listo*.
5. **Crear la clave.** Abrí la cuenta que creaste → pestaña *Claves* → *Agregar clave* → *Crear clave nueva* → *JSON* → *Crear*. Se descarga un archivo `.json`.
6. **Subir la clave al server** con el nombre `service_account.json`. Desde tu PC (cambiá la ruta, el usuario y el server):
   ```bash
   scp RUTA/AL/ARCHIVO.json usuario@server:~/telegram-calendar-bot/secrets/service_account.json
   ```
   Este archivo es una credencial: no lo compartas ni lo subas a git (ya está excluido en `.gitignore`).
7. **Compartir el calendario con la cuenta de servicio.** Para ver el correo de la cuenta, en el server:
   ```bash
   cd ~/telegram-calendar-bot && python3 -c "import json; print(json.load(open('secrets/service_account.json'))['client_email'])"
   ```
   En Google Calendar: configuración del calendario *Recordatorios* → *Compartir con personas específicas* → *Agregar personas* → pegá ese correo → permiso **Hacer cambios en eventos** → *Enviar*.
8. **Copiar el ID del calendario.** En esa misma configuración, sección *Integrar el calendario*: copiá el **ID de calendario** (termina en `@group.calendar.google.com`).

> Nunca compartas tu calendario principal con la cuenta de servicio. El bot igual rechaza cualquier calendario que no sea secundario.

---

## 4. Completar la configuración

Editá el archivo `.env`:

```bash
nano ~/telegram-calendar-bot/.env
```

Completá estas tres líneas (el resto puede quedar como está):

```
TELEGRAM_BOT_TOKEN=el token que te dio BotFather
ADMIN_TELEGRAM_ID=0
GOOGLE_CALENDAR_ID=el ID que copiaste, termina en @group.calendar.google.com
```

Guardá con `Ctrl+O`, `Enter`, y salí con `Ctrl+X`.

`ADMIN_TELEGRAM_ID=0` es a propósito: el bot arranca en modo configuración para decirte tu ID en el paso 6.

Si tu zona horaria no es Argentina, cambiá también `TIMEZONE` (ej. `America/Montevideo`, `Europe/Madrid`).

---

## 5. Instalar

```bash
cd ~/telegram-calendar-bot && sudo bash deploy/install.sh
```

Corrélo con `sudo` desde tu usuario normal (no como root): el bot corre con tu usuario. El instalador:

- crea el entorno de Python e instala las dependencias,
- registra el bot como servicio de systemd (arranca solo al prender el server y se levanta solo si se cae),
- programa un respaldo diario a las 03:30 y un chequeo de salud cada 5 minutos,
- crea el comando `bot-update` para actualizar.

---

## 6. Hacerte administrador

1. En Telegram, abrí tu bot y mandale `/start`. Te responde con tu **Telegram User ID** (un número).
2. Ponelo en `.env`:
   ```bash
   nano ~/telegram-calendar-bot/.env
   ```
   `ADMIN_TELEGRAM_ID=tu número`
3. Reiniciá el bot:
   ```bash
   sudo systemctl restart telegram-calendar-bot
   ```
4. Mandale `/start` de nuevo: ahora te reconoce como administrador. Probá `/estado`: tiene que decir que Google Calendar está conectado.

Listo. Probá escribirle: `recordame en 5 minutos probar el bot`.

---

## 7. Sumar a otras personas

1. Mandale al bot `/invitar Nombre` (ej. `/invitar Mama`). Te da un enlace de un solo uso que vence en 24 horas.
2. Mandale ese enlace a la persona. Cuando lo abre y toca *Iniciar*, te llega un pedido para aprobarla.
3. Por defecto es **destinatario**: solo recibe avisos, con un único botón *Confirmar*. Desde `/usuarios` podés darle permiso para crear eventos (**editor**).

Para cargarle un recordatorio a alguien: `recordale a mama todos los dias a las 9 tomar el remedio`.

---

## 8. Actualizar

Cuando haya una versión nueva, en el server:

```bash
bot-update
```

Baja lo nuevo, hace un respaldo de la base, reinstala y espera a que el bot arranque. Si no hay cambios, no hace nada. Nunca toca `.env`, `secrets/` ni `data/`.

---

## Comandos útiles en el server

| Para | Comando |
|---|---|
| Ver si está andando | `systemctl status telegram-calendar-bot` |
| Ver los logs en vivo | `journalctl -u telegram-calendar-bot -f` |
| Reiniciar | `sudo systemctl restart telegram-calendar-bot` |
| Hacer un respaldo ahora | `sudo systemctl start telegram-calendar-bot-backup` |
| Actualizar | `bot-update` |

Los respaldos quedan en `~/telegram-calendar-bot/backups/` e incluyen `.env` y la clave de Google: no los compartas, pero conviene guardar una copia fuera del server.

---

## Problemas comunes

| Síntoma | Qué hacer |
|---|---|
| El instalador dice `Falta .env` | Hiciste el paso 2 (`cp .env.example .env`)? |
| `/estado` dice que Google falla | Revisá que el calendario esté compartido con el correo de la cuenta de servicio (paso 3.7) con permiso *Hacer cambios en eventos*, y que `GOOGLE_CALENDAR_ID` sea el ID y no el nombre. |
| `no es un calendario secundario` | Copiaste el ID del calendario principal. Usá el de *Recordatorios*. |
| El bot no contesta | `journalctl -u telegram-calendar-bot -n 50`. Si dice `Conflict`, hay otra copia del bot corriendo con el mismo token: frenala. |
| Contesta a veces sí y a veces no | Suele ser IPv6 roto en la red. El bot usa IPv4 por defecto (`TELEGRAM_FORCE_IPV4=true`). |
| Avisos a deshoras | Revisá `TIMEZONE` en `.env` y que la hora del server esté sincronizada. |

Referencia completa de la configuración: [docs/CONFIGURACION.md](docs/CONFIGURACION.md).
