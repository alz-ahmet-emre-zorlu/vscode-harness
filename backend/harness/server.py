"""FastAPI + WebSocket orchestrator server for VS Code Harness."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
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
    AddContractRequest,
    ApplyDiscoveryRequest,
    BrowserInspectRequest,
    ContextBuildRequest,
    ContextBuildResponse,
    ContractEdge,
    CreateMemoryRequest,
    CreatePipelineRequest,
    CreateRunRequest,
    DagRun,
    DatabaseConfig,
    DiscoverRequest,
    DiscoveryResult,
    GateReportRequest,
    HistoryImportRequest,
    HistoryImportResponse,
    InstantiateBlueprintRequest,
    MemoryEntry,
    MemoryScope,
    NodeStatusUpdate,
    OverrideRequest,
    PaginatedExecutionsResponse,
    PipelineDefinition,
    SaveBlueprintRequest,
    SteerRunRequest,
    TaskQueueItem,
    TaskQueueRequest,
    TaskQueueUpdateRequest,
    UpdateProjectProfileRequest,
    UpdateRepoSettingsRequest,
    UpsertDependencyRequest,
    VerifyNodeRequest,
    VsCodeHeartbeatRequest,
)
from .pipelines import PipelineStore, render_blueprint_run
from .repo_discovery import (
    discover_dependencies_from_repos,
    discover_repo,
    discover_workspace_repos,
    extract_project_memories,
    find_global_copilot_instructions,
)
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
    latest_vscode_heartbeat: VsCodeHeartbeatRequest | None = None

    def refresh_manifest_dependents() -> None:
        engine.manifest = manifest
        context_builder.manifest = manifest
        verifier.manifest = manifest
        browser_inspector.manifest = manifest

    def persist_manifest() -> None:
        target_path = cfg.manifest_write_path or cfg.manifest_path
        target_path.write_text(
            json.dumps(manifest.model_dump(by_alias=True), indent=2),
            encoding="utf-8",
        )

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
        for affected in engine.consume_affected_runs():
            memory_store.sync_run(affected)
            await ws_manager.broadcast("GRAPH_UPDATE", affected.model_dump(mode="json"))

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
        if req.taskTemplates is not None:
            manifest.project.taskTemplates = req.taskTemplates
        persist_manifest()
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
        persist_manifest()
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
        persist_manifest()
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

    @app.post("/api/pipelines/{pipeline_id}/instantiate", response_model=DagRun)
    async def instantiate_blueprint(
        pipeline_id: str, body: InstantiateBlueprintRequest | None = None
    ) -> DagRun:
        try:
            pipeline = pipeline_store.get(pipeline_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        req = body or InstantiateBlueprintRequest()
        create_req = render_blueprint_run(
            pipeline=pipeline,
            variables=req.variables,
            initial_status=req.initial_status,
            extra_goal=req.extra_goal,
            ticket_key=req.ticket_key,
        )
        run = engine.create_run(create_req)
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/save-blueprint", response_model=PipelineDefinition)
    def save_run_as_blueprint(
        run_id: str, body: SaveBlueprintRequest
    ) -> PipelineDefinition:
        try:
            run = engine.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        repos = list(dict.fromkeys(n.repo for n in run.nodes if n.repo in manifest.repos))
        nodes_tpl = [
            {
                "id": n.id,
                "title": n.title,
                "description": n.description,
                "repo": n.repo,
                "depends_on": list(n.depends_on),
            }
            for n in run.nodes
        ]
        return pipeline_store.create(
            CreatePipelineRequest(
                name=body.name.strip() or f"Blueprint: {run.goal[:36]}",
                description=body.description.strip() or f"Saved from run {run.id}",
                repos=repos,
                default_goal=run.goal,
                variables=body.variables,
                nodes_template=nodes_tpl,
                tags=sorted(set([*body.tags, "blueprint"])),
                pinned=body.pinned,
            )
        )

    @app.get("/api/metrics/scorecard")
    def get_scorecard() -> dict[str, Any]:
        return engine.compute_scorecard()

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
        return discover_workspace_repos(
            req.paths, workspace_root=cfg.workspace_root, scan_children=req.scan_children
        )

    @app.delete("/api/manifest/repos/{repo_key}")
    async def delete_manifest_repo(repo_key: str) -> dict[str, Any]:
        if repo_key not in manifest.repos:
            raise HTTPException(status_code=404, detail=f"Repo not found: {repo_key}")
        del manifest.repos[repo_key]
        persist_manifest()
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/manifest/apply")
    async def apply_manifest_repos(req: ApplyDiscoveryRequest) -> dict[str, Any]:
        nonlocal manifest
        if req.replace_existing:
            manifest.repos = req.repos
        else:
            manifest.repos.update(req.repos)
        persist_manifest()
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/manifest/dependencies")
    async def upsert_dependency(req: UpsertDependencyRequest) -> dict[str, Any]:
        manifest.databases[req.key] = DatabaseConfig(
            label=req.label or req.key.upper(),
            version=req.version,
            role=req.role,
            uriEnv=req.uriEnv,
        )
        source_id = f"db.{req.key}"
        existing_pairs = {(c.source, c.to) for c in manifest.contracts}
        for repo_key in req.connected_repos:
            if (source_id, repo_key) not in existing_pairs:
                manifest.contracts.append(
                    ContractEdge(
                        source=source_id,
                        to=repo_key,
                        description=req.contract_description or req.role or f"{req.label} connection",
                    )
                )
                existing_pairs.add((source_id, repo_key))
        persist_manifest()
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.delete("/api/manifest/dependencies/{db_key}")
    async def delete_dependency(db_key: str) -> dict[str, Any]:
        if db_key not in manifest.databases:
            raise HTTPException(status_code=404, detail=f"Dependency not found: {db_key}")
        del manifest.databases[db_key]
        dep_node = f"db.{db_key}"
        manifest.contracts = [
            c for c in manifest.contracts if c.source != dep_node and c.to != dep_node
        ]
        persist_manifest()
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/manifest/contracts")
    async def add_manifest_contract(req: AddContractRequest) -> dict[str, Any]:
        if not any(c.source == req.source and c.to == req.to for c in manifest.contracts):
            manifest.contracts.append(
                ContractEdge(source=req.source, to=req.to, description=req.description)
            )
            persist_manifest()
            refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.delete("/api/manifest/contracts/{idx}")
    async def delete_manifest_contract(idx: int) -> dict[str, Any]:
        if idx < 0 or idx >= len(manifest.contracts):
            raise HTTPException(status_code=404, detail=f"Contract index out of range: {idx}")
        manifest.contracts.pop(idx)
        persist_manifest()
        refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return dumped

    @app.post("/api/manifest/dependencies/discover")
    async def discover_manifest_dependencies() -> dict[str, Any]:
        discovered_dbs, discovered_contracts = discover_dependencies_from_repos(
            manifest, cfg.workspace_root, verifier.resolve_repo_dir
        )
        added_dbs: list[str] = []
        for k, db_cfg in discovered_dbs.items():
            if k not in manifest.databases:
                manifest.databases[k] = db_cfg
                added_dbs.append(k)
        existing_pairs = {(c.source, c.to) for c in manifest.contracts}
        added_contracts = 0
        for edge in discovered_contracts:
            if (edge.source, edge.to) not in existing_pairs:
                manifest.contracts.append(edge)
                existing_pairs.add((edge.source, edge.to))
                added_contracts += 1
        if added_dbs or added_contracts:
            persist_manifest()
            refresh_manifest_dependents()
        dumped = manifest.model_dump(by_alias=True)
        await ws_manager.broadcast("MANIFEST_UPDATE", dumped)
        return {
            "added_databases": added_dbs,
            "added_contracts": added_contracts,
            "manifest": dumped,
        }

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
        node, locked_repos = engine.next_ready_with_locks(run_id)
        return {
            "run_status": run.status,
            "paused": run.paused,
            "waiting_on_lock": bool(locked_repos) and node is None,
            "locked_repos": locked_repos,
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

    @app.post("/api/runs/{run_id}/start", response_model=DagRun)
    async def start_planned_run(run_id: str) -> DagRun:
        try:
            run = engine.start_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.post("/api/runs/{run_id}/plan_hold", response_model=DagRun)
    async def hold_planned_run(
        run_id: str, body: dict[str, Any] | None = None
    ) -> DagRun:
        reason = str((body or {}).get("reason") or "")
        try:
            run = engine.hold_as_planned(run_id, reason=reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return run

    @app.get("/api/runs/{run_id}/handoff")
    def get_run_handoff(run_id: str) -> dict[str, Any]:
        try:
            run = engine.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        proj = manifest.project
        step_lines = [
            f"{idx + 1}. [{n.repo}] {n.id}: {n.title}"
            + (f" (depends on: {', '.join(n.depends_on)})" if n.depends_on else "")
            + (f"\n   Details: {n.description}" if n.description else "")
            for idx, n in enumerate(run.nodes)
        ]
        contract_lines = [
            f"- {c.source} -> {c.to}: {c.description}" for c in manifest.contracts
        ]
        proj_memories = memory_store.list(scope="project")[:6]
        repo_memories = []
        for rk in {n.repo for n in run.nodes if n.repo in manifest.repos}:
            repo_memories.extend(memory_store.list(scope=rk)[:4])
        mem_lines = [f"- [{m.scope}] {m.title}: {m.content[:260]}" for m in [*proj_memories, *repo_memories]]

        parts = [
            f"# Harness Handoff Task (Run {run.id})",
            f"Project: {proj.name} ({proj.projectType})",
            f"Business Context: {proj.businessDescription}" if proj.businessDescription else "",
            f"Goal: {run.goal}",
            "## Planned Steps\n" + ("\n".join(step_lines) if step_lines else "- Execute goal"),
            "## Live Steering & Attachments\n" + "\n".join(f"- {s}" for s in run.steering_notes)
            if run.steering_notes
            else "",
            "## Contracts\n" + "\n".join(contract_lines) if contract_lines else "",
            "## Key Project & Repo Memory\n" + "\n".join(mem_lines) if mem_lines else "",
            "Please execute these steps using your repo tools, verify builds/tests, and summarize any contract updates.",
        ]
        return {
            "run_id": run.id,
            "goal": run.goal,
            "status": run.status,
            "prompt": "\n\n".join(p for p in parts if p),
        }

    @app.post("/api/runs/{run_id}/steer")
    async def steer_run(run_id: str, body: SteerRunRequest) -> dict[str, Any]:
        try:
            run, target_node_id = engine.steer_run(
                run_id=run_id,
                prompt=body.prompt,
                node_id=body.node_id,
                attachments=body.attachments,
                retry_failed=body.retry_failed,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await emit_run(run)
        return {
            "run": run.model_dump(mode="json"),
            "target_node_id": target_node_id,
        }

    @app.post("/api/runs/{run_id}/context/{node_id}", response_model=ContextBuildResponse)
    def build_context(
        run_id: str, node_id: str, body: ContextBuildRequest | None = None
    ) -> ContextBuildResponse:
        try:
            run = engine.get_run(run_id)
            node = engine.get_node(run_id, node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        req = body or ContextBuildRequest()
        return context_builder.build(
            node=node,
            file_snippets=req.file_snippets,
            extra_notes=req.extra_notes,
            soft_cap_tokens=req.soft_cap_tokens,
            steering_notes=run.steering_notes,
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

    @app.post("/api/memory/bootstrap")
    async def bootstrap_project_memory() -> dict[str, Any]:
        entries, repos_scanned = extract_project_memories(
            manifest, cfg.workspace_root, verifier.resolve_repo_dir
        )
        saved_ids: list[str] = []
        for entry in entries:
            saved = memory_store.add(entry)
            saved_ids.append(saved.id)
        await ws_manager.broadcast(
            "MEMORY_UPDATE", {"bootstrapped": len(saved_ids), "repos": repos_scanned}
        )
        return {
            "memories_saved": len(saved_ids),
            "repos_scanned": repos_scanned,
            "memory_ids": saved_ids,
            "sync": memory_store.get_sync_status(),
        }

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
        item = TaskQueueItem(goal=req.goal, source=req.source, run_id=req.run_id)
        task_queue.append(item)
        await ws_manager.broadcast("TASK_REQUESTED", item.model_dump(mode="json"))
        await ws_manager.broadcast("QUEUE_UPDATE", [t.model_dump(mode="json") for t in task_queue])
        return item

    @app.post("/api/tasks/queue/{task_id}/claim", response_model=TaskQueueItem)
    async def claim_task(
        task_id: str, body: TaskQueueUpdateRequest | None = None
    ) -> TaskQueueItem:
        for item in task_queue:
            if item.id == task_id:
                item.status = body.status if body else "RUNNING"
                if body and body.run_id:
                    item.run_id = body.run_id
                await ws_manager.broadcast(
                    "QUEUE_UPDATE", [t.model_dump(mode="json") for t in task_queue]
                )
                return item
        raise HTTPException(status_code=404, detail="Queued task not found")

    @app.post("/api/tasks/queue/{task_id}/complete", response_model=TaskQueueItem)
    async def complete_task(
        task_id: str, body: TaskQueueUpdateRequest
    ) -> TaskQueueItem:
        for item in task_queue:
            if item.id == task_id:
                item.status = body.status
                if body.run_id:
                    item.run_id = body.run_id
                await ws_manager.broadcast(
                    "QUEUE_UPDATE", [t.model_dump(mode="json") for t in task_queue]
                )
                return item
        raise HTTPException(status_code=404, detail="Queued task not found")

    @app.delete("/api/tasks/queue/{task_id}")
    async def delete_queued_task(task_id: str) -> dict[str, bool]:
        for idx, item in enumerate(task_queue):
            if item.id == task_id:
                task_queue.pop(idx)
                await ws_manager.broadcast(
                    "QUEUE_UPDATE", [t.model_dump(mode="json") for t in task_queue]
                )
                return {"deleted": True}
        raise HTTPException(status_code=404, detail="Queued task not found")

    @app.post("/api/history/import", response_model=HistoryImportResponse)
    async def import_chat_history(req: HistoryImportRequest) -> HistoryImportResponse:
        mem_ids: list[str] = []
        pipe_ids: list[str] = []
        deps_added = 0
        contracts_added = 0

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

        if req.databases or req.contracts:
            for k, db_cfg in req.databases.items():
                if k not in manifest.databases:
                    manifest.databases[k] = db_cfg
                    deps_added += 1
            existing_pairs = {(c.source, c.to) for c in manifest.contracts}
            for edge in req.contracts:
                if (edge.source, edge.to) not in existing_pairs:
                    manifest.contracts.append(edge)
                    existing_pairs.add((edge.source, edge.to))
                    contracts_added += 1
            if deps_added or contracts_added:
                persist_manifest()
                refresh_manifest_dependents()
                await ws_manager.broadcast("MANIFEST_UPDATE", manifest.model_dump(by_alias=True))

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
            dependencies_added=deps_added,
            contracts_added=contracts_added,
            memory_ids=mem_ids,
            pipeline_ids=pipe_ids,
        )

    @app.post("/api/diagnostics/vscode")
    async def report_vscode_heartbeat(req: VsCodeHeartbeatRequest) -> dict[str, Any]:
        nonlocal latest_vscode_heartbeat
        latest_vscode_heartbeat = req
        context_builder.global_instruction_paths = list(req.global_instruction_files)
        payload = req.model_dump(mode="json")
        await ws_manager.broadcast("DIAGNOSTICS_UPDATE", payload)
        return {"ok": True, "tools": len(req.discovered_tools)}

    @app.get("/api/diagnostics")
    def get_diagnostics() -> dict[str, Any]:
        sync_status = memory_store.get_sync_status()
        neo4j_configured = bool(cfg.neo4j_uri and cfg.neo4j_password)
        playwright_installed = importlib.util.find_spec("playwright") is not None

        vscode_connected = False
        if latest_vscode_heartbeat is not None:
            try:
                hb_dt = datetime.fromisoformat(latest_vscode_heartbeat.updated_at)
                vscode_connected = (datetime.now(timezone.utc) - hb_dt).total_seconds() <= 120
            except Exception:
                vscode_connected = True

        tools = latest_vscode_heartbeat.discovered_tools if latest_vscode_heartbeat else []
        sonar_mcp_active = any(t.category == "sonar" for t in tools)
        fortify_mcp_active = any(t.category == "fortify" for t in tools)
        standards_mcp_active = any(t.category == "standards" for t in tools)
        jira_mcp_active = any(t.category == "jira" for t in tools)

        skills_status: list[dict[str, Any]] = []
        has_local_copilot = False
        for s in manifest.skills:
            p = (cfg.workspace_root / s).resolve()
            exists = p.is_file()
            if exists and ("copilot-instructions" in s or s.endswith(".instructions.md")):
                has_local_copilot = True
            skills_status.append({"scope": "project", "path": s, "exists": exists})
        for repo_key, repo_cfg in manifest.repos.items():
            repo_dir = verifier.resolve_repo_dir(repo_key)
            if (repo_dir / ".github" / "copilot-instructions.md").is_file():
                has_local_copilot = True
                skills_status.append(
                    {"scope": repo_key, "path": ".github/copilot-instructions.md", "exists": True}
                )
            for s in repo_cfg.skills:
                exists = (repo_dir / s).is_file() or (cfg.workspace_root / s).is_file()
                if exists and ("copilot-instructions" in s or s.endswith(".instructions.md")):
                    has_local_copilot = True
                skills_status.append({"scope": repo_key, "path": s, "exists": exists})

        if not has_local_copilot:
            extra_global = (
                latest_vscode_heartbeat.global_instruction_files
                if latest_vscode_heartbeat
                else None
            )
            for gpath in find_global_copilot_instructions(extra_global):
                skills_status.append({"scope": "global", "path": str(gpath), "exists": True})

        repos_status = [
            {
                "key": key,
                "label": rcfg.label,
                "path": rcfg.path,
                "exists": verifier.resolve_repo_dir(key).exists(),
                "devUrl": rcfg.devUrl,
                "sonar_enabled": rcfg.sonar.enabled,
                "sonar_scope": rcfg.sonar.scope,
                "fortify_enabled": rcfg.fortify.enabled,
                "fortify_scope": rcfg.fortify.scope,
            }
            for key, rcfg in manifest.repos.items()
        ]

        return {
            "backend": {
                "status": "ok",
                "version": "0.3.5",
                "manifest_path": str(cfg.manifest_path),
                "manifest_write_path": str(cfg.manifest_write_path or cfg.manifest_path),
                "workspace_root": str(cfg.workspace_root),
            },
            "neo4j": {
                "mode": sync_status["mode"],
                "configured": neo4j_configured,
                "pending_sync": sync_status["pending_sync"],
            },
            "playwright": {"installed": playwright_installed},
            "vscode": {
                "connected": vscode_connected,
                "heartbeat": latest_vscode_heartbeat.model_dump(mode="json")
                if latest_vscode_heartbeat
                else None,
            },
            "gates_summary": {
                "sonar_mcp_active": sonar_mcp_active,
                "fortify_mcp_active": fortify_mcp_active,
                "standards_mcp_active": standards_mcp_active,
                "jira_mcp_active": jira_mcp_active,
                "fallback_mode": "VS Code Diagnostics + CLI",
            },
            "skills": skills_status,
            "repos": repos_status,
        }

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
