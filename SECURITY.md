# Seguridad

## Reportar una falla

Si encontrás una falla de seguridad (por ejemplo, que alguien no autorizado pueda ver o cambiar recordatorios, o que se filtre el token o la clave de Google), **no abras un issue público**. Reportala en privado desde la pestaña **Security → Report a vulnerability** del repo.

Contá qué pasa, cómo reproducirlo y qué versión usás (`/estado` la muestra). Respondo apenas pueda; es un proyecto personal sin plazos garantizados.

## Tus credenciales

- `.env` (token de Telegram) y `secrets/service_account.json` (clave de Google) **nunca** van a git: ya están en `.gitignore`.
- Si alguno se filtra, revocalo enseguida: en `@BotFather` con `/revoke`, y en Google Cloud borrando la clave de la cuenta de servicio. Ver [docs/CONFIGURACION.md](docs/CONFIGURACION.md), sección "Si se filtra algo".
- Los respaldos (`backups/`) incluyen `.env` y la clave: no los compartas.
