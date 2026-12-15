"""Conexion con Telegram.

Si la red IPv6 del server queda rota (pasa seguido despues de un corte de
luz, cuando el router se reinicia), httpx a veces intenta IPv6 y falla con
ConnectError: el bot contesta algunas veces si y otras no. Con force_ipv4
las conexiones salen solo por IPv4, y un intento de conexion fallido se
reintenta solo antes de dar error.
"""

import httpx
from telegram.request import HTTPXRequest

CONNECT_RETRIES = 2


class TelegramRequest(HTTPXRequest):
    def __init__(self, *, force_ipv4: bool = True, **kwargs) -> None:
        self._force_ipv4 = force_ipv4
        super().__init__(**kwargs)

    def _build_client(self) -> httpx.AsyncClient:
        # Un transporte nuevo cada vez: PTB vuelve a crear el cliente al reiniciarse.
        kwargs = dict(self._client_kwargs)
        kwargs["transport"] = httpx.AsyncHTTPTransport(
            limits=kwargs["limits"],
            http1=kwargs.get("http1", True),
            http2=kwargs.get("http2", False),
            # Ligarse a 0.0.0.0 obliga a usar IPv4.
            local_address="0.0.0.0" if self._force_ipv4 else None,
            retries=CONNECT_RETRIES,  # solo reintenta errores al conectar
        )
        return httpx.AsyncClient(**kwargs)
