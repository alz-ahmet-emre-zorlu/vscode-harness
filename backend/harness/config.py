"""Configuration and manifest loader."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .models import Manifest

_ENV_REF_RE = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}")


def _load_dotenv_file(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        value = _ENV_REF_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class HarnessSettings:
    workspace_root: Path
    manifest_path: Path
    state_dir: Path
    screenshots_dir: Path
    host: str
    port: int
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: str
    postgres_ro_uri: str
    ui_url: str
    ldap_user: str
    ldap_password: str
    manifest_write_path: Path | None = None


def find_workspace_root() -> Path:
    env_root = os.getenv("HARNESS_WORKSPACE_ROOT")
    if env_root:
        return Path(env_root).resolve()
    cwd = Path.cwd().resolve()
    for candidate in (cwd, cwd.parent, Path(__file__).resolve().parents[2]):
        if (candidate / "architecture.manifest.json").is_file():
            return candidate
    return Path(__file__).resolve().parents[2]


def load_settings(workspace_root: Path | None = None) -> HarnessSettings:
    root = (workspace_root or find_workspace_root()).resolve()
    _load_dotenv_file(root / ".env")

    manifest_env = os.getenv("HARNESS_MANIFEST_PATH", "").strip()
    if manifest_env:
        explicit = Path(manifest_env)
        if not explicit.is_absolute():
            explicit = (root / explicit).resolve()
        manifest_path = explicit
        manifest_write_path = explicit
    else:
        local_manifest = (root / "architecture.manifest.local.json").resolve()
        template_manifest = (root / "architecture.manifest.json").resolve()
        manifest_path = local_manifest if local_manifest.is_file() else template_manifest
        manifest_write_path = local_manifest

    state_dir = root / ".harness"
    screenshots_dir = state_dir / "screenshots"

    return HarnessSettings(
        workspace_root=root,
        manifest_path=manifest_path,
        manifest_write_path=manifest_write_path,
        state_dir=state_dir,
        screenshots_dir=screenshots_dir,
        host=os.getenv("HARNESS_HOST", "127.0.0.1"),
        port=int(os.getenv("HARNESS_PORT", "8765")),
        neo4j_uri=os.getenv("NEO4J_URI", ""),
        neo4j_user=os.getenv("NEO4J_USER", "neo4j"),
        neo4j_password=os.getenv("NEO4J_PASSWORD", ""),
        postgres_ro_uri=os.getenv("POSTGRES_RO_URI", ""),
        ui_url=os.getenv("HARNESS_UI_URL", "http://localhost:4200"),
        ldap_user=os.getenv("HARNESS_LDAP_USER", ""),
        ldap_password=os.getenv("HARNESS_LDAP_PASS", ""),
    )


def load_manifest(manifest_path: Path) -> Manifest:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return Manifest.model_validate(data)
