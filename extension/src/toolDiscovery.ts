import * as path from "path";
import * as vscode from "vscode";

export interface DiscoveredToolInfo {
  name: string;
  description: string;
  tags: readonly string[];
  category: "sonar" | "fortify" | "standards" | "jira" | "other";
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
  if (match(undefined, ["jira", "ticket", "sprint", "backlog", "atlassian"])) return "jira";
  if (hay.includes("issue") && !hay.includes("sonar") && !hay.includes("fortify")) return "jira";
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

const WRITE_TOOL_VERBS = ["create", "update", "comment", "delete", "transition", "edit", "assign", "close", "dismiss"];

export function findJiraIssueTool(): vscode.LanguageModelToolInformation | undefined {
  const rawTools = vscode.lm.tools ?? [];
  const jiraCandidates = rawTools.filter((t) => {
    const hay = `${t.name} ${t.description ?? ""}`.toLowerCase();
    const isJira = hay.includes("jira") || hay.includes("ticket") || hay.includes("atlassian");
    const isWrite = WRITE_TOOL_VERBS.some((v) => t.name.toLowerCase().includes(v));
    return isJira && !isWrite;
  });
  return (
    jiraCandidates.find((t) => /get|fetch|read|view/i.test(t.name) && /issue|ticket/i.test(t.name)) ??
    jiraCandidates.find((t) => /search|jql|find/i.test(t.name)) ??
    jiraCandidates[0]
  );
}

export function buildJiraToolInput(
  tool: vscode.LanguageModelToolInformation,
  issueKey: string
): Record<string, unknown> {
  const schema = (tool.inputSchema ?? {}) as { properties?: Record<string, unknown> };
  const props = schema.properties && typeof schema.properties === "object" ? Object.keys(schema.properties) : [];
  for (const preferred of ["issue_key", "issueKey", "key", "issueIdOrKey", "ticketKey", "id"]) {
    if (props.includes(preferred)) {
      return { [preferred]: issueKey };
    }
  }
  if (props.includes("jql")) {
    return { jql: `key = ${issueKey}` };
  }
  if (props.includes("query")) {
    return { query: issueKey };
  }
  return props.length > 0 ? { [props[0]]: issueKey } : { issue_key: issueKey, key: issueKey };
}

export function findFortifyAuditTools(): vscode.LanguageModelToolInformation[] {
  const rawTools = vscode.lm.tools ?? [];
  return rawTools.filter((t) => {
    const hay = `${t.name} ${t.description ?? ""}`.toLowerCase();
    const isFortify = hay.includes("fortify") || hay.includes("sast") || hay.includes("fod");
    const isWrite = WRITE_TOOL_VERBS.some((v) => t.name.toLowerCase().includes(v));
    return isFortify && !isWrite;
  });
}

function renderToolResultText(result: vscode.LanguageModelToolResult): string {
  const chunks: string[] = [];
  for (const part of result.content ?? []) {
    if (part instanceof vscode.LanguageModelTextPart) {
      chunks.push(part.value);
    } else if (part && typeof part === "object" && "value" in part) {
      const val = (part as { value?: unknown }).value;
      chunks.push(typeof val === "string" ? val : JSON.stringify(val));
    }
  }
  return chunks.join("\n").trim();
}

export async function invokeMcpToolSafe(
  toolName: string,
  input: Record<string, unknown>,
  toolInvocationToken: vscode.ChatParticipantToolToken | undefined,
  token: vscode.CancellationToken,
  timeoutMs = 15000
): Promise<{ ok: boolean; text: string; error?: string }> {
  try {
    const callPromise = Promise.resolve(
      vscode.lm.invokeTool(toolName, { input, toolInvocationToken }, token)
    );
    const timeoutPromise = new Promise<never>((_, reject) => {
      const t = setTimeout(() => reject(new Error(`MCP tool '${toolName}' timed out after ${timeoutMs}ms`)), timeoutMs);
      token.onCancellationRequested(() => clearTimeout(t));
    });
    const res = await Promise.race([callPromise, timeoutPromise]);
    const text = renderToolResultText(res);
    return { ok: true, text };
  } catch (err) {
    return {
      ok: false,
      text: "",
      error: err instanceof Error ? err.message : String(err),
    };
  }
}
