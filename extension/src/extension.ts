import * as vscode from "vscode";
import { GraphPanel } from "./graphPanel";
import { CopilotLlmClient } from "./llmClient";
import {
  BackendDagRun,
  ChatReferenceBundle,
  extractChatReferences,
  OrchestratorBridge,
} from "./orchestratorBridge";
import {
  buildJiraToolInput,
  collectWorkspaceDiagnostics,
  findFortifyAuditTools,
  findJiraIssueTool,
  invokeMcpToolSafe,
} from "./toolDiscovery";

const activeRuns = new Map<string, { id: string; goal: string }>();
let lastUiTaskNotificationId: string | null = null;

function getBackendUrl(): string {
  return vscode.workspace
    .getConfiguration("vscodeHarness")
    .get<string>("backendUrl", "http://127.0.0.1:8765");
}

function getMaxConcurrent(): number {
  const raw = vscode.workspace
    .getConfiguration("vscodeHarness")
    .get<number>("maxConcurrentRequests", 1);
  return Math.min(2, Math.max(1, raw));
}

export function activate(context: vscode.ExtensionContext): void {
  const extVersion = String(context.extension.packageJSON?.version ?? "0.3.5");
  const llm = new CopilotLlmClient(context.globalState);
  const makeBridge = () => new OrchestratorBridge(getBackendUrl(), llm, extVersion);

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
    vscode.commands.registerCommand(
      "vscode-harness.openLocalUiInSimpleBrowser",
      async (targetUrl?: string) => {
        let url = targetUrl;
        if (!url) {
          const input = await vscode.window.showInputBox({
            prompt: "Local UI URL to open inside VS Code",
            value: "http://localhost:4200",
          });
          if (!input) return;
          url = input;
        }
        await vscode.commands.executeCommand("simpleBrowser.show", url);
      }
    )
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.stopActiveRun", async () => {
      if (activeRuns.size === 0) {
        vscode.window.showInformationMessage("No active Harness run to pause.");
        return;
      }
      const bridge = makeBridge();
      let targetId: string | undefined;
      if (activeRuns.size === 1) {
        targetId = activeRuns.keys().next().value;
      } else {
        const picked = await vscode.window.showQuickPick(
          Array.from(activeRuns.values()).map((r) => ({
            label: r.id,
            description: r.goal,
          })),
          { placeHolder: "Select active Harness run to pause" }
        );
        targetId = picked?.label;
      }
      if (!targetId) return;
      await bridge.requestJson(`/api/runs/${targetId}/pause`, { method: "POST" });
      vscode.window.showInformationMessage(`Paused Harness run ${targetId}.`);
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.syncDiagnostics", async () => {
      const bridge = makeBridge();
      await bridge.pushDiagnosticsHeartbeat();
      vscode.window.showInformationMessage("Harness diagnostics refreshed to backend.");
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.selectModel", async () => {
      const models = await llm.listAvailableModels();
      const items: Array<{ label: string; description: string; detail: string; modelId: string }> = [
        {
          label: "$(sparkle) Auto (Follow Copilot Chat Picker)",
          description: "Clears pinnedModelId",
          detail: "Uses whichever model you pick in the VS Code Chat dropdown (including custom models).",
          modelId: "",
        },
        ...models.map((m) => ({
          label: m.name || m.id,
          description: `${m.vendor} · ${m.family || m.id}`,
          detail: `Pin exact model ID: ${m.id}`,
          modelId: m.id,
        })),
      ];
      const picked = await vscode.window.showQuickPick(items, {
        placeHolder: "Select model policy for VS Code Harness",
      });
      if (!picked) return;
      await vscode.workspace
        .getConfiguration("vscodeHarness")
        .update("pinnedModelId", picked.modelId, vscode.ConfigurationTarget.Global);
      const bridge = makeBridge();
      await bridge.pushDiagnosticsHeartbeat().catch(() => {});
      vscode.window.showInformationMessage(
        picked.modelId
          ? `Harness pinned model: ${picked.label}`
          : "Harness model set to Auto (Follow Copilot Chat Picker)."
      );
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("vscode-harness.selectWorkerModel", async () => {
      const models = await llm.listAvailableModels();
      const items: Array<{ label: string; description: string; detail: string; modelId: string }> = [
        {
          label: "$(sparkle) Auto (Use Planner / Chat Picker Model)",
          description: "Clears workerModelId",
          detail: "Uses the same model as planning unless pinnedModelId is set.",
          modelId: "",
        },
        ...models.map((m) => ({
          label: m.name || m.id,
          description: `${m.vendor} · ${m.family || m.id}`,
          detail: `Use as worker model for execution & queued tasks: ${m.id}`,
          modelId: m.id,
        })),
      ];
      const picked = await vscode.window.showQuickPick(items, {
        placeHolder: "Select Worker Model for Execution / Queued Work (e.g. gpt-6 luna)",
      });
      if (!picked) return;
      await vscode.workspace
        .getConfiguration("vscodeHarness")
        .update("workerModelId", picked.modelId, vscode.ConfigurationTarget.Global);
      vscode.window.showInformationMessage(
        picked.modelId
          ? `Harness worker model: ${picked.label}`
          : "Harness worker model reset to Auto."
      );
    })
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      "vscode-harness.handoffRunToAgent",
      async (runId?: string) => {
        const bridge = makeBridge();
        let targetId = runId;
        if (!targetId) {
          const runs = await bridge.requestJson<BackendDagRun[]>("/api/runs");
          targetId = runs.find((r) => r.status === "PLANNED" || r.status === "PAUSED")?.id ?? runs[0]?.id;
        }
        if (!targetId) {
          vscode.window.showWarningMessage("No Harness run found to hand off.");
          return;
        }
        const handoff = await bridge.getHandoffPrompt(targetId);
        await vscode.commands.executeCommand("workbench.action.chat.open", {
          query: handoff.prompt,
          isPartialQuery: false,
        });
        vscode.window.showInformationMessage(
          `Opened Copilot Chat with Handoff prompt for run ${targetId}. Select Agent / gpt-6 luna (Medium) and press Send.`
        );
      }
    )
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      "vscode-harness.queuePlannedRun",
      async (runId?: string, goal?: string) => {
        const bridge = makeBridge();
        if (!runId || !goal) {
          vscode.window.showWarningMessage("Missing runId or goal for FIFO queue.");
          return;
        }
        await bridge.enqueueTask(goal, "chat", runId);
        vscode.window.showInformationMessage(`Queued PLANNED run ${runId} in FIFO queue.`);
      }
    )
  );

  const sendHeartbeat = () => {
    const bridge = new OrchestratorBridge(getBackendUrl(), llm);
    bridge.pushDiagnosticsHeartbeat().catch(() => {});
  };
  sendHeartbeat();
  const hbHandle = setInterval(sendHeartbeat, 30000);
  context.subscriptions.push({ dispose: () => clearInterval(hbHandle) });

  // Listen for tasks queued from the Graph UI and prompt user in VS Code to launch via @harness.
  const pollHandle = setInterval(async () => {
    try {
      const bridge = makeBridge();
      const queue = await bridge.requestJson<
        Array<{ id: string; goal: string; status: string }>
      >("/api/tasks/queue");
      const latest = queue.filter((t) => t.status === "QUEUED").pop();
      if (latest && latest.id !== lastUiTaskNotificationId) {
        lastUiTaskNotificationId = latest.id;
        const choice = await vscode.window.showInformationMessage(
          `Harness UI queued task: "${latest.goal}"`,
          "Run in Copilot Chat"
        );
        if (choice === "Run in Copilot Chat") {
          await vscode.commands.executeCommand("workbench.action.chat.open", {
            query: `@harness /run ${latest.goal}`,
          });
        }
      }
    } catch {
      // Backend offline; ignore quietly.
    }
  }, 5000);
  context.subscriptions.push({ dispose: () => clearInterval(pollHandle) });

  const participant = vscode.chat.createChatParticipant(
    "vscode-harness.participant",
    async (request, chatContext, stream, token) => {
      const bridge = makeBridge();
      const command = request.command;
      const prompt = request.prompt.trim();

      if (request.model) {
        const changed = llm.recordChatModel(request.model);
        if (changed) {
          bridge.pushDiagnosticsHeartbeat().catch(() => {});
        }
        stream.markdown(
          `> _Model: **${request.model.name || request.model.id}** (\`${request.model.vendor}/${request.model.id}\`)_\n\n`
        );
      }

      const refs: ChatReferenceBundle = await extractChatReferences(request.references);

      const showPlannedOptions = (run: BackendDagRun, reason: string) => {
        const stepsList = run.nodes
          .map((n, i) => `${i + 1}. \`${n.repo}\` — **${n.title}** (\`${n.id}\`)`)
          .join("\n");
        stream.markdown(
          `📋 Plan hazır (\`${run.id}\` · **${run.status}**) — ${reason}\n\n${stepsList}\n\n` +
            "Aşağıdan başka bir **Copilot Agent**'a (ör. `gpt-6 luna`) handoff yapabilir veya **Harness FIFO Kuyruğu**na alabilirsiniz:\n"
        );
        stream.button({
          command: "vscode-harness.handoffRunToAgent",
          title: "🤝 Copilot Agent'a Handoff Yap",
          arguments: [run.id],
        });
        stream.button({
          command: "vscode-harness.queuePlannedRun",
          title: "📥 Harness FIFO Kuyruğuna At",
          arguments: [run.id, run.goal],
        });
      };

      const executeAndDrainQueue = async (
        runGoal: string,
        runRefs: ChatReferenceBundle,
        existingPlannedRun?: BackendDagRun
      ): Promise<void> => {
        const planned =
          existingPlannedRun ??
          (await bridge.planRun(
            runGoal,
            token,
            request.model,
            runRefs.textNotes,
            runRefs.imageParts,
            "PLANNED",
            (waitMsg) => stream.progress(waitMsg)
          ));
        const run = await bridge.startRun(planned.id);
        activeRuns.set(run.id, { id: run.id, goal: run.goal });
        stream.markdown(
          `Started DAG run \`${run.id}\` (**PLANNED → RUNNING**, ${run.nodes.length} nodes` +
            (runRefs.imageParts.length > 0 ? `, **${runRefs.imageParts.length}** image attached` : "") +
            ").\n\n"
        );
        try {
          await bridge.executeLoop(run.id, stream, token, request.model);
        } finally {
          activeRuns.delete(run.id);
        }

        // Automatically drain queued FIFO tasks while within concurrency limit and not cancelled.
        while (!token.isCancellationRequested && activeRuns.size < getMaxConcurrent()) {
          const queue = await bridge.listQueue().catch(() => []);
          const nextQueued = queue.find((t) => t.status === "QUEUED");
          if (!nextQueued) break;

          await bridge.claimTask(nextQueued.id, nextQueued.run_id ?? undefined);
          stream.markdown(
            `\n---\n**Queue FIFO:** Sıradaki görev başlatılıyor (\`${nextQueued.id}\`): ${nextQueued.goal}\n`
          );
          let queuedRunId = nextQueued.run_id ?? undefined;
          try {
            const qRun = queuedRunId
              ? await bridge.startRun(queuedRunId)
              : await bridge.startRun(
                  (
                    await bridge.planRun(
                      nextQueued.goal,
                      token,
                      request.model,
                      undefined,
                      undefined,
                      "PLANNED",
                      (w) => stream.progress(w)
                    )
                  ).id
                );
            queuedRunId = qRun.id;
            activeRuns.set(qRun.id, { id: qRun.id, goal: qRun.goal });
            await bridge.claimTask(nextQueued.id, qRun.id);
            const finished = await bridge.executeLoop(qRun.id, stream, token, request.model);
            if (finished.status === "PLANNED") {
              // Held back to PLANNED/queue on 429 — stop draining this turn.
              break;
            }
            await bridge.completeTask(
              nextQueued.id,
              finished.status === "COMPLETED" ? "DONE" : "FAILED",
              qRun.id
            );
          } catch {
            await bridge.completeTask(nextQueued.id, "FAILED", queuedRunId);
          } finally {
            if (queuedRunId) {
              activeRuns.delete(queuedRunId);
            }
          }
        }
      };

      try {
        if (command === "queue") {
          if (!prompt) {
            const items = await bridge.listQueue();
            if (items.length === 0) {
              stream.markdown("Görev kuyruğu boş. Eklemek için: `@harness /queue <görev>`");
            } else {
              stream.markdown(
                items
                  .map((q) => `- \`${q.id}\` [**${q.status}**]: ${q.goal}`)
                  .join("\n")
              );
            }
            return;
          }
          const created = await bridge.enqueueTask(prompt, "chat");
          stream.markdown(
            `Görev kuyruğa eklendi (\`${created.id}\`): **${created.goal}**. Aktif koşu bitince otomatik sıradan çalıştırılacak.`
          );
          return;
        }

        const shouldAutoSteer = !command && activeRuns.size > 0;
        if (command === "steer" || shouldAutoSteer) {
          let targetRunId = activeRuns.keys().next().value as string | undefined;
          if (!targetRunId) {
            const recent = await bridge.requestJson<BackendDagRun[]>("/api/runs");
            const candidate =
              recent.find((r) => r.status === "RUNNING" || r.status === "FAILED" || r.status === "PAUSED") ??
              recent[0];
            targetRunId = candidate?.id;
          }
          if (!targetRunId) {
            stream.markdown("Yönlendirilecek aktif veya geçmiş bir koşu bulunamadı.");
            return;
          }
          const guidance = [prompt, refs.textNotes].filter(Boolean).join("\n\n") || "Apply attached context";
          if (refs.imageParts.length > 0) {
            bridge.attachRunImages(targetRunId, refs.imageParts);
          }
          const steered = await bridge.steerRun(targetRunId, guidance, refs.labels, true);
          const alreadyLooping = activeRuns.has(targetRunId);
          stream.markdown(
            `Canlı yönlendirme (\`${targetRunId}\`${steered.target_node_id ? ` · node \`${steered.target_node_id}\`` : ""}) eklendi` +
              (refs.imageParts.length > 0 ? ` (**${refs.imageParts.length}** görsel ekli)` : "") +
              ".\n"
          );
          if (!alreadyLooping && steered.run.status === "RUNNING") {
            GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
            activeRuns.set(targetRunId, { id: targetRunId, goal: steered.run.goal });
            try {
              await bridge.executeLoop(targetRunId, stream, token, request.model);
            } finally {
              activeRuns.delete(targetRunId);
            }
          }
          return;
        }
        if (command === "absorb") {
          const mode = prompt.toLowerCase();
          if (["project", "repos", "agents", "bootstrap"].includes(mode)) {
            stream.progress("Scanning configured repos (AGENTS.md, DESIGN.md, SKILL.md, manifests) -> Neo4j...");
            const res = await bridge.bootstrapProjectMemory();
            stream.markdown(
              `Proje dokümanları tarandı: **${res.memories_saved}** hafıza kaydı oluşturuldu (**${res.repos_scanned.join(", ") || "project"}**). Mod: \`${res.sync?.mode ?? "unknown"}\` (pending: ${res.sync?.pending_sync ?? 0}).`
            );
            return;
          }

          if (chatContext.history.length === 0 && !prompt) {
            stream.markdown(
              [
                "Hafıza/Pipeline içe aktarmak için 3 yöntemden birini kullanın:",
                "- `@harness /absorb project` — Manifestteki tüm repoların `AGENTS.md`, `DESIGN.md`, `SKILL.md`, `README.md` ve stack bilgilerini tarayıp doğrudan Neo4j'e yazar.",
                "- `@harness /absorb <Copilot özeti veya JSON>` — Copilot Chat'ten aldığınız özeti ya da `{ \"memories\": [...], \"pipelines\": [...], \"databases\": {...}, \"contracts\": [...] }` JSON'unu doğrudan absorb eder.",
                "- Mevcut bir Copilot sohbetinin en altına `@harness /absorb` yazarak o sohbeti özetleyip Neo4j + Pipelines'a aktarır (veya Graph UI -> **Pipelines** içinden JSON import yapabilirsiniz).",
              ].join("\n")
            );
            return;
          }
          stream.progress("Analyzing summary / chat history -> Neo4j memories & Pipelines...");
          const res = await bridge.absorbChatHistory(chatContext.history, prompt, token, request.model);
          stream.markdown(
            `İşlem tamamlandı: **${res.memories_saved}** hafıza kaydı (Neo4j/JSON), **${res.pipelines_created}** Pipeline` +
              (res.dependencies_added || res.contracts_added
                ? `, **${res.dependencies_added ?? 0}** bağımlılık ve **${res.contracts_added ?? 0}** kontrat`
                : "") +
              " oluşturuldu."
          );
          return;
        }

        if (command === "init") {
          const lowerPrompt = prompt.toLowerCase();
          if (lowerPrompt === "dep scan" || lowerPrompt === "deps scan" || lowerPrompt === "dependencies") {
            stream.progress("Scanning configured repos (AGENTS.md, requirements, configs) for external dependencies...");
            const res = await bridge.discoverDependencies();
            stream.markdown(
              res.added_databases.length > 0 || res.added_contracts > 0
                ? `Yeni bağımlılıklar eklendi: **${res.added_databases.join(", ") || "-"}** (${res.added_contracts} kontrat -> \`architecture.manifest.local.json\`).`
                : "Yeni dış bağımlılık bulunamadı (mevcut tüm tespit edilen bağımlılıklar zaten manifestte)."
            );
            return;
          }
          if (lowerPrompt.startsWith("dep add ")) {
            const rawSpec = prompt.slice(8).trim();
            const [depKey, depLabel, targetRepo, desc] = rawSpec.split("|").map((s) => s.trim());
            if (!depKey || !targetRepo) {
              stream.markdown(
                "Kullanım: `@harness /init dep add <key> | <Label> | <repo_key> | <açıklama>`\nÖrnek: `@harness /init dep add db2 | IBM DB2 (AS400) | as400-mcp | DB2 SQL queries`"
              );
              return;
            }
            await bridge.addDependency({
              key: depKey,
              label: depLabel || depKey.toUpperCase(),
              role: desc || `${depLabel || depKey} integration`,
              connected_repos: targetRepo.split(/[,\s+]+/).filter(Boolean),
              contract_description: desc || `${depLabel || depKey} connection`,
            });
            stream.markdown(
              `Bağımlılık kaydedildi: \`db.${depKey}\` -> \`${targetRepo}\` (\`architecture.manifest.local.json\`).`
            );
            return;
          }
          stream.progress("Scanning workspace / parent folders for repositories...");
          const { discovered } = await bridge.discoverAndApplyWorkspace();
          if (discovered.length === 0) {
            stream.markdown("No candidate repositories detected in open workspace folders.");
            return;
          }

          if (prompt.toLowerCase().startsWith("apply")) {
            const rawArgs = prompt.slice(5).trim();
            const reposPayload: Record<string, Record<string, unknown>> = {};

            if (!rawArgs) {
              for (const item of discovered) {
                reposPayload[item.suggested_key] = item.config;
              }
            } else {
              const tokens = rawArgs.split(/\s+/).filter(Boolean);
              for (const tok of tokens) {
                const [selector, customKey] = tok.includes("=")
                  ? tok.split("=", 2)
                  : [tok, ""];
                const match = discovered.find(
                  (d) =>
                    String(d.config.label ?? "").toLowerCase() === selector.toLowerCase() ||
                    d.suggested_key.toLowerCase() === selector.toLowerCase()
                );
                if (match) {
                  const targetKey = customKey.trim() || match.suggested_key;
                  reposPayload[targetKey] = match.config;
                }
              }
            }

            const appliedKeys = Object.keys(reposPayload);
            if (appliedKeys.length === 0) {
              stream.markdown(
                "No discovered repositories matched your selection. Run `@harness /init` to list candidates."
              );
              return;
            }

            await bridge.requestJson("/api/manifest/apply", {
              method: "POST",
              body: JSON.stringify({ repos: reposPayload, replace_existing: true }),
            });
            stream.markdown(
              `Saved **${appliedKeys.length}** repo(s) to \`architecture.manifest.local.json\`: ${appliedKeys
                .map((k) => `\`${k}\``)
                .join(", ")}.`
            );
            return;
          }

          const lines = discovered.map(
            (d) =>
              `- **\`${String(d.config.label ?? d.suggested_key)}\`** -> suggested key \`${d.suggested_key}\` (${String(d.config.stack ?? "")}) — path: \`${String(d.config.path ?? "")}\``
          );
          stream.markdown(
            `Detected **${discovered.length}** candidate repo(s):\n${lines.join("\n")}\n\n` +
              `To include all: \`@harness /init apply\`\n` +
              `To pick specific folders/tags (e.g. when multiple projects share a parent folder): \`@harness /init apply folderA=ui folderB=bff\` — or select them in the Graph UI **Project** tab.`
          );
          return;
        }

        if (command === "stop") {
          if (activeRuns.size === 0 && !prompt) {
            stream.markdown("No active run to pause.");
            return;
          }
          if (prompt.toLowerCase() === "all") {
            const ids = Array.from(activeRuns.keys());
            for (const id of ids) {
              await bridge.requestJson(`/api/runs/${id}/pause`, { method: "POST" });
            }
            stream.markdown(`Paused ${ids.length} run(s): ${ids.map((id) => `\`${id}\``).join(", ")}.`);
            return;
          }
          if (prompt) {
            await bridge.requestJson(`/api/runs/${prompt}/pause`, { method: "POST" });
            stream.markdown(`Paused run \`${prompt}\`.`);
            return;
          }
          if (activeRuns.size === 1) {
            const onlyId = activeRuns.keys().next().value as string;
            await bridge.requestJson(`/api/runs/${onlyId}/pause`, { method: "POST" });
            stream.markdown(`Paused run \`${onlyId}\`.`);
            return;
          }
          const list = Array.from(activeRuns.values())
            .map((r) => `- \`${r.id}\`: ${r.goal}`)
            .join("\n");
          stream.markdown(
            `Multiple runs active. Specify \`@harness /stop <runId>\` or \`@harness /stop all\`:\n${list}`
          );
          return;
        }

        if (command === "status") {
          if (activeRuns.size > 0) {
            const activeLines = Array.from(activeRuns.values()).map(
              (r) => `- \`${r.id}\` (**RUNNING**): ${r.goal}`
            );
            stream.markdown(`Active runs (${activeRuns.size}):\n${activeLines.join("\n")}`);
            return;
          }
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
            const scope = scopeRaw || "project";
            const saved = await bridge.requestJson<{ id: string; scope: string; title: string }>(
              "/api/memory",
              {
                method: "POST",
                body: JSON.stringify({
                  scope,
                  title: title || "Note",
                  content: bodyParts.join(" | ") || rest,
                  tags: [],
                  source: "manual",
                }),
              }
            );
            stream.markdown(`Saved memory \`${saved.id}\` under **${saved.scope}**.`);
            return;
          }

          const scopeQuery = prompt ? `?scope=${encodeURIComponent(prompt)}` : "";
          const entries = await bridge.requestJson<
            Array<{ id: string; scope: string; title: string; content: string; source: string }>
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
              .map((m) => `- **[${m.scope} · ${m.source}] ${m.title}**: ${m.content}`)
              .join("\n")
          );
          return;
        }

        if (command === "browser") {
          if (prompt.startsWith("http")) {
            await vscode.commands.executeCommand("simpleBrowser.show", prompt);
            stream.markdown(`Opened \`${prompt}\` inside VS Code Simple Browser.`);
            return;
          }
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

        if (command === "ticket") {
          const keyMatch = prompt.match(/\b([A-Z][A-Z0-9]+-\d+)\b/);
          const issueKey = keyMatch?.[1] ?? "";
          let ticketBody = prompt;
          let jiraNotice = "";

          if (issueKey) {
            const jiraTool = findJiraIssueTool();
            if (!jiraTool) {
              jiraNotice =
                "⚠️ Jira MCP aracı (`vscode.lm.tools`) bulunamadı — güvenlik nedeniyle skip edildi; verilen metinden planlanıyor.";
            } else {
              stream.progress(`Jira MCP (${jiraTool.name}) üzerinden ${issueKey} okunuyor (read-only)...`);
              const res = await invokeMcpToolSafe(
                jiraTool.name,
                buildJiraToolInput(jiraTool, issueKey),
                request.toolInvocationToken,
                token,
                15000
              );
              if (res.ok && res.text) {
                ticketBody = `Jira Ticket ${issueKey}:\n${res.text.slice(0, 8000)}${prompt ? `\n\nExtra notes: ${prompt}` : ""}`;
              } else {
                jiraNotice = `⚠️ Jira MCP (${jiraTool.name}) hata/timeout nedeniyle skip edildi: ${res.error ?? "boş yanıt"}.`;
              }
            }
          }

          if (!ticketBody && !refs.textNotes) {
            stream.markdown(
              `${jiraNotice ? `${jiraNotice}\n\n` : ""}Kullanım: \`@harness /ticket LP-142\` veya ticket açıklamasını doğrudan ekleyin: \`@harness /ticket LP-142 Özet...\``
            );
            return;
          }

          GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
          const combinedContext = [ticketBody, refs.textNotes].filter(Boolean).join("\n\n");
          const planned = await bridge.planRun(
            issueKey ? `[${issueKey}] ${prompt || "Implement Jira ticket"}` : prompt,
            token,
            request.model,
            combinedContext,
            refs.imageParts,
            "PLANNED",
            (w) => stream.progress(w),
            issueKey
          );
          if (jiraNotice) {
            stream.markdown(`${jiraNotice}\n\n`);
          }
          showPlannedOptions(
            planned,
            issueKey ? `Jira **${issueKey}** read-only alındı -> PLANNED.` : "Ticket metninden PLANNED oluşturuldu."
          );
          return;
        }

        if (command === "audit") {
          const fortifyTools = findFortifyAuditTools();
          const diags = collectWorkspaceDiagnostics();
          const lines: string[] = [
            "### Read-Only Security & Quality Audit",
            `- Active HTTP Fortify MCP Tools: **${fortifyTools.length}** (${fortifyTools.map((t) => `\`${t.name}\``).join(", ") || "yok — IDE Diagnostics fallback"})`,
            `- Current IDE Diagnostics: **${diags.length}** bulgu`,
          ];
          if (fortifyTools.length > 0) {
            const firstTool = fortifyTools[0];
            const schemaProps = Object.keys(
              ((firstTool.inputSchema ?? {}) as { properties?: Record<string, unknown> }).properties ?? {}
            );
            if (schemaProps.length === 0) {
              const res = await invokeMcpToolSafe(
                firstTool.name,
                {},
                request.toolInvocationToken,
                token,
                12000
              );
              if (res.ok && res.text) {
                lines.push(`\n**Fortify MCP (\`${firstTool.name}\`) Özeti:**\n\`\`\`\n${res.text.slice(0, 1800)}\n\`\`\``);
              } else if (res.error) {
                lines.push(`- ⚠️ Fortify MCP çağrısı atlandı: ${res.error}`);
              }
            }
          }
          if (diags.length > 0) {
            lines.push(
              "\n**Öne Çıkan IDE Diagnostics:**\n" +
                diags
                  .slice(0, 10)
                  .map((d) => `- \`${d.file}:${d.line}\` [${d.severity}/${d.source}] ${d.message}`)
                  .join("\n")
            );
          }
          stream.markdown(lines.join("\n"));
          return;
        }

        if (!prompt && refs.labels.length === 0) {
          stream.markdown(
            "Provide a goal, e.g. `@harness /run Improve Angular dependency graph and verify in browser`."
          );
          return;
        }

        if (command === "plan" && prompt.toLowerCase().startsWith("blueprint:")) {
          const tokens = prompt.slice("blueprint:".length).trim().split(/\s+/).filter(Boolean);
          const bpId = tokens[0] ?? "";
          const vars: Record<string, string> = {};
          const extraParts: string[] = [];
          for (const tok of tokens.slice(1)) {
            if (tok.includes("=")) {
              const [k, v] = tok.split("=", 2);
              if (k && v !== undefined) vars[k] = v;
            } else {
              extraParts.push(tok);
            }
          }
          GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
          const bpRun = await bridge.instantiateBlueprint(bpId, vars, extraParts.join(" "));
          showPlannedOptions(bpRun, `Blueprint \`${bpId}\` (0 planning token) -> PLANNED.`);
          return;
        }

        const effectiveGoal = prompt || `Analyze & apply attached references (${refs.labels.join(", ")})`;
        GraphPanel.createOrShow(context.extensionUri, getBackendUrl());
        stream.progress("Converting goal to PLANNED DAG via Copilot LM...");
        const plannedRun = await bridge.planRun(
          effectiveGoal,
          token,
          request.model,
          refs.textNotes,
          refs.imageParts,
          "PLANNED",
          (waitMsg) => stream.progress(waitMsg)
        );

        if (command === "plan") {
          showPlannedOptions(
            plannedRun,
            "Sadece planlandı (`/plan`), yürütme başlatılmadı."
          );
          return;
        }

        if (activeRuns.size >= getMaxConcurrent()) {
          showPlannedOptions(
            plannedRun,
            `Eşzamanlı limit dolu (**${activeRuns.size}/${getMaxConcurrent()}** aktif koşu devam ediyor).`
          );
          return;
        }

        await executeAndDrainQueue(effectiveGoal, refs, plannedRun);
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
  activeRuns.clear();
}
