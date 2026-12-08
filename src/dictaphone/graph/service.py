"""Index sessions into the graph and answer questions from it.

Retrieval follows the usual GraphRAG "local search" shape, without vectors:

1. find entities named in the question (stemmed full-text match on names and aliases);
2. take their facts and the facts that match the question words;
3. add the best matching transcript lines (text units) as a fallback;
4. give the numbered context to the LLM and ask for an answer that cites it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from dictaphone.core.config import SummarySettings
from dictaphone.core.models import Session, Transcript
from dictaphone.core.store import Store
from dictaphone.graph.extract import (
    Complete,
    ExtractionError,
    dialogue_of,
    extract,
    json_object,
)
from dictaphone.graph.store import Entity, Fact, GraphStore, IndexedSession
from dictaphone.graph.text import entity_key, format_clock, fts_any
from dictaphone.summary import SummaryError, build_client, default_model

_LOG = logging.getLogger(__name__)

MAX_CONTEXT_FACTS = 40
MAX_CONTEXT_LINES = 8
FACTS_PER_ENTITY = 12

ANSWER_PROMPT = """Answer the question from the owner's recorded calls.

"Me" is the owner. Use only the numbered context below. Cite every claim with
its number in square brackets, like [3]. When facts disagree, the newer call
wins; say so if it matters. When several items answer the question, list
each one with its date. If the context does not answer the question, say
that plainly instead of guessing. Keep it short. Answer in {language}.

CONTEXT:
{context}

QUESTION: {question}
"""


class GraphUnavailable(RuntimeError):
    """No LLM provider is configured, so the graph cannot be built or asked."""


@dataclass(frozen=True)
class ContextItem:
    number: int
    kind: str  # "fact" or "line"
    session_id: str
    said_on: str
    at_s: float
    text: str
    fact_id: int | None = None
    speaker: str = ""


@dataclass
class Answer:
    question: str
    answer: str | None
    context: list[ContextItem] = field(default_factory=list)
    entities: list[Entity] = field(default_factory=list)
    error: str | None = None


def transcript_digest(transcript: Transcript) -> str:
    """Hash of the dialogue text. A session is re-extracted only when it changes."""
    lines = [f"{turn.speaker}|{turn.start:.1f}|{turn.text}" for turn in dialogue_of(transcript)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:24]


def make_complete(
    settings: SummarySettings,
    *,
    model: str = "",
    environ: Mapping[str, str] | None = None,
) -> tuple[Complete, str]:
    """A one-argument completion function for the configured provider, plus the model name."""
    if settings.provider == "off":
        raise GraphUnavailable("no LLM provider: set summary.provider to ollama or anthropic")
    chosen = model.strip() or settings.model.strip() or default_model(settings.provider)
    try:
        client = build_client(settings, environ, json_mode=True, max_tokens=8000, timeout=300.0)
    except SummaryError as exc:
        raise GraphUnavailable(str(exc)) from exc

    def complete(prompt: str) -> str:
        return client.complete(prompt, chosen)

    return complete, chosen


def make_answerer(
    settings: SummarySettings,
    *,
    model: str = "",
    environ: Mapping[str, str] | None = None,
) -> Complete:
    """Like :func:`make_complete` but for free text (no JSON mode)."""
    if settings.provider == "off":
        raise GraphUnavailable("no LLM provider: set summary.provider to ollama or anthropic")
    chosen = model.strip() or settings.model.strip() or default_model(settings.provider)
    try:
        client = build_client(settings, environ, max_tokens=2000, timeout=300.0)
    except SummaryError as exc:
        raise GraphUnavailable(str(exc)) from exc

    def complete(prompt: str) -> str:
        return client.complete(prompt, chosen)

    return complete


def index_session(
    store: Store,
    graph: GraphStore,
    session_id: str,
    complete: Complete,
    *,
    model: str,
    force: bool = False,
) -> IndexedSession | None:
    """Extract one session into the graph. None when it has no transcript.

    Skips the LLM call when the transcript is unchanged since the last run,
    unless ``force`` is set.
    """
    session = store.get(session_id)
    transcript = store.transcript_for(session_id)
    if session is None or transcript is None:
        return None
    digest = transcript_digest(transcript)
    previous = graph.indexed(session_id)
    if previous is not None and previous.digest == digest and not force:
        return previous
    extraction = extract(transcript, complete, graph.known_names)
    return graph.replace_session(
        session_id,
        _said_on(session),
        extraction,
        digest=digest,
        model=model,
    )


def pending_sessions(store: Store, graph: GraphStore) -> list[str]:
    """Transcribed sessions that are not in the graph yet, oldest first."""
    done = {item.session_id for item in graph.indexed_sessions()}
    sessions, _total = store.list_sessions(limit=100000)
    ready = [session for session in sessions if session.has_transcript and session.id not in done]
    ready.sort(key=lambda session: session.started_at)
    return [session.id for session in ready]


LINK_PROMPT = """Which of the KNOWN entities does the question refer to?
Names may be in another alphabet or language ("Маркус" is "Marcus").
Reply with one JSON object: {{"names": ["exact KNOWN name", ...]}}. Use [] when none.

KNOWN: {known}

QUESTION: {question}
"""


def link_entities(
    graph: GraphStore, question: str, complete: Complete, *, limit: int = 4
) -> list[Entity]:
    """Ask the LLM which known entities a question names (cross-language fallback)."""
    known = graph.known_names(question, limit=150)
    if not known:
        return []
    try:
        reply = complete(LINK_PROMPT.format(known="; ".join(known), question=question))
        data = json_object(reply)
    except (ExtractionError, SummaryError):
        return []
    except Exception:  # a transport error only costs the fallback
        _LOG.warning("entity linking failed", exc_info=True)
        return []
    names = data.get("names")
    found: list[Entity] = []
    for name in names if isinstance(names, list) else []:
        if not isinstance(name, str):
            continue
        bare = name.split(" (")[0].strip()
        for entity in graph.list_entities(query=bare, limit=3):
            if entity_key(entity.name) == entity_key(bare) and entity not in found:
                found.append(entity)
                break
    return found[:limit]


def retrieve(
    graph: GraphStore,
    store: Store | None,
    question: str,
    link: Complete | None = None,
) -> tuple[list[ContextItem], list[Entity]]:
    """Numbered context for ``question``: graph facts first, then transcript lines.

    ``link`` is an optional LLM used only when no entity matches by name.
    """
    entities = graph.match_entities(question, limit=6)
    if not entities and link is not None:
        entities = link_entities(graph, question, link)
    scores: dict[int, float] = {}
    for rank, fact_id in enumerate(graph.search_facts(question, limit=30)):
        scores[fact_id] = scores.get(fact_id, 0.0) + 2.0 - rank * 0.05
    for weight, entity in zip((3.0, 2.0, 1.5, 1.0, 1.0, 1.0), entities, strict=False):
        for rank, fact in enumerate(graph.facts_for_entity(entity.id, limit=FACTS_PER_ENTITY)):
            scores[fact.id] = scores.get(fact.id, 0.0) + weight - rank * 0.05
    # One hop through the call: what else was said in the calls with this
    # person or company, even when the model did not link the fact to them.
    for weight, entity in zip((1.2, 0.8), entities, strict=False):
        for session_id in graph.sessions_of(entity.id, limit=4):
            for fact in graph.facts_for_session(session_id):
                scores[fact.id] = scores.get(fact.id, 0.0) + weight
    best = sorted(scores, key=lambda fact_id: -scores[fact_id])[:MAX_CONTEXT_FACTS]
    facts = graph.facts_by_ids(best)
    # Oldest first so "newer wins" reads naturally in the prompt.
    facts.sort(key=lambda fact: (fact.said_on, fact.session_id, fact.at_s))
    items: list[ContextItem] = []
    for fact in facts:
        items.append(_fact_item(len(items) + 1, fact))
    if store is not None:
        seen = {(item.session_id, round(item.at_s)) for item in items}
        for hit in _transcript_lines(store, question, MAX_CONTEXT_LINES):
            key = (hit[0], round(hit[1]))
            if key in seen:
                continue
            seen.add(key)
            items.append(
                ContextItem(
                    number=len(items) + 1,
                    kind="line",
                    session_id=hit[0],
                    said_on=hit[4],
                    at_s=hit[1],
                    text=hit[3],
                    speaker=hit[2],
                )
            )
    return items, entities


def ask(
    graph: GraphStore,
    store: Store | None,
    question: str,
    complete: Complete | None,
) -> Answer:
    """Retrieve context and, when ``complete`` is given, have the LLM answer from it."""
    cleaned = " ".join(question.split())[:1000]
    items, entities = retrieve(graph, store, cleaned, complete)
    result = Answer(question=cleaned, answer=None, context=items, entities=entities)
    if complete is None:
        return result
    if not items:
        result.answer = None
        result.error = "nothing in the recordings matches this question"
        return result
    titles = _titles(store, {item.session_id for item in items})
    prompt = ANSWER_PROMPT.format(
        context=render_context(items, titles),
        question=cleaned,
        language=question_language(cleaned),
    )
    try:
        result.answer = complete(prompt).strip() or None
    except (SummaryError, ExtractionError) as exc:
        result.error = str(exc)
    except Exception as exc:  # provider transport errors are reported, not raised
        _LOG.warning("graph answer failed", exc_info=True)
        result.error = f"LLM call failed: {exc}"
    return result


def question_language(question: str) -> str:
    """The language to answer in, from the script of the question."""
    cyrillic = sum(1 for ch in question if "\u0400" <= ch <= "\u04ff")
    latin = sum(1 for ch in question if ch.isascii() and ch.isalpha())
    if cyrillic > latin:
        return "Ukrainian" if any(ch in "іїєґІЇЄҐ" for ch in question) else "Russian"
    if latin:
        return "English"
    return "the language of the question"


def render_context(items: list[ContextItem], titles: Mapping[str, str]) -> str:
    lines: list[str] = []
    for item in items:
        day = item.said_on[:10]
        title = titles.get(item.session_id, item.session_id)
        where = f"{day} · {title} · {format_clock(item.at_s)}"
        if item.kind == "line":
            who = "Me" if item.speaker == "me" else "Them"
            lines.append(f"[{item.number}] {where} — transcript, {who}: {item.text}")
        else:
            lines.append(f"[{item.number}] {where} — {item.text}")
    return "\n".join(lines)


def context_json(item: ContextItem) -> dict[str, object]:
    return {
        "n": item.number,
        "kind": item.kind,
        "session_id": item.session_id,
        "said_on": item.said_on,
        "at": item.at_s,
        "text": item.text,
        "fact_id": item.fact_id,
        "speaker": item.speaker,
    }


def _fact_item(number: int, fact: Fact) -> ContextItem:
    text = fact.text
    if fact.kind == "task" and fact.due:
        text = f"{text} (due: {fact.due})"
    elif fact.kind != "statement":
        text = f"{text} ({fact.kind})"
    return ContextItem(
        number=number,
        kind="fact",
        session_id=fact.session_id,
        said_on=fact.said_on,
        at_s=fact.at_s,
        text=text,
        fact_id=fact.id,
    )


def _transcript_lines(
    store: Store, question: str, limit: int
) -> list[tuple[str, float, str, str, str]]:
    match = fts_any(question)
    if match is None:
        return []
    hits = store.search_match(match, limit=limit)
    started: dict[str, str] = {}
    out: list[tuple[str, float, str, str, str]] = []
    for hit in hits:
        if hit.session_id not in started:
            session = store.get(hit.session_id)
            started[hit.session_id] = _said_on(session) if session else ""
        out.append((hit.session_id, hit.start, hit.speaker, hit.text, started[hit.session_id]))
    return out


def _titles(store: Store | None, ids: set[str]) -> dict[str, str]:
    if store is None:
        return {}
    out: dict[str, str] = {}
    for session_id in ids:
        session = store.get(session_id)
        if session is not None and session.title:
            out[session_id] = session.title
    return out


def _said_on(session: Session) -> str:
    return session.started_at or session.created_at


def run_pending(
    store: Store,
    graph: GraphStore,
    complete: Complete,
    *,
    model: str,
    on_done: Callable[[str, IndexedSession | None, str | None], None] | None = None,
) -> int:
    """Index every transcribed session that is not in the graph. Returns the failures."""
    failures = 0
    for session_id in pending_sessions(store, graph):
        try:
            record = index_session(store, graph, session_id, complete, model=model)
            error = None
        except (ExtractionError, SummaryError) as exc:
            record = None
            error = str(exc)
            failures += 1
        if on_done is not None:
            on_done(session_id, record, error)
    return failures


def entity_json(entity: Entity) -> dict[str, object]:
    return {
        "id": entity.id,
        "name": entity.name,
        "kind": entity.kind,
        "description": entity.description,
        "aliases": list(entity.aliases),
        "sessions": entity.sessions,
        "facts": entity.facts,
        "first_seen": entity.first_seen,
        "last_seen": entity.last_seen,
    }


def fact_json(fact: Fact) -> dict[str, object]:
    return {
        "id": fact.id,
        "session_id": fact.session_id,
        "said_on": fact.said_on,
        "at": fact.at_s,
        "kind": fact.kind,
        "text": fact.text,
        "relation": fact.relation,
        "subject": fact.subject,
        "object": fact.object,
        "due": fact.due,
        "entities": [{"id": entity_id, "name": name} for entity_id, name in fact.entities],
    }


def answer_json(result: Answer) -> dict[str, object]:
    return {
        "question": result.question,
        "answer": result.answer,
        "error": result.error,
        "context": [context_json(item) for item in result.context],
        "entities": [entity_json(entity) for entity in result.entities],
    }


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)
