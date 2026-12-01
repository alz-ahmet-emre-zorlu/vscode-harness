# VS Code Autonomous Harness

Autonomous multi-repo DAG orchestrator, scoped project/repo memory engine, live React Flow execution graph, and headless browser verifier designed for VS Code Copilot (`vscode.lm` — no external OpenAI/Anthropic HTTP endpoint required).

## Default Target Stack (`architecture.manifest.json`)
- **UI**: Angular 22, Node 26.13.1 (LDAP login, chat, dependency graph, admin panel)
- **BFF**: Java 25, Spring Boot 4.1.3 (Core ↔ UI router, Swagger/OpenAPI)
- **Core**: Python 3.14 (local venv 3.11), Flask API, LLM/embeddings/chat completion, LangGraph + custom Langfuse
- **Databases**: Neo4j 5.26 (graph & dependencies) + PostgreSQL (logs, chat details, usage)

> Customize `architecture.manifest.json` to reuse this harness on any multi-repo project.

## Architecture
1. **Python Backend (`backend/`)**: FastAPI + WebSocket server (`http://127.0.0.1:8765`)
   - `DagEngine`: Dependency resolution, self-healing retries (`maxRetries`), manual prompt overrides, and automatic downstream `INVALIDATED` propagation when `core` or `db` contracts change.
   - `MemoryStore`: Neo4j 5.26 graph persistence (`project`, `ui`, `bff`, `core` scopes) with automatic `.harness/memory.json` fallback when Neo4j is offline.
   - `HierarchicalContextBuilder`: Injects global project memory + relevant contracts + target repo memory while hiding unrelated repos and staying inside the `160k` soft cap (`200k` input / `32k` output window).
   - `Verifier` & `BrowserInspector`: Runs repo build/test commands and optional Playwright checks against local Angular routes (`/chat`, `/graph`, `/admin`) with LDAP login support.
2. **React Flow Graph UI (`ui/`)**: Live dual-layer graph (**Execution DAG** + **Architecture**), node inspector drawer (logs, diff, browser diagnostics, manual override/retry), and scoped memory panel.
3. **Thin VS Code Extension (`extension/`)**:
   - `@harness` Chat Participant (`/run`, `/browser`, `/memory`, `/status`, `/stop`)
   - `ConcurrencyGate`: Strictly enforces max 1–2 concurrent `vscode.lm` requests (`vscodeHarness.maxConcurrentRequests`, default `1`, clamped `[1, 2]`).
   - `GraphPanel`: Embeds the React Flow UI directly in a VS Code Webview panel.

## Quickstart

### 1. Configure Environment
```bash
cp .env.example .env
# Edit NEO4J_URI / NEO4J_PASSWORD, HARNESS_LDAP_USER / HARNESS_LDAP_PASS as needed
```

### 2. Start Python Backend
```bash
cd backend
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/pytest
.venv/bin/uvicorn harness.server:app --host 127.0.0.1 --port 8765 --reload
```
*(Optional browser inspection)*:
```bash
uv pip install --python .venv/bin/python -e ".[browser]"
.venv/bin/playwright install chromium
```

### 3. Build React Flow UI
```bash
cd ui
npm install
npm run build
```
When `ui/dist` exists, the Python backend automatically serves it at `http://127.0.0.1:8765/`.

### 4. Compile & Launch VS Code Extension
```bash
cd extension
npm install
npm run compile
```
Open `/Users/ez/Projects/vscode-harness/extension` in VS Code and press `F5` (Extension Development Host), then open Copilot Chat and run:
- `@harness /run Improve Angular dependency graph and verify in browser`
- `@harness /browser /chat /graph /admin`
- `@harness /memory add ui | Graph | Use @xyflow/react wrapper`
- Command Palette: `Harness: Open Live Execution Graph`
