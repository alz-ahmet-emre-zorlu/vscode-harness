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

export interface LlmReply {
  text: string;
  inputTokens: number;
  outputTokens: number;
  modelId: string;
}

export class CopilotLlmClient {
  private gate: ConcurrencyGate;
  private budget: TokenBudgetGuard;

  constructor() {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    const maxConcurrent = cfg.get<number>("maxConcurrentRequests", 1);
    const softCap = cfg.get<number>("inputTokenSoftCap", 160_000);
    this.gate = new ConcurrencyGate(maxConcurrent);
    this.budget = new TokenBudgetGuard(softCap);
  }

  refreshConfig(): void {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    this.gate = new ConcurrencyGate(cfg.get<number>("maxConcurrentRequests", 1));
    this.budget = new TokenBudgetGuard(cfg.get<number>("inputTokenSoftCap", 160_000));
  }

  async selectModel(): Promise<vscode.LanguageModelChat> {
    const cfg = vscode.workspace.getConfiguration("vscodeHarness");
    const family = cfg.get<string>("modelFamily", "").trim();
    const selector: vscode.LanguageModelChatSelector = family
      ? { vendor: "copilot", family }
      : { vendor: "copilot" };

    let models = await vscode.lm.selectChatModels(selector);
    if (models.length === 0 && family) {
      models = await vscode.lm.selectChatModels({ vendor: "copilot" });
    }
    if (models.length === 0) {
      models = await vscode.lm.selectChatModels({});
    }
    if (models.length === 0) {
      throw new Error(
        "No VS Code Language Model available. Ensure GitHub Copilot Chat is signed in."
      );
    }
    return models[0];
  }

  async sendPrompt(prompt: string, token: vscode.CancellationToken): Promise<LlmReply> {
    const { text: boundedPrompt, tokens: inputTokens } = this.budget.trimText(prompt);

    return this.gate.run(async () => {
      const model = await this.selectModel();
      const messages = [vscode.LanguageModelChatMessage.User(boundedPrompt)];
      const response = await model.sendRequest(messages, {}, token);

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
    });
  }
}
