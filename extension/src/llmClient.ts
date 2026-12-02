import * as vscode from "vscode";

const CHARS_PER_TOKEN = 4;

/**
 * Strict FIFO async semaphore enforcing max 1-2 concurrent Copilot LM calls.
 */
export class ConcurrencyGate {
  private active = 0;
  private readonly queue: Array<() => void> = [];
  private readonly limit: number;

  constructor(maxConcurrent = 1) {
    this.limit = Math.min(2, Math.max(1, maxConcurrent));
  }

  async run<T>(fn: () => Promise<T>): Promise<T> {
    if (this.active >= this.limit) {
      await new Promise<void>((resolve) => this.queue.push(resolve));
    }
    this.active += 1;
    try {
      return await fn();
    } finally {
      this.active -= 1;
      const next = this.queue.shift();
      if (next) {
        next();
      }
    }
  }
}

export function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.max(1, Math.ceil(text.length / CHARS_PER_TOKEN));
}

export class TokenBudgetGuard {
  constructor(private readonly inputSoftCap = 160_000) {}

  trimText(text: string, reservedTokens = 4000): { text: string; tokens: number } {
    const budget = Math.max(2000, this.inputSoftCap - reservedTokens);
    const current = estimateTokens(text);
    if (current <= budget) {
      return { text, tokens: current };
    }
    const maxChars = budget * CHARS_PER_TOKEN;
    const clipped = text.slice(0, maxChars) + "\n...[trimmed to inputSoftCap]";
    return { text: clipped, tokens: estimateTokens(clipped) };
  }
}

export class RateLimitExhaustedError extends Error {
  constructor(message = "RATE_LIMIT_EXHAUSTED: 429 / concurrent limit persisted after retries") {
    super(message);
    this.name = "RateLimitExhaustedError";
  }
}

export function isRateLimitError(err: unknown): boolean {
  if (err instanceof RateLimitExhaustedError) return true;
  const msg = (err instanceof Error ? `${err.name} ${err.message}` : String(err)).toLowerCase();
  return (
    msg.includes("429") ||
    msg.includes("rate limit") ||
    msg.includes("too many requests") ||
    msg.includes("concurrent") ||
    msg.includes("capacity") ||
    msg.includes("overloaded") ||
    msg.includes("quota") ||
    msg.includes("busy")
  );
}

function sleepWithCancel(ms: number, token: vscode.CancellationToken): Promise<void> {
  return new Promise((resolve) => {
    if (token.isCancellationRequested) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      sub.dispose();
      resolve();
    }, ms);
    const sub = token.onCancellationRequested(() => {
      clearTimeout(timer);
      sub.dispose();
      resolve();
    });
  });
}

export interface LlmReply {
  text: string;
  inputTokens: number;
  outputTokens: number;
  modelId: string;
}

export interface ModelDiagnosticsInfo {
  modelLabel: string;
  modelSource: "pinned" | "chat-picker" | "auto-fallback";
  availableModels: string[];
}

export class CopilotLlmClient {
  private gate: ConcurrencyGate;
  private budget: TokenBudgetGuard;
  // Metadata strings only; never retain LanguageModelChat instances past a request.
  private lastChatModelMeta: { id: string; name: string; vendor: string } | null = null;

  constructor(private readonly globalState?: vscode.Memento) {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    const maxConcurrent = cfg.get<number>("maxConcurrentRequests", 1);
    const softCap = cfg.get<number>("inputTokenSoftCap", 160_000);
    this.gate = new ConcurrencyGate(maxConcurrent);
    this.budget = new TokenBudgetGuard(softCap);
    const saved = globalState?.get<{ id: string; name: string; vendor: string }>(
      "vscodeHarness.lastChatModelMeta"
    );
    if (saved?.id) {
      this.lastChatModelMeta = saved;
    }
  }

  refreshConfig(): void {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    this.gate = new ConcurrencyGate(cfg.get<number>("maxConcurrentRequests", 1));
    this.budget = new TokenBudgetGuard(cfg.get<number>("inputTokenSoftCap", 160_000));
  }

  recordChatModel(model?: vscode.LanguageModelChat): boolean {
    if (!model) return false;
    const changed =
      this.lastChatModelMeta?.id !== model.id || this.lastChatModelMeta?.name !== model.name;
    this.lastChatModelMeta = {
      id: model.id,
      name: model.name || model.id,
      vendor: model.vendor || "chat",
    };
    if (changed && this.globalState) {
      void this.globalState.update("vscodeHarness.lastChatModelMeta", this.lastChatModelMeta);
    }
    return changed;
  }

  async listAvailableModels(): Promise<vscode.LanguageModelChat[]> {
    try {
      return await vscode.lm.selectChatModels({});
    } catch {
      return [];
    }
  }

  private matchModelByQuery(
    models: vscode.LanguageModelChat[],
    query: string
  ): vscode.LanguageModelChat | undefined {
    const needle = query.trim().toLowerCase();
    if (!needle) return undefined;
    return (
      models.find(
        (m) => m.id.toLowerCase() === needle || (m.name && m.name.toLowerCase() === needle)
      ) ??
      models.find(
        (m) =>
          m.id.toLowerCase().includes(needle) ||
          (m.name && m.name.toLowerCase().includes(needle)) ||
          (m.family && m.family.toLowerCase().includes(needle))
      )
    );
  }

  async selectModel(
    preferredModel?: vscode.LanguageModelChat,
    role: "planner" | "worker" = "planner"
  ): Promise<vscode.LanguageModelChat> {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    const workerId = cfg.get<string>("workerModelId", "").trim();
    const pinnedId = cfg.get<string>("pinnedModelId", "").trim();
    const family = cfg.get<string>("modelFamily", "").trim();
    const allModels = await this.listAvailableModels();

    if (role === "worker" && workerId) {
      const workerMatch = this.matchModelByQuery(allModels, workerId);
      if (workerMatch) {
        return workerMatch;
      }
    }

    if (pinnedId) {
      const pinned = this.matchModelByQuery(allModels, pinnedId);
      if (pinned) {
        return pinned;
      }
    }

    if (preferredModel) {
      this.recordChatModel(preferredModel);
      return preferredModel;
    }

    if (family) {
      const byFamily = await vscode.lm.selectChatModels({ family });
      if (byFamily.length > 0) {
        return byFamily[0];
      }
      const fuzzy = this.matchModelByQuery(allModels, family);
      if (fuzzy) {
        return fuzzy;
      }
    }

    if (allModels.length > 0) {
      return allModels[0];
    }
    throw new Error(
      "No VS Code Language Model available. Ensure GitHub Copilot Chat or a custom LM provider is active."
    );
  }

  async getDiagnosticsModelInfo(): Promise<ModelDiagnosticsInfo> {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    const pinnedId = cfg.get<string>("pinnedModelId", "").trim();
    const allModels = await this.listAvailableModels();
    const availableModels = allModels.map((m) =>
      m.name && m.name !== m.id ? `${m.name} (${m.id})` : m.id
    );

    if (pinnedId) {
      const needle = pinnedId.toLowerCase();
      const match = allModels.find(
        (m) => m.id.toLowerCase() === needle || (m.name && m.name.toLowerCase() === needle)
      );
      return {
        modelLabel: match ? match.name || match.id : pinnedId,
        modelSource: "pinned",
        availableModels,
      };
    }

    if (this.lastChatModelMeta) {
      return {
        modelLabel: `${this.lastChatModelMeta.name} (${this.lastChatModelMeta.id})`,
        modelSource: "chat-picker",
        availableModels,
      };
    }

    const fallback = allModels[0];
    return {
      modelLabel: fallback
        ? `${fallback.name || fallback.id} (Chat picker awaits @harness run)`
        : "Waiting for @harness Chat call",
      modelSource: "auto-fallback",
      availableModels,
    };
  }

  async sendPrompt(
    prompt: string,
    token: vscode.CancellationToken,
    preferredModel?: vscode.LanguageModelChat,
    attachments?: vscode.LanguageModelDataPart[],
    role: "planner" | "worker" = "planner",
    onWait?: (message: string) => void
  ): Promise<LlmReply> {
    const { text: boundedPrompt, tokens: inputTokens } = this.budget.trimText(prompt);

    return this.gate.run(async () => {
      const model = await this.selectModel(preferredModel, role);
      const max429Waits = 3;

      for (let waitAttempt = 0; ; waitAttempt += 1) {
        try {
          let response: vscode.LanguageModelChatResponse;
          if (attachments && attachments.length > 0) {
            const parts: Array<vscode.LanguageModelTextPart | vscode.LanguageModelDataPart> = [
              new vscode.LanguageModelTextPart(boundedPrompt),
              ...attachments,
            ];
            try {
              response = await model.sendRequest(
                [vscode.LanguageModelChatMessage.User(parts)],
                {},
                token
              );
            } catch (attachErr) {
              if (isRateLimitError(attachErr)) {
                throw attachErr;
              }
              // Fall back to text-only only if provider rejects image parts.
              response = await model.sendRequest(
                [vscode.LanguageModelChatMessage.User(boundedPrompt)],
                {},
                token
              );
            }
          } else {
            response = await model.sendRequest(
              [vscode.LanguageModelChatMessage.User(boundedPrompt)],
              {},
              token
            );
          }

          let output = "";
          for await (const fragment of response.text) {
            if (token.isCancellationRequested) {
              break;
            }
            output += fragment;
          }

          return {
            text: output,
            inputTokens,
            outputTokens: estimateTokens(output),
            modelId: model.id,
          };
        } catch (err) {
          if (!isRateLimitError(err) || token.isCancellationRequested) {
            throw err;
          }
          if (waitAttempt >= max429Waits) {
            throw new RateLimitExhaustedError(
              err instanceof Error ? err.message : String(err)
            );
          }
          onWait?.(
            `429 / eşzamanlı limit (${model.name || model.id}) — 10 saniye bekleniyor (${waitAttempt + 1}/${max429Waits})...`
          );
          await sleepWithCancel(10_000, token);
          if (token.isCancellationRequested) {
            throw new RateLimitExhaustedError("Cancelled during 429 wait");
          }
        }
      }
    });
  }
}
