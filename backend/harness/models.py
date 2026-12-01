"""Domain models for the VS Code Harness orchestrator."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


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


MemoryScope = Literal["project", "ui", "bff", "core"]
RepoTarget = Literal["project", "ui", "bff", "core", "db.neo4j", "db.postgres"]


class LlmLimits(BaseModel):
    maxInputTokens: int = 200_000
    inputSoftCap: int = 160_000
    maxOutputTokens: int = 32_000
    maxConcurrentRequests: int = 1
    maxAllowedConcurrent: int = 2


class ProjectMeta(BaseModel):
    name: str
    description: str = ""
    maxRetries: int = 3
    llmLimits: LlmLimits = Field(default_factory=LlmLimits)


class AuthConfig(BaseModel):
    type: str = "ldap"
    loginRoute: str = "/login"
    usernameSelector: str = "input[name='username'], input[formControlName='username']"
    passwordSelector: str = "input[type='password']"
    submitSelector: str = "button[type='submit']"


class RepoConfig(BaseModel):
    label: str
    path: str
    stack: str = ""
    entryPoints: list[str] = Field(default_factory=list)
    contractFiles: list[str] = Field(default_factory=list)
    verifyCommands: list[str] = Field(default_factory=list)
    devUrl: str | None = None
    swaggerPath: str | None = None
    routes: list[str] = Field(default_factory=list)
    auth: AuthConfig | None = None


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
    version: str = "1.0"
    project: ProjectMeta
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


class DagNode(BaseModel):
    id: str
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
    browser_check: BrowserCheckResult | None = None
    token_usage: dict[str, int] = Field(default_factory=lambda: {"input": 0, "output": 0})
    manual_prompt: str | None = None
    contract_touched: bool = False


class DagEdge(BaseModel):
    id: str
    source: str
    target: str
    label: str = ""


class DagRun(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:10])
    goal: str
    status: Literal["RUNNING", "PAUSED", "COMPLETED", "FAILED"] = "RUNNING"
    paused: bool = False
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class CreateRunRequest(BaseModel):
    goal: str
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
    created_at: str = Field(default_factory=utc_now_iso)


class CreateMemoryRequest(BaseModel):
    scope: MemoryScope = "project"
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)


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
