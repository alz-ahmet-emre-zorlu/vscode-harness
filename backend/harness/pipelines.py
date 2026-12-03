"""Git-free reusable pipeline store persisted in `.harness/pipelines.json`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from .models import CreatePipelineRequest, CreateRunRequest, DagNode, PipelineDefinition


DEFAULT_PIPELINES = [
    PipelineDefinition(
        id="full-stack-feature",
        name="Full-Stack Feature (Core -> BFF -> UI)",
        description="End-to-end feature across Core Python, Spring BFF Swagger, and Angular UI + browser verification.",
        repos=["core", "bff", "ui"],
        default_goal="[project] Implement {feature} (endpoint {endpoint}) across Core, BFF Swagger, and Angular UI",
        variables=["feature", "endpoint"],
        nodes_template=[
            {
                "id": "n1",
                "title": "Core: {feature} ({endpoint})",
                "description": "Implement {feature} backend logic and {endpoint} schema + pytest.",
                "repo": "core",
                "depends_on": [],
            },
            {
                "id": "n2",
                "title": "BFF: Proxy & Swagger for {feature}",
                "description": "Expose {endpoint} in Spring BFF Swagger/OpenAPI and run ./mvnw test.",
                "repo": "bff",
                "depends_on": ["n1"],
            },
            {
                "id": "n3",
                "title": "UI: Integrate {feature} & verify browser",
                "description": "Wire Angular UI for {feature} ({endpoint}), run build/tests and verify browser.",
                "repo": "ui",
                "depends_on": ["n2"],
            },
        ],
        tags=["full-stack", "blueprint"],
        pinned=True,
    ),
    PipelineDefinition(
        id="ui-polish-browser",
        name="UI Polish & Browser Loop",
        description="Improve Angular UI routes, run build/tests, and verify with Playwright.",
        repos=["ui"],
        default_goal="[repo:ui] Polish {route}: {goal_detail} and verify zero console/HTTP errors",
        variables=["route", "goal_detail"],
        nodes_template=[
            {
                "id": "n1",
                "title": "UI update on {route}",
                "description": "Update {route} for: {goal_detail}. Verify build, tests, and Playwright check.",
                "repo": "ui",
                "depends_on": [],
            }
        ],
        tags=["ui", "angular", "blueprint"],
        pinned=False,
    ),
    PipelineDefinition(
        id="security-audit",
        name="Sonar & Fortify Security Audit",
        description="Resolve Sonar Major+ issues & Quality Gate, audit read-only Fortify findings, and re-verify regression.",
        repos=["core", "bff", "ui"],
        default_goal="Audit and fix Sonar Major+ issues and review Fortify findings ({scope_note})",
        variables=["scope_note"],
        nodes_template=[
            {
                "id": "n1",
                "title": "Security audit & fix ({scope_note})",
                "description": "Review Sonar/Fortify findings for {scope_note}, fix real issues, log false positives, and re-verify tests.",
                "repo": "project",
                "depends_on": [],
            }
        ],
        tags=["sonar", "fortify", "blueprint"],
        pinned=False,
    ),
]


def _fill_template(text: str, variables: dict[str, str]) -> str:
    if not text or not variables:
        return text

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return variables.get(key, match.group(0))

    return re.sub(r"\{([A-Za-z0-9_]+)\}", replace, text)


def render_blueprint_run(
    pipeline: PipelineDefinition,
    variables: dict[str, str] | None = None,
    initial_status: Literal["PLANNED", "RUNNING"] = "PLANNED",
    extra_goal: str = "",
    ticket_key: str = "",
) -> CreateRunRequest:
    """Instantiate a parameterized Blueprint/Pipeline directly into a CreateRunRequest without LLM tokens."""
    vals = {k: str(v).strip() for k, v in (variables or {}).items() if str(v).strip()}
    goal = _fill_template(pipeline.default_goal or pipeline.name, vals)
    if extra_goal.strip():
        goal = f"{goal}\n{extra_goal.strip()}"

    nodes: list[DagNode] = []
    if pipeline.nodes_template:
        for idx, raw in enumerate(pipeline.nodes_template):
            nid = str(raw.get("id") or f"n{idx + 1}")
            title = _fill_template(str(raw.get("title") or f"Step {idx + 1}"), vals)
            desc = _fill_template(str(raw.get("description") or goal), vals)
            repo = str(raw.get("repo") or (pipeline.repos[0] if pipeline.repos else "project"))
            deps = [str(d) for d in (raw.get("depends_on") or []) if d]
            nodes.append(DagNode(id=nid, title=title, description=desc, repo=repo, depends_on=deps))
    else:
        target_repos = pipeline.repos or ["project"]
        for idx, rkey in enumerate(target_repos):
            nodes.append(
                DagNode(
                    id=f"n{idx + 1}",
                    title=f"{pipeline.name}: {rkey}",
                    description=goal,
                    repo=rkey,
                    depends_on=[] if idx == 0 else [f"n{idx}"],
                )
            )

    return CreateRunRequest(
        goal=goal,
        pipeline_id=pipeline.id,
        pipeline_name=pipeline.name,
        ticket_key=ticket_key,
        initial_status=initial_status,
        nodes=nodes,
    )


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
            variables=req.variables,
            nodes_template=req.nodes_template,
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
