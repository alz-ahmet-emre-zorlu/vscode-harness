"""Verification runner for per-repo build, test, and company library policy gates."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from .models import GateFinding, Manifest, VerificationResult


class Verifier:
    """Runs manifest-configured verification commands and library policy checks."""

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

    def check_company_libraries(
        self, repo: str, files_changed: list[str]
    ) -> list[GateFinding]:
        cfg = self.manifest.repos.get(repo)
        if cfg is None or not cfg.companyLibraries.forbidden or not files_changed:
            return []

        repo_dir = self.resolve_repo_dir(repo)
        if not repo_dir.exists():
            return []

        findings: list[GateFinding] = []
        for rel in files_changed:
            target = (repo_dir / rel).resolve()
            if not target.is_file():
                continue
            try:
                target.relative_to(repo_dir)
            except ValueError:
                continue
            content = target.read_text(encoding="utf-8", errors="ignore")
            for forbidden in cfg.companyLibraries.forbidden:
                if forbidden in content:
                    findings.append(
                        GateFinding(
                            repo=repo,
                            tool="standards",
                            source="cli",
                            rule_id="company-library-forbidden",
                            finding_type="library-policy",
                            severity="ERROR",
                            message=f"Forbidden library '{forbidden}' referenced in {rel}",
                            file=rel,
                            status="OPEN",
                        )
                    )
        return findings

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
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_seconds,
                )
                duration_ms = int((time.monotonic() - started) * 1000)
                results.append(
                    VerificationResult(
                        command=cmd,
                        cwd=str(cwd),
                        exit_code=proc.returncode,
                        stdout=(proc.stdout or "")[-8000:],
                        stderr=(proc.stderr or "")[-8000:],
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
            except Exception as exc:
                duration_ms = int((time.monotonic() - started) * 1000)
                results.append(
                    VerificationResult(
                        command=cmd,
                        cwd=str(cwd),
                        exit_code=1,
                        stdout="",
                        stderr=f"Command execution error: {exc}",
                        duration_ms=duration_ms,
                        passed=False,
                    )
                )
                break
        return results
