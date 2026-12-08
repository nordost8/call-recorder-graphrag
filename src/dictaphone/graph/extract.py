"""Ask an LLM for the entities and facts in one transcript.

The transcript is cut into chunks of whole dialogue turns. Each chunk is sent
with the names the graph already knows, so the model reuses them instead of
inventing a second node for the same person. The reply must be one JSON
object; anything else in it is ignored.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from dictaphone.core.models import DialogueTurn, Transcript
from dictaphone.graph.text import (
    OWNER,
    clean_name,
    entity_key,
    format_clock,
    is_other_side,
    is_owner,
    parse_clock,
    stem,
)

ENTITY_KINDS = ("person", "organization", "project", "product", "place", "topic", "other")
FACT_KINDS = ("statement", "task", "decision", "plan", "opinion")
CHUNK_CHARS = 6000
MAX_FACTS_PER_CHUNK = 25
MAX_KNOWN = 120

Complete = Callable[[str], str]

PROMPT = """You turn a call transcript into a small knowledge graph.

Lines look like "[mm:ss] Me: text". "Me" is the owner of this recorder (the
microphone side). "Them" is whoever is on the other side of the call.

Reply with ONE JSON object and nothing else:
{{"entities": [{{"name": "...", "kind": "person|organization|project|product|place|topic|other",
   "description": "one short sentence", "aliases": ["other names used for it"]}}],
 "facts": [{{"text": "one self-contained sentence", "kind": "statement|task|decision|plan|opinion",
   "subject": "entity name or empty", "relation": "short verb phrase",
   "object": "entity name or empty", "entities": ["every entity name the fact involves"],
   "due": "deadline as said, or empty", "at": "mm:ss where it was said"}}]}}

Example (shape only):
{{"entities": [{{"name": "Olena", "kind": "person", "description": "Designer at Acme.",
   "aliases": []}}, {{"name": "Acme", "kind": "organization", "description": "Client.",
   "aliases": []}}],
 "facts": [{{"text": "Me promised Olena to send the Acme estimate.", "kind": "task",
   "subject": "Me", "relation": "promised to send", "object": "Olena",
   "entities": ["Me", "Olena", "Acme"], "due": "Friday", "at": "04:12"}}]}}

Rules:
- Use only what is said in the transcript. Do not guess.
- An entity is a named person, organisation, project, product, place, or a
  clear topic in one to four words. Never a sentence, never two things joined
  with "and".
- The owner is the entity "Me". Never create an entity for "Them"; if the other
  person's name is said, use that name instead.
- If a name means the same thing as one in KNOWN, write it exactly as in KNOWN.
- Facts name who did what. Never write "he", "she", or "they" in a fact.
- "statement" is the default kind. Use "task" only when someone commits to do
  something or is asked to; put the deadline in "due". "decision" is a choice
  that was agreed. "plan" is a future intention without a commitment.
- Write every description and fact in {language}. Names stay as spoken.
- Skip greetings and small talk. At most {max_facts} facts.

KNOWN: {known}

TRANSCRIPT:
{transcript}
"""


class ExtractionError(RuntimeError):
    """The model reply could not be read as a graph."""


@dataclass(frozen=True)
class EntityDraft:
    name: str
    kind: str
    description: str = ""
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class FactDraft:
    text: str
    kind: str
    entities: tuple[str, ...]
    subject: str = ""
    obj: str = ""
    relation: str = ""
    due: str = ""
    at_s: float = 0.0


@dataclass
class Extraction:
    entities: list[EntityDraft] = field(default_factory=list)
    facts: list[FactDraft] = field(default_factory=list)

    def merge(self, other: Extraction) -> None:
        self.entities.extend(other.entities)
        self.facts.extend(other.facts)


def chunk_dialogue(
    turns: Sequence[DialogueTurn], limit: int = CHUNK_CHARS
) -> list[tuple[float, str]]:
    """Whole turns as ``[mm:ss] Me: text`` lines, at most ``limit`` characters a chunk.

    Returns ``(start_seconds, text)`` per chunk. A single turn longer than the
    limit becomes its own chunk rather than being split mid-sentence.
    """
    chunks: list[tuple[float, str]] = []
    lines: list[str] = []
    size = 0
    start = 0.0
    for turn in turns:
        text = turn.text.strip()
        if not text:
            continue
        who = "Me" if turn.speaker == "me" else "Them"
        line = f"[{format_clock(turn.start)}] {who}: {text}"
        if lines and size + len(line) + 1 > limit:
            chunks.append((start, "\n".join(lines)))
            lines = []
            size = 0
        if not lines:
            start = turn.start
        lines.append(line)
        size += len(line) + 1
    if lines:
        chunks.append((start, "\n".join(lines)))
    return chunks


def dialogue_of(transcript: Transcript) -> list[DialogueTurn]:
    """Dialogue turns, or one turn per segment when the transcript has none."""
    if transcript.dialogue:
        return list(transcript.dialogue)
    return [
        DialogueTurn(
            speaker=segment.speaker,
            track=segment.track,
            start=segment.start,
            end=segment.end,
            text=segment.text,
        )
        for segment in transcript.segments
    ]


LANGUAGE_NAMES = {
    "uk": "Ukrainian",
    "ru": "Russian",
    "en": "English",
    "de": "German",
    "pl": "Polish",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
}
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_JOINERS = frozenset({"and", "&", "і", "й", "та", "и", "und", "or", "або"})


def output_language(transcript: Transcript) -> str:
    """Language for facts: the owner's microphone language, else the dominant script."""
    code = transcript.language_mic.split("-")[0].lower()
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    text = " ".join(turn.text for turn in dialogue_of(transcript))
    cyrillic = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if cyrillic > latin:
        return "Ukrainian" if any(ch in "іїєґІЇЄҐ" for ch in text) else "Russian"
    return "the language of the conversation"


def build_prompt(chunk: str, known: Sequence[str], language: str = "English") -> str:
    names = [name for name in known if name][:MAX_KNOWN]
    listing = "; ".join(names) if names else "(none yet)"
    return PROMPT.format(
        max_facts=MAX_FACTS_PER_CHUNK, known=listing, transcript=chunk, language=language
    )


def plausible_entity(name: str, *, allow_cjk: bool = False) -> bool:
    """Reject sentences, lists, and owner combinations that small models emit as entities."""
    if not allow_cjk and _CJK.search(name):
        return False
    if any(mark in name for mark in ",;:!?"):
        return False
    words = entity_key(name).split()
    if not words or len(words) > 5:
        return False
    if len(words) > 1 and any(word in _JOINERS for word in words):
        return False
    return not (len(words) > 1 and any(word in {"me", "them"} for word in words))


def extract(
    transcript: Transcript,
    complete: Complete,
    known: Callable[[str], Sequence[str]] | Sequence[str] = (),
    *,
    chunk_chars: int = CHUNK_CHARS,
) -> Extraction:
    """Run every chunk through ``complete`` and collect the drafts.

    ``known`` is a list of names, or a function that returns the relevant
    known names for one chunk of text (so the prompt stays short).
    A chunk whose reply is not valid JSON is retried once, then skipped.
    """
    result = Extraction()
    turns = dialogue_of(transcript)
    chunks = chunk_dialogue(turns, chunk_chars)
    language = output_language(transcript)
    allow_cjk = any(_CJK.search(turn.text) for turn in turns)
    failures = 0
    bounds = [start for start, _text in chunks] + [float("inf")]
    for index, (start, text) in enumerate(chunks):
        in_chunk = [turn for turn in turns if start <= turn.start < bounds[index + 1]]
        names = known(text) if callable(known) else known
        prompt = build_prompt(text, names, language)
        parsed: Extraction | None = None
        for _attempt in range(2):
            try:
                parsed = parse_reply(complete(prompt), default_at=start)
                break
            except ExtractionError:
                continue
        if parsed is None:
            failures += 1
            continue
        kept = _filtered(parsed, allow_cjk=allow_cjk, source=text)
        kept.facts = [_snapped(fact, in_chunk) for fact in kept.facts]
        result.merge(kept)
    if chunks and failures == len(chunks):
        raise ExtractionError("the model never returned a readable graph")
    return result


def _stems(text: str) -> set[str]:
    return {stem(word) for word in entity_key(text).split() if len(word) >= 4}


def _snapped(fact: FactDraft, turns: Sequence[DialogueTurn]) -> FactDraft:
    """Point the fact at the line it came from.

    Small models often return a wrong ``at``. The line that shares the most
    words with the fact wins; the model's time only breaks ties.
    """
    if not turns:
        return fact
    words = _stems(fact.text)

    def score(turn: DialogueTurn) -> float:
        overlap = len(words & _stems(turn.text))
        return overlap * 10.0 - abs(turn.start - fact.at_s) / 60.0

    best = max(turns, key=score)
    return FactDraft(
        text=fact.text,
        kind=fact.kind,
        entities=fact.entities,
        subject=fact.subject,
        obj=fact.obj,
        relation=fact.relation,
        due=fact.due,
        at_s=best.start,
    )


def _grounded(entity: EntityDraft, haystack: str) -> bool:
    """The entity (or one of its aliases) is actually said in this chunk."""
    for name in (entity.name, *entity.aliases):
        words = [word for word in entity_key(name).split() if len(word) >= 2]
        if words and all(stem(word) in haystack for word in words):
            return True
    return False


def _filtered(extraction: Extraction, *, allow_cjk: bool, source: str = "") -> Extraction:
    """Drop junk and invented entities, repeated facts, and text in a foreign script.

    Small local models copy names from the prompt example or invent summary
    phrases; an entity must be said in the chunk to become a node.
    """
    kept = Extraction()
    names: set[str] = set()
    haystack = entity_key(source) if source else ""
    seen_facts: set[str] = set()
    for entity in extraction.entities:
        if haystack and entity.name != OWNER and not _grounded(entity, haystack):
            continue
        if entity.name == OWNER or plausible_entity(entity.name, allow_cjk=allow_cjk):
            aliases = tuple(
                alias for alias in entity.aliases if plausible_entity(alias, allow_cjk=allow_cjk)
            )
            kept.entities.append(EntityDraft(entity.name, entity.kind, entity.description, aliases))
            names.add(entity_key(entity.name))
            names.update(entity_key(alias) for alias in aliases)
    for fact in extraction.facts:
        if not allow_cjk and _CJK.search(fact.text):
            continue
        fact_key = entity_key(fact.text)
        if fact_key in seen_facts:
            continue
        seen_facts.add(fact_key)
        linked = tuple(
            name
            for name in fact.entities
            if name == OWNER or plausible_entity(name, allow_cjk=allow_cjk)
        )
        kept.facts.append(
            FactDraft(
                text=fact.text,
                kind=fact.kind,
                entities=linked,
                subject=fact.subject if fact.subject in linked else "",
                obj=fact.obj if fact.obj in linked else "",
                relation=fact.relation,
                due=fact.due,
                at_s=fact.at_s,
            )
        )
    return kept


def parse_reply(reply: str, *, default_at: float = 0.0) -> Extraction:
    """Read the JSON object out of ``reply`` and validate every field."""
    data = json_object(reply)
    out = Extraction()
    for raw in _list(data.get("entities")):
        entity = _entity(raw)
        if entity is not None:
            out.entities.append(entity)
    for raw in _list(data.get("facts"))[: MAX_FACTS_PER_CHUNK * 2]:
        fact = _fact(raw, default_at)
        if fact is not None:
            out.facts.append(fact)
    return out


def json_object(reply: str) -> dict[str, object]:
    text = reply.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text[:4].lower() == "json":
            text = text[4:]
    first = text.find("{")
    last = text.rfind("}")
    if first < 0 or last <= first:
        raise ExtractionError("no JSON object in the reply")
    try:
        loaded: object = json.loads(text[first : last + 1])
    except json.JSONDecodeError as exc:
        raise ExtractionError(f"invalid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ExtractionError("the reply is not a JSON object")
    return {str(key): value for key, value in loaded.items()}


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def _str(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit].strip()


def normalize_name(name: str) -> str:
    """Display name with the owner spelled ``Me``. Empty for roles like "Them"."""
    cleaned = clean_name(name)
    if not cleaned or not entity_key(cleaned):
        return ""
    if is_owner(cleaned):
        return OWNER
    if is_other_side(cleaned):
        return ""
    return cleaned


def _entity(raw: object) -> EntityDraft | None:
    if not isinstance(raw, dict):
        return None
    name = normalize_name(_str(raw.get("name"), 80))
    if not name:
        return None
    kind = _str(raw.get("kind"), 20).lower()
    if name == OWNER:
        kind = "person"
    if kind not in ENTITY_KINDS:
        kind = "other"
    aliases: list[str] = []
    for alias in _list(raw.get("aliases")):
        cleaned = normalize_name(_str(alias, 80))
        if cleaned and cleaned != name and cleaned != OWNER and cleaned not in aliases:
            aliases.append(cleaned)
    return EntityDraft(
        name=name,
        kind=kind,
        description=_str(raw.get("description"), 300),
        aliases=tuple(aliases[:8]),
    )


def _fact(raw: object, default_at: float) -> FactDraft | None:
    if not isinstance(raw, dict):
        return None
    text = _str(raw.get("text"), 400)
    if len(text) < 4:
        return None
    kind = _str(raw.get("kind"), 20).lower()
    if kind not in FACT_KINDS:
        kind = "statement"
    subject = normalize_name(_str(raw.get("subject"), 80))
    obj = normalize_name(_str(raw.get("object"), 80))
    names: list[str] = []
    for value in [subject, obj, *_list(raw.get("entities"))]:
        name = normalize_name(value) if isinstance(value, str) else ""
        if name and entity_key(name) not in {entity_key(item) for item in names}:
            names.append(name)
    at = parse_clock(raw.get("at"))
    return FactDraft(
        text=text,
        kind=kind,
        entities=tuple(names[:8]),
        subject=subject,
        obj=obj,
        relation=_str(raw.get("relation"), 60),
        due=_str(raw.get("due"), 60),
        at_s=default_at if at is None else at,
    )
