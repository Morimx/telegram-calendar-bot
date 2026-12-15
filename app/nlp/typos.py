"""Correccion de errores de tipeo frecuentes, antes de interpretar.

Conservadora a proposito: corregir de mas cambia el sentido del pedido.
- Palabras sueltas conocidas: "maniana" -> "mañana".
- Dias y meses mal escritos: "juebes" -> "jueves", "novienbre" -> "noviembre".
- El verbo del comienzo, solo para pedidos de borrar y de crear:
  "elimna", "borar", "canselá", "recodame". Los verbos de "mover" no se
  corrigen: "pasar" o "pasear" son titulos comunes y terminarian moviendo
  un evento por error.
"""

import difflib
import re
import unicodedata

WORDS = {
    "maniana": "mañana",
    "mñana": "mañana",
    "mañna": "mañana",
    "manaña": "mañana",
    "mannana": "mañana",
    "hoi": "hoy",
}
CALENDAR_WORDS = [
    "lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo",
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "septiembre", "setiembre", "octubre", "noviembre", "diciembre",
]  # fmt: skip
LEAD_VERBS = [
    # borrar
    "eliminar", "elimina", "eliminalo", "eliminala",
    "borrar", "borra", "borralo", "borrala",
    "cancelar", "cancela", "cancelalo", "cancelala",
    "anular", "anula", "anulalo", "anulala",
    "sacar", "saca", "sacalo", "sacala",
    "quitar", "quita", "quitalo", "quitala",
    # crear
    "recordame", "recordarme", "recorda", "acordame", "agendame", "agendar", "agenda",
    "recordale", "recordales", "agendale", "anotale",
    "anotame", "anota", "avisame", "avisale", "avisales", "avisanos", "programa", "programame",
]  # fmt: skip
# Palabras que pueden ir antes del verbo: "quiero eliminar", "por favor borrá".
LEADING_FILLER = {
    "quiero", "quisiera", "necesito", "hay", "que", "me", "podes", "podrias",
    "por", "favor", "y", "che", "porfa",
}  # fmt: skip
CUTOFF = 0.85
TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)


def _plain(word: str) -> str:
    text = unicodedata.normalize("NFKD", word.lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _sound(word: str) -> str:
    """Clave fonetica rioplatense: b/v y s/z suenan igual."""
    return word.replace("b", "v").replace("z", "s")


def _close(word: str, options: list[str]) -> str | None:
    """Opcion parecida (misma inicial, largo similar) o None."""
    if len(word) < 4:
        return None
    for option in options:  # "juebes" -> "jueves", "biernes" -> "viernes"
        if _sound(option) == _sound(word):
            return option
    candidates = [o for o in options if o[0] == word[0] and abs(len(o) - len(word)) <= 2]
    match = difflib.get_close_matches(word, candidates, n=1, cutoff=CUTOFF)
    return match[0] if match else None


def fix_typos(text: str) -> str:
    out: list[str] = []
    position = 0
    lead_done = False
    for match in TOKEN.finditer(text):
        word = match.group()
        plain = _plain(word)
        fixed = WORDS.get(plain)
        if fixed is None and plain not in CALENDAR_WORDS:
            fixed = _close(plain, CALENDAR_WORDS)
        if not lead_done and plain not in LEADING_FILLER:
            lead_done = True
            if fixed is None and plain not in LEAD_VERBS:
                fixed = _close(plain, LEAD_VERBS)
        out.append(text[position : match.start()])
        out.append(fixed if fixed is not None else word)
        position = match.end()
    out.append(text[position:])
    return "".join(out)
