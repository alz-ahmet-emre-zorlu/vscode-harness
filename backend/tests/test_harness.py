"""Unit and API tests for VS Code Harness backend."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness.config import HarnessSettings, load_manifest
from harness.context_builder import HierarchicalContextBuilder
from harness.dag_engine import DagEngine
from harness.memory import MemoryStore
from harness.models import (
    CreateRunRequest,
    DagNode,
    MemoryEntry,
    NodeStatus,
    NodeStatusUpdate,
)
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

    # Retry n1 up to max_retries, then fail on overflow.
    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="pytest failed"))
    assert engine.get_node(run.id, "n1").retries == 1
    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="pytest failed"))
    assert engine.get_node(run.id, "n1").retries == 2
    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.RETRYING, error="still broken"))
    assert engine.get_node(run.id, "n1").status == NodeStatus.FAILED

    # Manual override resets n1 and unlocks pipeline.
    engine.manual_override(run.id, "n1", "Use Pydantic v2 response schema")
    assert engine.next_ready_node(run.id).id == "n1"

    engine.update_node_status(run.id, "n1", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.next_ready_node(run.id).id == "n2"
    engine.update_node_status(run.id, "n2", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.next_ready_node(run.id).id == "n3"
    engine.update_node_status(run.id, "n3", NodeStatusUpdate(status=NodeStatus.DONE))
    assert engine.get_run(run.id).status == "COMPLETED"

    # Now re-open n1 with contract_touched=True -> n2 (bff) and n3 (ui) become INVALIDATED.
    engine.manual_override(run.id, "n1", "Change response field name")
    engine.update_node_status(
        run.id, "n1", NodeStatusUpdate(status=NodeStatus.DONE, contract_touched=True)
    )
    assert engine.get_node(run.id, "n2").status == NodeStatus.INVALIDATED
    assert engine.get_node(run.id, "n3").status == NodeStatus.INVALIDATED
    assert engine.next_ready_node(run.id).id == "n2"


def test_memory_store_json_fallback_and_scoping(tmp_settings: HarnessSettings) -> None:
    store = MemoryStore(fallback_path=tmp_settings.state_dir / "memory.json")
    assert store.get_backend_mode() == "json"

    m_proj = store.add(MemoryEntry(scope="project", title="Auth", content="LDAP SSO via BFF", tags=["ldap"]))
    m_ui = store.add(MemoryEntry(scope="ui", title="Graph", content="Angular 22 + ReactFlow wrapper", tags=["ui"]))
    m_core = store.add(MemoryEntry(scope="core", title="LangGraph", content="Custom Langfuse tracing", tags=["llm"]))

    assert len(store.list()) == 3
    assert [m.id for m in store.list(scope="ui")] == [m_ui.id]
    assert [m.id for m in store.search("langfuse", scope="core")] == [m_core.id]
    assert store.delete(m_proj.id) is True
    assert store.delete("missing") is False
    assert len(store.list(scope="project")) == 0


def test_hierarchical_context_builder_budget_and_isolation(tmp_settings: HarnessSettings) -> None:
    manifest = load_manifest(tmp_settings.manifest_path)
    store = MemoryStore(fallback_path=tmp_settings.state_dir / "memory.json")
    store.add(MemoryEntry(scope="project", title="Global", content="Use 160k soft cap"))
    store.add(MemoryEntry(scope="core", title="Core Note", content="Flask + Python 3.11 venv"))
    store.add(MemoryEntry(scope="ui", title="UI Secret", content="ANGULAR_ONLY_DETAIL"))

    builder = HierarchicalContextBuilder(manifest=manifest, memory_store=store)
    core_node = DagNode(id="c1", title="Fix LangGraph node", repo="core")

    ctx = builder.build(
        node=core_node,
        file_snippets={"app.py": "x" * 2000},
        soft_cap_tokens=300,
    )
    assert "ANGULAR_ONLY_DETAIL" not in ctx.prompt_context
    assert "Flask + Python 3.11 venv" in ctx.prompt_context
    assert ctx.truncated is True
    assert ctx.estimated_tokens <= 310


def test_fastapi_endpoints(tmp_settings: HarnessSettings) -> None:
    app = create_app(settings=tmp_settings)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["memory_backend"] == "json"
        assert health.json()["llm_limits"]["maxInputTokens"] == 200000

        mem = client.post(
            "/api/memory",
            json={"scope": "bff", "title": "Swagger", "content": "Spring 4.1.3 /v3/api-docs"},
        )
        assert mem.status_code == 200
        assert len(client.get("/api/memory?scope=bff").json()) == 1

        run_resp = client.post(
            "/api/runs",
            json={
                "goal": "Improve graph UX",
                "nodes": [
                    {"id": "u1", "title": "Polish graph component", "repo": "ui"}
                ],
                "edges": [],
            },
        )
        assert run_resp.status_code == 200
        run_id = run_resp.json()["id"]

        nxt = client.get(f"/api/runs/{run_id}/next")
        assert nxt.status_code == 200
        assert nxt.json()["node"]["id"] == "u1"
