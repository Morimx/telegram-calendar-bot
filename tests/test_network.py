"""Conexion con Telegram: solo IPv4 y reintento al conectar."""

from app.bot.network import CONNECT_RETRIES, TelegramRequest


def pool(request):
    return request._client._transport._pool


def test_forces_ipv4_and_retries():
    p = pool(TelegramRequest(connection_pool_size=8))
    assert p._local_address == "0.0.0.0" and p._retries == CONNECT_RETRIES
    assert p._max_connections == 8


def test_ipv4_can_be_turned_off():
    assert pool(TelegramRequest(force_ipv4=False))._local_address is None


async def test_client_is_rebuilt_after_shutdown():
    request = TelegramRequest()
    first = request._client._transport
    await request.initialize()
    await request.shutdown()
    await request.initialize()  # PTB crea un cliente nuevo: transporte nuevo, no el cerrado
    assert request._client._transport is not first
    await request.shutdown()
