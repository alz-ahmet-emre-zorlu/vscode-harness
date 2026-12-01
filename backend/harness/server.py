"""FastAPI + WebSocket orchestrator server for VS Code Harness."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .browser_inspector import BrowserInspector
from .config import HarnessSettings, load_manifest, load_settings
from .context_builder import HierarchicalContextBuilder
from .dag_engine import DagEngine
from .memory import MemoryStore
from .models import (
    ApplyDiscoveryRequest,
    BrowserInspectRequest,
    ContextBuildRequest,
    ContextBuildResponse,
    CreateMemoryRequest,
    CreatePipelineRequest,
    CreateRunRequest,
    DagRun,
    DiscoverRequest,
    DiscoveryResult,
    GateReportRequest,
    HistoryImportRequest,
    HistoryImportResponse,
    MemoryEntry,
    MemoryScope,
    NodeStatusUpdate,
    OverrideRequest,
    PaginatedExecutionsResponse,
    PipelineDefinition,
    TaskQueueItem,
    TaskQueueRequest,
    UpdateProjectProfileRequest,
    UpdateRepoSettingsRequest,
    VerifyNodeRequest,
)
from .pipelines import PipelineStore
from .repo_discovery import discover_repo, discover_workspace_repos
from .verifier import Verifier


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, event_type: str, payload: Any) -> None:
        dead: list[WebSocket] = []
        message = {"type": event_type, "payload": payload}
        for ws in list(self._clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


def create_app(settings: HarnessSettings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    manifest = load_manifest(cfg.manifest_path)

    memory_store = MemoryStore(
        fallback_path=cfg.state_dir / "memory.json",
        neo4j_uri=cfg.neo4j_uri,
        neo4j_user=cfg.neo4j_user,
        neo4j_password=cfg.neo4j_password,
    )
    engine = DagEngine(manifest=manifest, state_dir=cfg.state_dir)
    pipeline_store = PipelineStore(file_path=cfg.state_dir / "pipelines.json")
    context_builder = HierarchicalContextBuilder(
        manifest=manifest, memory_store=memory_store, workspace_root=cfg.workspace_root
    )
    verifier = Verifier(manifest=manifest, workspace_root=cfg.workspace_root)
    browser_inspector = BrowserInspector(
        manifest=manifest,
        screenshots_dir=cfg.screenshots_dir,
        default_ui_url=cfg.ui_url,
        ldap_user=cfg.ldap_user,
        ldap_password=cfg.ldap_password,
    )
    ws_manager = ConnectionManager()
    task_queue: list[TaskQueueItem] = []

    def refresh_manifest_dependents() -> None:
        engine.manifest = manifest
        context_builder.manifest = manifest
        verifier.manifest = manifest
        browser_inspector.manifest = manifest

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            memory_store.close()

    app = FastAPI(title="VS Code Harness Backend", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    async def emit_run(run: DagRun) -> None:
        memory_store.sync_run(run)
        await ws_manager.broadcast("GRAPH_UPDATE", run.model_dump(mode="json"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        sync_status = memory_store.get_sync_status()
        return {
            "status": "ok",
            "project": manifest.project.name,
            "memory_backend": sync_status["mode"],
            "memory_sync": sync_status,
            "llm_limits": manifest.project.llmLimits.model_dump(),
        }

    @app.get("/api/manifest")
    def get_manifest() -> dict[str, Any]:
        return manifest.model_dump(by_alias=True)

    @app.put("/api/manifest/project")
    async def update_project_profile(req: UpdateProjectProfileRequest) -> dict[str, Any]:
        manifest.project.name = req.name
        manifest.project.projectType = req.projectType
        manifest.project.description = req.description
        manifest.project.businessDescription = req.businessDescription
        manifest.project.tags = [t.strip() for t in req.tags if t.strip()]
        manifest.project.customInstructions = req.customInstructions
        cfg.manifest_path.write_text(
            json.dumps(manifest.model_dump(by_alias=True), indent=2),
            encoding="utf-8",
        )
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.put("/api/manifest/repos/{repo_key}")
    async def update_repo_settings(
        repo_key: str, req: UpdateRepoSettingsRequest
    ) -> dict[str, Any]:
        if repo_key not in manifest.repos:
            raise HTTPException(status_code=404, detail=f"Repo not found: {repo_key}")
        target = manifest.repos[repo_key]
        if req.devUrl is not None:
            target.devUrl = req.devUrl
        if req.verifyCommands is not None:
            target.verifyCommands = req.verifyCommands
        if req.sonar is not None:
            target.sonar = req.sonar
        if req.fortify is not None:
            target.fortify = req.fortify
        cfg.manifest_path.write_text(
            json.dumps(manifest.model_dump(by_alias=True), indent=2),
            encoding="utf-8",
        )
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/manifest/repos/extract")
    async def extract_manifest_repos_metadata() -> dict[str, Any]:
        for repo_key, repo_cfg in manifest.repos.items():
            repo_dir = verifier.resolve_repo_dir(repo_key)
            if not repo_dir.exists():
                continue
            discovered = discover_repo(repo_dir, workspace_root=cfg.workspace_root).config
            if not repo_cfg.devUrl and discovered.devUrl:
                repo_cfg.devUrl = discovered.devUrl
            if not repo_cfg.swaggerPath and discovered.swaggerPath:
                repo_cfg.swaggerPath = discovered.swaggerPath
            if not repo_cfg.sonar.url and discovered.sonar.url:
                repo_cfg.sonar.url = discovered.sonar.url
            if not repo_cfg.sonar.projectKey and discovered.sonar.projectKey:
                repo_cfg.sonar.projectKey = discovered.sonar.projectKey
            if discovered.extractedMeta:
                repo_cfg.extractedMeta.update(discovered.extractedMeta)
        cfg.manifest_path.write_text(
            json.dumps(manifest.model_dump(by_alias=True), indent=2),
            encoding="utf-8",
        )
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.get("/api/pipelines", response_model=list[PipelineDefinition])
    def list_pipelines(q: str | None = Query(default=None)) -> list[PipelineDefinition]:
        return pipeline_store.list(q=q)

    @app.post("/api/pipelines", response_model=PipelineDefinition)
    def create_pipeline(req: CreatePipelineRequest) -> PipelineDefinition:
        return pipeline_store.create(req)

    @app.post("/api/pipelines/{pipeline_id}/pin", response_model=PipelineDefinition)
    def pin_pipeline(pipeline_id: str) -> PipelineDefinition:
        try:
            return pipeline_store.toggle_pin(pipeline_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/pipelines/{pipeline_id}")
    def delete_pipeline(pipeline_id: str) -> dict[str, bool]:
        if not pipeline_store.delete(pipeline_id):
            raise HTTPException(status_code=404, detail="Pipeline not found")
        return {"deleted": True}

    @app.get("/api/executions", response_model=PaginatedExecutionsResponse)
    def list_executions(
        status: str = Query(default="all"),
        pipeline_id: str | None = Query(default=None),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=12, ge=1, le=50),
    ) -> PaginatedExecutionsResponse:
        return engine.list_executions_paginated(
            status=status, pipeline_id=pipeline_id, page=page, page_size=page_size
        )

    @app.get("/api/runs/{run_id}/nodes/{node_id}/logs")
    def get_node_logs(run_id: str, node_id: str) -> dict[str, Any]:
        try:
            return engine.get_node_logs(run_id, node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/manifest/discover", response_model=DiscoveryResult)
    def discover_manifest_repos(req: DiscoverRequest) -> DiscoveryResult:
        return discover_workspace_repos(req.paths, workspace_root=cfg.workspace_root)

    @app.post("/api/manifest/apply")
    async def apply_manifest_repos(req: ApplyDiscoveryRequest) -> dict[str, Any]:
        nonlocal manifest
        if req.replace_existing:
            manifest.repos = req.repos
        else:
            manifest.repos.update(req.repos)
        cfg.manifest_path.write_text(
            json.dumps(manifest.model_dump(by_alias=True), indent=2),
            encoding="utf-8",
        )
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/runs", response_model=DagRun)
    async def create_run(req: CreateRunRequest) -> DagRun:
        run = engine.create_run(req)
        await emit_run(run)
        return run

    @app.get("/api/runs", response_model=list[DagRun])
    def list_runs() -> list[DagRun]:
        return engine.list_runs()

    @app.get("/api/runs/{run_id}", response_model=DagRun)
    def get_run(run_id: str) -> DagRun:
        try:
            return engine.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/next")
    def get_next_node(run_id: str) -> dict[str, Any]:
        try:
            run = engine.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        node = engine.next_ready_node(run_id)
        return {
            "run_status": run.status,
            "paused": run.paused,
            "node": node.model_dump(mode="json") if node else None,
        }

    @app.post("/api/runs/{run_id}/nodes/{node_id}/status", response_model=DagRun)
    async def update_node_status(
        run_id: str, node_id: str, update: NodeStatusUpdate
    ) -> DagRun:
        try:
            run = engine.update_node_status(run_id, node_id, update)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/nodes/{node_id}/override", response_model=DagRun)
    async def override_node(
        run_id: str, node_id: str, body: OverrideRequest
    ) -> DagRun:
        try:
            run = engine.manual_override(run_id, node_id, body.prompt, resume=body.resume)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/nodes/{node_id}/verify", response_model=DagRun)
    async def verify_node(
        run_id: str, node_id: str, body: VerifyNodeRequest | None = None
    ) -> DagRun:
        try:
            node = engine.get_node(run_id, node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        cmds = body.commands if body else None
        results = await asyncio.to_thread(verifier.run_commands, node.repo, cmds)
        lib_findings = await asyncio.to_thread(
            verifier.check_company_libraries, node.repo, node.files_changed
        )
        run = engine.record_verification(run_id, node_id, results)
        if lib_findings:
            run = engine.record_gate_findings(
                run_id, node_id, lib_findings, quality_gate_passed=True
            )
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/nodes/{node_id}/gates", response_model=DagRun)
    async def report_node_gates(
        run_id: str, node_id: str, body: GateReportRequest
    ) -> DagRun:
        try:
            run = engine.record_gate_findings(
                run_id=run_id,
                node_id=node_id,
                findings=body.findings,
                quality_gate_passed=body.quality_gate_passed,
                require_reverify=body.require_reverify,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.get("/api/reports/false-positives")
    def list_false_positives(
        repo: str | None = Query(default=None),
        tool: str | None = Query(default=None),
        finding_type: str | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        return engine.list_false_positives(
            repo=repo, tool=tool, finding_type=finding_type, q=q
        )

    @app.post("/api/runs/{run_id}/pause", response_model=DagRun)
    async def pause_run(run_id: str) -> DagRun:
        try:
            run = engine.pause_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/resume", response_model=DagRun)
    async def resume_run(run_id: str) -> DagRun:
        try:
            run = engine.resume_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/context/{node_id}", response_model=ContextBuildResponse)
    def build_context(
        run_id: str, node_id: str, body: ContextBuildRequest | None = None
    ) -> ContextBuildResponse:
        try:
            node = engine.get_node(run_id, node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        req = body or ContextBuildRequest()
        return context_builder.build(
            node=node,
            file_snippets=req.file_snippets,
            extra_notes=req.extra_notes,
            soft_cap_tokens=req.soft_cap_tokens,
        )

    @app.post("/api/browser/inspect")
    async def inspect_browser(
        body: BrowserInspectRequest,
        run_id: str | None = Query(default=None),
        node_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        checks = await browser_inspector.inspect(
            routes=body.routes,
            base_url=body.base_url,
            login_first=body.login_first,
        )
        if run_id and node_id and checks:
            try:
                run = engine.record_browser_check(run_id, node_id, checks[0])
                await emit_run(run)
            except KeyError:
                pass
        return {
            "all_ok": all(c.ok for c in checks),
            "results": [c.model_dump(mode="json") for c in checks],
        }

    @app.get("/api/memory", response_model=list[MemoryEntry])
    def list_memory(
        scope: MemoryScope | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> list[MemoryEntry]:
        if q:
            return memory_store.search(q, scope=scope)
        return memory_store.list(scope=scope)

    @app.post("/api/memory", response_model=MemoryEntry)
    async def add_memory(req: CreateMemoryRequest) -> MemoryEntry:
        entry = MemoryEntry(
            scope=req.scope,
            title=req.title,
            content=req.content,
            tags=req.tags,
            source=req.source,
        )
        saved = memory_store.add(entry)
        await ws_manager.broadcast("MEMORY_UPDATE", saved.model_dump(mode="json"))
        return saved

    @app.post("/api/memory/sync")
    async def sync_memory() -> dict[str, Any]:
        result = memory_store.try_reconnect_and_flush()
        await ws_manager.broadcast("MEMORY_UPDATE", result)
        return result

    @app.delete("/api/memory/{entry_id}")
    async def delete_memory(entry_id: str) -> dict[str, bool]:
        deleted = memory_store.delete(entry_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory entry not found")
        await ws_manager.broadcast("MEMORY_UPDATE", {"deleted_id": entry_id})
        return {"deleted": True}

    @app.get("/api/tasks/queue", response_model=list[TaskQueueItem])
    def list_task_queue() -> list[TaskQueueItem]:
        return task_queue

    @app.post("/api/tasks/queue", response_model=TaskQueueItem)
    async def enqueue_task(req: TaskQueueRequest) -> TaskQueueItem:
        item = TaskQueueItem(goal=req.goal, source=req.source)
        task_queue.append(item)
        await ws_manager.broadcast("TASK_REQUESTED", item.model_dump(mode="json"))
        return item

    @app.post("/api/history/import", response_model=HistoryImportResponse)
    async def import_chat_history(req: HistoryImportRequest) -> HistoryImportResponse:
        mem_ids: list[str] = []
        pipe_ids: list[str] = []

        for m in req.memories:
            saved = memory_store.add(
                MemoryEntry(
                    scope=m.scope,
                    title=m.title,
                    content=m.content,
                    tags=sorted(set(m.tags + ["absorbed-chat"])),
                    source="auto",
                )
            )
            mem_ids.append(saved.id)

        for p in req.pipelines:
            created = pipeline_store.create(p)
            pipe_ids.append(created.id)

        # Deterministic extraction from VS Code Chat Export JSON or raw transcript when no structured arrays supplied.
        raw_lines: list[str] = []
        if req.exported_chat_json:
            for item in req.exported_chat_json.get("requests", []):
                msg_text = ((item.get("message") or {}).get("text") or "").strip()
                if msg_text:
                    raw_lines.append(f"USER: {msg_text}")
                for resp in item.get("response", []) or []:
                    val = resp.get("value") if isinstance(resp, dict) else None
                    if isinstance(val, str) and val.strip():
                        raw_lines.append(f"ASSISTANT: {val.strip()[:500]}")
        if req.transcript.strip():
            raw_lines.extend(req.transcript.strip().splitlines())

        if raw_lines and not req.memories and not req.pipelines:
            user_goals = [
                line.replace("USER:", "").strip()
                for line in raw_lines
                if line.startswith("USER:") or line.lstrip().startswith(("- [ ]", "TODO:", "Goal:"))
            ]
            summary_body = "\n".join(raw_lines[:20])[:1200]
            saved = memory_store.add(
                MemoryEntry(
                    scope="project",
                    title="Imported Copilot Chat Decisions",
                    content=summary_body,
                    tags=["imported-chat"],
                    source="auto",
                )
            )
            mem_ids.append(saved.id)

            if user_goals:
                first_goal = user_goals[-1].lstrip("- [ ]").strip()
                created = pipeline_store.create(
                    CreatePipelineRequest(
                        name=f"Chat Pipeline: {first_goal[:48]}",
                        description="Auto-created from imported Copilot Chat history",
                        repos=list(manifest.repos.keys()),
                        default_goal=first_goal,
                        tags=["imported-chat"],
                    )
                )
                pipe_ids.append(created.id)

        await ws_manager.broadcast("MEMORY_UPDATE", {"imported": len(mem_ids)})
        return HistoryImportResponse(
            memories_saved=len(mem_ids),
            pipelines_created=len(pipe_ids),
            memory_ids=mem_ids,
            pipeline_ids=pipe_ids,
        )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws_manager.connect(ws)
        try:
            runs = engine.list_runs()
            if runs:
                await ws.send_json(
                    {"type": "GRAPH_UPDATE", "payload": runs[0].model_dump(mode="json")}
                )
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(ws)
        except Exception:
            ws_manager.disconnect(ws)

    ui_dist = cfg.workspace_root / "ui" / "dist"
    if ui_dist.is_dir():
        app.mount("/", StaticFiles(directory=str(ui_dist), html=True), name="ui")

    return app


app = create_app()


def main() -> None:
    import uvicorn

    cfg = load_settings()
    uvicorn.run(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
