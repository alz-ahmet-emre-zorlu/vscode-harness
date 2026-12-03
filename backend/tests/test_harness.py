"""Unit and API tests for VS Code Harness backend v2."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness.config import HarnessSettings, load_manifest
from harness.context_builder import HierarchicalContextBuilder
from harness.dag_engine import DagEngine
from harness.memory import MemoryStore
from harness.models import (
    CompanyLibraryPolicy,
    CreateRunRequest,
    DagNode,
    GateFinding,
    Manifest,
    MemoryEntry,
    NodeStatus,
    NodeStatusUpdate,
    ProjectMeta,
    RepoConfig,
)
from harness.repo_discovery import discover_workspace_repos
from harness.server import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def tmp_settings(tmp_path: Path) -> HarnessSettings:
    manifest_copy = tmp_path / "architecture.manifest.json"
    shutil.copy(REPO_ROOT / "architecture.manifest.json", manifest_copy)
    return HarnessSettings(
        workspace_root=tmp_path,
        manifest_path=manifest_copy,
        state_dir=tmp_path / ".harness",
        screenshots_dir=tmp_path / ".harness" / "screenshots",
        host="127.0.0.1",
        port=8765,
        neo4j_uri="",
        neo4j_user="neo4j",
        neo4j_password="",
        postgres_ro_uri="",
        ui_url="http://localhost:4200",
        ldap_user="",
        ldap_password="",
    )


def test_dag_ordering_retries_and_contract_invalidation(tmp_settings: HarnessSettings) -> None:
    manifest = load_manifest(tmp_settings.manifest_path)
    engine = DagEngine(manifest=manifest, state_dir=tmp_settings.state_dir)

    run = engine.create_run(
        CreateRunRequest(
            goal="Update chat completion schema across Core, BFF, UI",
            nodes=[
                DagNode(id="n1", title="Core Flask endpoint", repo="core", max_retries=2),
                DagNode(id="n2", title="BFF Swagger router", repo="bff", depends_on=["n1"]),
                DagNode(id="n3", title="Angular chat UI", repo="ui", depends_on=["n2"]),
            ],
        )
    )

    assert engine.next_ready_node(run.id).id == "n1"

    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="pytest failed"))
    assert engine.get_node(run.id, "n1").retries == 1
    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="pytest failed"))
    assert engine.get_node(run.id, "n1").retries == 2
    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="still broken"))
    assert engine.get_node(run.id, "n1").status == NodeStatus.FAILED

    engine.manual_override(run.id, "n1", "Use Pydantic v2 response schema")
    assert engine.next_ready_node(run.id).id == "n1"

    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.next_ready_node(run.id).id == "n2"
    engine.update_node_status(run.id, "n2", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.next_ready_node(run.id).id == "n3"
    engine.update_node_status(run.id, "n3", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.get_run(run.id).status == "COMPLETED"

    engine.manual_override(run.id, "n1", "Change response field name")
    engine.update_node_status(
        run.id, "n1", NodeStatusUpdate(status=NodeStatus.DONE, contract_touched=True)
    )
    assert engine.get_node(run.id, "n2").status == NodeStatus.INVALIDATED
    assert engine.get_node(run.id, "n3").status == NodeStatus.INVALIDATED
    assert engine.next_ready_node(run.id).id == "n2"


def test_memory_store_json_fallback_dedup_and_neo4j_flush(tmp_settings: HarnessSettings) -> None:
    store = MemoryStore(fallback_path=tmp_settings.state_dir / "memory.json")
    assert store.get_backend_mode() == "json"

    m_proj = store.add(MemoryEntry(scope="project", title="Auth", content="LDAP SSO via BFF", tags=["ldap"]))
    store.add(MemoryEntry(scope="ui", title="Graph", content="Angular 22 + ReactFlow wrapper", tags=["ui"]))
    # Dedup on same (scope, title)
    store.add(MemoryEntry(scope="ui", title="graph", content="Updated ReactFlow wrapper note", tags=["reactflow"], source="auto"))
    assert len(store.list(scope="ui")) == 1
    assert store.list(scope="ui")[0].content == "Updated ReactFlow wrapper note"
    assert store.get_sync_status()["pending_sync"] == 2

    # Simulate Neo4j coming online on a new store instance -> automatic flush of queued JSON entries.
    recorded_params: list[dict] = []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def run(self, _cypher, **kwargs):
            if "id" in kwargs:
                recorded_params.append(kwargs)
            return []

    class FakeDriver:
        def verify_connectivity(self):
            return True

        def session(self):
            return FakeSession()

        def close(self):
            return None

    online_store = MemoryStore(
        fallback_path=tmp_settings.state_dir / "memory.json",
        neo4j_uri="bolt://localhost:7687",
        neo4j_user="neo4j",
        neo4j_password="secret",
        driver_factory=lambda *_a, **_kw: FakeDriver(),
    )
    assert online_store.get_backend_mode() == "neo4j"
    assert online_store.get_sync_status()["pending_sync"] == 0
    assert len(recorded_params) == 2
    assert store.delete(m_proj.id) is True


def test_dynamic_single_repo_and_skill_library_context(tmp_settings: HarnessSettings) -> None:
    # Single custom repo "payments-api" (no ui/bff/core hardcoding).
    repo_dir = tmp_settings.workspace_root / "payments-api"
    repo_dir.mkdir()
    (repo_dir / "SKILL.md").write_text("Always use @corp/money-sdk for rounding.", encoding="utf-8")

    manifest = Manifest(
        project=ProjectMeta(name="single-repo-app"),
        repos={
            "payments-api": RepoConfig(
                label="Payments API",
                path="payments-api",
                stack="FastAPI",
                skills=["SKILL.md"],
                companyLibraries=CompanyLibraryPolicy(
                    required=["@corp/money-sdk"],
                    forbidden=["float_math_legacy"],
                ),
            )
        },
    )
    store = MemoryStore(fallback_path=tmp_settings.state_dir / "memory.json")
    store.add(MemoryEntry(scope="payments-api", title="Ledger", content="Idempotency key header required"))

    builder = HierarchicalContextBuilder(
        manifest=manifest, memory_store=store, workspace_root=tmp_settings.workspace_root
    )
    node = DagNode(
        id="p1",
        title="Add refund endpoint",
        repo="payments-api",
        gate_findings=[
            GateFinding(
                repo="payments-api",
                tool="sonar",
                rule_id="python:S3776",
                severity="MAJOR",
                message="Reduce cognitive complexity",
                file="routes/refund.py",
                line=42,
                status="OPEN",
            )
        ],
    )
    ctx = builder.build(node=node)
    assert "Always use @corp/money-sdk for rounding." in ctx.prompt_context
    assert "Forbidden Libraries (DO NOT USE): float_math_legacy" in ctx.prompt_context
    assert "python:S3776" in ctx.prompt_context
    assert "Idempotency key header required" in ctx.prompt_context


def test_repo_discovery_from_manifests_and_agents_md(tmp_path: Path) -> None:
    ui_dir = tmp_path / "web-portal"
    ui_dir.mkdir()
    (ui_dir / "package.json").write_text(
        json.dumps(
            {
                "dependencies": {"@angular/core": "^22.0.0", "@corp/design-kit": "^1.2.0"},
                "scripts": {"build": "ng build", "test": "ng test"},
            }
        ),
        encoding="utf-8",
    )
    (ui_dir / "DESIGN.md").write_text("# Design tokens", encoding="utf-8")

    bff_dir = tmp_path / "gateway-svc"
    bff_dir.mkdir()
    (bff_dir / "pom.xml").write_text("<project><artifactId>spring-boot-starter-web</artifactId></project>", encoding="utf-8")

    core_dir = tmp_path / "ml-engine"
    core_dir.mkdir()
    (core_dir / "pyproject.toml").write_text("[project]\ndependencies=['flask','langgraph','langfuse']", encoding="utf-8")

    res = discover_workspace_repos([str(ui_dir), str(bff_dir), str(core_dir)], workspace_root=tmp_path)
    by_key = {r.suggested_key: r for r in res.repos}
    assert set(by_key.keys()) == {"ui", "bff", "core"}
    assert "DESIGN.md" in by_key["ui"].config.skills
    assert "@corp/design-kit" in by_key["ui"].config.companyLibraries.preferred
    assert "mvn test" in by_key["bff"].config.verifyCommands
    assert "pytest" in by_key["core"].config.verifyCommands


def test_gates_false_positive_report_and_task_queue_endpoints(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["memory_sync"]["mode"] == "json"

        run_resp = client.post(
            "/api/runs",
            json={
                "goal": "Secure BFF router",
                "nodes": [{"id": "b1", "title": "Harden BFF", "repo": "bff"}],
                "edges": [],
            },
        )
        run_id = run_resp.json()["id"]

        # Report a Major Sonar issue -> forces RETRYING.
        g1 = client.post(
            f"/api/runs/{run_id}/nodes/b1/gates",
            json={
                "quality_gate_passed": False,
                "findings": [
                    {
                        "id": "sonar-1",
                        "repo": "bff",
                        "tool": "sonar",
                        "rule_id": "java:S3776",
                        "finding_type": "code-smell",
                        "severity": "MAJOR",
                        "message": "Cognitive Complexity 19 > 15",
                        "file": "GraphController.java",
                        "line": 88,
                        "status": "OPEN",
                    }
                ],
            },
        )
        assert g1.status_code == 200
        assert g1.json()["nodes"][0]["status"] == "RETRYING"

        # Fix Sonar + report read-only Fortify false positive -> requires regression verify.
        g2 = client.post(
            f"/api/runs/{run_id}/nodes/b1/gates",
            json={
                "quality_gate_passed": True,
                "require_reverify": True,
                "findings": [
                    {
                        "id": "sonar-1",
                        "repo": "bff",
                        "tool": "sonar",
                        "rule_id": "java:S3776",
                        "finding_type": "code-smell",
                        "severity": "MAJOR",
                        "message": "Fixed complexity",
                        "status": "FIXED",
                    },
                    {
                        "id": "fortify-1",
                        "repo": "bff",
                        "tool": "fortify",
                        "rule_id": "FORTIFY-SSRF-01",
                        "finding_type": "vulnerability",
                        "severity": "HIGH",
                        "message": "Potential SSRF on RestClient",
                        "file": "CoreRouterClient.java",
                        "line": 44,
                        "url": "https://fortify.internal/issues/9912",
                        "status": "FALSE_POSITIVE",
                        "rationale": "Base URL comes strictly from immutable Spring configuration properties",
                    },
                ],
            },
        )
        assert g2.status_code == 200
        assert g2.json()["nodes"][0]["status"] == "VERIFYING"

        fp = client.get("/api/reports/false-positives?repo=bff&tool=fortify")
        assert fp.status_code == 200
        items = fp.json()
        assert len(items) == 1
        assert items[0]["url"] == "https://fortify.internal/issues/9912"

        q_resp = client.post("/api/tasks/queue", json={"goal": "Check chat UI", "source": "ui"})
        assert q_resp.status_code == 200
        assert len(client.get("/api/tasks/queue").json()) == 1


def test_project_profile_update_and_context_injection(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        upd = client.put(
            "/api/manifest/project",
            json={
                "name": "corp-rag-hub",
                "projectType": "enterprise-ai-platform",
                "description": "Internal AI suite",
                "businessDescription": "Banking compliance RAG assistant with LDAP SSO",
                "tags": ["banking", "ldap", "strict-audit"],
                "customInstructions": "Never log PII in Langfuse traces",
            },
        )
        assert upd.status_code == 200
        proj = upd.json()["project"]
        assert proj["projectType"] == "enterprise-ai-platform"
        assert "strict-audit" in proj["tags"]

        run_id = client.post(
            "/api/runs",
            json={"goal": "Add trace sanitizer", "nodes": [{"id": "c1", "title": "Sanitize traces", "repo": "core"}]},
        ).json()["id"]
        ctx = client.post(f"/api/runs/{run_id}/context/c1", json={}).json()
        assert "Banking compliance RAG assistant with LDAP SSO" in ctx["prompt_context"]
        assert "Never log PII in Langfuse traces" in ctx["prompt_context"]
        assert "strict-audit" in ctx["prompt_context"]


def test_repo_critical_extraction_disabled_gates_pipelines_and_executions(
    tmp_settings: HarnessSettings,
) -> None:
    # Create a Spring BFF repo with sonar-project.properties, application.yml, and .env.example.
    bff_dir = tmp_settings.workspace_root / "bff-svc"
    (bff_dir / "src" / "main" / "resources").mkdir(parents=True)
    (bff_dir / "pom.xml").write_text("<project><artifactId>spring-boot</artifactId></project>", encoding="utf-8")
    (bff_dir / "sonar-project.properties").write_text(
        "sonar.projectKey=corp-bff\nsonar.host.url=https://sonar.corp.local\n",
        encoding="utf-8",
    )
    (bff_dir / "src" / "main" / "resources" / "application.yml").write_text(
        "server:\n  port: 8089\nspring:\n  application:\n    name: bff-router\n",
        encoding="utf-8",
    )
    (bff_dir / ".env.example").write_text("LDAP_URL=ldap://localhost\nSECRET_TOKEN=changeme\n", encoding="utf-8")

    discovered = discover_workspace_repos([str(bff_dir)], workspace_root=tmp_settings.workspace_root).repos[0]
    assert discovered.config.devUrl == "http://localhost:8089"
    assert discovered.config.sonar.projectKey == "corp-bff"
    assert discovered.config.sonar.url == "https://sonar.corp.local"
    assert discovered.config.extractedMeta["springAppName"] == "bff-router"
    assert "LDAP_URL" in discovered.config.extractedMeta["envKeys"]
    assert "changeme" not in discovered.config.extractedMeta["envKeys"]

    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        # Disable Sonar on core, verify Sonar MAJOR finding does NOT block core node.
        upd = client.put(
            "/api/manifest/repos/core",
            json={
                "devUrl": "http://localhost:5055",
                "sonar": {"enabled": False, "url": "", "projectKey": "", "scope": "changed_files_only", "maxIssuesPerPass": 10},
            },
        )
        assert upd.status_code == 200
        assert upd.json()["repos"]["core"]["devUrl"] == "http://localhost:5055"

        r1 = client.post(
            "/api/runs",
            json={
                "goal": "Core change",
                "pipeline_id": "full-stack-feature",
                "pipeline_name": "Full-Stack Feature (Core -> BFF -> UI)",
                "nodes": [{"id": "c1", "title": "Update Flask route", "repo": "core"}],
            },
        ).json()
        g = client.post(
            f"/api/runs/{r1['id']}/nodes/c1/gates",
            json={
                "quality_gate_passed": True,
                "findings": [
                    {
                        "id": "s1",
                        "repo": "core",
                        "tool": "sonar",
                        "severity": "MAJOR",
                        "message": "Ignored because sonar disabled on core",
                        "status": "OPEN",
                    }
                ],
            },
        )
        assert g.status_code == 200
        assert g.json()["nodes"][0]["status"] == "PENDING"
        client.post(f"/api/runs/{r1['id']}/nodes/c1/status", json={"status": "DONE", "log": "On-demand log line"})

        # Pipelines: create + pin + search
        p_new = client.post(
            "/api/pipelines",
            json={"name": "Nightly BFF Check", "repos": ["bff"], "default_goal": "Check BFF", "tags": ["nightly"]},
        ).json()
        client.post(f"/api/pipelines/{p_new['id']}/pin")
        pins = client.get("/api/pipelines?q=nightly").json()
        assert len(pins) == 1 and pins[0]["pinned"] is True

        # Create extra runs to test pagination + status filter + on-demand logs.
        client.post(
            "/api/runs",
            json={"goal": "UI run", "pipeline_id": "ui-polish-browser", "nodes": [{"id": "u1", "title": "UI", "repo": "ui"}]},
        )
        ex_passed = client.get("/api/executions?status=passed&page=1&page_size=10").json()
        assert ex_passed["total"] == 1
        assert ex_passed["items"][0]["id"] == r1["id"]

        logs = client.get(f"/api/runs/{r1['id']}/nodes/c1/logs").json()
        assert any("On-demand log line" in line for line in logs["logs"])


def test_history_import_from_vscode_export_and_structured_payload(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        # 1) VS Code "Chat: Export Chat..." JSON structure
        r1 = client.post(
            "/api/history/import",
            json={
                "exported_chat_json": {
                    "requests": [
                        {
                            "message": {"text": "Refactor Neo4j Cypher query and verify Angular /graph"},
                            "response": [{"value": "Use parameterized MATCH queries and @xyflow/react wrapper."}],
                        }
                    ]
                }
            },
        )
        assert r1.status_code == 200
        assert r1.json()["memories_saved"] == 1
        assert r1.json()["pipelines_created"] == 1

        # 2) Pre-extracted structured payload (from @harness /absorb)
        r2 = client.post(
            "/api/history/import",
            json={
                "memories": [
                    {
                        "scope": "core",
                        "title": "Langfuse Callback",
                        "content": "Always pass session_id to Langfuse handler",
                        "tags": ["langfuse"],
                    }
                ],
                "pipelines": [
                    {
                        "name": "Langfuse Audit Pipeline",
                        "description": "Ensure trace propagation across Core and BFF",
                        "repos": ["core", "bff"],
                        "default_goal": "Verify Langfuse trace headers across Core and BFF",
                        "tags": ["langfuse", "absorbed"],
                    }
                ],
            },
        )
        assert r2.status_code == 200
        assert r2.json()["memories_saved"] == 1
        assert r2.json()["pipelines_created"] == 1
        assert any(p["name"] == "Langfuse Audit Pipeline" for p in client.get("/api/pipelines").json())


def test_diagnostics_endpoint_and_vscode_heartbeat(tmp_settings: HarnessSettings) -> None:
    (tmp_settings.workspace_root / "AGENTS.md").write_text("# Agents", encoding="utf-8")
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        hb = client.post(
            "/api/diagnostics/vscode",
            json={
                "extension_version": "0.2.0",
                "copilot_model": "gpt-4o",
                "max_concurrent_requests": 1,
                "input_token_soft_cap": 160000,
                "workspace_folders": ["ui", "bff", "core"],
                "discovered_tools": [
                    {"name": "sonarqube_issues", "category": "sonar", "description": "Query SonarQube issues"}
                ],
            },
        )
        assert hb.status_code == 200
        assert hb.json()["tools"] == 1

        diag = client.get("/api/diagnostics")
        assert diag.status_code == 200
        data = diag.json()
        assert data["backend"]["status"] == "ok"
        assert data["neo4j"]["mode"] == "json"
        assert data["vscode"]["connected"] is True
        assert data["vscode"]["heartbeat"]["copilot_model"] == "gpt-4o"
        assert data["gates_summary"]["sonar_mcp_active"] is True
        assert data["gates_summary"]["fortify_mcp_active"] is False
        assert any(s["path"] == "AGENTS.md" and s["exists"] is True for s in data["skills"])
        assert len(data["repos"]) == 3


def test_parallel_runs_scope_lock_and_cross_run_drift(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        # 1) Feature A scoped to [group:core+bff] drops out-of-scope ui node.
        run_a = client.post(
            "/api/runs",
            json={
                "goal": "[group:core+bff] Add embeddings endpoint & BFF route",
                "nodes": [
                    {"id": "a1", "title": "Core route", "repo": "core"},
                    {"id": "a2", "title": "BFF route", "repo": "bff", "depends_on": ["a1"]},
                    {"id": "a3", "title": "Sneaky UI edit", "repo": "ui", "depends_on": ["a2"]},
                ],
            },
        ).json()
        assert run_a["allowed_repos"] == ["core", "bff"]
        assert [n["id"] for n in run_a["nodes"]] == ["a1", "a2"]
        assert any("Dropped out-of-scope node 'a3'" in w for w in run_a["warnings"])

        # 2) Feature B scoped to [repo:ui] starts in parallel without waiting on Feature A's core node.
        run_b = client.post(
            "/api/runs",
            json={
                "goal": "[repo:ui] Polish dependency graph",
                "nodes": [{"id": "b1", "title": "Polish graph", "repo": "ui"}],
            },
        ).json()
        client.post(f"/api/runs/{run_a['id']}/nodes/a1/status", json={"status": "RUNNING"})
        nxt_b = client.get(f"/api/runs/{run_b['id']}/next").json()
        assert nxt_b["node"]["id"] == "b1"
        assert nxt_b["waiting_on_lock"] is False

        # 3) A 3rd run touching ui must wait while Feature B holds the ui repo lock.
        client.post(f"/api/runs/{run_b['id']}/nodes/b1/status", json={"status": "RUNNING"})
        run_c = client.post(
            "/api/runs",
            json={
                "goal": "[repo:ui] Adjust admin table",
                "nodes": [{"id": "c1", "title": "Admin table", "repo": "ui"}],
            },
        ).json()
        nxt_c = client.get(f"/api/runs/{run_c['id']}/next").json()
        assert nxt_c["node"] is None
        assert nxt_c["waiting_on_lock"] is True
        assert nxt_c["locked_repos"] == ["ui"]

        # 4) Feature A completes bff with contract_touched=True -> emits drift warning onto active Feature B (ui).
        client.post(f"/api/runs/{run_a['id']}/nodes/a1/status", json={"status": "DONE"})
        client.post(
            f"/api/runs/{run_a['id']}/nodes/a2/status",
            json={"status": "DONE", "contract_touched": True},
        )
        refreshed_b = client.get(f"/api/runs/{run_b['id']}").json()
        assert any("Cross-run contract drift" in w for w in refreshed_b["warnings"])


def test_local_manifest_override_protects_tracked_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    template = tmp_path / "architecture.manifest.json"
    shutil.copy(REPO_ROOT / "architecture.manifest.json", template)
    original_template_text = template.read_text(encoding="utf-8")

    # Initially reads template, but writes to gitignored architecture.manifest.local.json.
    settings = load_settings(workspace_root=tmp_path)
    assert settings.manifest_path == template
    assert settings.manifest_write_path == (tmp_path / "architecture.manifest.local.json").resolve()

    app = create_app(settings=settings)
    with TestClient(app) as client:
        resp = client.put(
            "/api/manifest/project",
            json={
                "name": "fork-custom-app",
                "projectType": "single-repo-app",
                "description": "Custom local config",
                "businessDescription": "Fork internal config",
                "tags": ["fork-local"],
                "customInstructions": "",
            },
        )
        assert resp.status_code == 200

    # Template file must stay untouched; local override file must now exist and take precedence.
    assert template.read_text(encoding="utf-8") == original_template_text
    reloaded = load_settings(workspace_root=tmp_path)
    assert reloaded.manifest_path == (tmp_path / "architecture.manifest.local.json").resolve()
    assert load_manifest(reloaded.manifest_path).project.name == "fork-custom-app"


def test_dotenv_expands_pc_env_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    shutil.copy(REPO_ROOT / "architecture.manifest.json", tmp_path / "architecture.manifest.json")
    monkeypatch.setenv("CORP_USERNAME", "jdoe")
    monkeypatch.setenv("CORP_NEO4J_PASS", "neo-pass-123")
    monkeypatch.delenv("HARNESS_LDAP_USER", raising=False)
    monkeypatch.delenv("NEO4J_PASSWORD", raising=False)

    (tmp_path / ".env").write_text(
        "HARNESS_LDAP_USER=${env:CORP_USERNAME}\nNEO4J_PASSWORD=${CORP_NEO4J_PASS}\n",
        encoding="utf-8",
    )
    settings = load_settings(workspace_root=tmp_path)
    assert settings.ldap_user == "jdoe"
    assert settings.neo4j_password == "neo-pass-123"


def test_parent_folder_discovery_and_selective_apply_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    parent = tmp_path / "workspace-parent"
    parent.mkdir()
    shutil.copy(REPO_ROOT / "architecture.manifest.json", parent / "architecture.manifest.json")

    # Project A repos + unrelated folders inside the same parent directory.
    (parent / "proj-a-ui").mkdir()
    (parent / "proj-a-ui" / "package.json").write_text('{"dependencies":{"@angular/core":"22.0.0"}}', encoding="utf-8")
    (parent / "proj-b-api").mkdir()
    (parent / "proj-b-api" / "pyproject.toml").write_text('[project]\ndependencies=["fastapi"]', encoding="utf-8")
    (parent / "node_modules" / "pkg").mkdir(parents=True)
    (parent / "vscode-harness" / "backend" / "harness").mkdir(parents=True)
    (parent / "vscode-harness" / "extension").mkdir(parents=True)

    app = create_app(settings=load_settings(workspace_root=parent))
    with TestClient(app) as client:
        disc = client.post("/api/manifest/discover", json={"paths": [str(parent)]}).json()
        labels = [r["config"]["label"] for r in disc["repos"]]
        assert labels == ["proj-a-ui", "proj-b-api"]

        # Selectively apply ONLY proj-a-ui (excluding proj-b-api).
        chosen = disc["repos"][0]
        applied = client.post(
            "/api/manifest/apply",
            json={"repos": {"ui": chosen["config"]}, "replace_existing": True},
        )
        assert applied.status_code == 200
        assert list(applied.json()["repos"].keys()) == ["ui"]

        # Remove repo via DELETE endpoint.
        deleted = client.delete("/api/manifest/repos/ui")
        assert deleted.status_code == 200
        assert deleted.json()["repos"] == {}


def test_llm_schema_normalization_prevents_422(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        # Simulate LLM returning from/to edges and camelCase dependsOn/name nodes.
        run_resp = client.post(
            "/api/runs",
            json={
                "goal": "Fix multi-repo flow",
                "nodes": [
                    {"id": "n1", "name": "Step one", "repo": "core"},
                    {"id": "n2", "name": "Step two", "repo": "bff", "dependsOn": ["n1"]},
                ],
                "edges": [{"from": "n1", "to": "n2"}],
            },
        )
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["edges"][0] == {"id": "n1->n2", "source": "n1", "target": "n2", "label": ""}
        assert data["nodes"][1]["depends_on"] == ["n1"]

        # Simulate /absorb LLM returning summary/title/goal variants.
        imp = client.post(
            "/api/history/import",
            json={
                "memories": [{"scope": "project", "summary": "Use LDAP cookie"}],
                "pipelines": [{"title": "Absorbed Job", "goal": "[repo:ui] Fix graph"}],
            },
        )
        assert imp.status_code == 200
        assert imp.json()["memories_saved"] == 1
        assert imp.json()["pipelines_created"] == 1


def test_llm_endpoints_tolerate_nulls_aliases_and_malformed_edges(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        run_resp = client.post(
            "/api/runs",
            json={
                "goal": None,
                "pipeline_name": None,
                "allowed_repos": None,
                "steps": [
                    {
                        "id": "n1",
                        "title": "Core task",
                        "description": None,
                        "repo": None,
                        "depends_on": None,
                        "logs": None,
                    },
                    {
                        "id": "n2",
                        "name": "BFF task",
                        "repo": "bff",
                        "depends_on": "n1",
                    },
                ],
                "edges": [
                    {"from_node": "n1", "to_node": "n2", "label": None},
                    ["n1", "n2"],
                    {"broken": "edge_missing_endpoints"},
                    None,
                ],
            },
        )
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["nodes"][1]["depends_on"] == ["n1"]
        assert any(e["source"] == "n1" and e["target"] == "n2" for e in data["edges"])

        run_id = data["id"]
        gate_resp = client.post(
            f"/api/runs/{run_id}/nodes/n1/gates",
            json={
                "findings": [
                    {
                        "tool": "sonar",
                        "source": "unknown_src",
                        "rule_id": "java:S100",
                        "severity": "major",
                        "message": None,
                        "line": "",
                        "status": "false_positive",
                        "rationale": None,
                    },
                    "ignored-non-dict",
                ]
            },
        )
        assert gate_resp.status_code == 200
        finding = gate_resp.json()["nodes"][0]["gate_findings"][0]
        assert finding["status"] == "FALSE_POSITIVE"
        assert finding["source"] == "mcp"
        assert finding["line"] is None

        imp = client.post(
            "/api/history/import",
            json={
                "transcript": None,
                "memories": [
                    {"scope": None, "summary": "Always run pytest", "tags": "pytest", "source": "llm"},
                    {"scope": "project"},  # empty item skipped cleanly
                ],
                "pipelines": [
                    {"title": "Quick check", "repos": "core", "tags": None, "goal": "[repo:core] check"},
                    {},
                ],
            },
        )
        assert imp.status_code == 200
        assert imp.json()["memories_saved"] == 1
        assert imp.json()["pipelines_created"] == 1


def test_memory_bootstrap_scans_agents_md_and_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    harness_dir = tmp_path / "vscode-harness"
    harness_dir.mkdir()
    shutil.copy(REPO_ROOT / "architecture.manifest.json", harness_dir / "architecture.manifest.json")

    ui_dir = tmp_path / "ui"
    ui_dir.mkdir()
    (ui_dir / "AGENTS.md").write_text("# UI Rules\nUse standalone components and LDAP auth.", encoding="utf-8")
    (ui_dir / "DESIGN.md").write_text("# Design\nDark theme tokens.", encoding="utf-8")
    (ui_dir / ".env").write_text("SECRET_TOKEN=must_never_be_imported\n", encoding="utf-8")

    bff_dir = tmp_path / "bff"
    bff_dir.mkdir()
    (bff_dir / "SKILL.md").write_text("# BFF Skill\nExpose Swagger OpenAPI docs.", encoding="utf-8")

    core_dir = tmp_path / "core"
    core_dir.mkdir()
    (core_dir / "README.md").write_text("# Core\nFlask + LangGraph orchestrator.", encoding="utf-8")

    app = create_app(settings=load_settings(workspace_root=harness_dir))
    with TestClient(app) as client:
        boot = client.post("/api/memory/bootstrap")
        assert boot.status_code == 200
        payload = boot.json()
        assert payload["memories_saved"] >= 6
        assert set(payload["repos_scanned"]) >= {"ui", "bff", "core"}

        mems = client.get("/api/memory").json()
        all_content = "\n".join(m["content"] for m in mems)
        assert "Use standalone components and LDAP auth." in all_content
        assert "Dark theme tokens." in all_content
        assert "Expose Swagger OpenAPI docs." in all_content
        assert "SECRET_TOKEN" not in all_content
        assert "must_never_be_imported" not in all_content


def test_global_copilot_instructions_fallback_in_context_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    shutil.copy(REPO_ROOT / "architecture.manifest.json", tmp_path / "architecture.manifest.json")

    global_instr = tmp_path / "global-copilot-instructions.md"
    global_instr.write_text("Global Rule: Always log correlationId on BFF responses.", encoding="utf-8")

    app = create_app(settings=load_settings(workspace_root=tmp_path))
    with TestClient(app) as client:
        # Simulate extension heartbeat reporting VS Code global instruction path.
        hb = client.post(
            "/api/diagnostics/vscode",
            json={
                "copilot_model": "Allianz Custom Model (allianz-llm)",
                "model_source": "chat-picker",
                "available_models": ["allianz-llm", "claude-haiku-5.5"],
                "global_instruction_files": [str(global_instr)],
            },
        )
        assert hb.status_code == 200

        diag = client.get("/api/diagnostics").json()
        assert diag["vscode"]["heartbeat"]["model_source"] == "chat-picker"
        assert any(s["scope"] == "global" and s["exists"] for s in diag["skills"])

        run = client.post(
            "/api/runs",
            json={
                "goal": "Check context injection",
                "nodes": [{"id": "g1", "title": "Check", "repo": "bff"}],
            },
        ).json()
        ctx = client.post(f"/api/runs/{run['id']}/context/g1", json={}).json()
        assert "Always log correlationId on BFF responses." in ctx["prompt_context"]


def test_task_templates_persist_to_local_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    shutil.copy(REPO_ROOT / "architecture.manifest.json", tmp_path / "architecture.manifest.json")

    app = create_app(settings=load_settings(workspace_root=tmp_path))
    with TestClient(app) as client:
        resp = client.put(
            "/api/manifest/project",
            json={
                "name": "custom-app",
                "taskTemplates": {
                    "repo": "[repo:{repo}] CUSTOM REPO TEMPLATE",
                    "group": "[group:{group}] CUSTOM GROUP TEMPLATE",
                    "project": "[project] CUSTOM PROJECT TEMPLATE",
                },
            },
        )
        assert resp.status_code == 200
        tpl = resp.json()["project"]["taskTemplates"]
        assert tpl["repo"] == "[repo:{repo}] CUSTOM REPO TEMPLATE"

    local_saved = load_manifest(tmp_path / "architecture.manifest.local.json")
    assert local_saved.project.taskTemplates.project == "[project] CUSTOM PROJECT TEMPLATE"


def test_dependency_discovery_crud_and_history_absorb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from harness.config import load_settings

    monkeypatch.delenv("HARNESS_MANIFEST_PATH", raising=False)
    shutil.copy(REPO_ROOT / "architecture.manifest.json", tmp_path / "architecture.manifest.json")

    as400_dir = tmp_path / "lp-as400-mcp"
    as400_dir.mkdir()
    (as400_dir / "AGENTS.md").write_text(
        "# AS400 MCP\nConnects to IBM DB2 via ibm_db for AS400 ledger queries.", encoding="utf-8"
    )
    (as400_dir / ".env").write_text("DB2_PASS=topsecret_never_leak\n", encoding="utf-8")

    app = create_app(settings=load_settings(workspace_root=tmp_path))
    with TestClient(app) as client:
        client.post(
            "/api/manifest/apply",
            json={
                "repos": {
                    "as400-mcp": {
                        "label": "lp-as400-mcp",
                        "path": "lp-as400-mcp",
                        "stack": "Python",
                    }
                },
                "replace_existing": True,
            },
        )

        disc = client.post("/api/manifest/dependencies/discover")
        assert disc.status_code == 200
        body = disc.json()
        assert "db2" in body["added_databases"]
        assert any(
            c["from"] == "db.db2" and c["to"] == "as400-mcp"
            for c in body["manifest"]["contracts"]
        )

        # Manual dependency upsert & delete.
        up = client.post(
            "/api/manifest/dependencies",
            json={
                "key": "redis",
                "label": "Redis Cache",
                "connected_repos": ["as400-mcp"],
                "contract_description": "Response cache",
            },
        )
        assert up.status_code == 200
        assert "redis" in up.json()["databases"]

        deleted = client.delete("/api/manifest/dependencies/redis")
        assert deleted.status_code == 200
        assert "redis" not in deleted.json()["databases"]

        # History import absorbing extra database + contract.
        imp = client.post(
            "/api/history/import",
            json={
                "memories": [{"scope": "as400-mcp", "title": "DB2 Pool", "content": "Use pooling"}],
                "databases": {"kafka": {"label": "Kafka", "role": "Async audit events"}},
                "contracts": [{"from": "db.kafka", "to": "as400-mcp", "description": "Audit stream"}],
            },
        )
        assert imp.status_code == 200
        assert imp.json()["dependencies_added"] == 1
        assert imp.json()["contracts_added"] == 1


def test_verifier_handles_utf8_and_oserror_without_500(
    tmp_settings: HarnessSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from harness.verifier import Verifier

    manifest = load_manifest(tmp_settings.manifest_path)
    verifier = Verifier(manifest=manifest, workspace_root=tmp_settings.workspace_root)
    verifier.resolve_repo_dir("ui").mkdir(parents=True, exist_ok=True)

    # First check UTF-8/decode safety + non-500 on OSError.
    def fake_run(*_args, **kwargs):
        assert kwargs.get("encoding") == "utf-8"
        assert kwargs.get("errors") == "replace"
        raise OSError("Simulated Windows spawn error")

    monkeypatch.setattr(subprocess, "run", fake_run)
    results = verifier.run_commands("ui", commands=["ng build"])
    assert len(results) == 1
    assert results[0].passed is False
    assert "Simulated Windows spawn error" in results[0].stderr


def test_run_steering_injects_context_and_requeues_failed_node(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        run_resp = client.post(
            "/api/runs",
            json={
                "goal": "Build response graph",
                "nodes": [{"id": "n1", "title": "Architect step", "repo": "project"}],
            },
        )
        run_id = run_resp.json()["id"]

        # Fail n1.
        client.post(
            f"/api/runs/{run_id}/nodes/n1/status",
            json={"status": "FAILED", "error": "Invalid JSON output"},
        )
        failed_run = client.get(f"/api/runs/{run_id}").json()
        assert failed_run["status"] == "FAILED"

        # Live steer with attachment labels re-queues n1 and injects steering into context.
        steered = client.post(
            f"/api/runs/{run_id}/steer",
            json={
                "prompt": "Use the attached LP RPG Analyzer page",
                "attachments": ["Browser Screenshot"],
                "retry_failed": True,
            },
        )
        assert steered.status_code == 200
        body = steered.json()
        assert body["target_node_id"] == "n1"
        assert body["run"]["status"] == "RUNNING"
        assert body["run"]["nodes"][0]["status"] == "PENDING"

        ctx = client.post(f"/api/runs/{run_id}/context/n1", json={}).json()
        assert "Live User Steering" in ctx["prompt_context"]
        assert "Use the attached LP RPG Analyzer page" in ctx["prompt_context"]
        assert "Browser Screenshot" in ctx["prompt_context"]


def test_task_queue_claim_complete_and_delete(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        t1 = client.post("/api/tasks/queue", json={"goal": "Task 1", "source": "chat"}).json()
        t2 = client.post("/api/tasks/queue", json={"goal": "Task 2", "source": "ui"}).json()
        assert t1["status"] == "QUEUED"

        claimed = client.post(
            f"/api/tasks/queue/{t1['id']}/claim",
            json={"status": "RUNNING", "run_id": "run-abc"},
        )
        assert claimed.status_code == 200
        assert claimed.json()["status"] == "RUNNING"
        assert claimed.json()["run_id"] == "run-abc"

        done = client.post(
            f"/api/tasks/queue/{t1['id']}/complete",
            json={"status": "DONE", "run_id": "run-abc"},
        )
        assert done.status_code == 200
        assert done.json()["status"] == "DONE"

        deleted = client.delete(f"/api/tasks/queue/{t2['id']}")
        assert deleted.status_code == 200
        queue = client.get("/api/tasks/queue").json()
        assert len(queue) == 1
        assert queue[0]["id"] == t1["id"]


def test_planned_run_lifecycle_start_hold_and_handoff(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        planned = client.post(
            "/api/runs",
            json={
                "goal": "Add DB2 query inspector",
                "initial_status": "PLANNED",
                "nodes": [
                    {"id": "n1", "title": "Inspect schema", "repo": "core"},
                    {"id": "n2", "title": "Expose endpoint", "repo": "bff", "depends_on": ["n1"]},
                ],
            },
        ).json()
        run_id = planned["id"]
        assert planned["status"] == "PLANNED"
        assert planned["paused"] is True

        # While PLANNED, /next must return None so execution waits.
        nxt = client.get(f"/api/runs/{run_id}/next").json()
        assert nxt["node"] is None

        # Handoff prompt exposes full goal & steps for Copilot Agent.
        handoff = client.get(f"/api/runs/{run_id}/handoff")
        assert handoff.status_code == 200
        assert "Add DB2 query inspector" in handoff.json()["prompt"]
        assert "Inspect schema" in handoff.json()["prompt"]

        # Starting transitions PLANNED -> RUNNING and unlocks n1.
        started = client.post(f"/api/runs/{run_id}/start").json()
        assert started["status"] == "RUNNING"
        assert client.get(f"/api/runs/{run_id}/next").json()["node"]["id"] == "n1"

        # Holding back on 429 returns to PLANNED without FAILING.
        held = client.post(
            f"/api/runs/{run_id}/plan_hold",
            json={"reason": "429 backoff parked"},
        ).json()
        assert held["status"] == "PLANNED"
        assert held["paused"] is True
        assert any("429 backoff parked" in w for w in held["warnings"])


def test_scorecard_aggregates_models_repos_and_errors(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        r1 = client.post(
            "/api/runs",
            json={
                "goal": "Feature A",
                "planner_model": "allianz-custom",
                "nodes": [
                    {"id": "n1", "title": "Core", "repo": "core"},
                    {"id": "n2", "title": "BFF", "repo": "bff", "depends_on": ["n1"]},
                ],
            },
        ).json()
        client.post(
            f"/api/runs/{r1['id']}/nodes/n1/status",
            json={"status": "DONE", "input_tokens": 1000, "output_tokens": 500, "model_id": "gpt-6-luna"},
        )
        client.post(
            f"/api/runs/{r1['id']}/nodes/n2/status",
            json={"status": "RETRYING", "error": "Checkstyle violation"},
        )
        client.post(
            f"/api/runs/{r1['id']}/nodes/n2/status",
            json={"status": "DONE", "input_tokens": 800, "output_tokens": 300, "model_id": "allianz-custom"},
        )

        sc = client.get("/api/metrics/scorecard")
        assert sc.status_code == 200
        body = sc.json()
        assert body["summary"]["total_runs"] == 1
        assert body["summary"]["completed"] == 1
        assert body["summary"]["first_pass_node_rate_pct"] == 50.0
        models = {m["model"]: m for m in body["by_model"]}
        assert models["gpt-6-luna"]["first_pass_rate_pct"] == 100.0
        assert models["allianz-custom"]["avg_retries"] == 1.0
        assert body["top_errors"][0]["message"] == "Checkstyle violation"


def test_blueprint_instantiate_and_save_run_as_blueprint(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        inst = client.post(
            "/api/pipelines/full-stack-feature/instantiate",
            json={
                "variables": {"feature": "AuditLog", "endpoint": "/api/v1/audit"},
                "initial_status": "PLANNED",
                "ticket_key": "LP-142",
            },
        )
        assert inst.status_code == 200
        run = inst.json()
        assert run["status"] == "PLANNED"
        assert run["ticket_key"] == "LP-142"
        assert "AuditLog" in run["goal"]
        assert "/api/v1/audit" in run["nodes"][0]["description"]
        assert len(run["nodes"]) == 3

        saved_bp = client.post(
            f"/api/runs/{run['id']}/save-blueprint",
            json={"name": "Saved Audit Blueprint", "variables": ["feature"]},
        )
        assert saved_bp.status_code == 200
        bp = saved_bp.json()
        assert bp["name"] == "Saved Audit Blueprint"
        assert len(bp["nodes_template"]) == 3


def test_diagnostics_reports_jira_mcp_and_ticket_key_on_run(
    tmp_settings: HarnessSettings,
) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        hb = client.post(
            "/api/diagnostics/vscode",
            json={
                "copilot_model": "gpt-6-luna",
                "discovered_tools": [
                    {"name": "jira_get_issue", "category": "jira", "description": "Read Jira ticket"},
                    {"name": "fortify_list_issues", "category": "fortify", "description": "Read Fortify SAST"},
                ],
            },
        )
        assert hb.status_code == 200
        diag = client.get("/api/diagnostics").json()
        assert diag["gates_summary"]["jira_mcp_active"] is True
        assert diag["gates_summary"]["fortify_mcp_active"] is True
