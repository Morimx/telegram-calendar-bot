"""Lectura estricta de callback_data ('accion:numero[:numero...]').

Un boton puede ser reenviado o fabricado: aca solo se valida la forma. Los
permisos y la existencia de lo referido se comprueban despues, en cada handler.
"""


def parse_callback(
    data: str | None, sizes: dict[str, int | tuple[int, ...]]
) -> tuple[str, list[int]] | None:
    """'rl:12:600' -> ('rl', [12, 600]). None si no tiene la forma esperada."""
    parts = (data or "").split(":")
    action, args = parts[0], parts[1:]
    allowed = sizes.get(action)
    if allowed is None:
        return None
    if len(args) not in ((allowed,) if isinstance(allowed, int) else allowed):
        return None
    if not all(arg.isdigit() and len(arg) <= 12 for arg in args):
        return None
    return action, [int(arg) for arg in args]
