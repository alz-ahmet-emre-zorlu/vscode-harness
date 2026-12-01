"""Verification runner for per-repo build, typecheck, and test gates."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from .models import Manifest, VerificationResult


class Verifier:
    """Runs manifest-configured verification commands inside each repo root."""

    def __init__(self, manifest: Manifest, workspace_root: Path) -> None:
        self.manifest = manifest
        self.workspace_root = workspace_root.resolve()

    def resolve_repo_dir(self, repo: str) -> Path:
        cfg = self.manifest.repos.get(repo)
        if cfg is None:
            return self.workspace_root
        candidate = Path(cfg.path)
        if not candidate.is_absolute():
            candidate = (self.workspace_root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate

    def run_commands(
        self,
        repo: str,
        commands: list[str] | None = None,
        timeout_seconds: int = 180,
    ) -> list[VerificationResult]:
        cfg = self.manifest.repos.get(repo)
        cmds = commands if commands is not None else (cfg.verifyCommands if cfg else [])
        cwd = self.resolve_repo_dir(repo)

        if not cmds:
            return []

        if not cwd.exists():
            return [
                VerificationResult(
                    command=cmds[0],
                    cwd=str(cwd),
                    exit_code=2,
                    stderr=f"Target repo directory does not exist: {cwd}",
                    passed=False,
                )
            ]

        results: list[VerificationResult] = []
        for cmd in cmds:
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(cwd),
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
                duration_ms = int((time.monotonic() - started) * 1000)
                results.append(
                    VerificationResult(
                        command=cmd,
                        cwd=str(cwd),
                        exit_code=proc.returncode,
                        stdout=proc.stdout[-8000:],
                        stderr=proc.stderr[-8000:],
                        duration_ms=duration_ms,
                        passed=proc.returncode == 0,
                    )
                )
                if proc.returncode != 0:
                    break
            except subprocess.TimeoutExpired as exc:
                duration_ms = int((time.monotonic() - started) * 1000)
                results.append(
                    VerificationResult(
                        command=cmd,
                        cwd=str(cwd),
                        exit_code=124,
                        stdout=(exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                        stderr=f"Command timed out after {timeout_seconds}s",
                        duration_ms=duration_ms,
                        passed=False,
                    )
                )
                break
        return results
