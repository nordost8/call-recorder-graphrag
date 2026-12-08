"""Name keys and full-text queries shared by the graph store and retrieval."""

from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"\w+", re.UNICODE)
_NOT_NAME = re.compile(r"[^\w\s'\-]+", re.UNICODE)
_SPACES = re.compile(r"\s+")

# The recorder owner. Every transcript calls the microphone side "Me".
OWNER = "Me"
OWNER_WORDS = frozenset({"me", "i", "я", "мене", "мені", "myself", "owner"})
# The other side of the call is a role, not a person; it must not become one node.
OTHER_SIDE_WORDS = frozenset(
    {
        "them",
        "they",
        "other side",
        "speaker",
        "interlocutor",
        "вони",
        "співрозмовник",
        "співрозмовниця",
        "собеседник",
        "они",
        "unknown",
    }
)

# Question words that would otherwise match half the graph.
_STOP_WORDS = (
    "the and for what who whom when where which why how did does was were are is about "
    "with from that this have has had tell say said any all our my me you your their "
    "there then than into onto will would що хто коли де як чому який яка яке які про для "
    "від мені мене мій моя моє мої нам наш наша вони він вона воно це цей ця ті той та "
    "так але або чи не ні був була було були казав казала сказав сказала говорив говорила "
    "розкажи скажи всі все щось что кто когда где как почему какой какая какие про для "
    "мне меня мой моя они он она это или был была было были сказал сказала говорил "
    "говорила"
)
_STOP = frozenset(_STOP_WORDS.split())


def entity_key(name: str) -> str:
    """Case- and punctuation-insensitive identity of a name."""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = text.replace("’", "'").replace("ʼ", "'")
    text = _NOT_NAME.sub(" ", text)
    return _SPACES.sub(" ", text).strip(" -'")


def clean_name(name: str, limit: int = 80) -> str:
    """Trimmed display name. Empty when nothing printable is left."""
    text = _SPACES.sub(" ", unicodedata.normalize("NFKC", name)).strip()
    return text[:limit].strip()


def is_owner(name: str) -> bool:
    return entity_key(name) in OWNER_WORDS


def is_other_side(name: str) -> bool:
    return entity_key(name) in OTHER_SIDE_WORDS


def stem(token: str) -> str:
    """Crude prefix for inflected languages.

    Ukrainian and Russian change word endings by case ("Сашa", "Сашею",
    "Сашi"). Dropping the last letters and running an FTS5 prefix query
    finds every form without a stemmer dependency.
    """
    # Case endings run up to three letters ("Олександр-ові", "Саш-ею").
    if len(token) >= 8:
        return token[:-3]
    if len(token) >= 5:
        return token[:-2]
    return token


def search_terms(text: str) -> list[str]:
    """Distinct lowercase stems worth searching for, in order of appearance."""
    seen: list[str] = []
    for raw in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        if len(raw) < 2 or raw in _STOP or (raw.isdigit() and len(raw) < 3):
            continue
        token = stem(raw)
        if token not in seen:
            seen.append(token)
    return seen[:16]


def fts_any(text: str) -> str | None:
    """FTS5 expression matching any stem as a prefix. None when nothing is left."""
    terms = search_terms(text)
    if not terms:
        return None
    return " OR ".join('"' + term.replace('"', "") + '"*' for term in terms)


def format_clock(seconds: float) -> str:
    """``mm:ss`` or ``h:mm:ss`` for prompts and citations."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def parse_clock(value: object) -> float | None:
    """Seconds from ``mm:ss``, ``h:mm:ss``, or a number. None when unreadable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if value >= 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip().strip("[]")
    if not text:
        return None
    parts = text.split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if any(number < 0 for number in numbers) or len(numbers) > 3:
        return None
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return seconds
