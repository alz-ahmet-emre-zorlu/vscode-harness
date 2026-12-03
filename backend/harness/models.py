"""Domain models for the VS Code Harness orchestrator."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    text = str(val)
    return text if text != "" else default


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        stripped = val.strip()
        return [stripped] if stripped else []
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    return []


def _extract_edge_endpoints(data: Any) -> tuple[str, str] | None:
    if isinstance(data, (list, tuple)) and len(data) >= 2:
        src = _as_str(data[0]).strip()
        tgt = _as_str(data[1]).strip()
        return (src, tgt) if src and tgt else None
    if isinstance(data, dict):
        src = _as_str(
            data.get("source")
            or data.get("from")
            or data.get("from_node")
            or data.get("src")
            or data.get("parent")
        ).strip()
        tgt = _as_str(
            data.get("target")
            or data.get("to")
            or data.get("to_node")
            or data.get("dst")
            or data.get("child")
        ).strip()
        return (src, tgt) if src and tgt else None
    return None


class NodeStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    RETRYING = "RETRYING"
    DONE = "DONE"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    INVALIDATED = "INVALIDATED"


# Dynamic scope and repo identifiers support 1, 2, or N repositories.
MemoryScope = str
RepoTarget = str


class LlmLimits(BaseModel):
    maxInputTokens: int = 200_000
    inputSoftCap: int = 160_000
    maxOutputTokens: int = 32_000
    maxConcurrentRequests: int = 1
    maxAllowedConcurrent: int = 2


class TaskTemplatesConfig(BaseModel):
    repo: str = (
        "[repo:{repo}]\n"
        "Amaç: ...\n"
        "Kabul: build/test geçsin, konsol/HTTP hatası 0 olsun.\n"
        "Sınır: Diğer repolara dokunma."
    )
    group: str = (
        "[group:{group}]\n"
        "Amaç: ...\n"
        "Kabul: kontrat ve testler geçsin, Sonar Major+ 0 olsun.\n"
        "Sınır: İlgisiz repolara dokunma."
    )
    project: str = (
        "[project]\n"
        "Amaç: ...\n"
        "Kabul: uçtan uca akış + browser + Sonar/Fortify gate geçsin.\n"
        "Sınır: Mevcut auth/chat akışı bozulmasın."
    )


class ProjectMeta(BaseModel):
    name: str
    projectType: str = "multi-repo-app"
    description: str = ""
    businessDescription: str = ""
    tags: list[str] = Field(default_factory=list)
    customInstructions: str = ""
    taskTemplates: TaskTemplatesConfig = Field(default_factory=TaskTemplatesConfig)
    maxRetries: int = 3
    llmLimits: LlmLimits = Field(default_factory=LlmLimits)


class UpdateProjectProfileRequest(BaseModel):
    name: str
    projectType: str = "multi-repo-app"
    description: str = ""
    businessDescription: str = ""
    tags: list[str] = Field(default_factory=list)
    customInstructions: str = ""
    taskTemplates: TaskTemplatesConfig | None = None


class AuthConfig(BaseModel):
    type: str = "ldap"
    loginRoute: str = "/login"
    usernameSelector: str = "input[name='username'], input[formControlName='username']"
    passwordSelector: str = "input[type='password']"
    submitSelector: str = "button[type='submit']"


class CompanyLibraryPolicy(BaseModel):
    required: list[str] = Field(default_factory=list)
    preferred: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)


class GateRuleConfig(BaseModel):
    enabled: bool = True
    readOnlyMcp: bool = False
    failOnSeverities: list[str] = Field(default_factory=list)
    requireQualityGatePass: bool = False
    allowFalsePositiveReport: bool = True
    reverifyFlowAfterFix: bool = True
    mcpKeywords: list[str] = Field(default_factory=list)


class GatesConfig(BaseModel):
    sonar: GateRuleConfig = Field(
        default_factory=lambda: GateRuleConfig(
            failOnSeverities=["BLOCKER", "CRITICAL", "MAJOR"],
            requireQualityGatePass=True,
            mcpKeywords=["sonar", "sonarqube", "sonarlint"],
        )
    )
    fortify: GateRuleConfig = Field(
        default_factory=lambda: GateRuleConfig(
            readOnlyMcp=True,
            failOnSeverities=["CRITICAL", "HIGH"],
            mcpKeywords=["fortify", "sast", "fod"],
        )
    )
    standards: GateRuleConfig = Field(
        default_factory=lambda: GateRuleConfig(
            failOnSeverities=["ERROR"],
            allowFalsePositiveReport=False,
            mcpKeywords=["lint", "style", "standard", "guideline"],
        )
    )


class RepoToolConfig(BaseModel):
    enabled: bool = True
    url: str = ""
    projectKey: str = ""
    scope: Literal["changed_files_only", "full_repo"] = "changed_files_only"
    maxIssuesPerPass: int = 10


class RepoConfig(BaseModel):
    label: str
    path: str
    stack: str = ""
    entryPoints: list[str] = Field(default_factory=list)
    contractFiles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    companyLibraries: CompanyLibraryPolicy = Field(default_factory=CompanyLibraryPolicy)
    verifyCommands: list[str] = Field(default_factory=list)
    devUrl: str | None = None
    swaggerPath: str | None = None
    routes: list[str] = Field(default_factory=list)
    auth: AuthConfig | None = None
    sonar: RepoToolConfig = Field(default_factory=RepoToolConfig)
    fortify: RepoToolConfig = Field(default_factory=RepoToolConfig)
    extractedMeta: dict[str, str] = Field(default_factory=dict)


class DatabaseConfig(BaseModel):
    label: str
    version: str = ""
    role: str = ""
    uriEnv: str = ""


class ContractEdge(BaseModel):
    model_config = {"populate_by_name": True}

    source: str = Field(alias="from")
    to: str
    description: str = ""


class UpsertDependencyRequest(BaseModel):
    key: str
    label: str = ""
    version: str = ""
    role: str = ""
    uriEnv: str = ""
    connected_repos: list[str] = Field(default_factory=list)
    contract_description: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_dep(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        raw_key = _as_str(out.get("key") or out.get("label"), "dependency").lower()
        import re

        slug = re.sub(r"[^a-z0-9_-]+", "-", raw_key).strip("-") or "dependency"
        if slug.startswith("db."):
            slug = slug[3:]
        out["key"] = slug
        out["label"] = _as_str(out.get("label"), slug.upper())
        out["version"] = _as_str(out.get("version"))
        out["role"] = _as_str(out.get("role"))
        out["uriEnv"] = _as_str(out.get("uriEnv"))
        out["connected_repos"] = _as_str_list(out.get("connected_repos"))
        out["contract_description"] = _as_str(out.get("contract_description"))
        return out


class AddContractRequest(BaseModel):
    model_config = {"populate_by_name": True}

    source: str = Field(alias="from")
    to: str
    description: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_contract(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        src = _as_str(out.get("from") or out.get("source"))
        tgt = _as_str(out.get("to") or out.get("target"))
        out["from"] = src
        out["to"] = tgt
        out["description"] = _as_str(out.get("description"))
        return out


class Manifest(BaseModel):
    version: str = "2.0"
    project: ProjectMeta
    skills: list[str] = Field(default_factory=list)
    gates: GatesConfig = Field(default_factory=GatesConfig)
    repos: dict[str, RepoConfig] = Field(default_factory=dict)
    databases: dict[str, DatabaseConfig] = Field(default_factory=dict)
    contracts: list[ContractEdge] = Field(default_factory=list)
    invalidationRules: dict[str, list[str]] = Field(default_factory=dict)


class VerificationResult(BaseModel):
    command: str
    cwd: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    passed: bool = False


class BrowserCheckResult(BaseModel):
    url: str
    route: str
    ok: bool
    status_code: int | None = None
    title: str = ""
    console_errors: list[str] = Field(default_factory=list)
    failed_requests: list[str] = Field(default_factory=list)
    dom_summary: str = ""
    screenshot_path: str | None = None
    error: str | None = None


class GateFinding(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    repo: str = "project"
    tool: str = "sonar"
    source: Literal["mcp", "diagnostics", "cli"] = "mcp"
    rule_id: str = ""
    finding_type: str = "issue"
    severity: str = "MAJOR"
    message: str
    file: str = ""
    line: int | None = None
    url: str = ""
    status: Literal["OPEN", "FIXED", "FALSE_POSITIVE"] = "OPEN"
    rationale: str = ""
    created_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="before")
    @classmethod
    def _normalize_finding(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["id"] = _as_str(out.get("id"), uuid4().hex[:8])
        out["repo"] = _as_str(out.get("repo"), "project")
        out["tool"] = _as_str(out.get("tool"), "sonar")
        raw_source = _as_str(out.get("source"), "mcp").lower()
        out["source"] = raw_source if raw_source in {"mcp", "diagnostics", "cli"} else "mcp"
        out["rule_id"] = _as_str(out.get("rule_id"))
        out["finding_type"] = _as_str(out.get("finding_type"), "issue")
        out["severity"] = _as_str(out.get("severity"), "MAJOR").upper()
        out["message"] = _as_str(out.get("message") or out["rule_id"], "Gate finding")
        out["file"] = _as_str(out.get("file"))
        out["url"] = _as_str(out.get("url"))
        out["rationale"] = _as_str(out.get("rationale"))
        raw_status = _as_str(out.get("status"), "OPEN").upper()
        out["status"] = raw_status if raw_status in {"OPEN", "FIXED", "FALSE_POSITIVE"} else "OPEN"
        raw_line = out.get("line")
        if raw_line is None or raw_line == "":
            out["line"] = None
        else:
            try:
                out["line"] = int(raw_line)
            except (TypeError, ValueError):
                out["line"] = None
        return out


class DagNode(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:6])
    title: str
    description: str = ""
    repo: RepoTarget = "project"
    status: NodeStatus = NodeStatus.PENDING
    retries: int = 0
    max_retries: int = 3
    depends_on: list[str] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    diff: str = ""
    logs: list[str] = Field(default_factory=list)
    verification: list[VerificationResult] = Field(default_factory=list)
    gate_findings: list[GateFinding] = Field(default_factory=list)
    browser_check: BrowserCheckResult | None = None
    regression_verified: bool = False
    token_usage: dict[str, int] = Field(default_factory=lambda: {"input": 0, "output": 0})
    manual_prompt: str | None = None
    contract_touched: bool = False
    model_id: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_node(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        raw_deps = out.get("depends_on")
        if raw_deps is None:
            raw_deps = out.get("dependsOn") if out.get("dependsOn") is not None else out.get("dependencies")
        out["depends_on"] = _as_str_list(raw_deps)
        out["id"] = _as_str(out.get("id"), uuid4().hex[:6])
        out["title"] = _as_str(out.get("title") or out.get("name") or out["id"], "Task Step")
        out["description"] = _as_str(out.get("description"))
        out["repo"] = _as_str(out.get("repo"), "project")
        out["diff"] = _as_str(out.get("diff"))
        out["files_changed"] = _as_str_list(out.get("files_changed"))
        out["logs"] = _as_str_list(out.get("logs"))
        if "status" in out and out["status"] is not None:
            raw_status = _as_str(out["status"], NodeStatus.PENDING.value).upper()
            try:
                out["status"] = NodeStatus(raw_status)
            except ValueError:
                out["status"] = NodeStatus.PENDING
        return out


class DagEdge(BaseModel):
    id: str
    source: str
    target: str
    label: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_edge(cls, data: Any) -> Any:
        endpoints = _extract_edge_endpoints(data)
        if isinstance(data, (list, tuple)) and endpoints:
            return {"id": f"{endpoints[0]}->{endpoints[1]}", "source": endpoints[0], "target": endpoints[1], "label": ""}
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if endpoints:
            out["source"], out["target"] = endpoints
        out["label"] = _as_str(out.get("label"))
        if not _as_str(out.get("id")) and out.get("source") and out.get("target"):
            out["id"] = f"{out['source']}->{out['target']}"
        elif "id" in out and out["id"] is not None:
            out["id"] = str(out["id"])
        return out


class DagRun(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    planner_model: str = ""
    ticket_key: str = ""
    allowed_repos: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    steering_notes: list[str] = Field(default_factory=list)
    status: Literal["PLANNED", "RUNNING", "PAUSED", "COMPLETED", "FAILED"] = "RUNNING"
    paused: bool = False
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class SteerRunRequest(BaseModel):
    prompt: str
    node_id: str | None = None
    attachments: list[str] = Field(default_factory=list)
    retry_failed: bool = True

    @model_validator(mode="before")
    @classmethod
    def _normalize_steer(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["prompt"] = _as_str(out.get("prompt"), "Apply user steering guidance")
        out["attachments"] = _as_str_list(out.get("attachments"))
        return out


class CreateRunRequest(BaseModel):
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    planner_model: str = ""
    ticket_key: str = ""
    allowed_repos: list[str] = Field(default_factory=list)
    initial_status: Literal["PLANNED", "RUNNING"] = "RUNNING"
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_run_request(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["goal"] = _as_str(out.get("goal"), "Autonomous task")
        out["pipeline_name"] = _as_str(out.get("pipeline_name"))
        out["planner_model"] = _as_str(out.get("planner_model"))
        out["ticket_key"] = _as_str(out.get("ticket_key"))
        out["allowed_repos"] = _as_str_list(out.get("allowed_repos"))
        raw_nodes = out.get("nodes")
        if raw_nodes is None:
            raw_nodes = out.get("steps") if out.get("steps") is not None else out.get("tasks")
        out["nodes"] = (
            [n for n in raw_nodes if isinstance(n, (dict, DagNode))]
            if isinstance(raw_nodes, list)
            else []
        )
        raw_edges = out.get("edges")
        if isinstance(raw_edges, list):
            # Drop malformed/incomplete edges; DagEngine rebuilds edges from depends_on.
            out["edges"] = [
                e for e in raw_edges if isinstance(e, DagEdge) or _extract_edge_endpoints(e) is not None
            ]
        else:
            out["edges"] = []
        return out


class NodeStatusUpdate(BaseModel):
    status: NodeStatus
    log: str | None = None
    diff: str | None = None
    files_changed: list[str] | None = None
    contract_touched: bool | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    model_id: str | None = None


class OverrideRequest(BaseModel):
    prompt: str
    resume: bool = True


class VerifyNodeRequest(BaseModel):
    commands: list[str] | None = None


class GateReportRequest(BaseModel):
    findings: list[GateFinding] = Field(default_factory=list)
    quality_gate_passed: bool = True
    require_reverify: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_report(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        raw_findings = out.get("findings")
        out["findings"] = (
            [f for f in raw_findings if isinstance(f, (dict, GateFinding))]
            if isinstance(raw_findings, list)
            else []
        )
        return out


class BrowserInspectRequest(BaseModel):
    base_url: str | None = None
    routes: list[str] = Field(default_factory=lambda: ["/chat", "/graph", "/admin"])
    login_first: bool = True


class MemoryEntry(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    scope: MemoryScope = "project"
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source: Literal["manual", "auto"] = "manual"
    synced_to_neo4j: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class CreateMemoryRequest(BaseModel):
    scope: MemoryScope = "project"
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source: Literal["manual", "auto"] = "manual"

    @model_validator(mode="before")
    @classmethod
    def _normalize_memory(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["scope"] = _as_str(out.get("scope"), "project")
        content = _as_str(out.get("content") or out.get("summary") or out.get("text") or out.get("body"))
        out["content"] = content
        out["title"] = _as_str(out.get("title"), content[:48] or "Memory Note")
        out["tags"] = _as_str_list(out.get("tags"))
        raw_source = _as_str(out.get("source"), "manual").lower()
        out["source"] = raw_source if raw_source in {"manual", "auto"} else "auto"
        return out


class ContextBuildRequest(BaseModel):
    file_snippets: dict[str, str] = Field(default_factory=dict)
    extra_notes: str = ""
    soft_cap_tokens: int | None = None


class ContextBuildResponse(BaseModel):
    node_id: str
    repo: str
    estimated_tokens: int
    soft_cap_tokens: int
    truncated: bool
    prompt_context: str
    sections: dict[str, Any] = Field(default_factory=dict)


class TaskQueueItem(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    goal: str
    source: Literal["ui", "chat"] = "ui"
    status: Literal["QUEUED", "CLAIMED", "RUNNING", "DONE", "FAILED"] = "QUEUED"
    run_id: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class TaskQueueRequest(BaseModel):
    goal: str
    source: Literal["ui", "chat"] = "ui"
    run_id: str | None = None


class TaskQueueUpdateRequest(BaseModel):
    status: Literal["QUEUED", "CLAIMED", "RUNNING", "DONE", "FAILED"] = "RUNNING"
    run_id: str | None = None


class DiscoveredRepo(BaseModel):
    suggested_key: str
    config: RepoConfig
    evidence: list[str] = Field(default_factory=list)


class DiscoverRequest(BaseModel):
    paths: list[str] = Field(default_factory=list)
    scan_children: bool = True


class DiscoveryResult(BaseModel):
    repos: list[DiscoveredRepo] = Field(default_factory=list)


class ApplyDiscoveryRequest(BaseModel):
    repos: dict[str, RepoConfig]
    replace_existing: bool = False


class UpdateRepoSettingsRequest(BaseModel):
    devUrl: str | None = None
    verifyCommands: list[str] | None = None
    sonar: RepoToolConfig | None = None
    fortify: RepoToolConfig | None = None


class PipelineDefinition(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    name: str
    description: str = ""
    repos: list[str] = Field(default_factory=list)
    default_goal: str = ""
    variables: list[str] = Field(default_factory=list)
    nodes_template: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class CreatePipelineRequest(BaseModel):
    name: str
    description: str = ""
    repos: list[str] = Field(default_factory=list)
    default_goal: str = ""
    variables: list[str] = Field(default_factory=list)
    nodes_template: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_pipeline(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["name"] = _as_str(out.get("name") or out.get("title"), "Pipeline")
        out["description"] = _as_str(out.get("description"))
        out["default_goal"] = _as_str(out.get("default_goal") or out.get("goal"))
        out["repos"] = _as_str_list(out.get("repos"))
        out["variables"] = _as_str_list(out.get("variables"))
        raw_tpl = out.get("nodes_template")
        out["nodes_template"] = (
            [n for n in raw_tpl if isinstance(n, dict)] if isinstance(raw_tpl, list) else []
        )
        out["tags"] = _as_str_list(out.get("tags"))
        out["pinned"] = bool(out.get("pinned", False))
        return out


class InstantiateBlueprintRequest(BaseModel):
    variables: dict[str, str] = Field(default_factory=dict)
    initial_status: Literal["PLANNED", "RUNNING"] = "PLANNED"
    extra_goal: str = ""
    ticket_key: str = ""


class SaveBlueprintRequest(BaseModel):
    name: str
    description: str = ""
    variables: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False


class ExecutionSummary(BaseModel):
    id: str
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    status: Literal["PLANNED", "RUNNING", "PAUSED", "COMPLETED", "FAILED"]
    paused: bool
    nodes_total: int
    nodes_done: int
    nodes_failed: int
    created_at: str
    updated_at: str


class PaginatedExecutionsResponse(BaseModel):
    items: list[ExecutionSummary] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
    total_pages: int


class HistoryImportRequest(BaseModel):
    transcript: str = ""
    exported_chat_json: dict[str, Any] | None = None
    memories: list[CreateMemoryRequest] = Field(default_factory=list)
    pipelines: list[CreatePipelineRequest] = Field(default_factory=list)
    databases: dict[str, DatabaseConfig] = Field(default_factory=dict)
    contracts: list[ContractEdge] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_history_import(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["transcript"] = _as_str(out.get("transcript"))
        raw_memories = out.get("memories")
        out["memories"] = (
            [
                m
                for m in raw_memories
                if isinstance(m, CreateMemoryRequest)
                or (
                    isinstance(m, dict)
                    and any(m.get(k) for k in ("title", "content", "summary", "text", "body"))
                )
            ]
            if isinstance(raw_memories, list)
            else []
        )
        raw_pipelines = out.get("pipelines")
        out["pipelines"] = (
            [
                p
                for p in raw_pipelines
                if isinstance(p, CreatePipelineRequest)
                or (
                    isinstance(p, dict)
                    and any(p.get(k) for k in ("name", "title", "default_goal", "goal"))
                )
            ]
            if isinstance(raw_pipelines, list)
            else []
        )
        raw_dbs = out.get("databases")
        if isinstance(raw_dbs, dict):
            cleaned_dbs: dict[str, Any] = {}
            for k, v in raw_dbs.items():
                if isinstance(v, DatabaseConfig):
                    cleaned_dbs[k] = v
                elif isinstance(v, dict):
                    cleaned_dbs[str(k)] = {
                        "label": _as_str(v.get("label"), str(k).upper()),
                        "version": _as_str(v.get("version")),
                        "role": _as_str(v.get("role")),
                        "uriEnv": _as_str(v.get("uriEnv")),
                    }
            out["databases"] = cleaned_dbs
        else:
            out["databases"] = {}

        raw_contracts = out.get("contracts")
        if isinstance(raw_contracts, list):
            cleaned_contracts: list[Any] = []
            for c in raw_contracts:
                if isinstance(c, ContractEdge):
                    cleaned_contracts.append(c)
                elif isinstance(c, dict):
                    src = _as_str(c.get("from") or c.get("source"))
                    tgt = _as_str(c.get("to") or c.get("target"))
                    if src and tgt:
                        cleaned_contracts.append(
                            {
                                "from": src,
                                "to": tgt,
                                "description": _as_str(c.get("description")),
                            }
                        )
            out["contracts"] = cleaned_contracts
        else:
            out["contracts"] = []
        return out


class HistoryImportResponse(BaseModel):
    memories_saved: int
    pipelines_created: int
    dependencies_added: int = 0
    contracts_added: int = 0
    memory_ids: list[str] = Field(default_factory=list)
    pipeline_ids: list[str] = Field(default_factory=list)


class DiscoveredToolStatus(BaseModel):
    name: str
    category: str = "other"
    description: str = ""


class VsCodeHeartbeatRequest(BaseModel):
    extension_version: str = "0.2.0"
    copilot_model: str = ""
    model_source: str = "auto-fallback"
    available_models: list[str] = Field(default_factory=list)
    max_concurrent_requests: int = 1
    input_token_soft_cap: int = 160_000
    workspace_folders: list[str] = Field(default_factory=list)
    global_instruction_files: list[str] = Field(default_factory=list)
    discovered_tools: list[DiscoveredToolStatus] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now_iso)
