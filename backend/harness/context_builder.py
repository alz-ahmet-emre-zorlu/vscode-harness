"""Hierarchical context builder with dynamic repo scopes, skills, libraries, and gate feedback."""

from __future__ import annotations

from pathlib import Path

from .memory import MemoryStore
from .models import ContextBuildResponse, DagNode, Manifest, MemoryScope
from .repo_discovery import find_global_copilot_instructions

CHARS_PER_TOKEN = 4
MAX_SKILL_FILE_CHARS = 6000


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)


class HierarchicalContextBuilder:
    """Assembles scoped prompt context for any node across 1, 2, or N repos."""

    def __init__(
        self,
        manifest: Manifest,
        memory_store: MemoryStore,
        workspace_root: Path | None = None,
    ) -> None:
        self.manifest = manifest
        self.memory_store = memory_store
        self.workspace_root = workspace_root
        self.global_instruction_paths: list[str] = []

    def _target_scope(self, repo: str) -> MemoryScope:
        if repo in self.manifest.repos:
            return repo
        return "project"

    def _resolve_repo_root(self, repo: str) -> Path | None:
        if self.workspace_root is None:
            return None
        cfg = self.manifest.repos.get(repo)
        if cfg is None:
            return self.workspace_root
        p = Path(cfg.path)
        return p if p.is_absolute() else (self.workspace_root / p).resolve()

    def _load_skill_snippets(self, repo: str) -> list[str]:
        snippets: list[str] = []
        seen: set[Path] = set()
        has_local_copilot_instructions = False

        def try_read(base: Path | None, rel_path: str) -> None:
            nonlocal has_local_copilot_instructions
            if base is None:
                return
            candidate = (base / rel_path).resolve()
            if candidate in seen or not candidate.is_file():
                return
            seen.add(candidate)
            if rel_path.endswith("copilot-instructions.md") or rel_path.endswith(".instructions.md"):
                has_local_copilot_instructions = True
            text = candidate.read_text(encoding="utf-8", errors="ignore")[:MAX_SKILL_FILE_CHARS]
            if text.strip():
                snippets.append(f"### Skill: {rel_path}\n{text.strip()}")

        for global_skill in self.manifest.skills:
            try_read(self.workspace_root, global_skill)

        repo_cfg = self.manifest.repos.get(repo)
        if repo_cfg is not None:
            repo_root = self._resolve_repo_root(repo)
            try_read(repo_root, ".github/copilot-instructions.md")
            for repo_skill in repo_cfg.skills:
                try_read(repo_root, repo_skill)
                try_read(self.workspace_root, repo_skill)

        # Fall back to global user-level Copilot instructions if project/repo has none.
        if not has_local_copilot_instructions:
            for gpath in find_global_copilot_instructions(self.global_instruction_paths):
                if gpath in seen:
                    continue
                seen.add(gpath)
                text = gpath.read_text(encoding="utf-8", errors="ignore")[:MAX_SKILL_FILE_CHARS]
                if text.strip():
                    snippets.append(f"### Global Skill: {gpath.name}\n{text.strip()}")

        return snippets

    def build(
        self,
        node: DagNode,
        file_snippets: dict[str, str] | None = None,
        extra_notes: str = "",
        soft_cap_tokens: int | None = None,
        steering_notes: list[str] | None = None,
    ) -> ContextBuildResponse:
        cap = soft_cap_tokens or self.manifest.project.llmLimits.inputSoftCap
        scope = self._target_scope(node.repo)

        project_memories = self.memory_store.list(scope="project")[:15]
        repo_memories = (
            self.memory_store.list(scope=scope)[:20] if scope != "project" else []
        )

        is_global_or_db = node.repo not in self.manifest.repos
        relevant_contracts = [
            c
            for c in self.manifest.contracts
            if is_global_or_db or c.source == node.repo or c.to == node.repo
        ]

        repo_cfg = self.manifest.repos.get(node.repo)
        sections: list[tuple[str, str]] = []

        proj = self.manifest.project
        biz_lines = [
            f"- Project: {proj.name} ({proj.projectType})",
        ]
        if proj.businessDescription.strip():
            biz_lines.append(f"- Business Domain: {proj.businessDescription.strip()}")
        if proj.tags:
            biz_lines.append(f"- High-Level Tags: {', '.join(proj.tags)}")
        if proj.customInstructions.strip():
            biz_lines.append(f"- Custom Guardrails: {proj.customInstructions.strip()}")
        sections.append(("project_profile", "## Project Business Context\n" + "\n".join(biz_lines)))

        sections.append(
            (
                "task",
                (
                    f"## Current Node\n"
                    f"- ID: {node.id}\n"
                    f"- Title: {node.title}\n"
                    f"- Target Repo: {node.repo}\n"
                    f"- Retries: {node.retries}/{node.max_retries}\n"
                    f"- Description: {node.description}\n"
                    + (
                        f"- Manual Override Guidance: {node.manual_prompt}\n"
                        if node.manual_prompt
                        else ""
                    )
                ),
            )
        )

        if steering_notes:
            sections.append(
                (
                    "steering",
                    "## Live User Steering & Attachments\n"
                    + "\n".join(f"- {note}" for note in steering_notes[-10:]),
                )
            )

        if repo_cfg is not None:
            libs = repo_cfg.companyLibraries
            lib_lines: list[str] = []
            if libs.required:
                lib_lines.append(f"- Required Company Libraries: {', '.join(libs.required)}")
            if libs.preferred:
                lib_lines.append(f"- Preferred Libraries: {', '.join(libs.preferred)}")
            if libs.forbidden:
                lib_lines.append(f"- Forbidden Libraries (DO NOT USE): {', '.join(libs.forbidden)}")

            sections.append(
                (
                    "target_repo",
                    (
                        f"## Target Repo Spec ({node.repo})\n"
                        f"- Label: {repo_cfg.label}\n"
                        f"- Stack: {repo_cfg.stack}\n"
                        f"- Entry Points: {', '.join(repo_cfg.entryPoints)}\n"
                        f"- Contract Files: {', '.join(repo_cfg.contractFiles)}\n"
                        f"- Verify Commands: {', '.join(repo_cfg.verifyCommands)}\n"
                        + (f"- Dev URL: {repo_cfg.devUrl}\n" if repo_cfg.devUrl else "")
                        + (f"- Swagger Path: {repo_cfg.swaggerPath}\n" if repo_cfg.swaggerPath else "")
                        + (
                            f"- Extracted Meta: {repo_cfg.extractedMeta}\n"
                            if repo_cfg.extractedMeta
                            else ""
                        )
                        + ("\n".join(lib_lines) + "\n" if lib_lines else "")
                    ),
                )
            )

        # Policy reminder for security & quality gates (respects per-repo enable/disable & scope).
        gates = self.manifest.gates
        sonar_enabled = repo_cfg.sonar.enabled if repo_cfg else gates.sonar.enabled
        fortify_enabled = repo_cfg.fortify.enabled if repo_cfg else gates.fortify.enabled
        sonar_line = (
            f"- Sonar ({repo_cfg.sonar.scope if repo_cfg else 'changed_files_only'}, max {repo_cfg.sonar.maxIssuesPerPass if repo_cfg else 10}/pass"
            + (f", key={repo_cfg.sonar.projectKey}" if repo_cfg and repo_cfg.sonar.projectKey else "")
            + (f", url={repo_cfg.sonar.url}" if repo_cfg and repo_cfg.sonar.url else "")
            + f"): fix {', '.join(gates.sonar.failOnSeverities)} issues & pass Quality Gate; re-verify tests/flow after fixing."
            if sonar_enabled
            else "- Sonar: DISABLED for this repo (skip)."
        )
        fortify_line = (
            f"- Fortify ({repo_cfg.fortify.scope if repo_cfg else 'changed_files_only'}, read-only MCP"
            + (f", url={repo_cfg.fortify.url}" if repo_cfg and repo_cfg.fortify.url else "")
            + f"): fix real {', '.join(gates.fortify.failOnSeverities)} vulnerabilities; if false positive, report rule_id, file/line, url, and rationale without attempting remote dismissal."
            if fortify_enabled
            else "- Fortify: DISABLED for this repo (skip)."
        )
        sections.append(
            (
                "gates_policy",
                (
                    "## Mandatory Quality & Security Gates\n"
                    f"{sonar_line}\n"
                    f"{fortify_line}\n"
                    "- Auto-memory: include any reusable discovery in `learnedMemories`."
                ),
            )
        )

        skill_snippets = self._load_skill_snippets(node.repo)
        if skill_snippets:
            sections.append(("skills", "## Applicable Skills & Guidelines\n" + "\n\n".join(skill_snippets)))

        if relevant_contracts:
            contract_lines = [f"- {c.source} -> {c.to}: {c.description}" for c in relevant_contracts]
            sections.append(("contracts", "## Relevant Contracts\n" + "\n".join(contract_lines)))

        if project_memories:
            mem_lines = [f"- [{m.title}] {m.content}" for m in project_memories]
            sections.append(("project_memory", "## Global Project Memory\n" + "\n".join(mem_lines)))

        if repo_memories:
            rmem_lines = [f"- [{m.title}] {m.content}" for m in repo_memories]
            sections.append(("repo_memory", f"## {node.repo.upper()} Repo Memory\n" + "\n".join(rmem_lines)))

        open_findings = [f for f in node.gate_findings if f.status == "OPEN"]
        if open_findings:
            finding_lines = [
                f"- [{f.tool.upper()} {f.severity}] {f.rule_id} ({f.file}:{f.line or '?'}): {f.message}"
                for f in open_findings
            ]
            sections.append(
                ("gate_findings", "## Open Security / Quality Findings to Resolve\n" + "\n".join(finding_lines))
            )

        if node.verification:
            last_failed = [v for v in node.verification if not v.passed]
            if last_failed:
                v = last_failed[-1]
                sections.append(
                    (
                        "last_error",
                        (
                            f"## Last Verification Failure ({v.command}, exit={v.exit_code})\n"
                            f"STDERR:\n{v.stderr[-4000:]}\n"
                            f"STDOUT:\n{v.stdout[-2000:]}"
                        ),
                    )
                )

        if extra_notes.strip():
            sections.append(("extra_notes", f"## Notes\n{extra_notes.strip()}"))

        if file_snippets:
            snippet_blocks = [
                f"### {path}\n```\n{content}\n```" for path, content in file_snippets.items()
            ]
            sections.append(("files", "## Relevant Files\n" + "\n\n".join(snippet_blocks)))

        assembled_parts: list[str] = []
        used_tokens = 0
        truncated = False
        included_sections: dict[str, int] = {}

        for name, body in sections:
            tokens = estimate_tokens(body)
            if used_tokens + tokens <= cap:
                assembled_parts.append(body)
                used_tokens += tokens
                included_sections[name] = tokens
            else:
                remaining_chars = max(0, (cap - used_tokens) * CHARS_PER_TOKEN)
                truncated = True
                if remaining_chars > 120:
                    clipped = body[: remaining_chars - 32] + "\n...[truncated]"
                    assembled_parts.append(clipped)
                    clip_tokens = estimate_tokens(clipped)
                    used_tokens += clip_tokens
                    included_sections[name] = clip_tokens
                break

        prompt_context = "\n\n".join(assembled_parts)
        return ContextBuildResponse(
            node_id=node.id,
            repo=node.repo,
            estimated_tokens=estimate_tokens(prompt_context),
            soft_cap_tokens=cap,
            truncated=truncated,
            prompt_context=prompt_context,
            sections=included_sections,
        )
