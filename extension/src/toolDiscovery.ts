import * as path from "path";
import * as vscode from "vscode";

export interface DiscoveredToolInfo {
  name: string;
  description: string;
  tags: readonly string[];
  category: "sonar" | "fortify" | "standards" | "other";
}

export interface DiagnosticFindingSummary {
  source: string;
  severity: string;
  code: string;
  message: string;
  file: string;
  line: number;
}

export interface GateKeywords {
  sonar?: string[];
  fortify?: string[];
  standards?: string[];
}

function classifyTool(
  name: string,
  description: string,
  keywords: GateKeywords
): DiscoveredToolInfo["category"] {
  const hay = `${name} ${description}`.toLowerCase();
  const match = (list: string[] | undefined, defaults: string[]) =>
    (list && list.length > 0 ? list : defaults).some((kw) => hay.includes(kw.toLowerCase()));

  if (match(keywords.sonar, ["sonar", "sonarqube", "sonarlint"])) return "sonar";
  if (match(keywords.fortify, ["fortify", "sast", "fod"])) return "fortify";
  if (match(keywords.standards, ["lint", "style", "standard", "guideline"])) return "standards";
  return "other";
}

/**
 * Dynamically discovers active VS Code MCP / extension tools via `vscode.lm.tools`.
 */
export function discoverActiveLmTools(keywords: GateKeywords = {}): DiscoveredToolInfo[] {
  const rawTools = (vscode.lm as unknown as {
    tools?: ReadonlyArray<{ name: string; description?: string; tags?: readonly string[] }>;
  }).tools;

  if (!rawTools || rawTools.length === 0) {
    return [];
  }

  return rawTools.map((t) => ({
    name: t.name,
    description: t.description ?? "",
    tags: t.tags ?? [],
    category: classifyTool(t.name, t.description ?? "", keywords),
  }));
}

/**
 * Fallback: collects live IDE diagnostics (SonarLint, ESLint, Checkstyle, Ruff, TypeScript)
 * from `vscode.languages.getDiagnostics()` scoped to `repoRoot`.
 */
export function collectWorkspaceDiagnostics(repoRoot?: string): DiagnosticFindingSummary[] {
  const all = vscode.languages.getDiagnostics();
  const findings: DiagnosticFindingSummary[] = [];
  const normalizedRoot = repoRoot ? path.resolve(repoRoot) : undefined;

  for (const [uri, diags] of all) {
    if (uri.scheme !== "file") continue;
    const fsPath = path.resolve(uri.fsPath);
    if (
      normalizedRoot &&
      fsPath !== normalizedRoot &&
      !fsPath.startsWith(normalizedRoot + path.sep)
    ) {
      continue;
    }

    for (const d of diags) {
      if (d.severity > vscode.DiagnosticSeverity.Warning) continue;
      const sev =
        d.severity === vscode.DiagnosticSeverity.Error ? "MAJOR" : "MINOR";
      const code =
        typeof d.code === "object" && d.code !== null
          ? String(d.code.value)
          : d.code !== undefined
          ? String(d.code)
          : "";
      findings.push({
        source: d.source ?? "vscode-diagnostics",
        severity: sev,
        code,
        message: d.message,
        file: normalizedRoot ? path.relative(normalizedRoot, fsPath) : fsPath,
        line: d.range.start.line + 1,
      });
      if (findings.length >= 40) return findings;
    }
  }
  return findings;
}

export function formatToolAndDiagnosticContext(
  tools: DiscoveredToolInfo[],
  diagnostics: DiagnosticFindingSummary[]
): string {
  const gateTools = tools.filter((t) => t.category !== "other");
  const lines: string[] = ["## Active VS Code MCP Tools & IDE Diagnostics"];

  if (gateTools.length > 0) {
    lines.push("Discovered MCP/Extension Gate Tools:");
    for (const t of gateTools) {
      lines.push(`- [${t.category}] ${t.name}: ${t.description}`);
    }
  } else {
    lines.push(
      "- No Sonar/Fortify MCP tools registered in `vscode.lm.tools`; using IDE Diagnostics + CLI fallback."
    );
  }

  if (diagnostics.length > 0) {
    lines.push("Current IDE Diagnostics (SonarLint/Linter fallback):");
    for (const d of diagnostics.slice(0, 20)) {
      lines.push(`- [${d.source} ${d.severity}] ${d.code} (${d.file}:${d.line}): ${d.message}`);
    }
  }

  return lines.join("\n");
}
