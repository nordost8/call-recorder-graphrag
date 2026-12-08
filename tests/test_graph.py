"""Knowledge graph: extraction parsing, storage, merging, retrieval, and the API.

The LLM is a fake function that returns canned JSON, so nothing leaves the machine.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dictaphone.core.audio import write_wav
from dictaphone.core.config import Config
from dictaphone.core.models import DialogueTurn, Transcript
from dictaphone.core.store import Store
from dictaphone.graph.extract import (
    ExtractionError,
    chunk_dialogue,
    extract,
    output_language,
    parse_reply,
    plausible_entity,
)
from dictaphone.graph.service import ask, index_session, pending_sessions, retrieve
from dictaphone.graph.store import GraphStore, graph_for
from dictaphone.graph.text import entity_key, fts_any, parse_clock, search_terms

SID = "20261001_100000"
SID2 = "20261002_100000"

REPLY_ONE = {
    "entities": [
        {"name": "Олександр", "kind": "person", "description": "Дизайнер у Acme.", "aliases": []},
        {"name": "Acme", "kind": "organization", "description": "Клієнт.", "aliases": []},
        {"name": "Me and Them", "kind": "other", "description": "", "aliases": []},
        {"name": "Ракета", "kind": "project", "description": "Новий сайт.", "aliases": []},
    ],
    "facts": [
        {
            "text": "Me пообіцяв Олександру надіслати кошторис для Acme.",
            "kind": "task",
            "subject": "Me",
            "relation": "пообіцяв надіслати",
            "object": "Олександр",
            "entities": ["Me", "Олександр", "Acme"],
            "due": "п'ятниця",
            "at": "00:04",
        },
        {
            "text": "Олександр веде проєкт Ракета.",
            "kind": "statement",
            "subject": "Олександр",
            "object": "Ракета",
            "entities": ["Олександр", "Ракета", "Invented Corp"],
            "at": "00:09",
        },
        {"text": "讨论了项目", "kind": "statement", "entities": [], "at": "00:10"},
    ],
}

REPLY_TWO = {
    "entities": [
        {"name": "Саша", "kind": "person", "description": "Тепер у Globex.", "aliases": []},
        {"name": "Globex", "kind": "organization", "description": "", "aliases": []},
    ],
    "facts": [
        {
            "text": "Саша перейшов працювати в Globex.",
            "kind": "statement",
            "subject": "Саша",
            "object": "Globex",
            "entities": ["Саша", "Globex"],
            "at": "00:02",
        }
    ],
}


def _transcript(session_id: str, lines: list[tuple[str, str]]) -> Transcript:
    turns = tuple(
        DialogueTurn(speaker, "mic" if speaker == "me" else "system", i * 3.0, i * 3.0 + 2, text)
        for i, (speaker, text) in enumerate(lines)
    )
    return Transcript(
        session_id=session_id,
        model="fake",
        device="cpu",
        created_at="2026-10-01T10:00:00+00:00",
        language_mic="uk",
        language_system="auto",
        segments=(),
        dialogue=turns,
    )


ONE = _transcript(
    SID,
    [
        ("them", "Привіт, це Олександр з Acme."),
        ("me", "Добре, кошторис надішлю до п'ятниці."),
        ("them", "Ракета стартує наступного місяця."),
    ],
)
TWO = _transcript(
    SID2,
    [("them", "Саша тепер працює в Globex."), ("me", "Зрозумів, дякую.")],
)


def _fake(reply: dict[str, object]) -> object:
    def complete(_prompt: str) -> str:
        return "Here you go:\n```json\n" + json.dumps(reply, ensure_ascii=False) + "\n```"

    return complete


def _seed(store: Store, session_id: str, transcript: Transcript) -> None:
    folder = store.data_dir / session_id
    folder.mkdir(parents=True, exist_ok=True)
    write_wav(folder / "mic.wav", seconds=0.1)
    store.ingest_folder(folder)
    store.save_transcript(transcript)


@pytest.fixture
def graph(tmp_path: Path) -> GraphStore:
    return GraphStore(tmp_path / "graph.sqlite")


def test_text_helpers() -> None:
    assert entity_key("  Олександр  Петренко! ") == "олександр петренко"
    assert parse_clock("01:02") == 62.0
    assert parse_clock("1:00:05") == 3605.0
    assert parse_clock("soon") is None
    # Inflected Ukrainian forms reach the same prefix.
    assert search_terms("Що казав Олександром?") == ["олександ"]
    assert fts_any("про що") is None


def test_parse_reply_tolerates_fences_and_bad_fields() -> None:
    parsed = parse_reply("```json\n" + json.dumps(REPLY_ONE, ensure_ascii=False) + "\n```")
    assert [entity.name for entity in parsed.entities][:2] == ["Олександр", "Acme"]
    first = parsed.facts[0]
    assert first.kind == "task"
    assert first.due == "п'ятниця"
    assert first.at_s == 4.0
    with pytest.raises(ExtractionError):
        parse_reply("no json here")


def test_plausible_entity_rejects_junk() -> None:
    assert plausible_entity("Олександр")
    assert plausible_entity("Acme Corp")
    assert not plausible_entity("Me and Them")
    assert not plausible_entity("Олександр і Марія")
    assert not plausible_entity("这是项目")
    assert not plausible_entity("one two three four five six")


def test_extract_filters_invented_and_foreign(graph: GraphStore) -> None:
    result = extract(ONE, _fake(REPLY_ONE), graph.known_names)  # type: ignore[arg-type]
    names = {entity.name for entity in result.entities}
    assert names == {"Олександр", "Acme", "Ракета"}
    texts = [fact.text for fact in result.facts]
    assert all("讨论" not in text for text in texts)
    assert len(texts) == 2


def test_output_language_and_chunks() -> None:
    assert output_language(ONE) == "Ukrainian"
    chunks = chunk_dialogue(ONE.dialogue, limit=60)
    assert len(chunks) >= 2
    assert chunks[0][1].startswith("[00:00] Them:")


def test_store_links_merges_and_prunes(store: Store, graph: GraphStore) -> None:
    _seed(store, SID, ONE)
    _seed(store, SID2, TWO)
    record = index_session(store, graph, SID, _fake(REPLY_ONE), model="fake")  # type: ignore[arg-type]
    assert record is not None and record.facts == 2
    # Unchanged transcript: the LLM is not called again.
    again = index_session(store, graph, SID, _boom, model="fake")
    assert again is not None and again.digest == record.digest
    index_session(store, graph, SID2, _fake(REPLY_TWO), model="fake")  # type: ignore[arg-type]

    names = {entity.name for entity in graph.list_entities()}
    assert "Invented Corp" not in names
    alex = graph.list_entities(query="Олександр")[0]
    sasha = graph.list_entities(query="Саша")[0]
    merged = graph.merge(sasha.id, alex.id)
    assert "Саша" in merged.aliases
    assert {fact.text for fact in graph.facts_for_entity(alex.id)} >= {
        "Саша перейшов працювати в Globex."
    }
    # A re-extraction that says "Саша" lands on the merged entity.
    index_session(store, graph, SID2, _fake(REPLY_TWO), model="fake", force=True)  # type: ignore[arg-type]
    assert all(entity.name != "Саша" for entity in graph.list_entities())

    tasks = graph.tasks()
    assert tasks[0].due == "п'ятниця"
    graph.forget_session(SID)
    assert all(entity.name != "Ракета" for entity in graph.list_entities())
    assert pending_sessions(store, graph) == [SID]


def test_retrieve_and_ask_cite_numbers(store: Store, graph: GraphStore) -> None:
    _seed(store, SID, ONE)
    index_session(store, graph, SID, _fake(REPLY_ONE), model="fake")  # type: ignore[arg-type]
    items, entities = retrieve(graph, store, "Що я обіцяв Олександрові?")
    assert entities and entities[0].name == "Олександр"
    assert items[0].kind == "fact"
    seen: list[str] = []

    def answer(prompt: str) -> str:
        seen.append(prompt)
        return "Ти пообіцяв надіслати кошторис до п'ятниці [1]."

    result = ask(graph, store, "Що я обіцяв Олександрові?", answer)
    assert result.answer is not None and "[1]" in result.answer
    assert "[1]" in seen[0] and "кошторис" in seen[0]
    empty = ask(graph, store, "квантова хромодинаміка", answer)
    assert empty.answer is None and empty.error


def test_api_graph_and_ask(client: TestClient, config: Config, store: Store) -> None:
    _seed(store, SID, ONE)
    graph = graph_for(config.state_dir)
    index_session(store, graph, SID, _fake(REPLY_ONE), model="fake")  # type: ignore[arg-type]

    overview = client.get("/api/v1/graph").json()
    assert overview["stats"]["facts"] == 2
    assert overview["enabled"] is False
    assert any(node["name"] == "Олександр" for node in overview["nodes"])
    assert overview["edges"]

    found = client.get("/api/v1/graph/entities", params={"q": "Олександра"}).json()
    entity_id = found["entities"][0]["id"]
    detail = client.get(f"/api/v1/graph/entities/{entity_id}").json()
    assert detail["facts"] and SID in detail["sessions"]

    asked = client.post("/api/v1/ask", json={"question": "кошторис"}).json()
    assert asked["answer"] is None
    assert asked["context"][0]["session_id"] == SID

    assert client.post(f"/api/v1/sessions/{SID}/graph").status_code == 409
    assert client.get(f"/api/v1/sessions/{SID}/graph").json()["indexed"]["facts"] == 2
    assert client.get("/api/v1/graph/tasks").json()["tasks"][0]["kind"] == "task"
    assert client.delete(f"/api/v1/sessions/{SID}").status_code == 204
    assert client.get("/api/v1/graph").json()["stats"]["facts"] == 0


def _boom(_prompt: str) -> str:
    raise AssertionError("the LLM must not be called for an unchanged transcript")


def test_prefix_names_share_one_entity(store: Store, graph: GraphStore) -> None:
    _seed(store, SID, ONE)
    reply = {
        "entities": [
            {"name": "Acme", "kind": "organization"},
            {"name": "Олександр", "kind": "person"},
        ],
        "facts": [{"text": "Олександр працює в Acme.", "entities": ["Олександр", "Acme"]}],
    }
    index_session(store, graph, SID, _fake(reply), model="fake")  # type: ignore[arg-type]
    two = _transcript(SID2, [("them", "Acme Corp підписала договір з Олександром Петренком.")])
    _seed(store, SID2, two)
    reply_two = {
        "entities": [
            {"name": "Acme Corp", "kind": "organization"},
            {"name": "Олександр Петренко", "kind": "person"},
        ],
        "facts": [
            {"text": "Acme Corp підписала договір.", "entities": ["Acme Corp"], "at": "59:00"}
        ],
    }
    index_session(store, graph, SID2, _fake(reply_two), model="fake")  # type: ignore[arg-type]
    names = sorted(entity.name for entity in graph.list_entities())
    assert names == ["Acme", "Олександр"]
    acme = graph.list_entities(query="Acme")[0]
    assert "Acme Corp" in acme.aliases
    # The impossible time from the model is snapped to the line that says it.
    fact = graph.facts_for_session(SID2)[0]
    assert fact.at_s == 0.0
