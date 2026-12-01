"""Hierarchical context builder respecting the 200k input / 160k soft cap."""

from __future__ import annotations

from .memory import MemoryStore
from .models import ContextBuildResponse, DagNode, Manifest, MemoryScope

CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)


def _target_scope(repo: str) -> MemoryScope:
    if repo in ("ui", "bff", "core"):
        return repo  # type: ignore[return-value]
    return "project"


class HierarchicalContextBuilder:
    """Assembles scoped prompt context for a single DAG node.

    Keeps global project memory and relevant API/DB contract summaries while
    hiding unrelated repo implementation details to prevent context bloat.
    """

    def __init__(self, manifest: Manifest, memory_store: MemoryStore) -> None:
        self.manifest = manifest
        self.memory_store = memory_store

    def build(
        self,
        node: DagNode,
        file_snippets: dict[str, str] | None = None,
        extra_notes: str = "",
        soft_cap_tokens: int | None = None,
    ) -> ContextBuildResponse:
        cap = soft_cap_tokens or self.manifest.project.llmLimits.inputSoftCap
        scope = _target_scope(node.repo)

        project_memories = self.memory_store.list(scope="project")[:15]
        repo_memories = (
            self.memory_store.list(scope=scope)[:20] if scope != "project" else []
        )

        # Filter contracts to only those touching the node's repo (or all if project/db).
        relevant_contracts = [
            c
            for c in self.manifest.contracts
            if node.repo in ("project", "db.neo4j", "db.postgres")
            or c.source == node.repo
            or c.to == node.repo
        ]

        repo_cfg = self.manifest.repos.get(node.repo)

        sections: list[tuple[str, str]] = []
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

        if repo_cfg is not None:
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
                        + (
                            f"- Swagger Path: {repo_cfg.swaggerPath}\n"
                            if repo_cfg.swaggerPath
                            else ""
                        )
                    ),
                )
            )

        if relevant_contracts:
            contract_lines = [
                f"- {c.source} -> {c.to}: {c.description}" for c in relevant_contracts
            ]
            sections.append(
                ("contracts", "## Relevant Contracts\n" + "\n".join(contract_lines))
            )

        if project_memories:
            mem_lines = [f"- [{m.title}] {m.content}" for m in project_memories]
            sections.append(
                ("project_memory", "## Global Project Memory\n" + "\n".join(mem_lines))
            )

        if repo_memories:
            rmem_lines = [f"- [{m.title}] {m.content}" for m in repo_memories]
            sections.append(
                (
                    "repo_memory",
                    f"## {node.repo.upper()} Repo Memory\n" + "\n".join(rmem_lines),
                )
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
                f"### {path}\n```\n{content}\n```"
                for path, content in file_snippets.items()
            ]
            sections.append(
                ("files", "## Relevant Files\n" + "\n\n".join(snippet_blocks))
            )

        # Assemble within token soft cap, truncating lower-priority sections if needed.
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
