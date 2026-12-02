"""Automatic workspace repository discovery from AGENTS.md, package.json, pom.xml, pyproject.toml."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import (
    CompanyLibraryPolicy,
    DiscoveredRepo,
    DiscoveryResult,
    RepoConfig,
    RepoToolConfig,
)

SKILL_CANDIDATES = (
    "AGENTS.md",
    "CLAUDE.md",
    "DESIGN.md",
    "SKILL.md",
    ".github/copilot-instructions.md",
)


def _find_skills(root: Path) -> list[str]:
    found: list[str] = []
    for rel in SKILL_CANDIDATES:
        if (root / rel).is_file():
            found.append(rel)
    for skill_file in sorted(root.glob("**/SKILL.md"))[:5]:
        rel_str = str(skill_file.relative_to(root))
        if rel_str not in found and "node_modules" not in rel_str and ".venv" not in rel_str:
            found.append(rel_str)
    return found


def _read_agents_hint(root: Path) -> str:
    for candidate in ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md"):
        p = root / candidate
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="ignore")[:2000].lower()
    return ""


def _inspect_package_json(pkg_path: Path) -> tuple[str, list[str], list[str], list[str]]:
    data = json.loads(pkg_path.read_text(encoding="utf-8"))
    deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
    scripts = data.get("scripts", {})

    if "@angular/core" in deps:
        framework = "Angular"
    elif "react" in deps:
        framework = "React"
    elif "vue" in deps:
        framework = "Vue"
    else:
        framework = "Node.js"

    stack = f"{framework} (package.json)"
    verify_cmds: list[str] = []
    if "build" in scripts:
        verify_cmds.append("npm run build")
    if "test" in scripts:
        verify_cmds.append("npm test -- --watch=false" if framework == "Angular" else "npm test")

    # Surface scoped packages (often corporate libraries) as preferred hints.
    scoped = sorted(k for k in deps if k.startswith("@") and not k.startswith("@types/") and not k.startswith("@angular/"))
    evidence = [f"package.json ({framework})"]
    return stack, verify_cmds, scoped[:10], evidence


def _inspect_java(root: Path) -> tuple[str, list[str], list[str], list[str]] | None:
    pom = root / "pom.xml"
    gradle = root / "build.gradle"
    gradle_kts = root / "build.gradle.kts"
    if pom.is_file():
        text = pom.read_text(encoding="utf-8", errors="ignore")
        is_spring = "spring-boot" in text.lower()
        stack = "Java / Spring Boot (pom.xml)" if is_spring else "Java / Maven (pom.xml)"
        cmd = "./mvnw test" if (root / "mvnw").exists() or (root / "mvnw.cmd").exists() else "mvn test"
        libs = ["springdoc-openapi"] if "springdoc" in text.lower() else []
        return stack, [cmd], libs, ["pom.xml"]
    if gradle.is_file() or gradle_kts.is_file():
        cmd = "./gradlew test" if (root / "gradlew").exists() or (root / "gradlew.bat").exists() else "gradle test"
        return "Java / Gradle", [cmd], [], [gradle.name if gradle.is_file() else gradle_kts.name]
    return None


def _inspect_python(root: Path) -> tuple[str, list[str], list[str], list[str]] | None:
    pyproject = root / "pyproject.toml"
    reqs = root / "requirements.txt"
    if not pyproject.is_file() and not reqs.is_file():
        return None
    raw = ""
    evidence: list[str] = []
    if pyproject.is_file():
        raw += pyproject.read_text(encoding="utf-8", errors="ignore").lower()
        evidence.append("pyproject.toml")
    if reqs.is_file():
        raw += "\n" + reqs.read_text(encoding="utf-8", errors="ignore").lower()
        evidence.append("requirements.txt")

    parts = ["Python"]
    for kw, label in (("flask", "Flask"), ("fastapi", "FastAPI"), ("langgraph", "LangGraph"), ("langfuse", "Langfuse")):
        if kw in raw:
            parts.append(label)
    libs = [kw for kw in ("langgraph", "langfuse", "pydantic") if kw in raw]
    return " / ".join(parts), ["pytest"], libs, evidence


def _extract_sonar_properties(root: Path) -> tuple[RepoToolConfig | None, list[str]]:
    prop_file = root / "sonar-project.properties"
    if not prop_file.is_file():
        return None, []
    props: dict[str, str] = {}
    for line in prop_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#") or "=" not in clean:
            continue
        k, _, v = clean.partition("=")
        props[k.strip()] = v.strip()
    return (
        RepoToolConfig(
            enabled=True,
            url=props.get("sonar.host.url", ""),
            projectKey=props.get("sonar.projectKey", ""),
            scope="changed_files_only",
        ),
        ["sonar-project.properties"],
    )


def _extract_spring_meta(root: Path) -> tuple[dict[str, str], str | None, str | None, list[str]]:
    meta: dict[str, str] = {}
    dev_url: str | None = None
    swagger_path: str | None = None
    ev: list[str] = []

    for rel in (
        "src/main/resources/application.yml",
        "src/main/resources/application.yaml",
        "src/main/resources/application.properties",
    ):
        p = root / rel
        if not p.is_file():
            continue
        ev.append(rel)
        text = p.read_text(encoding="utf-8", errors="ignore")
        port_match = re.search(r"(?:server\.port|port)\s*[:=]\s*(\d{2,5})", text)
        if port_match:
            port = port_match.group(1)
            meta["serverPort"] = port
            dev_url = f"http://localhost:{port}"
        name_match = re.search(r"(?:spring\.application\.name|name)\s*[:=]\s*([A-Za-z0-9_.-]+)", text)
        if name_match:
            meta["springAppName"] = name_match.group(1)
        sw_match = re.search(r"springdoc\.api-docs\.path\s*[:=]\s*(\S+)", text)
        if sw_match:
            swagger_path = sw_match.group(1)
        break
    return meta, dev_url, swagger_path, ev


def _extract_angular_port(root: Path) -> tuple[str | None, list[str]]:
    ang = root / "angular.json"
    if not ang.is_file():
        return None, []
    text = ang.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r'"port"\s*:\s*(\d{2,5})', text)
    port = m.group(1) if m else "4200"
    return f"http://localhost:{port}", ["angular.json"]


def _extract_env_keys(root: Path) -> list[str]:
    keys: list[str] = []
    for name in (".env.example", ".env.template"):
        p = root / name
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            clean = line.strip()
            if clean and not clean.startswith("#") and "=" in clean:
                k = clean.partition("=")[0].strip()
                if k and k not in keys:
                    keys.append(k)
    return keys[:25]


def discover_repo(folder_path: Path, workspace_root: Path | None = None) -> DiscoveredRepo:
    root = folder_path.resolve()
    skills = _find_skills(root)
    agents_hint = _read_agents_hint(root)
    evidence: list[str] = list(skills)

    stack = "Unknown"
    verify_cmds: list[str] = []
    preferred_libs: list[str] = []
    suggested_key = re.sub(r"[^a-z0-9_-]+", "-", root.name.lower()).strip("-") or "repo"
    dev_url: str | None = None
    swagger_path: str | None = None
    extracted_meta: dict[str, str] = {}

    pkg = root / "package.json"
    if pkg.is_file():
        stack, verify_cmds, preferred_libs, pkg_ev = _inspect_package_json(pkg)
        evidence.extend(pkg_ev)
        ang_url, ang_ev = _extract_angular_port(root)
        if ang_url:
            dev_url = ang_url
            evidence.extend(ang_ev)
        if "angular" in stack.lower() or "react" in stack.lower() or "vue" in stack.lower():
            suggested_key = "ui"
    elif (java_info := _inspect_java(root)) is not None:
        stack, verify_cmds, preferred_libs, j_ev = java_info
        evidence.extend(j_ev)
        sp_meta, sp_url, sp_swagger, sp_ev = _extract_spring_meta(root)
        extracted_meta.update(sp_meta)
        dev_url = sp_url or dev_url
        swagger_path = sp_swagger or swagger_path
        evidence.extend(sp_ev)
        if "spring" in stack.lower() or "bff" in agents_hint:
            suggested_key = "bff"
    elif (py_info := _inspect_python(root)) is not None:
        stack, verify_cmds, preferred_libs, py_ev = py_info
        evidence.extend(py_ev)
        if "core" in agents_hint or "flask" in stack.lower() or "langgraph" in stack.lower():
            suggested_key = "core"

    sonar_cfg, sonar_ev = _extract_sonar_properties(root)
    evidence.extend(sonar_ev)
    env_keys = _extract_env_keys(root)
    if env_keys:
        extracted_meta["envKeys"] = ", ".join(env_keys)
        evidence.append(".env.example")

    # Allow AGENTS.md explicit role hints to refine suggested_key.
    for role in ("ui", "bff", "core"):
        if re.search(rf"\brole\s*:\s*{role}\b", agents_hint):
            suggested_key = role
            break

    rel_path = str(root)
    if workspace_root is not None:
        try:
            rel_path = str(root.relative_to(workspace_root.resolve())) or "."
        except ValueError:
            rel_path = str(root)

    cfg = RepoConfig(
        label=root.name,
        path=rel_path,
        stack=stack,
        skills=skills,
        companyLibraries=CompanyLibraryPolicy(preferred=preferred_libs),
        verifyCommands=verify_cmds,
        devUrl=dev_url,
        swaggerPath=swagger_path,
        sonar=sonar_cfg or RepoToolConfig(enabled=sonar_cfg is not None),
        extractedMeta=extracted_meta,
    )
    return DiscoveredRepo(suggested_key=suggested_key, config=cfg, evidence=evidence)


IGNORED_DIRS = {
    ".git",
    ".harness",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "out",
    "__pycache__",
    ".idea",
    ".vscode",
}

REPO_MARKER_FILES = (
    "package.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
)


def _is_repo_root(root: Path) -> bool:
    if any((root / m).is_file() for m in REPO_MARKER_FILES):
        return True
    return any(root.glob("*.csproj")) or any(root.glob("*.sln"))


def _is_candidate_child(child: Path) -> bool:
    if child.name.startswith(".") or child.name in IGNORED_DIRS:
        return False
    # Skip vscode-harness itself when scanning a parent folder containing it.
    if (child / "backend" / "harness").is_dir() and (child / "extension").is_dir():
        return False
    if _is_repo_root(child):
        return True
    return any((child / marker).exists() for marker in ("AGENTS.md", "SKILL.md", "DESIGN.md", ".git"))


def discover_workspace_repos(
    paths: list[str],
    workspace_root: Path | None = None,
    scan_children: bool = True,
) -> DiscoveryResult:
    discovered: list[DiscoveredRepo] = []
    seen_keys: dict[str, int] = {}
    seen_paths: set[Path] = set()

    def register(repo_dir: Path) -> None:
        resolved = repo_dir.resolve()
        if resolved in seen_paths:
            return
        seen_paths.add(resolved)
        item = discover_repo(resolved, workspace_root=workspace_root)
        key = item.suggested_key
        if key in seen_keys:
            seen_keys[key] += 1
            item.suggested_key = f"{key}-{seen_keys[key]}"
        else:
            seen_keys[key] = 1
        discovered.append(item)

    for raw in paths:
        p = Path(raw)
        if not p.exists() or not p.is_dir():
            continue
        if _is_repo_root(p) or not scan_children:
            register(p)
        else:
            children = sorted(
                (c for c in p.iterdir() if c.is_dir() and _is_candidate_child(c)),
                key=lambda c: c.name.lower(),
            )
            if children:
                for child in children:
                    register(child)
            else:
                register(p)

    return DiscoveryResult(repos=discovered)
