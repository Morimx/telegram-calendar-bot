"""Botones. callback_data admite 64 bytes: solo viaja 'accion:ID interno'.
Cada callback se vuelve a validar en el backend (rol, evento, calendario)."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.gcal.events import EventView

MAX_LABEL = 40
REMINDER_PRESETS = [(600, "10 min"), (1800, "30 min"), (3600, "1 hora"), (86400, "1 día")]


def event_list_keyboard(
    items: list[tuple[int, str]], action: str = "ev"
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(label[:MAX_LABEL], callback_data=f"{action}:{event_id}")]
            for event_id, label in items
        ]
    )


def event_card_keyboard(event_id: int, event: EventView) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("Cambiar fecha", callback_data=f"mv:{event_id}"),
            InlineKeyboardButton("Cambiar título", callback_data=f"rn:{event_id}"),
        ],
        [
            InlineKeyboardButton("Avisos", callback_data=f"rs:{event_id}"),
            InlineKeyboardButton("Eliminar", callback_data=f"del:{event_id}"),
        ],
    ]
    if event.html_link:
        rows.append([InlineKeyboardButton("Ver en Google Calendar", url=event.html_link)])
    return InlineKeyboardMarkup(rows)


def confirm_delete_keyboard(event_id: int, recurring: bool = False) -> InlineKeyboardMarkup:
    if recurring:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("Solo esta fecha", callback_data=f"delok:{event_id}")],
                [InlineKeyboardButton("Toda la serie", callback_data=f"delser:{event_id}")],
                [InlineKeyboardButton("No, cancelar", callback_data=f"ev:{event_id}")],
            ]
        )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Sí, eliminar", callback_data=f"delok:{event_id}"),
                InlineKeyboardButton("No, cancelar", callback_data=f"ev:{event_id}"),
            ]
        ]
    )


def _preset_row(event_id: int, target_id: int | None = None) -> list[InlineKeyboardButton]:
    suffix = "" if target_id is None else f":{target_id}"
    return [
        InlineKeyboardButton(label, callback_data=f"rl:{event_id}:{seconds}{suffix}")
        for seconds, label in REMINDER_PRESETS
    ]


def creation_keyboard(
    event_id: int, people: list[tuple[int, str, bool]], presets: bool = True
) -> InlineKeyboardMarkup:
    """Al crear: a quien mas avisar (tocar agrega o quita) y avisos propios."""
    rows: list[list[InlineKeyboardButton]] = []
    buttons = [
        InlineKeyboardButton(
            (f"✅ {alias}" if on else f"Avisar a {alias}")[:MAX_LABEL],
            callback_data=f"nw:{event_id}:{user_id}",
        )
        for user_id, alias, on in people
    ]
    rows += [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    if presets:
        rows += reminder_offer_keyboard(event_id).inline_keyboard
    if people:
        rows.append([InlineKeyboardButton("Listo", callback_data=f"nd:{event_id}")])
    return InlineKeyboardMarkup(rows)


def reminder_offer_keyboard(event_id: int) -> InlineKeyboardMarkup:
    """Se ofrece al crear un evento: avisos previos con un toque."""
    return InlineKeyboardMarkup(
        [
            _preset_row(event_id),
            [
                InlineKeyboardButton("Otra anticipación", callback_data=f"ro:{event_id}"),
                InlineKeyboardButton("Ver avisos", callback_data=f"rs:{event_id}"),
            ],
        ]
    )


def rules_keyboard(
    event_id: int,
    rules: list[tuple[int, str]],
    target_id: int | None = None,
    detail_button: str | None = None,
    people: list[tuple[int, str]] | None = None,
) -> InlineKeyboardMarkup:
    """Panel de avisos. target_id None = avisos del propio administrador."""
    suffix = "" if target_id is None else f":{target_id}"
    rows = [
        [InlineKeyboardButton(label[:MAX_LABEL], callback_data=f"rx:{rule_id}")]
        for rule_id, label in rules
    ]
    rows.append(_preset_row(event_id, target_id))
    rows.append(
        [InlineKeyboardButton("Otra anticipación", callback_data=f"ro:{event_id}{suffix}")]
    )
    if detail_button and target_id is not None:
        rows.append(
            [InlineKeyboardButton(detail_button, callback_data=f"rd:{event_id}:{target_id}")]
        )
    for user_id, label in people or []:
        rows.append(
            [InlineKeyboardButton(label[:MAX_LABEL], callback_data=f"rs:{event_id}:{user_id}")]
        )
    rows.append([InlineKeyboardButton("Volver al evento", callback_data=f"ev:{event_id}")])
    return InlineKeyboardMarkup(rows)
