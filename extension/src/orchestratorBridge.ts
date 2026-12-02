import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import { CopilotLlmClient } from "./llmClient";
import {
  collectWorkspaceDiagnostics,
  discoverActiveLmTools,
  formatToolAndDiagnosticContext,
  GateKeywords,
} from "./toolDiscovery";

export interface BackendDagNode {
  id: string;
  title: string;
  description: string;
  repo: string;
  status: string;
  retries: number;
  max_retries: number;
  depends_on: string[];
}

export interface BackendDagRun {
  id: string;
  goal: string;
  status: string;
  paused: boolean;
  nodes: BackendDagNode[];
}

interface PlannedEditFile {
  path: string;
  content: string;
}

interface LearnedMemoryItem {
  scope?: string;
  title: string;
  content: string;
  tags?: string[];
}

interface ReportedGateFinding {
  id?: string;
  tool: "sonar" | "fortify" | "standards";
  source?: "mcp" | "diagnostics" | "cli";
  rule_id?: string;
  finding_type?: string;
  severity?: string;
  message: string;
  file?: string;
  line?: number;
  url?: string;
  status: "OPEN" | "FIXED" | "FALSE_POSITIVE";
  rationale?: string;
}

interface NodeExecutionOutput {
  summary?: string;
  contractTouched?: boolean;
  files?: PlannedEditFile[];
  learnedMemories?: LearnedMemoryItem[];
  gateFindings?: ReportedGateFinding[];
}

function extractJsonBlock(raw: string): string {
  const fenced = raw.match(/```(?:json)?\s*([\s\S]*?)```/i);
  if (fenced) {
    return fenced[1].trim();
  }
  const start = raw.indexOf("{");
  const end = raw.lastIndexOf("}");
  if (start !== -1 && end > start) {
    return raw.slice(start, end + 1);
  }
  return raw.trim();
}

function asStringList(val: unknown): string[] {
  if (Array.isArray(val)) {
    return val.map((x) => (x == null ? "" : String(x).trim())).filter(Boolean);
  }
  if (typeof val === "string" && val.trim()) {
    return [val.trim()];
  }
  return [];
}

function normalizePlannedDag(
  parsed: Record<string, unknown>,
  repoKeys: string[],
  goal: string
): { nodes: Array<Record<string, unknown>>; edges: Array<Record<string, unknown>> } {
  const rawNodes = Array.isArray(parsed.nodes)
    ? parsed.nodes
    : Array.isArray(parsed.steps)
      ? parsed.steps
      : [];

  const nodes: Array<Record<string, unknown>> = rawNodes
    .filter((n): n is Record<string, unknown> => Boolean(n && typeof n === "object"))
    .map((n, idx) => {
      const id = String(n.id ?? `n${idx + 1}`).trim() || `n${idx + 1}`;
      const title = String(n.title ?? n.name ?? id).trim() || `Step ${idx + 1}`;
      const description = typeof n.description === "string" ? n.description : "";
      const repo =
        typeof n.repo === "string" && n.repo.trim()
          ? n.repo.trim()
          : repoKeys[0] ?? "project";
      const depends_on = asStringList(n.depends_on ?? n.dependsOn ?? n.dependencies);
      return { id, title, description, repo, depends_on };
    });

  const rawEdges = Array.isArray(parsed.edges) ? parsed.edges : [];
  const edges: Array<Record<string, unknown>> = [];
  for (const e of rawEdges) {
    if (Array.isArray(e) && e.length >= 2) {
      const source = String(e[0] ?? "").trim();
      const target = String(e[1] ?? "").trim();
      if (source && target) {
        edges.push({ id: `${source}->${target}`, source, target, label: "" });
      }
      continue;
    }
    if (e && typeof e === "object") {
      const obj = e as Record<string, unknown>;
      const source = String(
        obj.source ?? obj.from ?? obj.from_node ?? obj.src ?? obj.parent ?? ""
      ).trim();
      const target = String(
        obj.target ?? obj.to ?? obj.to_node ?? obj.dst ?? obj.child ?? ""
      ).trim();
      if (source && target) {
        const id =
          typeof obj.id === "string" && obj.id.trim()
            ? obj.id.trim()
            : `${source}->${target}`;
        const label = typeof obj.label === "string" ? obj.label : "";
        edges.push({ id, source, target, label });
      }
    }
  }

  if (nodes.length === 0) {
    nodes.push({ id: "n1", title: "Execute goal", description: goal, repo: repoKeys[0] ?? "project", depends_on: [] });
  }
  return { nodes, edges };
}

export class OrchestratorBridge {
  constructor(
    private readonly backendUrl: string,
    private readonly llm: CopilotLlmClient
  ) {}

  private api(endpoint: string): string {
    return `${this.backendUrl.replace(/\/$/, "")}${endpoint}`;
  }

  async requestJson<T>(endpoint: string, init?: RequestInit): Promise<T> {
    const res = await fetch(this.api(endpoint), {
      headers: { "Content-Type": "application/json" },
      ...init,
    });
    if (!res.ok) {
      const detail = await res.text();
      throw new Error(`Harness API ${endpoint} failed (${res.status}): ${detail}`);
    }
    return (await res.json()) as T;
  }

  async discoverAndApplyWorkspace(): Promise<{
    discovered: Array<{ suggested_key: string; config: Record<string, unknown>; evidence: string[] }>;
  }> {
    const folders = vscode.workspace.workspaceFolders ?? [];
    const paths = folders.map((f) => f.uri.fsPath);
    const res = await this.requestJson<{
      repos: Array<{ suggested_key: string; config: Record<string, unknown>; evidence: string[] }>;
    }>("/api/manifest/discover", {
      method: "POST",
      body: JSON.stringify({ paths }),
    });
    return { discovered: res.repos };
  }

  async bootstrapProjectMemory(): Promise<{
    memories_saved: number;
    repos_scanned: string[];
    sync?: { mode: string; pending_sync: number };
  }> {
    return this.requestJson("/api/memory/bootstrap", {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  async addDependency(payload: {
    key: string;
    label: string;
    role?: string;
    connected_repos: string[];
    contract_description?: string;
  }): Promise<{ databases?: Record<string, unknown>; contracts?: unknown[] }> {
    return this.requestJson("/api/manifest/dependencies", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async discoverDependencies(): Promise<{
    added_databases: string[];
    added_contracts: number;
  }> {
    return this.requestJson("/api/manifest/dependencies/discover", {
      method: "POST",
      body: JSON.stringify({}),
    });
  }

  private collectGlobalInstructionPaths(): string[] {
    const found: string[] = [];
    const seen = new Set<string>();
    const addIfExists = (p: string) => {
      const resolved = path.resolve(p);
      if (seen.has(resolved) || !fs.existsSync(resolved)) return;
      seen.add(resolved);
      found.push(resolved);
    };

    const chatCfg = vscode.workspace.getConfiguration("chat");
    const locs = chatCfg.get<Record<string, boolean> | string[]>("instructionsFilesLocations");
    const folderRoots = (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath);
    const rawPaths: string[] = [];
    if (Array.isArray(locs)) {
      rawPaths.push(...locs);
    } else if (locs && typeof locs === "object") {
      for (const [k, enabled] of Object.entries(locs)) {
        if (enabled) rawPaths.push(k);
      }
    }
    const copilotCfg = vscode.workspace.getConfiguration("github.copilot.chat");
    const codeGen = copilotCfg.get<Array<{ file?: string }>>("codeGeneration.instructions", []);
    if (Array.isArray(codeGen)) {
      for (const item of codeGen) {
        if (item?.file) rawPaths.push(item.file);
      }
    }

    for (const raw of rawPaths) {
      const expanded = raw.startsWith("~") ? path.join(os.homedir(), raw.slice(1)) : raw;
      if (path.isAbsolute(expanded)) {
        addIfExists(expanded);
      } else {
        for (const root of folderRoots) {
          addIfExists(path.join(root, expanded));
        }
      }
    }

    const userDirs = [
      path.join(os.homedir(), ".copilot"),
      path.join(os.homedir(), "Library", "Application Support", "Code", "User"),
      path.join(os.homedir(), ".config", "Code", "User"),
    ];
    if (process.env.APPDATA) {
      userDirs.push(path.join(process.env.APPDATA, "Code", "User"));
      userDirs.push(path.join(process.env.APPDATA, "Code - Insiders", "User"));
    }
    for (const dir of userDirs) {
      addIfExists(path.join(dir, "copilot-instructions.md"));
      const promptsDir = path.join(dir, "prompts");
      if (fs.existsSync(promptsDir) && fs.statSync(promptsDir).isDirectory()) {
        for (const entry of fs.readdirSync(promptsDir)) {
          if (entry.endsWith(".instructions.md")) {
            addIfExists(path.join(promptsDir, entry));
          }
        }
      }
    }
    return found.slice(0, 8);
  }

  async absorbChatHistory(
    history: ReadonlyArray<vscode.ChatRequestTurn | vscode.ChatResponseTurn>,
    focusHint: string,
    token: vscode.CancellationToken,
    preferredModel?: vscode.LanguageModelChat
  ): Promise<{
    memories_saved: number;
    pipelines_created: number;
    dependencies_added?: number;
    contracts_added?: number;
  }> {
    const hint = focusHint.trim();
    if (hint) {
      try {
        const candidateJson = JSON.parse(extractJsonBlock(hint)) as Record<string, unknown>;
        if (candidateJson && typeof candidateJson === "object") {
          if (Array.isArray(candidateJson.requests)) {
            return this.requestJson("/api/history/import", {
              method: "POST",
              body: JSON.stringify({ exported_chat_json: candidateJson }),
            });
          }
          if (
            Array.isArray(candidateJson.memories) ||
            Array.isArray(candidateJson.pipelines) ||
            (candidateJson.databases && typeof candidateJson.databases === "object") ||
            Array.isArray(candidateJson.contracts)
          ) {
            return this.requestJson("/api/history/import", {
              method: "POST",
              body: JSON.stringify({
                memories: Array.isArray(candidateJson.memories) ? candidateJson.memories : [],
                pipelines: Array.isArray(candidateJson.pipelines) ? candidateJson.pipelines : [],
                databases:
                  candidateJson.databases && typeof candidateJson.databases === "object"
                    ? candidateJson.databases
                    : {},
                contracts: Array.isArray(candidateJson.contracts) ? candidateJson.contracts : [],
              }),
            });
          }
        }
      } catch {
        // Not direct JSON; treat as focus hint or inline summary text below.
      }
    }

    const allTurns: string[] = [];
    for (const turn of history) {
      if (turn instanceof vscode.ChatRequestTurn) {
        allTurns.push(`USER: ${turn.prompt}`);
      } else if (turn instanceof vscode.ChatResponseTurn) {
        const chunks: string[] = [];
        for (const part of turn.response) {
          if (part instanceof vscode.ChatResponseMarkdownPart) {
            chunks.push(part.value.value);
          }
        }
        if (chunks.length > 0) {
          allTurns.push(`ASSISTANT: ${chunks.join("\n").slice(0, 2000)}`);
        }
      }
    }

    let selectedTurns = allTurns.slice(-20);
    if (hint) {
      if (allTurns.length === 0) {
        selectedTurns = [`USER: ${hint}`];
      } else {
        const keywords = hint
          .toLowerCase()
          .split(/\s+/)
          .filter((w) => w.length >= 3);
        if (keywords.length > 0) {
          const matched = allTurns.filter((t) =>
            keywords.some((kw) => t.toLowerCase().includes(kw))
          );
          if (matched.length > 0) {
            selectedTurns = matched.slice(-20);
          }
        }
      }
    }

    const transcript = selectedTurns.join("\n\n").slice(-50000);
    if (!transcript.trim()) {
      return { memories_saved: 0, pipelines_created: 0 };
    }

    const manifest = await this.requestJson<{ repos?: Record<string, unknown> }>("/api/manifest");
    const repoKeys = Object.keys(manifest.repos ?? {});
    const prompt = [
      "Analyze the TAIL / FINAL portion of this VS Code Copilot Chat transcript or project summary.",
      hint && allTurns.length > 0
        ? `Focus specifically on topic: ${hint}`
        : "Prioritize architectural decisions, confirmed patterns, conventions, external DB/service dependencies, and remaining actionable tasks.",
      "Extract:",
      "1. `memories`: confirmed architectural decisions, root causes, library rules, or conventions (scope: `project` or one of `" + repoKeys.join(", ") + "`).",
      "2. `pipelines`: actionable remaining tasks or repeatable workflows from the outcome, each with a clear `default_goal` using `[repo:<key>]` / `[group:...]` / `[project]` format.",
      "3. `databases` & `contracts` (optional, include when external stores like DB2/Redis/Kafka/Oracle are mentioned): map external dependencies (`db.<key>`) to the repo key that uses them.",
      "Return ONLY valid JSON: {\"memories\": [{\"scope\": \"project\", \"title\": \"...\", \"content\": \"...\", \"tags\": []}], \"pipelines\": [{\"name\": \"...\", \"description\": \"...\", \"repos\": [], \"default_goal\": \"...\", \"tags\": []}], \"databases\": {}, \"contracts\": []}",
      "",
      transcript,
    ].join("\n");

    let payload: Record<string, unknown> = { transcript };
    try {
      const reply = await this.llm.sendPrompt(prompt, token, preferredModel);
      const parsed = JSON.parse(extractJsonBlock(reply.text)) as {
        memories?: unknown[];
        pipelines?: unknown[];
        databases?: Record<string, unknown>;
        contracts?: unknown[];
      };
      payload = {
        transcript,
        memories: Array.isArray(parsed.memories) ? parsed.memories : [],
        pipelines: Array.isArray(parsed.pipelines) ? parsed.pipelines : [],
        databases: parsed.databases && typeof parsed.databases === "object" ? parsed.databases : {},
        contracts: Array.isArray(parsed.contracts) ? parsed.contracts : [],
      };
    } catch {
      // Fall back to backend deterministic transcript extractor.
      payload = { transcript };
    }

    return this.requestJson("/api/history/import", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }

  async pushDiagnosticsHeartbeat(): Promise<void> {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    let gateKeywords: GateKeywords = {};
    try {
      const manifest = await this.requestJson<{
        gates?: {
          sonar?: { mcpKeywords?: string[] };
          fortify?: { mcpKeywords?: string[] };
          standards?: { mcpKeywords?: string[] };
        };
      }>("/api/manifest");
      gateKeywords = {
        sonar: manifest.gates?.sonar?.mcpKeywords,
        fortify: manifest.gates?.fortify?.mcpKeywords,
        standards: manifest.gates?.standards?.mcpKeywords,
      };
    } catch {
      // Use default keywords if manifest isn't reachable.
    }

    const tools = discoverActiveLmTools(gateKeywords).map((t) => ({
      name: t.name,
      category: t.category,
      description: t.description.slice(0, 160),
    }));

    const modelInfo = await this.llm.getDiagnosticsModelInfo();
    const folders = (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath);
    const globalInstructions = this.collectGlobalInstructionPaths();
    await this.requestJson("/api/diagnostics/vscode", {
      method: "POST",
      body: JSON.stringify({
        extension_version: "0.2.0",
        copilot_model: modelInfo.modelLabel,
        model_source: modelInfo.modelSource,
        available_models: modelInfo.availableModels,
        max_concurrent_requests: Math.min(2, Math.max(1, cfg.get<number>("maxConcurrentRequests", 1))),
        input_token_soft_cap: cfg.get<number>("inputTokenSoftCap", 160000),
        workspace_folders: folders,
        global_instruction_files: globalInstructions,
        discovered_tools: tools,
      }),
    });
  }

  async planRun(
    goal: string,
    token: vscode.CancellationToken,
    preferredModel?: vscode.LanguageModelChat
  ): Promise<BackendDagRun> {
    const manifest = await this.requestJson<{
      repos?: Record<string, { label?: string; stack?: string }>;
    }>("/api/manifest");
    const repoKeys = Object.keys(manifest.repos ?? {});
    const allowedRepos = [...repoKeys, "db.neo4j", "db.postgres", "project"].join(", ");

    const prompt = [
      "You are the planner for a multi-repo autonomous harness.",
      "Decompose the user goal into an ordered DAG JSON object with keys `nodes` and `edges`.",
      `Each node must have: id (short string like n1), title, description, repo (one of: ${allowedRepos}), depends_on (array of node ids).`,
      'Each edge must have: id (e.g. "n1->n2"), source (node id), target (node id).',
      "Return ONLY valid JSON.",
      "",
      `Manifest summary: ${JSON.stringify(manifest).slice(0, 6000)}`,
      `Goal: ${goal}`,
    ].join("\n");

    let nodes: Array<Record<string, unknown>> = [];
    let edges: Array<Record<string, unknown>> = [];

    try {
      const reply = await this.llm.sendPrompt(prompt, token, preferredModel);
      const parsed = JSON.parse(extractJsonBlock(reply.text)) as Record<string, unknown>;
      const normalized = normalizePlannedDag(parsed, repoKeys, goal);
      nodes = normalized.nodes;
      edges = normalized.edges;
    } catch {
      // Fallback: build a pipeline matching whatever repos exist in manifest (1, 2, or N).
      if (repoKeys.length === 0) {
        nodes = [{ id: "n1", title: "Execute goal", description: goal, repo: "project", depends_on: [] }];
      } else {
        nodes = repoKeys.map((key, idx) => ({
          id: `n${idx + 1}`,
          title: `Implement & verify changes in ${key}`,
          description: goal,
          repo: key,
          depends_on: idx === 0 ? [] : [`n${idx}`],
        }));
      }
    }

    return this.requestJson<BackendDagRun>("/api/runs", {
      method: "POST",
      body: JSON.stringify({ goal, nodes, edges }),
    });
  }

  async executeLoop(
    runId: string,
    stream: vscode.ChatResponseStream,
    token: vscode.CancellationToken,
    preferredModel?: vscode.LanguageModelChat
  ): Promise<BackendDagRun> {
    const manifest = await this.requestJson<{
      gates?: {
        sonar?: { mcpKeywords?: string[] };
        fortify?: { mcpKeywords?: string[] };
        standards?: { mcpKeywords?: string[] };
      };
      repos?: Record<string, { path?: string; routes?: string[]; devUrl?: string }>;
    }>("/api/manifest");

    const gateKeywords: GateKeywords = {
      sonar: manifest.gates?.sonar?.mcpKeywords,
      fortify: manifest.gates?.fortify?.mcpKeywords,
      standards: manifest.gates?.standards?.mcpKeywords,
    };

    while (!token.isCancellationRequested) {
      const nextResp = await this.requestJson<{
        run_status: string;
        paused: boolean;
        waiting_on_lock?: boolean;
        locked_repos?: string[];
        node: BackendDagNode | null;
      }>(`/api/runs/${runId}/next`);

      if (!nextResp.node) {
        if (nextResp.waiting_on_lock && !nextResp.paused && nextResp.run_status === "RUNNING") {
          stream.progress(
            `Waiting for repo lock (${(nextResp.locked_repos ?? []).join(", ")}) held by another active run...`
          );
          await new Promise((resolve) => setTimeout(resolve, 1500));
          continue;
        }
        const finalRun = await this.requestJson<BackendDagRun>(`/api/runs/${runId}`);
        stream.markdown(
          `\nRun \`${runId}\` finished with status **${finalRun.status}**.\n`
        );
        return finalRun;
      }

      const node = nextResp.node;
      stream.progress(`[${node.repo}] Running ${node.id}: ${node.title}...`);

      await this.requestJson(`/api/runs/${runId}/nodes/${node.id}/status`, {
        method: "POST",
        body: JSON.stringify({
          status: "RUNNING",
          log: `Starting execution (attempt ${node.retries + 1})`,
        }),
      });

      const repoRoot = this.resolveRepoRootPath(node.repo, manifest.repos);
      const tools = discoverActiveLmTools(gateKeywords);
      const diagnostics = collectWorkspaceDiagnostics(repoRoot);
      const toolNotes = formatToolAndDiagnosticContext(tools, diagnostics);

      const ctx = await this.requestJson<{
        prompt_context: string;
        estimated_tokens: number;
      }>(`/api/runs/${runId}/context/${node.id}`, {
        method: "POST",
        body: JSON.stringify({ extra_notes: toolNotes }),
      });

      const execPrompt = [
        ctx.prompt_context,
        "",
        "## Output Format",
        "Return ONLY valid JSON with this structure:",
        '{"summary": "...", "contractTouched": false, "files": [{"path": "relative/path/in/repo", "content": "full file content"}], "learnedMemories": [{"scope": "repo_or_project", "title": "...", "content": "..."}], "gateFindings": [{"tool": "sonar|fortify|standards", "rule_id": "...", "finding_type": "vulnerability|code-smell|bug", "severity": "MAJOR|CRITICAL|HIGH", "message": "...", "file": "...", "line": 1, "url": "...", "status": "OPEN|FIXED|FALSE_POSITIVE", "rationale": "..."}]}',
        "If no file edit or memory/gate entry is needed, omit or leave arrays empty.",
      ].join("\n");

      let reply;
      try {
        reply = await this.llm.sendPrompt(execPrompt, token, preferredModel);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        await this.requestJson(`/api/runs/${runId}/nodes/${node.id}/status`, {
          method: "POST",
          body: JSON.stringify({ status: "RETRYING", error: msg }),
        });
        continue;
      }

      const changedFiles: string[] = [];
      let contractTouched = false;
      let summary = "Applied changes";
      let learnedMemories: LearnedMemoryItem[] = [];
      let gateFindings: ReportedGateFinding[] = [];

      try {
        const parsed = JSON.parse(extractJsonBlock(reply.text)) as NodeExecutionOutput;
        if (parsed.summary) summary = parsed.summary;
        contractTouched = Boolean(parsed.contractTouched);
        learnedMemories = Array.isArray(parsed.learnedMemories) ? parsed.learnedMemories : [];
        gateFindings = Array.isArray(parsed.gateFindings) ? parsed.gateFindings : [];

        if (Array.isArray(parsed.files)) {
          for (const fileEdit of parsed.files) {
            if (fileEdit?.path && typeof fileEdit.content === "string") {
              const applied = await this.applyWorkspaceFile(
                node.repo,
                fileEdit.path,
                fileEdit.content,
                manifest.repos
              );
              if (applied) {
                changedFiles.push(applied);
              }
            }
          }
        }
      } catch (err) {
        await this.requestJson(`/api/runs/${runId}/nodes/${node.id}/status`, {
          method: "POST",
          body: JSON.stringify({
            status: "RETRYING",
            error: `Invalid JSON output from model: ${err instanceof Error ? err.message : String(err)}`,
            input_tokens: reply.inputTokens,
            output_tokens: reply.outputTokens,
          }),
        });
        continue;
      }

      // Persist auto-extracted memories without extra LLM calls.
      for (const mem of learnedMemories) {
        if (mem?.title && mem?.content) {
          await this.requestJson("/api/memory", {
            method: "POST",
            body: JSON.stringify({
              scope: mem.scope || node.repo,
              title: mem.title,
              content: mem.content,
              tags: mem.tags ?? [node.repo],
              source: "auto",
            }),
          }).catch(() => {});
        }
      }

      await this.requestJson(`/api/runs/${runId}/nodes/${node.id}/status`, {
        method: "POST",
        body: JSON.stringify({
          status: "VERIFYING",
          log: summary,
          files_changed: changedFiles,
          contract_touched: contractTouched,
          input_tokens: reply.inputTokens,
          output_tokens: reply.outputTokens,
        }),
      });

      // Merge any fresh IDE diagnostics (SonarLint/ESLint/Checkstyle) after edits.
      const postEditDiags = collectWorkspaceDiagnostics(repoRoot);
      if (postEditDiags.length > 0 && gateFindings.length === 0) {
        for (const d of postEditDiags.slice(0, 10)) {
          gateFindings.push({
            tool: d.source.toLowerCase().includes("sonar") ? "sonar" : "standards",
            source: "diagnostics",
            rule_id: d.code,
            finding_type: "code-smell",
            severity: d.severity,
            message: d.message,
            file: d.file,
            line: d.line,
            status: "OPEN",
          });
        }
      }

      if (gateFindings.length > 0) {
        const hadFix = gateFindings.some((f) => f.status === "FIXED");
        await this.requestJson(`/api/runs/${runId}/nodes/${node.id}/gates`, {
          method: "POST",
          body: JSON.stringify({
            findings: gateFindings.map((f) => ({ ...f, repo: node.repo })),
            quality_gate_passed: !gateFindings.some(
              (f) => f.status === "OPEN" && f.tool === "sonar"
            ),
            require_reverify: hadFix,
          }),
        });
      }

      const afterVerify = await this.requestJson<BackendDagRun>(
        `/api/runs/${runId}/nodes/${node.id}/verify`,
        { method: "POST", body: JSON.stringify({}) }
      );

      const updatedNode = afterVerify.nodes.find((n) => n.id === node.id);
      const repoMeta = manifest.repos?.[node.repo];
      if (updatedNode?.status === "DONE" && (node.repo === "ui" || repoMeta?.routes?.length)) {
        await this.requestJson(
          `/api/browser/inspect?run_id=${encodeURIComponent(runId)}&node_id=${encodeURIComponent(node.id)}`,
          {
            method: "POST",
            body: JSON.stringify({
              routes: repoMeta?.routes ?? ["/chat", "/graph", "/admin"],
              base_url: repoMeta?.devUrl,
              login_first: true,
            }),
          }
        );
      }

      stream.markdown(
        `- **${node.id}** (\`${node.repo}\`): ${updatedNode?.status ?? "UPDATED"} — ${summary}\n`
      );
    }

    return this.requestJson<BackendDagRun>(`/api/runs/${runId}/pause`, {
      method: "POST",
    });
  }

  private resolveRepoRootPath(
    repo: string,
    manifestRepos?: Record<string, { path?: string }>
  ): string | undefined {
    const folders = vscode.workspace.workspaceFolders ?? [];
    const configuredPath = manifestRepos?.[repo]?.path?.trim();
    if (configuredPath) {
      if (path.isAbsolute(configuredPath) && fs.existsSync(configuredPath)) {
        return path.resolve(configuredPath);
      }
      for (const f of folders) {
        const candidate = path.resolve(f.uri.fsPath, configuredPath);
        if (fs.existsSync(candidate)) {
          return candidate;
        }
      }
    }

    const exact = folders.find((f) => f.name.toLowerCase() === repo.toLowerCase());
    if (exact) {
      return path.resolve(exact.uri.fsPath);
    }

    // Support staying in a parent folder (e.g. C:\Projects with subfolder C:\Projects\ui).
    for (const f of folders) {
      const sub = path.join(f.uri.fsPath, repo);
      if (fs.existsSync(sub) && fs.statSync(sub).isDirectory()) {
        return path.resolve(sub);
      }
    }

    if (folders.length === 1 && repo === "project") {
      return path.resolve(folders[0].uri.fsPath);
    }
    return undefined;
  }

  private async applyWorkspaceFile(
    repo: string,
    relPath: string,
    content: string,
    manifestRepos?: Record<string, { path?: string }>
  ): Promise<string | null> {
    const rootFs = this.resolveRepoRootPath(repo, manifestRepos);
    if (!rootFs) {
      throw new Error(
        `No folder or manifest path matches target repo '${repo}'. Run '@harness /init' or configure its path in the UI Project tab.`
      );
    }

    const resolved = path.resolve(rootFs, relPath);

    if (resolved !== rootFs && !resolved.startsWith(rootFs + path.sep)) {
      throw new Error(`Blocked unsafe file path outside workspace: ${relPath}`);
    }

    const targetUri = vscode.Uri.file(resolved);
    await vscode.workspace.fs.createDirectory(vscode.Uri.file(path.dirname(resolved)));
    await vscode.workspace.fs.writeFile(targetUri, Buffer.from(content, "utf8"));
    return path.relative(rootFs, resolved);
  }
}
