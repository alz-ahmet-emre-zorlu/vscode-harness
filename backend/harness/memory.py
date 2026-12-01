"""Project- and repo-scoped memory store with Neo4j auto-sync & JSON fallback."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Literal

from neo4j import GraphDatabase

from .models import DagRun, MemoryEntry, MemoryScope, utc_now_iso

logger = logging.getLogger(__name__)


class MemoryStore:
    """Stores memories in Neo4j 5.26 and `.harness/memory.json`.

    When Neo4j is offline, entries are written to JSON with `synced_to_neo4j=False`.
    On subsequent writes or explicit sync once Neo4j becomes reachable, unsynced
    JSON entries are automatically flushed to Neo4j without duplicates.
    """

    def __init__(
        self,
        fallback_path: Path,
        neo4j_uri: str = "",
        neo4j_user: str = "neo4j",
        neo4j_password: str = "",
        driver_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.fallback_path = fallback_path
        self._neo4j_uri = neo4j_uri
        self._neo4j_user = neo4j_user
        self._neo4j_password = neo4j_password
        self._driver_factory = driver_factory or GraphDatabase.driver
        self._driver: Any = None
        self._mode: Literal["neo4j", "json"] = "json"

        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.fallback_path.exists():
            self.fallback_path.write_text("[]", encoding="utf-8")

        self._try_connect()
        if self._driver is not None:
            self._flush_unsynced_to_neo4j()

    def _try_connect(self) -> bool:
        if self._driver is not None:
            return True
        if not (self._neo4j_uri and self._neo4j_password):
            return False
        try:
            driver = self._driver_factory(
                self._neo4j_uri,
                auth=(self._neo4j_user, self._neo4j_password),
                connection_timeout=2.0,
            )
            driver.verify_connectivity()
            self._driver = driver
            self._mode = "neo4j"
            self._ensure_constraints()
            return True
        except Exception as exc:
            logger.warning("Neo4j unreachable (%s); using JSON fallback at %s", exc, self.fallback_path)
            self._driver = None
            self._mode = "json"
            return False

    def close(self) -> None:
        if self._driver is not None:
            self._driver.close()
            self._driver = None

    def get_backend_mode(self) -> Literal["neo4j", "json"]:
        return self._mode

    def get_sync_status(self) -> dict[str, Any]:
        entries = self._read_json()
        pending = sum(1 for e in entries if not e.synced_to_neo4j)
        return {"mode": self._mode, "pending_sync": pending}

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

    def _upsert_neo4j(self, entry: MemoryEntry) -> None:
        if self._driver is None:
            return
        with self._driver.session() as session:
            session.run(
                """
                MERGE (r:Repo {name: $scope})
                MERGE (m:MemoryEntry {id: $id})
                SET m.scope = $scope,
                    m.title = $title,
                    m.content = $content,
                    m.tags = $tags,
                    m.source = $source,
                    m.created_at = $created_at
                MERGE (r)-[:HAS_MEMORY]->(m)
                """,
                id=entry.id,
                scope=entry.scope,
                title=entry.title,
                content=entry.content,
                tags=entry.tags,
                source=entry.source,
                created_at=entry.created_at,
            )

    def _flush_unsynced_to_neo4j(self) -> int:
        if self._driver is None:
            return 0
        entries = self._read_json()
        flushed = 0
        for entry in entries:
            if not entry.synced_to_neo4j:
                self._upsert_neo4j(entry)
                entry.synced_to_neo4j = True
                flushed += 1
        if flushed > 0:
            self._write_json(entries)
        return flushed

    def try_reconnect_and_flush(self) -> dict[str, Any]:
        connected = self._try_connect()
        flushed = self._flush_unsynced_to_neo4j() if connected else 0
        status = self.get_sync_status()
        return {"mode": status["mode"], "flushed": flushed, "pending_sync": status["pending_sync"]}

    def add(self, entry: MemoryEntry) -> MemoryEntry:
        # Attempt lazy reconnect & flush whenever Neo4j is configured.
        if self._driver is None and self._neo4j_uri and self._neo4j_password:
            self.try_reconnect_and_flush()

        entries = self._read_json()
        norm_title = entry.title.strip().lower()
        existing = next(
            (e for e in entries if e.scope == entry.scope and e.title.strip().lower() == norm_title),
            None,
        )
        if existing is not None:
            existing.content = entry.content
            existing.tags = sorted(set(existing.tags + entry.tags))
            existing.source = entry.source
            existing.created_at = utc_now_iso()
            existing.synced_to_neo4j = False
            target = existing
        else:
            entries.append(entry)
            target = entry

        if self._driver is not None:
            try:
                self._upsert_neo4j(target)
                target.synced_to_neo4j = True
            except Exception as exc:
                logger.warning("Neo4j write failed (%s); keeping entry queued in JSON", exc)
                self._driver = None
                self._mode = "json"
                target.synced_to_neo4j = False

        self._write_json(entries)
        return target

    def list(self, scope: MemoryScope | None = None) -> list[MemoryEntry]:
        if self._driver is not None:
            try:
                with self._driver.session() as session:
                    if scope:
                        rows = session.run(
                            "MATCH (m:MemoryEntry {scope: $scope}) RETURN m ORDER BY m.created_at DESC",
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
                            source=r["m"].get("source", "manual"),
                            synced_to_neo4j=True,
                            created_at=r["m"]["created_at"],
                        )
                        for r in rows
                    ]
            except Exception as exc:
                logger.warning("Neo4j read failed (%s); reading JSON fallback", exc)
                self._driver = None
                self._mode = "json"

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
        deleted_neo4j = False
        if self._driver is not None:
            try:
                with self._driver.session() as session:
                    res = session.run(
                        "MATCH (m:MemoryEntry {id: $id}) DETACH DELETE m RETURN count(m) AS deleted",
                        id=entry_id,
                    ).single()
                    deleted_neo4j = bool(res and res["deleted"] > 0)
            except Exception:
                pass

        entries = self._read_json()
        filtered = [e for e in entries if e.id != entry_id]
        deleted_json = len(filtered) != len(entries)
        if deleted_json:
            self._write_json(filtered)
        return deleted_json or deleted_neo4j

    def sync_run(self, run: DagRun) -> None:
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
