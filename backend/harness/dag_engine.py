"""Autonomous DAG orchestration state engine with contract invalidation."""

from __future__ import annotations

import json
from pathlib import Path

from .models import (
    BrowserCheckResult,
    CreateRunRequest,
    DagEdge,
    DagNode,
    DagRun,
    Manifest,
    NodeStatus,
    NodeStatusUpdate,
    VerificationResult,
    utc_now_iso,
)

READY_STATUSES = {NodeStatus.PENDING, NodeStatus.RETRYING, NodeStatus.INVALIDATED}


class DagEngine:
    """Manages DAG runs, dependency readiness, retries, and contract invalidation."""

    def __init__(self, manifest: Manifest, state_dir: Path | None = None) -> None:
        self.manifest = manifest
        self.state_dir = state_dir
        self._runs: dict[str, DagRun] = {}
        if self.state_dir is not None:
            (self.state_dir / "runs").mkdir(parents=True, exist_ok=True)
            self._load_persisted_runs()

    def _run_file(self, run_id: str) -> Path | None:
        if self.state_dir is None:
            return None
        return self.state_dir / "runs" / f"{run_id}.json"

    def _load_persisted_runs(self) -> None:
        if self.state_dir is None:
            return
        for path in sorted((self.state_dir / "runs").glob("*.json")):
            try:
                run = DagRun.model_validate_json(path.read_text(encoding="utf-8"))
                self._runs[run.id] = run
            except Exception:
                continue

    def _persist_run(self, run: DagRun) -> None:
        path = self._run_file(run.id)
        if path is not None:
            path.write_text(
                json.dumps(run.model_dump(mode="json"), indent=2),
                encoding="utf-8",
            )

    def create_run(self, req: CreateRunRequest) -> DagRun:
        default_retries = self.manifest.project.maxRetries
        nodes: list[DagNode] = []
        for node in req.nodes:
            copy = node.model_copy(deep=True)
            if copy.max_retries <= 0:
                copy.max_retries = default_retries
            nodes.append(copy)

        edges = list(req.edges)
        # Ensure edges exist for declared depends_on links so UI graph always renders them.
        existing_pairs = {(e.source, e.target) for e in edges}
        for node in nodes:
            for dep in node.depends_on:
                if (dep, node.id) not in existing_pairs:
                    edges.append(
                        DagEdge(
                            id=f"{dep}->{node.id}",
                            source=dep,
                            target=node.id,
                        )
                    )
                    existing_pairs.add((dep, node.id))

        run = DagRun(goal=req.goal, nodes=nodes, edges=edges)
        self._runs[run.id] = run
        self._persist_run(run)
        return run

    def list_runs(self) -> list[DagRun]:
        return sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)

    def get_run(self, run_id: str) -> DagRun:
        if run_id not in self._runs:
            raise KeyError(f"Run not found: {run_id}")
        return self._runs[run_id]

    def get_node(self, run_id: str, node_id: str) -> DagNode:
        run = self.get_run(run_id)
        for node in run.nodes:
            if node.id == node_id:
                return node
        raise KeyError(f"Node not found: {node_id}")

    def next_ready_node(self, run_id: str) -> DagNode | None:
        run = self.get_run(run_id)
        if run.paused or run.status != "RUNNING":
            return None

        status_by_id = {n.id: n.status for n in run.nodes}
        for node in run.nodes:
            if node.status not in READY_STATUSES:
                continue
            deps_done = all(
                status_by_id.get(dep_id) == NodeStatus.DONE
                for dep_id in node.depends_on
            )
            if deps_done:
                return node
        return None

    def update_node_status(
        self, run_id: str, node_id: str, update: NodeStatusUpdate
    ) -> DagRun:
        run = self.get_run(run_id)
        node = self.get_node(run_id, node_id)

        if update.status == NodeStatus.RETRYING:
            if node.retries + 1 > node.max_retries:
                node.status = NodeStatus.FAILED
                node.logs.append(
                    f"[{utc_now_iso()}] Max retries ({node.max_retries}) exceeded -> FAILED"
                )
            else:
                node.retries += 1
                node.status = NodeStatus.RETRYING
                node.logs.append(
                    f"[{utc_now_iso()}] Retry {node.retries}/{node.max_retries}"
                )
        else:
            node.status = update.status

        if update.log:
            node.logs.append(f"[{utc_now_iso()}] {update.log}")
        if update.error:
            node.logs.append(f"[{utc_now_iso()}] ERROR: {update.error}")
        if update.diff is not None:
            node.diff = update.diff
        if update.files_changed is not None:
            node.files_changed = update.files_changed
        if update.contract_touched is not None:
            node.contract_touched = update.contract_touched

        node.token_usage["input"] += max(0, update.input_tokens)
        node.token_usage["output"] += max(0, update.output_tokens)

        if node.status == NodeStatus.DONE and node.contract_touched:
            self.propagate_contract_invalidation(run, node.repo, source_node_id=node.id)

        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def record_verification(
        self, run_id: str, node_id: str, results: list[VerificationResult]
    ) -> DagRun:
        run = self.get_run(run_id)
        node = self.get_node(run_id, node_id)
        node.verification.extend(results)
        all_passed = all(r.passed for r in results) if results else True
        if all_passed:
            node.status = NodeStatus.DONE
            node.logs.append(f"[{utc_now_iso()}] Verification passed -> DONE")
            if node.contract_touched:
                self.propagate_contract_invalidation(
                    run, node.repo, source_node_id=node.id
                )
        else:
            if node.retries + 1 > node.max_retries:
                node.status = NodeStatus.FAILED
                node.logs.append(
                    f"[{utc_now_iso()}] Verification failed & max retries reached -> FAILED"
                )
            else:
                node.retries += 1
                node.status = NodeStatus.RETRYING
                node.logs.append(
                    f"[{utc_now_iso()}] Verification failed -> RETRYING ({node.retries}/{node.max_retries})"
                )

        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def record_browser_check(
        self, run_id: str, node_id: str, result: BrowserCheckResult
    ) -> DagRun:
        run = self.get_run(run_id)
        node = self.get_node(run_id, node_id)
        node.browser_check = result
        node.logs.append(
            f"[{utc_now_iso()}] Browser check {result.route}: ok={result.ok}"
        )
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def propagate_contract_invalidation(
        self, run: DagRun, changed_repo: str, source_node_id: str
    ) -> list[str]:
        """Mark downstream repo nodes as INVALIDATED when an upstream contract changes."""
        downstream = set(self.manifest.invalidationRules.get(changed_repo, []))
        if not downstream:
            return []

        invalidated_ids: list[str] = []
        for candidate in run.nodes:
            if candidate.id == source_node_id:
                continue
            if candidate.repo in downstream and candidate.status == NodeStatus.DONE:
                candidate.status = NodeStatus.INVALIDATED
                candidate.retries = 0
                candidate.logs.append(
                    f"[{utc_now_iso()}] Marked INVALIDATED due to contract change in {changed_repo} ({source_node_id})"
                )
                invalidated_ids.append(candidate.id)
        return invalidated_ids

    def pause_run(self, run_id: str) -> DagRun:
        run = self.get_run(run_id)
        run.paused = True
        run.status = "PAUSED"
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def resume_run(self, run_id: str) -> DagRun:
        run = self.get_run(run_id)
        run.paused = False
        run.status = "RUNNING"
        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def manual_override(
        self, run_id: str, node_id: str, prompt: str, resume: bool = True
    ) -> DagRun:
        run = self.get_run(run_id)
        node = self.get_node(run_id, node_id)
        node.manual_prompt = prompt
        node.retries = 0
        node.status = NodeStatus.PENDING
        node.logs.append(f"[{utc_now_iso()}] Manual override: {prompt}")
        if resume:
            run.paused = False
            run.status = "RUNNING"
        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def _recompute_run_status(self, run: DagRun) -> None:
        if run.paused:
            run.status = "PAUSED"
            return
        if not run.nodes:
            run.status = "COMPLETED"
            return

        statuses = [n.status for n in run.nodes]
        if all(s == NodeStatus.DONE for s in statuses):
            run.status = "COMPLETED"
        elif any(s in READY_STATUSES or s in (NodeStatus.RUNNING, NodeStatus.VERIFYING) for s in statuses):
            run.status = "RUNNING"
        elif any(s == NodeStatus.FAILED for s in statuses):
            run.status = "FAILED"
        else:
            run.status = "PAUSED"
