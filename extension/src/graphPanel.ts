import * as crypto from "crypto";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

export class GraphPanel {
  private static currentPanel: GraphPanel | undefined;
  private readonly panel: vscode.WebviewPanel;
  private readonly disposables: vscode.Disposable[] = [];

  static createOrShow(extensionUri: vscode.Uri, backendUrl: string): GraphPanel {
    const column = vscode.ViewColumn.Beside;
    if (GraphPanel.currentPanel) {
      GraphPanel.currentPanel.panel.reveal(column);
      return GraphPanel.currentPanel;
    }

    const uiDistUri = vscode.Uri.joinPath(extensionUri, "..", "ui", "dist");
    const panel = vscode.window.createWebviewPanel(
      "vscodeHarnessGraph",
      "Harness Execution Graph",
      column,
      {
        enableScripts: true,
        retainContextWhenHidden: true,
        localResourceRoots: [extensionUri, uiDistUri],
      }
    );

    GraphPanel.currentPanel = new GraphPanel(panel, extensionUri, backendUrl);
    return GraphPanel.currentPanel;
  }

  private constructor(
    panel: vscode.WebviewPanel,
    private readonly extensionUri: vscode.Uri,
    private readonly backendUrl: string
  ) {
    this.panel = panel;
    this.panel.webview.html = this.buildHtml();
    this.panel.onDidDispose(() => this.dispose(), null, this.disposables);
  }

  private buildHtml(): string {
    const distDir = path.resolve(this.extensionUri.fsPath, "..", "ui", "dist");
    const indexPath = path.join(distDir, "index.html");
    const nonce = crypto.randomBytes(16).toString("hex");
    const apiBase = this.backendUrl.replace(/\/$/, "");
    const wsBase = apiBase.replace(/^http/, "ws");

    if (!fs.existsSync(indexPath)) {
      return `<!DOCTYPE html>
<html lang="en">
<body style="font-family: sans-serif; padding: 20px; color: #e2e8f0; background: #0f172a;">
  <h2>VS Code Harness UI not built yet</h2>
  <p>Run <code>cd ui &amp;&amp; npm install &amp;&amp; npm run build</code> and reopen this panel,
     or open <a href="${apiBase}" style="color: #38bdf8;">${apiBase}</a> in your browser.</p>
</body>
</html>`;
    }

    let html = fs.readFileSync(indexPath, "utf8");
    const webview = this.panel.webview;

    html = html.replace(/(src|href)="(\/[^"]+)"/g, (_match, attr: string, assetPath: string) => {
      const cleanRel = assetPath.replace(/^\/+/, "");
      const diskUri = vscode.Uri.file(path.join(distDir, cleanRel));
      return `${attr}="${webview.asWebviewUri(diskUri)}"`;
    });

    const cspMeta = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource} 'unsafe-inline'; script-src ${webview.cspSource} 'nonce-${nonce}'; connect-src ${apiBase} ${wsBase};">`;
    const apiScript = `<script nonce="${nonce}">window.__HARNESS_API__ = ${JSON.stringify(apiBase)};</script>`;

    return html.replace("<head>", `<head>\n    ${cspMeta}\n    ${apiScript}`);
  }

  dispose(): void {
    GraphPanel.currentPanel = undefined;
    this.panel.dispose();
    while (this.disposables.length) {
      const d = this.disposables.pop();
      d?.dispose();
    }
  }
}
