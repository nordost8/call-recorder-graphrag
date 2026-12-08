"""SQLite storage for the knowledge graph (``graph.sqlite`` in the state directory).

Entities are unique by a normalised name key. Aliases point extra keys at an
entity, which is how a manual merge survives re-extraction. Facts belong to one
session and link to every entity they involve; re-indexing a session replaces
its facts. An entity that no session mentions any more is removed.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from dictaphone.core.timeutil import now_iso
from dictaphone.graph.extract import Extraction
from dictaphone.graph.text import OWNER, entity_key, fts_any, search_terms, stem

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS aliases (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS aliases_entity ON aliases(entity_id);
CREATE TABLE IF NOT EXISTS entity_sessions (
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    PRIMARY KEY (entity_id, session_id)
);
CREATE INDEX IF NOT EXISTS entity_sessions_session ON entity_sessions(session_id);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    said_on TEXT NOT NULL,
    at_s REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT '',
    subject_id INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    object_id INTEGER REFERENCES entities(id) ON DELETE SET NULL,
    due TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS facts_session ON facts(session_id);
CREATE TABLE IF NOT EXISTS fact_entities (
    fact_id INTEGER NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (fact_id, entity_id)
);
CREATE INDEX IF NOT EXISTS fact_entities_entity ON fact_entities(entity_id);
CREATE TABLE IF NOT EXISTS indexed (
    session_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL,
    model TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    entities INTEGER NOT NULL,
    facts INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    text, fact_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
    names, description, entity_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);
"""


class EntityNotFound(KeyError):
    """No entity with that id."""


@dataclass(frozen=True)
class Entity:
    id: int
    name: str
    kind: str
    description: str
    aliases: tuple[str, ...]
    sessions: int
    facts: int
    first_seen: str
    last_seen: str


@dataclass(frozen=True)
class Fact:
    id: int
    session_id: str
    said_on: str
    at_s: float
    kind: str
    text: str
    relation: str
    subject: str
    object: str
    due: str
    entities: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Edge:
    source: int
    target: int
    weight: int
    label: str


@dataclass(frozen=True)
class IndexedSession:
    session_id: str
    digest: str
    model: str
    indexed_at: str
    entities: int
    facts: int


class GraphStore:
    """Thread-safe access to ``graph.sqlite``. One short connection per call."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)

    @classmethod
    def open(cls, state_dir: Path) -> GraphStore:
        return cls(state_dir / "graph.sqlite")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    # ---- indexing -------------------------------------------------------

    def indexed(self, session_id: str) -> IndexedSession | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM indexed WHERE session_id = ?", (session_id,)
            ).fetchone()
        return None if row is None else _indexed_from_row(row)

    def indexed_sessions(self) -> list[IndexedSession]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM indexed ORDER BY indexed_at DESC").fetchall()
        return [_indexed_from_row(row) for row in rows]

    def known_names(self, text: str = "", *, limit: int = 120) -> list[str]:
        """Names worth showing the model: those that occur in ``text`` first, then the busiest.

        A name counts as occurring when every word of it (or of one of its
        aliases), cut to its stem, is found in the text. That catches
        inflected forms such as "Олександром" for "Олександр".
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.name AS name, e.kind AS kind,
                       (SELECT group_concat(a.name, '\x1f') FROM aliases a
                            WHERE a.entity_id = e.id) AS aliases,
                       (SELECT COUNT(*) FROM entity_sessions es WHERE es.entity_id = e.id) AS n
                FROM entities e ORDER BY n DESC, e.name
                """
            ).fetchall()
        haystack = entity_key(text)
        present: list[str] = []
        busy: list[str] = []
        for row in rows:
            label = f"{row['name']} ({row['kind']})"
            names = [str(row["name"])]
            if row["aliases"]:
                names.extend(str(row["aliases"]).split("\x1f"))
            if haystack and any(_occurs(name, haystack) for name in names):
                present.append(label)
            elif len(busy) < limit:
                busy.append(label)
        return (present + busy)[:limit]

    def replace_session(
        self,
        session_id: str,
        said_on: str,
        extraction: Extraction,
        *,
        digest: str,
        model: str,
    ) -> IndexedSession:
        """Drop the session's old facts and store ``extraction`` in their place."""
        with self._lock, self._connect() as conn:
            _drop_session(conn, session_id)
            ids: dict[str, int] = {}
            for draft in extraction.entities:
                entity_id = _upsert_entity(
                    conn, draft.name, draft.kind, draft.description, draft.aliases
                )
                ids[entity_key(draft.name)] = entity_id
                for alias in draft.aliases:
                    ids.setdefault(entity_key(alias), entity_id)
            fact_count = 0
            for fact in extraction.facts:
                linked: list[int] = []
                for name in fact.entities:
                    key = entity_key(name)
                    linked_id = ids.get(key)
                    if linked_id is None:
                        # Only names the model declared as entities (or the graph
                        # already knows) become nodes; stray phrases do not.
                        linked_id = _resolve(conn, key)
                        if linked_id is None:
                            continue
                        ids[key] = linked_id
                    if linked_id not in linked:
                        linked.append(linked_id)
                subject_id = ids.get(entity_key(fact.subject)) if fact.subject else None
                object_id = ids.get(entity_key(fact.obj)) if fact.obj else None
                cursor = conn.execute(
                    """
                    INSERT INTO facts (session_id, said_on, at_s, kind, text, relation,
                                       subject_id, object_id, due)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        said_on,
                        fact.at_s,
                        fact.kind,
                        fact.text,
                        fact.relation,
                        subject_id,
                        object_id,
                        fact.due,
                    ),
                )
                fact_id = int(cursor.lastrowid or 0)
                conn.executemany(
                    "INSERT OR IGNORE INTO fact_entities (fact_id, entity_id) VALUES (?, ?)",
                    [(fact_id, entity_id) for entity_id in linked],
                )
                conn.execute(
                    "INSERT INTO facts_fts (rowid, text, fact_id) VALUES (?, ?, ?)",
                    (fact_id, fact.text, fact_id),
                )
                fact_count += 1
            conn.executemany(
                "INSERT OR IGNORE INTO entity_sessions (entity_id, session_id) VALUES (?, ?)",
                [(entity_id, session_id) for entity_id in set(ids.values())],
            )
            _prune(conn)
            _refresh_entity_fts(conn)
            record = IndexedSession(
                session_id=session_id,
                digest=digest,
                model=model,
                indexed_at=now_iso(),
                entities=len(set(ids.values())),
                facts=fact_count,
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO indexed
                    (session_id, digest, model, indexed_at, entities, facts)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.session_id,
                    record.digest,
                    record.model,
                    record.indexed_at,
                    record.entities,
                    record.facts,
                ),
            )
        return record

    def forget_session(self, session_id: str) -> None:
        """Remove everything learned from one session (it was deleted)."""
        with self._lock, self._connect() as conn:
            _drop_session(conn, session_id)
            conn.execute("DELETE FROM indexed WHERE session_id = ?", (session_id,))
            _prune(conn)
            _refresh_entity_fts(conn)

    # ---- editing --------------------------------------------------------

    def merge(self, source_id: int, target_id: int) -> Entity:
        """Fold ``source`` into ``target``. The source name becomes an alias of the target."""
        if source_id == target_id:
            return self.entity(target_id)
        with self._lock, self._connect() as conn:
            source = conn.execute("SELECT * FROM entities WHERE id = ?", (source_id,)).fetchone()
            target = conn.execute("SELECT * FROM entities WHERE id = ?", (target_id,)).fetchone()
            if source is None:
                raise EntityNotFound(source_id)
            if target is None:
                raise EntityNotFound(target_id)
            for table, column in (("fact_entities", "fact_id"), ("entity_sessions", "session_id")):
                conn.execute(
                    f"""
                    INSERT OR IGNORE INTO {table} ({column}, entity_id)
                    SELECT {column}, ? FROM {table} WHERE entity_id = ?
                    """,
                    (target_id, source_id),
                )
            conn.execute(
                "UPDATE facts SET subject_id = ? WHERE subject_id = ?", (target_id, source_id)
            )
            conn.execute(
                "UPDATE facts SET object_id = ? WHERE object_id = ?", (target_id, source_id)
            )
            conn.execute(
                "UPDATE aliases SET entity_id = ? WHERE entity_id = ?", (target_id, source_id)
            )
            if not str(target["description"]) and str(source["description"]):
                conn.execute(
                    "UPDATE entities SET description = ? WHERE id = ?",
                    (str(source["description"]), target_id),
                )
            conn.execute("DELETE FROM entities WHERE id = ?", (source_id,))
            conn.execute(
                "INSERT OR REPLACE INTO aliases (key, name, entity_id) VALUES (?, ?, ?)",
                (str(source["key"]), str(source["name"]), target_id),
            )
            _refresh_entity_fts(conn)
        return self.entity(target_id)

    def rename(self, entity_id: int, name: str, kind: str | None = None) -> Entity:
        """Change the display name (and optionally the kind). The old name stays an alias."""
        key = entity_key(name)
        if not key:
            raise ValueError("name is empty")
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
            if row is None:
                raise EntityNotFound(entity_id)
            clash = conn.execute(
                "SELECT id FROM entities WHERE key = ? AND id != ?", (key, entity_id)
            ).fetchone()
            if clash is not None:
                raise ValueError("another entity already has that name; merge them instead")
            if str(row["key"]) != key:
                conn.execute(
                    "INSERT OR REPLACE INTO aliases (key, name, entity_id) VALUES (?, ?, ?)",
                    (str(row["key"]), str(row["name"]), entity_id),
                )
                conn.execute("DELETE FROM aliases WHERE key = ?", (key,))
            conn.execute(
                "UPDATE entities SET key = ?, name = ?, kind = ? WHERE id = ?",
                (key, name.strip(), kind or str(row["kind"]), entity_id),
            )
            _refresh_entity_fts(conn)
        return self.entity(entity_id)

    # ---- reading --------------------------------------------------------

    def entity(self, entity_id: int) -> Entity:
        found = self._entities("WHERE e.id = ?", (entity_id,), limit=1)
        if not found:
            raise EntityNotFound(entity_id)
        return found[0]

    def list_entities(self, *, query: str = "", kind: str = "", limit: int = 100) -> list[Entity]:
        """Entities by how many calls mention them, optionally filtered."""
        limit = max(1, min(limit, 1000))
        if query:
            match = fts_any(query)
            if match is None:
                return []
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT entity_id FROM entities_fts WHERE entities_fts MATCH ?
                    ORDER BY bm25(entities_fts, 5.0, 1.0) LIMIT ?
                    """,
                    (match, limit),
                ).fetchall()
            ids = [int(row["entity_id"]) for row in rows]
            if not ids:
                return []
            by_id = {
                entity.id: entity
                for entity in self._entities(
                    f"WHERE e.id IN ({','.join('?' * len(ids))})", tuple(ids), limit=limit
                )
            }
            ranked = [by_id[entity_id] for entity_id in ids if entity_id in by_id]
            return [entity for entity in ranked if not kind or entity.kind == kind]
        if kind:
            return self._entities("WHERE e.kind = ?", (kind,), limit=limit)
        return self._entities("", (), limit=limit)

    def facts_for_entity(self, entity_id: int, *, limit: int = 100) -> list[Fact]:
        return self._facts(
            "WHERE f.id IN (SELECT fact_id FROM fact_entities WHERE entity_id = ?)",
            (entity_id,),
            limit=limit,
        )

    def facts_for_session(self, session_id: str) -> list[Fact]:
        return self._facts("WHERE f.session_id = ?", (session_id,), limit=1000, newest=False)

    def facts_by_ids(self, ids: Sequence[int]) -> list[Fact]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self._facts(f"WHERE f.id IN ({marks})", tuple(ids), limit=len(ids))

    def search_facts(self, query: str, *, limit: int = 30) -> list[int]:
        """Fact ids matching any stem of ``query``, best first."""
        match = fts_any(query)
        if match is None:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT fact_id FROM facts_fts WHERE facts_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, limit),
            ).fetchall()
        return [int(row["fact_id"]) for row in rows]

    def sessions_of(self, entity_id: int, *, limit: int = 6) -> list[str]:
        """Sessions that mention the entity, newest call first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT es.session_id AS session_id, MAX(f.said_on) AS said_on
                FROM entity_sessions es
                LEFT JOIN facts f ON f.session_id = es.session_id
                WHERE es.entity_id = ?
                GROUP BY es.session_id ORDER BY said_on DESC LIMIT ?
                """,
                (entity_id, limit),
            ).fetchall()
        return [str(row["session_id"]) for row in rows]

    def tasks(self, *, limit: int = 100) -> list[Fact]:
        """Promises and to-dos, newest call first."""
        return self._facts("WHERE f.kind = 'task'", (), limit=limit)

    def neighbors(self, entity_id: int, *, limit: int = 20) -> list[tuple[Entity, int]]:
        """Entities that share facts with ``entity_id``, with the number of shared facts."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT other.entity_id AS id, COUNT(*) AS n
                FROM fact_entities mine
                JOIN fact_entities other
                  ON other.fact_id = mine.fact_id AND other.entity_id != mine.entity_id
                WHERE mine.entity_id = ?
                GROUP BY other.entity_id ORDER BY n DESC LIMIT ?
                """,
                (entity_id, limit),
            ).fetchall()
        weights = {int(row["id"]): int(row["n"]) for row in rows}
        if not weights:
            return []
        marks = ",".join("?" * len(weights))
        found = self._entities(f"WHERE e.id IN ({marks})", tuple(weights), limit=limit)
        found.sort(key=lambda entity: (-weights[entity.id], entity.name))
        return [(entity, weights[entity.id]) for entity in found]

    def overview(self, *, limit: int = 80) -> tuple[list[Entity], list[Edge]]:
        """The busiest entities and the edges among them, for drawing."""
        entities = self._entities("", (), limit=limit)
        ids = [entity.id for entity in entities]
        if not ids:
            return [], []
        marks = ",".join("?" * len(ids))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT a.entity_id AS source, b.entity_id AS target, COUNT(*) AS n,
                       MAX(f.id) AS latest
                FROM fact_entities a
                JOIN fact_entities b ON b.fact_id = a.fact_id AND a.entity_id < b.entity_id
                JOIN facts f ON f.id = a.fact_id
                WHERE a.entity_id IN ({marks}) AND b.entity_id IN ({marks})
                GROUP BY a.entity_id, b.entity_id
                """,
                (*ids, *ids),
            ).fetchall()
            latest = [int(row["latest"]) for row in rows]
            labels: dict[int, str] = {}
            if latest:
                label_rows = conn.execute(
                    f"SELECT id, relation FROM facts WHERE id IN ({','.join('?' * len(latest))})",
                    tuple(latest),
                ).fetchall()
                labels = {int(row["id"]): str(row["relation"]) for row in label_rows}
        edges = [
            Edge(
                source=int(row["source"]),
                target=int(row["target"]),
                weight=int(row["n"]),
                label=labels.get(int(row["latest"]), ""),
            )
            for row in rows
        ]
        return entities, edges

    def stats(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            facts = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            sessions = conn.execute("SELECT COUNT(*) FROM indexed").fetchone()[0]
        return {"entities": int(entities), "facts": int(facts), "sessions": int(sessions)}

    def match_entities(self, text: str, *, limit: int = 8) -> list[Entity]:
        """Entities whose name or alias stems occur in ``text``, best first."""
        terms = search_terms(text)
        if not terms:
            return []
        match = " OR ".join('names:"' + term.replace('"', "") + '"*' for term in terms)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT entity_id FROM entities_fts WHERE entities_fts MATCH ?
                ORDER BY bm25(entities_fts, 5.0, 0.0) LIMIT ?
                """,
                (match, limit),
            ).fetchall()
        ids = [int(row["entity_id"]) for row in rows]
        if not ids:
            return []
        by_id = {
            entity.id: entity
            for entity in self._entities(
                f"WHERE e.id IN ({','.join('?' * len(ids))})", tuple(ids), limit=limit
            )
        }
        return [by_id[entity_id] for entity_id in ids if entity_id in by_id]

    # ---- helpers --------------------------------------------------------

    def _entities(self, where: str, params: tuple[object, ...], *, limit: int) -> list[Entity]:
        sql = f"""
            SELECT e.id AS id, e.name AS name, e.kind AS kind, e.description AS description,
                   (SELECT COUNT(*) FROM entity_sessions es WHERE es.entity_id = e.id)
                       AS sessions,
                   (SELECT COUNT(*) FROM fact_entities fe WHERE fe.entity_id = e.id) AS facts,
                   (SELECT MIN(f.said_on) FROM facts f JOIN fact_entities fe
                        ON fe.fact_id = f.id WHERE fe.entity_id = e.id) AS first_seen,
                   (SELECT MAX(f.said_on) FROM facts f JOIN fact_entities fe
                        ON fe.fact_id = f.id WHERE fe.entity_id = e.id) AS last_seen,
                   (SELECT group_concat(a.name, '\x1f') FROM aliases a
                        WHERE a.entity_id = e.id) AS aliases
            FROM entities e {where}
            ORDER BY sessions DESC, facts DESC, e.name
            LIMIT ?
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, (*params, limit)).fetchall()
        return [_entity_from_row(row) for row in rows]

    def _facts(
        self,
        where: str,
        params: tuple[object, ...],
        *,
        limit: int,
        newest: bool = True,
    ) -> list[Fact]:
        order = "f.said_on DESC, f.at_s" if newest else "f.at_s"
        sql = f"""
            SELECT f.*, s.name AS subject_name, o.name AS object_name
            FROM facts f
            LEFT JOIN entities s ON s.id = f.subject_id
            LEFT JOIN entities o ON o.id = f.object_id
            {where}
            ORDER BY {order}
            LIMIT ?
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, (*params, limit)).fetchall()
            ids = [int(row["id"]) for row in rows]
            links: dict[int, list[tuple[int, str]]] = {fact_id: [] for fact_id in ids}
            if ids:
                link_rows = conn.execute(
                    f"""
                    SELECT fe.fact_id AS fact_id, e.id AS id, e.name AS name
                    FROM fact_entities fe JOIN entities e ON e.id = fe.entity_id
                    WHERE fe.fact_id IN ({",".join("?" * len(ids))})
                    ORDER BY e.name
                    """,
                    tuple(ids),
                ).fetchall()
                for link in link_rows:
                    links[int(link["fact_id"])].append((int(link["id"]), str(link["name"])))
        return [
            Fact(
                id=int(row["id"]),
                session_id=str(row["session_id"]),
                said_on=str(row["said_on"]),
                at_s=float(row["at_s"]),
                kind=str(row["kind"]),
                text=str(row["text"]),
                relation=str(row["relation"]),
                subject=str(row["subject_name"] or ""),
                object=str(row["object_name"] or ""),
                due=str(row["due"]),
                entities=tuple(links.get(int(row["id"]), [])),
            )
            for row in rows
        ]


def _upsert_entity(
    conn: sqlite3.Connection,
    name: str,
    kind: str,
    description: str,
    aliases: Iterable[str],
) -> int:
    key = entity_key(name)
    entity_id = _resolve(conn, key)
    if entity_id is None:
        for alias in aliases:
            entity_id = _resolve(conn, entity_key(alias))
            if entity_id is not None:
                break
    if entity_id is None and name != OWNER:
        entity_id = _same_by_prefix(conn, key, kind)
    if entity_id is None:
        cursor = conn.execute(
            "INSERT INTO entities (key, name, kind, description) VALUES (?, ?, ?, ?)",
            (key, OWNER if name == OWNER else name, kind, description),
        )
        entity_id = int(cursor.lastrowid or 0)
    else:
        row = conn.execute(
            "SELECT kind, description FROM entities WHERE id = ?", (entity_id,)
        ).fetchone()
        new_kind = kind if str(row["kind"]) == "other" and kind != "other" else str(row["kind"])
        # The latest description wins: people change jobs, projects change state.
        new_description = description or str(row["description"])
        conn.execute(
            "UPDATE entities SET kind = ?, description = ? WHERE id = ?",
            (new_kind, new_description, entity_id),
        )
        if _resolve(conn, key) is None:
            conn.execute(
                "INSERT OR IGNORE INTO aliases (key, name, entity_id) VALUES (?, ?, ?)",
                (key, name, entity_id),
            )
    for alias in aliases:
        alias_key = entity_key(alias)
        if alias_key and _resolve(conn, alias_key) is None:
            conn.execute(
                "INSERT OR IGNORE INTO aliases (key, name, entity_id) VALUES (?, ?, ?)",
                (alias_key, alias, entity_id),
            )
    return entity_id


def _same_by_prefix(conn: sqlite3.Connection, key: str, kind: str) -> int | None:
    """ "Northwind" and "Northwind Logistics", "Olena" and "Olena Koval": one entity.

    Two names match when the shorter one is the first word(s) of the longer
    one, the kinds agree (or one is "other"), and exactly one candidate exists.
    """
    words = key.split()
    if not words or len(words[0]) < 3 or kind in {"topic", "other"}:
        return None
    rows = conn.execute(
        "SELECT id, key, kind FROM entities WHERE key = ? OR key LIKE ? ESCAPE '\\'",
        (words[0], _like_prefix(words[0]) + " %"),
    ).fetchall()
    found: list[int] = []
    for row in rows:
        other = str(row["key"]).split()
        shorter, longer = (other, words) if len(other) <= len(words) else (words, other)
        if longer[: len(shorter)] != shorter or other == words:
            continue
        if str(row["kind"]) not in {kind, "other"}:
            continue
        found.append(int(row["id"]))
    return found[0] if len(found) == 1 else None


def _like_prefix(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve(conn: sqlite3.Connection, key: str) -> int | None:
    if not key:
        return None
    row = conn.execute("SELECT id FROM entities WHERE key = ?", (key,)).fetchone()
    if row is not None:
        return int(row["id"])
    row = conn.execute("SELECT entity_id FROM aliases WHERE key = ?", (key,)).fetchone()
    return None if row is None else int(row["entity_id"])


def _drop_session(conn: sqlite3.Connection, session_id: str) -> None:
    conn.execute(
        "DELETE FROM facts_fts WHERE rowid IN (SELECT id FROM facts WHERE session_id = ?)",
        (session_id,),
    )
    conn.execute("DELETE FROM facts WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM entity_sessions WHERE session_id = ?", (session_id,))


def _prune(conn: sqlite3.Connection) -> None:
    conn.execute(
        "DELETE FROM entities WHERE id NOT IN (SELECT DISTINCT entity_id FROM entity_sessions)"
    )


def _refresh_entity_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM entities_fts")
    conn.execute(
        """
        INSERT INTO entities_fts (rowid, names, description, entity_id)
        SELECT e.id,
               e.name || ' ' || COALESCE(
                   (SELECT group_concat(a.name, ' ') FROM aliases a WHERE a.entity_id = e.id),
                   ''),
               e.description, e.id
        FROM entities e
        """
    )


def _occurs(name: str, haystack: str) -> bool:
    words = [word for word in entity_key(name).split() if len(word) >= 2]
    if not words:
        return False
    return all(stem(word) in haystack for word in words)


def _entity_from_row(row: sqlite3.Row) -> Entity:
    raw_aliases = row["aliases"]
    aliases = tuple(str(raw_aliases).split("\x1f")) if raw_aliases else ()
    return Entity(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        description=str(row["description"]),
        aliases=aliases,
        sessions=int(row["sessions"]),
        facts=int(row["facts"]),
        first_seen=str(row["first_seen"] or ""),
        last_seen=str(row["last_seen"] or ""),
    )


def _indexed_from_row(row: sqlite3.Row) -> IndexedSession:
    return IndexedSession(
        session_id=str(row["session_id"]),
        digest=str(row["digest"]),
        model=str(row["model"]),
        indexed_at=str(row["indexed_at"]),
        entities=int(row["entities"]),
        facts=int(row["facts"]),
    )


_OPEN: dict[Path, GraphStore] = {}
_OPEN_LOCK = threading.Lock()


def graph_for(state_dir: Path) -> GraphStore:
    """One shared :class:`GraphStore` per state directory."""
    path = state_dir / "graph.sqlite"
    with _OPEN_LOCK:
        found = _OPEN.get(path)
        if found is None or not path.exists():
            found = GraphStore(path)
            _OPEN[path] = found
        return found
