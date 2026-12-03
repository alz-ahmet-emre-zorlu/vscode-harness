"""Autonomous DAG orchestration state engine with contract invalidation and gate audit."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import (
    BrowserCheckResult,
    CreateRunRequest,
    DagEdge,
    DagNode,
    DagRun,
    ExecutionSummary,
    GateFinding,
    Manifest,
    NodeStatus,
    NodeStatusUpdate,
    PaginatedExecutionsResponse,
    VerificationResult,
    utc_now_iso,
)

READY_STATUSES = {NodeStatus.PENDING, NodeStatus.RETRYING, NodeStatus.INVALIDATED}
ACTIVE_LOCK_STATUSES = {NodeStatus.RUNNING, NodeStatus.VERIFYING}


def parse_scope_from_goal(goal: str) -> list[str]:
    """Extract strict repo scope from `[repo:x]` or `[group:x+y]` tags."""
    if re.search(r"\[project\]", goal, re.IGNORECASE):
        return []
    repos: list[str] = []
    for match in re.finditer(r"\[(repo|group):([^\]]+)\]", goal, re.IGNORECASE):
        raw = match.group(2)
        for part in re.split(r"[+,]", raw):
            clean = part.strip()
            if clean and clean not in repos:
                repos.append(clean)
    return repos


class DagEngine:
    """Manages DAG runs, dependency readiness, retries, security gates, and invalidation."""

    def __init__(self, manifest: Manifest, state_dir: Path | None = None) -> None:
        self.manifest = manifest
        self.state_dir = state_dir
        self._runs: dict[str, DagRun] = {}
        self._affected_runs: list[DagRun] = []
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
        allowed = list(req.allowed_repos) if req.allowed_repos else parse_scope_from_goal(req.goal)
        allowed_set = set(allowed)
        warnings: list[str] = []

        nodes: list[DagNode] = []
        dropped_ids: set[str] = set()
        for node in req.nodes:
            if allowed_set and node.repo not in allowed_set:
                dropped_ids.add(node.id)
                warnings.append(
                    f"Dropped out-of-scope node '{node.id}' ({node.repo}); allowed_repos={allowed}"
                )
                continue
            copy = node.model_copy(deep=True)
            if copy.max_retries <= 0:
                copy.max_retries = default_retries
            nodes.append(copy)

        if dropped_ids:
            kept_ids = {n.id for n in nodes}
            for n in nodes:
                n.depends_on = [d for d in n.depends_on if d in kept_ids]

        kept_ids = {n.id for n in nodes}
        edges = [e for e in req.edges if e.source in kept_ids and e.target in kept_ids]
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

        run = DagRun(
            goal=req.goal,
            pipeline_id=req.pipeline_id,
            pipeline_name=req.pipeline_name,
            planner_model=req.planner_model,
            ticket_key=req.ticket_key,
            allowed_repos=allowed,
            warnings=warnings,
            status=req.initial_status,
            paused=(req.initial_status == "PLANNED"),
            nodes=nodes,
            edges=edges,
        )
        self._runs[run.id] = run
        self._persist_run(run)
        return run

    def list_runs(self) -> list[DagRun]:
        return sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)

    def list_executions_paginated(
        self,
        status: str | None = None,
        pipeline_id: str | None = None,
        page: int = 1,
        page_size: int = 12,
    ) -> PaginatedExecutionsResponse:
        runs = self.list_runs()
        status_norm = (status or "all").strip().lower()
        status_map = {
            "planned": "PLANNED",
            "passed": "COMPLETED",
            "completed": "COMPLETED",
            "failed": "FAILED",
            "running": "RUNNING",
            "paused": "PAUSED",
        }
        if status_norm != "all" and status_norm in status_map:
            target_status = status_map[status_norm]
            runs = [r for r in runs if r.status == target_status]
        if pipeline_id and pipeline_id != "all":
            runs = [r for r in runs if r.pipeline_id == pipeline_id]

        total = len(runs)
        safe_size = max(1, min(50, page_size))
        total_pages = max(1, math.ceil(total / safe_size))
        safe_page = max(1, min(page, total_pages))
        start = (safe_page - 1) * safe_size
        slice_runs = runs[start : start + safe_size]

        items = [
            ExecutionSummary(
                id=r.id,
                goal=r.goal,
                pipeline_id=r.pipeline_id,
                pipeline_name=r.pipeline_name,
                status=r.status,
                paused=r.paused,
                nodes_total=len(r.nodes),
                nodes_done=sum(1 for n in r.nodes if n.status == NodeStatus.DONE),
                nodes_failed=sum(1 for n in r.nodes if n.status == NodeStatus.FAILED),
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in slice_runs
        ]
        return PaginatedExecutionsResponse(
            items=items,
            total=total,
            page=safe_page,
            page_size=safe_size,
            total_pages=total_pages,
        )

    def get_node_logs(self, run_id: str, node_id: str) -> dict:
        node = self.get_node(run_id, node_id)
        return {
            "run_id": run_id,
            "node_id": node.id,
            "status": node.status,
            "logs": node.logs,
            "verification": [v.model_dump(mode="json") for v in node.verification],
        }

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

    def locked_repos_for_other_runs(self, run_id: str) -> set[str]:
        locked: set[str] = set()
        for other in self._runs.values():
            if other.id == run_id or other.paused or other.status != "RUNNING":
                continue
            for n in other.nodes:
                if n.status in ACTIVE_LOCK_STATUSES:
                    locked.add(n.repo)
        return locked

    def next_ready_with_locks(self, run_id: str) -> tuple[DagNode | None, list[str]]:
        run = self.get_run(run_id)
        if run.paused or run.status != "RUNNING":
            return None, []

        locked = self.locked_repos_for_other_runs(run_id)
        waiting_on: list[str] = []
        status_by_id = {n.id: n.status for n in run.nodes}
        for node in run.nodes:
            if node.status not in READY_STATUSES:
                continue
            deps_done = all(
                status_by_id.get(dep_id) == NodeStatus.DONE
                for dep_id in node.depends_on
            )
            if not deps_done:
                continue
            if node.repo in locked:
                if node.repo not in waiting_on:
                    waiting_on.append(node.repo)
                continue
            return node, waiting_on
        return None, waiting_on

    def next_ready_node(self, run_id: str) -> DagNode | None:
        node, _waiting = self.next_ready_with_locks(run_id)
        return node

    def consume_affected_runs(self) -> list[DagRun]:
        items = list(self._affected_runs)
        self._affected_runs.clear()
        return items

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
        if update.model_id:
            node.model_id = update.model_id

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
            node.regression_verified = True
            node.logs.append(f"[{utc_now_iso()}] Verification passed -> DONE")
            if node.contract_touched:
                self.propagate_contract_invalidation(
                    run, node.repo, source_node_id=node.id
                )
        else:
            node.regression_verified = False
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

    def record_gate_findings(
        self,
        run_id: str,
        node_id: str,
        findings: list[GateFinding],
        quality_gate_passed: bool = True,
        require_reverify: bool = False,
    ) -> DagRun:
        run = self.get_run(run_id)
        node = self.get_node(run_id, node_id)

        normalized: list[GateFinding] = []
        for f in findings:
            copy = f.model_copy(deep=True)
            if not copy.repo or copy.repo == "project":
                copy.repo = node.repo
            normalized.append(copy)

        # Merge by finding id (updates OPEN -> FIXED / FALSE_POSITIVE cleanly).
        by_id = {f.id: f for f in node.gate_findings}
        for f in normalized:
            by_id[f.id] = f
        node.gate_findings = list(by_id.values())

        blocking_open = self._blocking_open_findings(node.gate_findings, node.repo)
        if blocking_open or not quality_gate_passed:
            node.regression_verified = False
            if node.retries + 1 > node.max_retries:
                node.status = NodeStatus.FAILED
                node.logs.append(
                    f"[{utc_now_iso()}] Security/Quality Gate blocked ({len(blocking_open)} open) & max retries reached -> FAILED"
                )
            else:
                node.retries += 1
                node.status = NodeStatus.RETRYING
                node.logs.append(
                    f"[{utc_now_iso()}] Security/Quality Gate open ({len(blocking_open)} blocking) -> RETRYING ({node.retries}/{node.max_retries})"
                )
        elif require_reverify:
            node.status = NodeStatus.VERIFYING
            node.regression_verified = False
            node.logs.append(
                f"[{utc_now_iso()}] Gate fixes applied -> VERIFYING functional regression"
            )
        else:
            fp_count = sum(1 for f in node.gate_findings if f.status == "FALSE_POSITIVE")
            node.logs.append(
                f"[{utc_now_iso()}] Security/Quality Gate passed (false_positives={fp_count})"
            )

        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def _blocking_open_findings(
        self, findings: list[GateFinding], repo: str | None = None
    ) -> list[GateFinding]:
        gates = self.manifest.gates
        repo_cfg = self.manifest.repos.get(repo or "")
        sonar_enabled = repo_cfg.sonar.enabled if repo_cfg else gates.sonar.enabled
        fortify_enabled = repo_cfg.fortify.enabled if repo_cfg else gates.fortify.enabled

        blocking: list[GateFinding] = []
        for f in findings:
            if f.status != "OPEN":
                continue
            sev = f.severity.upper()
            tool = f.tool.lower()
            if "sonar" in tool and gates.sonar.enabled and sonar_enabled:
                if sev in {s.upper() for s in gates.sonar.failOnSeverities}:
                    blocking.append(f)
            elif "fortify" in tool and gates.fortify.enabled and fortify_enabled:
                if sev in {s.upper() for s in gates.fortify.failOnSeverities}:
                    blocking.append(f)
            elif "sonar" not in tool and "fortify" not in tool and gates.standards.enabled:
                if sev in {s.upper() for s in gates.standards.failOnSeverities}:
                    blocking.append(f)
        return blocking

    def list_false_positives(
        self,
        repo: str | None = None,
        tool: str | None = None,
        finding_type: str | None = None,
        q: str | None = None,
    ) -> list[dict]:
        query = (q or "").strip().lower()
        results: list[dict] = []
        for run in self.list_runs():
            for node in run.nodes:
                for f in node.gate_findings:
                    if f.status != "FALSE_POSITIVE":
                        continue
                    f_repo = f.repo or node.repo
                    if repo and repo != "all" and f_repo != repo:
                        continue
                    if tool and tool != "all" and f.tool.lower() != tool.lower():
                        continue
                    if finding_type and finding_type != "all" and f.finding_type.lower() != finding_type.lower():
                        continue
                    if query:
                        haystack = " ".join(
                            [f.rule_id, f.message, f.file, f.url, f.rationale, f.finding_type]
                        ).lower()
                        if query not in haystack:
                            continue
                    results.append(
                        {
                            "run_id": run.id,
                            "node_id": node.id,
                            "node_title": node.title,
                            "repo": f_repo,
                            **f.model_dump(mode="json"),
                        }
                    )
        return results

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

        # Cross-run contract drift detection for parallel active runs.
        for other in self._runs.values():
            if other.id == run.id or other.status != "RUNNING":
                continue
            touches_downstream = any(n.repo in downstream for n in other.nodes)
            if not touches_downstream:
                continue
            msg = (
                f"[{utc_now_iso()}] Cross-run contract drift: run '{run.id}' modified "
                f"'{changed_repo}' ({source_node_id}), which affects downstream repos {sorted(downstream)}."
            )
            if msg not in other.warnings:
                other.warnings.append(msg)
            for other_node in other.nodes:
                if other_node.repo in downstream and other_node.status == NodeStatus.DONE:
                    other_node.status = NodeStatus.INVALIDATED
                    other_node.retries = 0
                    other_node.logs.append(msg)
            self._recompute_run_status(other)
            other.updated_at = utc_now_iso()
            self._persist_run(other)
            if other not in self._affected_runs:
                self._affected_runs.append(other)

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

    def steer_run(
        self,
        run_id: str,
        prompt: str,
        node_id: str | None = None,
        attachments: list[str] | None = None,
        retry_failed: bool = True,
    ) -> tuple[DagRun, str | None]:
        """Inject live steering guidance/attachments into a run and optionally re-queue failed nodes."""
        run = self.get_run(run_id)
        parts = [prompt.strip()] if prompt.strip() else []
        if attachments:
            parts.append(f"Attachments: {', '.join(attachments)}")
        note = " | ".join(parts) or "User steering update"
        run.steering_notes.append(f"[{utc_now_iso()}] {note}")

        target = None
        if node_id:
            target = self.get_node(run_id, node_id)
        else:
            if retry_failed:
                target = next((n for n in run.nodes if n.status == NodeStatus.FAILED), None)
            if target is None:
                target = next(
                    (
                        n
                        for n in run.nodes
                        if n.status
                        in (
                            NodeStatus.RUNNING,
                            NodeStatus.RETRYING,
                            NodeStatus.PENDING,
                            NodeStatus.INVALIDATED,
                            NodeStatus.PAUSED,
                        )
                    ),
                    None,
                )

        if target is not None:
            target.manual_prompt = f"{target.manual_prompt}\n{note}".strip() if target.manual_prompt else note
            target.logs.append(f"[{utc_now_iso()}] Live steering: {note}")
            if target.status == NodeStatus.FAILED and retry_failed:
                target.status = NodeStatus.PENDING
                target.retries = 0
                run.paused = False
                run.status = "RUNNING"
            elif target.status == NodeStatus.PAUSED and retry_failed:
                target.status = NodeStatus.PENDING
                run.paused = False
                run.status = "RUNNING"

        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run, (target.id if target is not None else None)

    def start_run(self, run_id: str) -> DagRun:
        """Transition a PLANNED or PAUSED run into RUNNING so execution can begin."""
        run = self.get_run(run_id)
        run.paused = False
        run.status = "RUNNING"
        self._recompute_run_status(run)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def hold_as_planned(self, run_id: str, reason: str = "") -> DagRun:
        """Park a run back in PLANNED state (e.g. on 429 rate-limit exhaustion) without marking FAILED."""
        run = self.get_run(run_id)
        run.paused = True
        run.status = "PLANNED"
        if reason.strip():
            msg = f"[{utc_now_iso()}] {reason.strip()}"
            if msg not in run.warnings:
                run.warnings.append(msg)
        run.updated_at = utc_now_iso()
        self._persist_run(run)
        return run

    def _recompute_run_status(self, run: DagRun) -> None:
        if run.paused:
            if run.status != "PLANNED":
                run.status = "PAUSED"
            return
        if not run.nodes:
            run.status = "COMPLETED"
            return

        statuses = [n.status for n in run.nodes]
        if all(s == NodeStatus.DONE for s in statuses):
            run.status = "COMPLETED"
        elif any(
            s in READY_STATUSES or s in (NodeStatus.RUNNING, NodeStatus.VERIFYING)
            for s in statuses
        ):
            run.status = "RUNNING"
        elif any(s == NodeStatus.FAILED for s in statuses):
            run.status = "FAILED"
        else:
            run.status = "PAUSED"

    def compute_scorecard(self) -> dict[str, Any]:
        """Compute Software Factory KPIs across runs, models, repos, and recurring errors."""
        runs = self.list_runs()
        status_counts = {"COMPLETED": 0, "FAILED": 0, "RUNNING": 0, "PLANNED": 0, "PAUSED": 0}
        total_in = 0
        total_out = 0
        total_retries = 0
        durations: list[float] = []
        gates_fixed = 0
        gates_open = 0
        gates_fp = 0
        finished_nodes = 0
        first_pass_nodes = 0

        by_model: dict[str, dict[str, Any]] = {}
        by_repo: dict[str, dict[str, Any]] = {}
        error_counts: dict[str, int] = {}

        for run in runs:
            if run.status in status_counts:
                status_counts[run.status] += 1
            if run.status in ("COMPLETED", "FAILED"):
                try:
                    t0 = datetime.fromisoformat(run.created_at)
                    t1 = datetime.fromisoformat(run.updated_at)
                    sec = max(0.0, (t1 - t0).total_seconds())
                    durations.append(sec)
                except Exception:
                    pass

            for node in run.nodes:
                in_tok = int(node.token_usage.get("input", 0))
                out_tok = int(node.token_usage.get("output", 0))
                total_in += in_tok
                total_out += out_tok
                total_retries += node.retries

                is_done = node.status == NodeStatus.DONE
                is_failed = node.status == NodeStatus.FAILED
                if is_done or is_failed:
                    finished_nodes += 1
                    if is_done and node.retries == 0:
                        first_pass_nodes += 1

                model_key = node.model_id or run.planner_model or "untracked"
                m_bucket = by_model.setdefault(
                    model_key,
                    {
                        "model": model_key,
                        "nodes_total": 0,
                        "nodes_done": 0,
                        "nodes_failed": 0,
                        "first_pass": 0,
                        "retries_sum": 0,
                        "total_tokens": 0,
                    },
                )
                m_bucket["nodes_total"] += 1
                m_bucket["nodes_done"] += 1 if is_done else 0
                m_bucket["nodes_failed"] += 1 if is_failed else 0
                m_bucket["first_pass"] += 1 if (is_done and node.retries == 0) else 0
                m_bucket["retries_sum"] += node.retries
                m_bucket["total_tokens"] += in_tok + out_tok

                r_bucket = by_repo.setdefault(
                    node.repo,
                    {
                        "repo": node.repo,
                        "nodes_total": 0,
                        "nodes_done": 0,
                        "nodes_failed": 0,
                        "retries_sum": 0,
                        "total_tokens": 0,
                        "gates_open": 0,
                        "gates_fixed": 0,
                        "gates_fp": 0,
                    },
                )
                r_bucket["nodes_total"] += 1
                r_bucket["nodes_done"] += 1 if is_done else 0
                r_bucket["nodes_failed"] += 1 if is_failed else 0
                r_bucket["retries_sum"] += node.retries
                r_bucket["total_tokens"] += in_tok + out_tok

                for gf in node.gate_findings:
                    if gf.status == "FIXED":
                        gates_fixed += 1
                        r_bucket["gates_fixed"] += 1
                    elif gf.status == "FALSE_POSITIVE":
                        gates_fp += 1
                        r_bucket["gates_fp"] += 1
                    else:
                        gates_open += 1
                        r_bucket["gates_open"] += 1

                for line in node.logs:
                    if "ERROR:" in line:
                        msg = line.split("ERROR:", 1)[1].strip()
                        short_err = re.sub(r"\s+", " ", msg)[:90]
                        if short_err:
                            error_counts[short_err] = error_counts.get(short_err, 0) + 1

        terminal_runs = status_counts["COMPLETED"] + status_counts["FAILED"]
        pass_rate = (
            round((status_counts["COMPLETED"] / terminal_runs) * 100.0, 1)
            if terminal_runs > 0
            else 0.0
        )
        first_pass_rate = (
            round((first_pass_nodes / finished_nodes) * 100.0, 1)
            if finished_nodes > 0
            else 0.0
        )

        model_rows = []
        for m in by_model.values():
            fin = m["nodes_done"] + m["nodes_failed"]
            cnt = m["nodes_total"] or 1
            model_rows.append(
                {
                    "model": m["model"],
                    "nodes_total": m["nodes_total"],
                    "nodes_done": m["nodes_done"],
                    "nodes_failed": m["nodes_failed"],
                    "pass_rate_pct": round((m["nodes_done"] / fin) * 100.0, 1) if fin else 0.0,
                    "first_pass_rate_pct": round((m["first_pass"] / fin) * 100.0, 1) if fin else 0.0,
                    "avg_retries": round(m["retries_sum"] / cnt, 2),
                    "total_tokens": m["total_tokens"],
                }
            )
        model_rows.sort(key=lambda x: (-x["nodes_total"], -x["pass_rate_pct"]))

        repo_rows = []
        for r in by_repo.values():
            fin = r["nodes_done"] + r["nodes_failed"]
            cnt = r["nodes_total"] or 1
            repo_rows.append(
                {
                    "repo": r["repo"],
                    "nodes_total": r["nodes_total"],
                    "nodes_done": r["nodes_done"],
                    "nodes_failed": r["nodes_failed"],
                    "pass_rate_pct": round((r["nodes_done"] / fin) * 100.0, 1) if fin else 0.0,
                    "avg_retries": round(r["retries_sum"] / cnt, 2),
                    "total_tokens": r["total_tokens"],
                    "gates_open": r["gates_open"],
                    "gates_fixed": r["gates_fixed"],
                    "gates_fp": r["gates_fp"],
                }
            )
        repo_rows.sort(key=lambda x: (-x["nodes_total"], x["repo"]))

        top_errors = [
            {"message": msg, "count": cnt}
            for msg, cnt in sorted(error_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        ]

        return {
            "summary": {
                "total_runs": len(runs),
                "completed": status_counts["COMPLETED"],
                "failed": status_counts["FAILED"],
                "running": status_counts["RUNNING"],
                "planned": status_counts["PLANNED"],
                "paused": status_counts["PAUSED"],
                "pass_rate_pct": pass_rate,
                "first_pass_node_rate_pct": first_pass_rate,
                "total_input_tokens": total_in,
                "total_output_tokens": total_out,
                "total_retries": total_retries,
                "avg_duration_sec": round(sum(durations) / len(durations), 1) if durations else 0.0,
                "gates_fixed": gates_fixed,
                "gates_open": gates_open,
                "gates_false_positive": gates_fp,
            },
            "by_model": model_rows,
            "by_repo": repo_rows,
            "top_errors": top_errors,
        }
