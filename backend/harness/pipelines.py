"""Git-free reusable pipeline store persisted in `.harness/pipelines.json`."""

from __future__ import annotations

import json
from pathlib import Path

from .models import CreatePipelineRequest, PipelineDefinition


DEFAULT_PIPELINES = [
    PipelineDefinition(
        id="full-stack-feature",
        name="Full-Stack Feature (Core -> BFF -> UI)",
        description="End-to-end feature across DB, Core Python, Spring BFF Swagger, and Angular UI + browser verification.",
        repos=["core", "bff", "ui"],
        default_goal="Implement end-to-end feature across Core, BFF, and Angular UI and verify in browser",
        tags=["full-stack", "e2e"],
        pinned=True,
    ),
    PipelineDefinition(
        id="ui-polish-browser",
        name="UI Polish & Browser Loop",
        description="Improve Angular UI screens, run build/tests, and verify routes with LDAP login in Playwright.",
        repos=["ui"],
        default_goal="Polish Angular UI routes (/chat, /graph, /admin) and verify zero console/HTTP errors in browser",
        tags=["ui", "angular", "browser"],
        pinned=False,
    ),
    PipelineDefinition(
        id="security-audit",
        name="Sonar & Fortify Security Audit",
        description="Resolve Sonar Major+ issues & Quality Gate, audit read-only Fortify findings, and re-verify regression.",
        repos=["core", "bff", "ui"],
        default_goal="Audit and fix Sonar Major+ issues and review Fortify findings across changed files",
        tags=["sonar", "fortify", "security"],
        pinned=False,
    ),
]


class PipelineStore:
    """Manages reusable pipeline definitions without requiring a git repository."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.file_path.exists():
            self._write([p.model_copy(deep=True) for p in DEFAULT_PIPELINES])

    def _read(self) -> list[PipelineDefinition]:
        if not self.file_path.exists():
            return []
        raw = json.loads(self.file_path.read_text(encoding="utf-8"))
        return [PipelineDefinition.model_validate(item) for item in raw]

    def _write(self, items: list[PipelineDefinition]) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(
            json.dumps([p.model_dump(mode="json") for p in items], indent=2),
            encoding="utf-8",
        )

    def list(self, q: str | None = None) -> list[PipelineDefinition]:
        query = (q or "").strip().lower()
        items = self._read()
        if query:
            items = [
                p
                for p in items
                if query in p.name.lower()
                or query in p.description.lower()
                or any(query in t.lower() for t in p.tags)
                or any(query in r.lower() for r in p.repos)
            ]
        return sorted(items, key=lambda p: (not p.pinned, p.name.lower()))

    def get(self, pipeline_id: str) -> PipelineDefinition:
        for p in self._read():
            if p.id == pipeline_id:
                return p
        raise KeyError(f"Pipeline not found: {pipeline_id}")

    def create(self, req: CreatePipelineRequest) -> PipelineDefinition:
        items = self._read()
        item = PipelineDefinition(
            name=req.name,
            description=req.description,
            repos=req.repos,
            default_goal=req.default_goal,
            tags=req.tags,
            pinned=req.pinned,
        )
        items.append(item)
        self._write(items)
        return item

    def toggle_pin(self, pipeline_id: str) -> PipelineDefinition:
        items = self._read()
        target: PipelineDefinition | None = None
        for p in items:
            if p.id == pipeline_id:
                p.pinned = not p.pinned
                target = p
                break
        if target is None:
            raise KeyError(f"Pipeline not found: {pipeline_id}")
        self._write(items)
        return target

    def delete(self, pipeline_id: str) -> bool:
        items = self._read()
        filtered = [p for p in items if p.id != pipeline_id]
        if len(filtered) == len(items):
            return False
        self._write(filtered)
        return True
