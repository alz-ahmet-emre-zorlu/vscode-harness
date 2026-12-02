"""Domain models for the VS Code Harness orchestrator."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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


class ProjectMeta(BaseModel):
    name: str
    projectType: str = "multi-repo-app"
    description: str = ""
    businessDescription: str = ""
    tags: list[str] = Field(default_factory=list)
    customInstructions: str = ""
    maxRetries: int = 3
    llmLimits: LlmLimits = Field(default_factory=LlmLimits)


class UpdateProjectProfileRequest(BaseModel):
    name: str
    projectType: str = "multi-repo-app"
    description: str = ""
    businessDescription: str = ""
    tags: list[str] = Field(default_factory=list)
    customInstructions: str = ""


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

    @model_validator(mode="before")
    @classmethod
    def _normalize_node(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "depends_on" not in out and "dependsOn" in out:
            out["depends_on"] = out["dependsOn"]
        if not out.get("title"):
            out["title"] = out.get("name") or out.get("id") or "Task Step"
        if not out.get("id"):
            out["id"] = uuid4().hex[:6]
        return out


class DagEdge(BaseModel):
    id: str
    source: str
    target: str
    label: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_edge(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("source") and out.get("from"):
            out["source"] = out["from"]
        if not out.get("target") and out.get("to"):
            out["target"] = out["to"]
        if not out.get("id") and out.get("source") and out.get("target"):
            out["id"] = f"{out['source']}->{out['target']}"
        return out


class DagRun(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    allowed_repos: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: Literal["RUNNING", "PAUSED", "COMPLETED", "FAILED"] = "RUNNING"
    paused: bool = False
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class CreateRunRequest(BaseModel):
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    allowed_repos: list[str] = Field(default_factory=list)
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)


class NodeStatusUpdate(BaseModel):
    status: NodeStatus
    log: str | None = None
    diff: str | None = None
    files_changed: list[str] | None = None
    contract_touched: bool | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None


class OverrideRequest(BaseModel):
    prompt: str
    resume: bool = True


class VerifyNodeRequest(BaseModel):
    commands: list[str] | None = None


class GateReportRequest(BaseModel):
    findings: list[GateFinding] = Field(default_factory=list)
    quality_gate_passed: bool = True
    require_reverify: bool = False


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
        if not out.get("content"):
            out["content"] = out.get("summary") or out.get("text") or out.get("body") or ""
        if not out.get("title") and out.get("content"):
            out["title"] = str(out["content"])[:48]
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
    status: Literal["QUEUED", "CLAIMED"] = "QUEUED"
    created_at: str = Field(default_factory=utc_now_iso)


class TaskQueueRequest(BaseModel):
    goal: str
    source: Literal["ui", "chat"] = "ui"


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
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class CreatePipelineRequest(BaseModel):
    name: str
    description: str = ""
    repos: list[str] = Field(default_factory=list)
    default_goal: str = ""
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_pipeline(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("name") and out.get("title"):
            out["name"] = out["title"]
        if not out.get("default_goal") and out.get("goal"):
            out["default_goal"] = out["goal"]
        return out


class ExecutionSummary(BaseModel):
    id: str
    goal: str
    pipeline_id: str | None = None
    pipeline_name: str = ""
    status: Literal["RUNNING", "PAUSED", "COMPLETED", "FAILED"]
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


class HistoryImportResponse(BaseModel):
    memories_saved: int
    pipelines_created: int
    memory_ids: list[str] = Field(default_factory=list)
    pipeline_ids: list[str] = Field(default_factory=list)


class DiscoveredToolStatus(BaseModel):
    name: str
    category: str = "other"
    description: str = ""


class VsCodeHeartbeatRequest(BaseModel):
    extension_version: str = "0.2.0"
    copilot_model: str = ""
    max_concurrent_requests: int = 1
    input_token_soft_cap: int = 160_000
    workspace_folders: list[str] = Field(default_factory=list)
    discovered_tools: list[DiscoveredToolStatus] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now_iso)
