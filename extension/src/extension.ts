import * as vscode from "vscode";
import { GraphPanel } from "./graphPanel";
import { CopilotLlmClient } from "./llmClient";
import { BackendDagRun, OrchestratorBridge } from "./orchestratorBridge";

let activeRunId: string | null = null;

function getBackendUrl(): string {
  return vscode.workspace
    .getConfiguration("vscodeHarness")
    .get<string>("backendUrl", "http://127.0.0.1:8765");
}

export function activate(context: vscode.ExtensionContext): void {
  const llm = new CopilotLlmClient();

  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("vscodeHarness")) {
        llm.refreshConfig();
      }
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.openGraph", () => {
      GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.stopActiveRun", async () => {
      if (!activeRunId) {
        vscode.window.showInformationMessage("No active Harness run to pause.");
        return;
      }
      const bridge = new OrchestratorBridge(getBackendUrl(), llm);
      await bridge.requestJson(`/api/runs/${activeRunId}/pause`, { method: "POST" });
      vscode.window.showInformationMessage(`Paused Harness run ${activeRunId}.`);
    })
  );

  const participant = vscode.chat.createChatParticipant(
    "vscode-harness.participant",
    async (request, _chatContext, stream, token) => {
      const bridge = new OrchestratorBridge(getBackendUrl(), llm);
      const command = request.command ?? "run";
      const prompt = request.prompt.trim();

      try {
        if (command === "stop") {
          if (!activeRunId) {
            stream.markdown("No active run to pause.");
            return;
          }
          await bridge.requestJson(`/api/runs/${activeRunId}/pause`, { method: "POST" });
          stream.markdown(`Paused run \`${activeRunId}\`.`);
          return;
        }

        if (command === "status") {
          const runs = await bridge.requestJson<BackendDagRun[]>("/api/runs");
          if (runs.length === 0) {
            stream.markdown("No runs found.");
            return;
          }
          const latest = runs[0];
          stream.markdown(
            `Latest run \`${latest.id}\`: **${latest.status}** (${latest.nodes.length} nodes) — ${latest.goal}`
          );
          return;
        }

        if (command === "memory") {
          if (prompt.startsWith("add ")) {
            const rest = prompt.slice(4);
            const [scopeRaw, title, ...bodyParts] = rest.split("|").map((s) => s.trim());
            const scope = ["project", "ui", "bff", "core"].includes(scopeRaw)
              ? scopeRaw
              : "project";
            const saved = await bridge.requestJson<{ id: string; scope: string; title: string }>(
              "/api/memory",
              {
                method: "POST",
                body: JSON.stringify({
                  scope,
                  title: title || "Note",
                  content: bodyParts.join(" | ") || rest,
                  tags: [],
                }),
              }
            );
            stream.markdown(`Saved memory \`${saved.id}\` under **${saved.scope}**.`);
            return;
          }

          const scopeQuery = ["project", "ui", "bff", "core"].includes(prompt)
            ? `?scope=${prompt}`
            : "";
          const entries = await bridge.requestJson<
            Array<{ id: string; scope: string; title: string; content: string }>
          >(`/api/memory${scopeQuery}`);
          if (entries.length === 0) {
            stream.markdown(
              "No memory entries found. Add one with `@harness /memory add project | Title | Details`."
            );
            return;
          }
          stream.markdown(
            entries
              .slice(0, 15)
              .map((m) => `- **[${m.scope}] ${m.title}**: ${m.content}`)
              .join("\n")
          );
          return;
        }

        if (command === "browser") {
          const routes = prompt
            ? prompt.split(/\s+/).filter(Boolean)
            : ["/chat", "/graph", "/admin"];
          stream.progress(`Inspecting local UI routes: ${routes.join(", ")}...`);
          const result = await bridge.requestJson<{
            all_ok: boolean;
            results: Array<{
              route: string;
              ok: boolean;
              status_code?: number;
              error?: string;
              console_errors: string[];
            }>;
          }>("/api/browser/inspect", {
            method: "POST",
            body: JSON.stringify({ routes, login_first: true }),
          });
          stream.markdown(
            result.results
              .map(
                (r) =>
                  `- \`${r.route}\`: **${r.ok ? "OK" : "FAIL"}** (HTTP ${r.status_code ?? "-"})${r.error ? ` — ${r.error}` : ""}${r.console_errors.length ? ` | Console errors: ${r.console_errors.length}` : ""}`
              )
              .join("\n")
          );
          return;
        }

        if (!prompt) {
          stream.markdown(
            "Provide a goal, e.g. `@harness /run Improve Angular dependency graph and verify in browser`."
          );
          return;
        }

        GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
        stream.progress("Planning multi-repo DAG via Copilot LM...");
        const run = await bridge.planRun(prompt, token);
        activeRunId = run.id;
        stream.markdown(
          `Created DAG run \`${run.id}\` with **${run.nodes.length}** nodes. Starting autonomous loop...\n\n`
        );
        await bridge.executeLoop(run.id, stream, token);
      } catch (err) {
        stream.markdown(
          `Harness error: ${err instanceof Error ? err.message : String(err)}`
        );
      }
    }
  );

  context.subscriptions.push(participant);
}

export function deactivate(): void {
  activeRunId = null;
}
