"""Menus de comandos por rol. Es comodidad visual: la seguridad vive en
permissions.py, que valida cada comando en el backend."""

from telegram import BotCommand

PUBLIC_COMMANDS = [
    BotCommand("start", "Iniciar"),
    BotCommand("help", "Ayuda"),
]

# Menu minimo: el destinatario solo lee el aviso y toca Confirmar.
RECIPIENT_COMMANDS = PUBLIC_COMMANDS + [
    BotCommand("misrecordatorios", "Qué tengo agendado"),
]

ADMIN_COMMANDS = PUBLIC_COMMANDS + [
    BotCommand("nuevo", "Crear recordatorio"),
    BotCommand("pendientes", "Ver, cambiar o eliminar recordatorios"),
    BotCommand("eliminar", "Eliminar un recordatorio"),
    BotCommand("hoy", "Recordatorios de hoy"),
    BotCommand("manana", "Recordatorios de mañana"),
    BotCommand("semana", "Agenda de los próximos 7 días"),
    BotCommand("invitar", "Invitar a un destinatario"),
    BotCommand("usuarios", "Gestionar usuarios"),
    BotCommand("sincronizar", "Traer los cambios de Google Calendar"),
    BotCommand("borrartodo", "Borrar todo el calendario"),
    BotCommand("estado", "Estado general de servicios"),
]

EDITOR_COMMANDS = PUBLIC_COMMANDS + [
    BotCommand("nuevo", "Crear recordatorio"),
    BotCommand("pendientes", "Ver, cambiar o eliminar recordatorios"),
    BotCommand("eliminar", "Eliminar un recordatorio"),
    BotCommand("hoy", "Recordatorios de hoy"),
    BotCommand("manana", "Recordatorios de mañana"),
    BotCommand("semana", "Agenda de los próximos 7 días"),
    BotCommand("misrecordatorios", "Mis avisos"),
    BotCommand("notificaciones", "Pausar o reanudar mis avisos"),
    BotCommand("salir", "Dejar de participar"),
]
