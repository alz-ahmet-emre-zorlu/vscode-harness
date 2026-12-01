"""Project- and repo-scoped memory store backed by Neo4j 5.26 with JSON fallback."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal

from neo4j import GraphDatabase

from .models import DagRun, MemoryEntry, MemoryScope

logger = logging.getLogger(__name__)


class MemoryStore:
    """Stores project/repo memories in Neo4j 5.26 or falls back to `.harness/memory.json`."""

    def __init__(
        self,
        fallback_path: Path,
        neo4j_uri: str = "",
        neo4j_user: str = "neo4j",
        neo4j_password: str = "",
    ) -> None:
        self.fallback_path = fallback_path
        self._driver = None
        self._mode: Literal["neo4j", "json"] = "json"

        if neo4j_uri and neo4j_password:
            try:
                driver = GraphDatabase.driver(
                    neo4j_uri,
                    auth=(neo4j_user, neo4j_password),
                    connection_timeout=2.0,
                )
                driver.verify_connectivity()
                self._driver = driver
                self._mode = "neo4j"
                self._ensure_constraints()
            except Exception as exc:
                logger.warning("Neo4j unreachable (%s); using JSON memory fallback at %s", exc, fallback_path)
                self._driver = None
                self._mode = "json"

        if self._mode == "json":
            self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.fallback_path.exists():
                self.fallback_path.write_text("[]", encoding="utf-8")

    def close(self) -> None:
        if self._driver is not None:
            self._driver.close()
            self._driver = None

    def get_backend_mode(self) -> Literal["neo4j", "json"]:
        return self._mode

    def _ensure_constraints(self) -> None:
        if self._driver is None:
            return
        with self._driver.session() as session:
            session.run(
                "CREATE CONSTRAINT memory_entry_id IF NOT EXISTS "
                "FOR (m:MemoryEntry) REQUIRE m.id IS UNIQUE"
            )
            session.run(
                "CREATE CONSTRAINT repo_name IF NOT EXISTS "
                "FOR (r:Repo) REQUIRE r.name IS UNIQUE"
            )
            session.run(
                "CREATE CONSTRAINT dag_run_id IF NOT EXISTS "
                "FOR (d:DagRun) REQUIRE d.id IS UNIQUE"
            )

    def _read_json(self) -> list[MemoryEntry]:
        if not self.fallback_path.exists():
            return []
        raw = json.loads(self.fallback_path.read_text(encoding="utf-8"))
        return [MemoryEntry.model_validate(item) for item in raw]

    def _write_json(self, entries: list[MemoryEntry]) -> None:
        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        self.fallback_path.write_text(
            json.dumps([e.model_dump() for e in entries], indent=2),
            encoding="utf-8",
        )

    def add(self, entry: MemoryEntry) -> MemoryEntry:
        if self._driver is not None:
            with self._driver.session() as session:
                session.run(
                    """
                    MERGE (r:Repo {name: $scope})
                    CREATE (m:MemoryEntry {
                        id: $id,
                        scope: $scope,
                        title: $title,
                        content: $content,
                        tags: $tags,
                        created_at: $created_at
                    })
                    CREATE (r)-[:HAS_MEMORY]->(m)
                    """,
                    id=entry.id,
                    scope=entry.scope,
                    title=entry.title,
                    content=entry.content,
                    tags=entry.tags,
                    created_at=entry.created_at,
                )
            return entry

        entries = self._read_json()
        entries.append(entry)
        self._write_json(entries)
        return entry

    def list(self, scope: MemoryScope | None = None) -> list[MemoryEntry]:
        if self._driver is not None:
            with self._driver.session() as session:
                if scope:
                    rows = session.run(
                        """
                        MATCH (m:MemoryEntry {scope: $scope})
                        RETURN m ORDER BY m.created_at DESC
                        """,
                        scope=scope,
                    )
                else:
                    rows = session.run(
                        "MATCH (m:MemoryEntry) RETURN m ORDER BY m.created_at DESC"
                    )
                return [
                    MemoryEntry(
                        id=r["m"]["id"],
                        scope=r["m"]["scope"],
                        title=r["m"]["title"],
                        content=r["m"]["content"],
                        tags=list(r["m"].get("tags") or []),
                        created_at=r["m"]["created_at"],
                    )
                    for r in rows
                ]

        entries = self._read_json()
        if scope:
            entries = [e for e in entries if e.scope == scope]
        return sorted(entries, key=lambda e: e.created_at, reverse=True)

    def search(self, query: str, scope: MemoryScope | None = None) -> list[MemoryEntry]:
        q = query.strip().lower()
        entries = self.list(scope=scope)
        if not q:
            return entries
        return [
            e
            for e in entries
            if q in e.title.lower()
            or q in e.content.lower()
            or any(q in tag.lower() for tag in e.tags)
        ]

    def delete(self, entry_id: str) -> bool:
        if self._driver is not None:
            with self._driver.session() as session:
                res = session.run(
                    "MATCH (m:MemoryEntry {id: $id}) DETACH DELETE m RETURN count(m) AS deleted",
                    id=entry_id,
                ).single()
                return bool(res and res["deleted"] > 0)

        entries = self._read_json()
        filtered = [e for e in entries if e.id != entry_id]
        if len(filtered) == len(entries):
            return False
        self._write_json(filtered)
        return True

    def sync_run(self, run: DagRun) -> None:
        """Persist DAG execution graph in Neo4j when Neo4j is active."""
        if self._driver is None:
            return
        try:
            with self._driver.session() as session:
                session.run(
                    """
                    MERGE (d:DagRun {id: $id})
                    SET d.goal = $goal, d.status = $status, d.updated_at = $updated_at
                    """,
                    id=run.id,
                    goal=run.goal,
                    status=run.status,
                    updated_at=run.updated_at,
                )
                for node in run.nodes:
                    session.run(
                        """
                        MATCH (d:DagRun {id: $run_id})
                        MERGE (n:DagNode {run_id: $run_id, id: $id})
                        SET n.title = $title, n.repo = $repo, n.status = $status, n.retries = $retries
                        MERGE (d)-[:HAS_NODE]->(n)
                        """,
                        run_id=run.id,
                        id=node.id,
                        title=node.title,
                        repo=node.repo,
                        status=node.status.value,
                        retries=node.retries,
                    )
        except Exception as exc:
            logger.warning("Failed to sync run %s to Neo4j: %s", run.id, exc)
