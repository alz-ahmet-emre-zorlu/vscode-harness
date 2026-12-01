import * as path from "path";
import * as vscode from "vscode";
import { CopilotLlmClient } from "./llmClient";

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

interface NodeExecutionOutput {
  summary?: string;
  contractTouched?: boolean;
  files?: PlannedEditFile[];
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

  async planRun(
    goal: string,
    token: vscode.CancellationToken
  ): Promise<BackendDagRun> {
    const manifest = await this.requestJson<Record<string, unknown>>("/api/manifest");
    const prompt = [
      "You are the planner for a multi-repo autonomous harness.",
      "Decompose the user goal into an ordered DAG JSON object with keys `nodes` and `edges`.",
      "Each node must have: id (short string like n1), title, description, repo (one of: core, bff, ui, db.neo4j, db.postgres, project), depends_on (array of node ids).",
      "Return ONLY valid JSON.",
      "",
      `Manifest summary: ${JSON.stringify(manifest).slice(0, 6000)}`,
      `Goal: ${goal}`,
    ].join("\n");

    let nodes: Array<Record<string, unknown>> = [];
    let edges: Array<Record<string, unknown>> = [];

    try {
      const reply = await this.llm.sendPrompt(prompt, token);
      const parsed = JSON.parse(extractJsonBlock(reply.text)) as {
        nodes?: Array<Record<string, unknown>>;
        edges?: Array<Record<string, unknown>>;
      };
      if (Array.isArray(parsed.nodes) && parsed.nodes.length > 0) {
        nodes = parsed.nodes;
        edges = Array.isArray(parsed.edges) ? parsed.edges : [];
      }
    } catch {
      // Fallback to deterministic Core -> BFF -> UI pipeline if planner output was non-JSON.
      nodes = [
        {
          id: "n1",
          title: "Inspect & update Core Python endpoints",
          description: goal,
          repo: "core",
          depends_on: [],
        },
        {
          id: "n2",
          title: "Update Spring BFF router & Swagger DTOs",
          description: goal,
          repo: "bff",
          depends_on: ["n1"],
        },
        {
          id: "n3",
          title: "Update Angular 22 UI & verify in browser",
          description: goal,
          repo: "ui",
          depends_on: ["n2"],
        },
      ];
    }

    return this.requestJson<BackendDagRun>("/api/runs", {
      method: "POST",
      body: JSON.stringify({ goal, nodes, edges }),
    });
  }

  async executeLoop(
    runId: string,
    stream: vscode.ChatResponseStream,
    token: vscode.CancellationToken
  ): Promise<BackendDagRun> {
    while (!token.isCancellationRequested) {
      const nextResp = await this.requestJson<{
        run_status: string;
        paused: boolean;
        node: BackendDagNode | null;
      }>(`/api/runs/${runId}/next`);

      if (!nextResp.node) {
        const finalRun = await this.requestJson<BackendDagRun>(`/api/runs/${runId}`);
        stream.markdown(
          `\nRun \`${runId}\` stopped with status **${finalRun.status}**.\n`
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

      const ctx = await this.requestJson<{
        prompt_context: string;
        estimated_tokens: number;
      }>(`/api/runs/${runId}/context/${node.id}`, {
        method: "POST",
        body: JSON.stringify({}),
      });

      const execPrompt = [
        ctx.prompt_context,
        "",
        "## Output Format",
        "Return ONLY valid JSON with this structure:",
        '{"summary": "...", "contractTouched": false, "files": [{"path": "relative/path/in/repo", "content": "full file content"}]}',
        "If no file edit is needed, return `files: []`.",
      ].join("\n");

      let reply;
      try {
        reply = await this.llm.sendPrompt(execPrompt, token);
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

      try {
        const parsed = JSON.parse(extractJsonBlock(reply.text)) as NodeExecutionOutput;
        if (parsed.summary) summary = parsed.summary;
        contractTouched = Boolean(parsed.contractTouched);
        if (Array.isArray(parsed.files)) {
          for (const fileEdit of parsed.files) {
            if (fileEdit?.path && typeof fileEdit.content === "string") {
              const applied = await this.applyWorkspaceFile(
                node.repo,
                fileEdit.path,
                fileEdit.content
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

      const afterVerify = await this.requestJson<BackendDagRun>(
        `/api/runs/${runId}/nodes/${node.id}/verify`,
        { method: "POST", body: JSON.stringify({}) }
      );

      const updatedNode = afterVerify.nodes.find((n) => n.id === node.id);
      if (updatedNode?.status === "DONE" && node.repo === "ui") {
        await this.requestJson(
          `/api/browser/inspect?run_id=${encodeURIComponent(runId)}&node_id=${encodeURIComponent(node.id)}`,
          {
            method: "POST",
            body: JSON.stringify({ routes: ["/chat", "/graph", "/admin"], login_first: true }),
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

  private async applyWorkspaceFile(
    repo: string,
    relPath: string,
    content: string
  ): Promise<string | null> {
    const folders = vscode.workspace.workspaceFolders;
    if (!folders || folders.length === 0) {
      return null;
    }

    const matchingFolder =
      folders.find((f) => f.name.toLowerCase() === repo.toLowerCase()) ?? folders[0];
    const rootFs = path.resolve(matchingFolder.uri.fsPath);
    const resolved = path.resolve(rootFs, relPath);

    // Block path traversal outside the target workspace folder.
    if (resolved !== rootFs && !resolved.startsWith(rootFs + path.sep)) {
      throw new Error(`Blocked unsafe file path outside workspace: ${relPath}`);
    }

    const targetUri = vscode.Uri.file(resolved);
    await vscode.workspace.fs.createDirectory(vscode.Uri.file(path.dirname(resolved)));
    await vscode.workspace.fs.writeFile(targetUri, Buffer.from(content, "utf8"));
    return path.relative(rootFs, resolved);
  }
}
