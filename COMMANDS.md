# VS Code Harness — Komut Referansı (`COMMANDS.md`)

Bu doküman `@harness` Copilot Chat komutlarını, VS Code Command Palette komutlarını, görev şablonlarını, Graph UI görünümlerini ve Backend REST/WebSocket uç noktalarını tek yerde toplar.

---

## 1. Copilot Chat Komutları (`@harness`)

VS Code Chat panelinde (`Ctrl+Alt+I`) doğrudan kullanılır:

| Komut | Ne İşe Yarar? | Örnek Kullanım |
|---|---|---|
| `@harness /init` | Açık workspace klasörlerini (`AGENTS.md`, `package.json`, `pom.xml`, `pyproject.toml`, `sonar-project.properties`, `application.yml`, `angular.json`) tarar ve repo rollerini önerir. | `@harness /init` |
| `@harness /init apply` | Önerilen repo etiketlerini ve çıkarılan meta verileri `architecture.manifest.json` dosyasına kaydeder. | `@harness /init apply` |
| `@harness /run <görev>` | Görevi DAG'a böler, canlı Execution Graph panelini açar; build/test, Sonar/Fortify kapıları ve UI browser doğrulaması geçene kadar durmadan çalışır. | `@harness /run [repo:ui] ...` |
| `@harness /absorb [odak]` | Açık Copilot Chat sohbetinin **son kısmındaki** (aksi belirtilmedikçe en güncel sonuç & kararlara odaklanır) yazışmaları okuyup Neo4j/JSON hafızasına ve Pipeline'lara dönüştürür. | `@harness /absorb` veya `@harness /absorb ldap` |
| `@harness /browser [rotalar veya URL]` | Local Angular UI rotalarını Playwright (LDAP login destekli) ile kontrol eder; `http://...` verilirse VS Code içi Simple Browser'da açar. | `@harness /browser /chat /graph /admin` veya `@harness /browser http://localhost:4200` |
| `@harness /memory [scope]` | Proje veya repo bazlı hafıza kayıtlarını listeler (`project`, `ui`, `bff`, `core` veya özel repo anahtarı). | `@harness /memory ui` |
| `@harness /memory add <scope> \| <başlık> \| <içerik>` | Manuel hafıza kaydı ekler (Neo4j açıksa Neo4j'e, kapalıysa JSON kuyruğuna yazar). | `@harness /memory add bff \| Swagger \| /v3/api-docs aktif` |
| `@harness /status` | Çalışan paralel koşuların tamamını (aktif koşu yoksa en son koşuyu) listeler. | `@harness /status` |
| `@harness /stop [runId \| all]` | Tek aktif koşuyu, belirtilen `runId`'yi veya `all` ile tüm aktif koşuları duraklatır (`PAUSED`). | `@harness /stop` veya `@harness /stop all` |

---

## 2. Standart Görev Yazım Şablonları

En az retry ve en temiz bağlam için 4 satırlı şablon (`Kapsam` → `Amaç` → `Kabul` → `Sınır`):

### Tek Repo (`[repo:<anahtar>]`)
```text
@harness /run [repo:ui]
Amaç: /graph sayfasındaki Mermaid diyagramını @xyflow/react wrapper ile değiştir, zoom ve filtre ekle.
Kabul: ng build ve ng test geçsin; /graph rotasında konsol ve HTTP 4xx/5xx hatası 0 olsun.
Sınır: BFF/Core'a dokunma; DESIGN.md token'larını ve kurumsal UI kütüphanesini kullan.
```

### Grup (`[group:<repo1>+<repo2>]`)
```text
@harness /run [group:core+bff]
Amaç: Core /api/v1/graph/dependencies endpoint'ine pagination ekle ve BFF Swagger DTO'sunu güncelle.
Kabul: pytest ve ./mvnw test geçsin; /v3/api-docs güncellensin; Sonar Major+ 0 olsun.
Sınır: UI reposuna dokunma; kontrat değiştiyse UI node'u INVALIDATED işaretlensin.
```

### Proje Geneli (`[project]`)
```text
@harness /run [project]
Amaç: Admin paneline kullanıcı bazlı Langfuse token kullanım tablosu ekle.
Kabul: Postgres sorgusu -> Core Flask API -> BFF Swagger -> Angular /admin tablosu çalışsın; LDAP ile /admin browser kontrolü ve Sonar/Fortify gate'i geçsin.
Sınır: Postgres sadece read-only kullanılsın; mevcut /chat akışı bozulmasın.
```

### Aynı Pencerede Paralel Çoklu Chat Kullanımı
- **Chat Sekmesi 1:** `@harness /run [group:core+bff] ...` *(kapsam dışı `ui` düğümleri backend tarafından otomatik engellenir)*
- **Chat Sekmesi 2:** `@harness /run [repo:ui] ...` *(aynı anda farklı repoda çalışır; iki koşu aynı repoya denk gelirse per-repo kilit sırayla yürütür; kontrat değişirse `Cross-run contract drift` uyarısı düşer)*

---

## 3. VS Code Command Palette Komutları (`Ctrl+Shift+P`)

- **`Harness: Open Live Execution Graph`** (`vscode-harness.openGraph`) — React Flow canlı graf panelini açar.
- **`Harness: Open Local UI in VS Code Browser`** (`vscode-harness.openLocalUiInSimpleBrowser`) — Local UI URL'ini VS Code Simple Browser sekmesinde açar.
- **`Harness: Pause Active Run`** (`vscode-harness.stopActiveRun`) — Aktif DAG koşusunu duraklatır.
- **`Harness: Refresh Diagnostics to Backend`** (`vscode-harness.syncDiagnostics`) — Aktif `vscode.lm.tools` MCP'lerini, workspace klasörlerini ve limitleri anlık olarak backend Diagnostics ekranına gönderir.

---

## 4. Graph UI Görünümleri (`http://127.0.0.1:8765`)

- **Üst Bar Görünümleri:** `Execution DAG` · `Architecture` · `Pipelines` (arama, 📌 pinleme, Chat Export import) · `Executions` (All/Passed/Failed/Running filtre, 10–15/sayfa, on-demand log) · `Diagnostics` (Backend, Neo4j, Playwright, VS Code Extension heartbeat, aktif MCP'ler, `SKILL.md` ve repo erişim durumu).
- **Çoklu Koşu Çubuğu:** Birden fazla paralel koşu aktifken üstte **`Active Parallel Runs`** butonları çıkar; tek tıkla koşular arasında geçiş yapılır.
- **Sağ Çekmece Sekmeleri:** `Inspector` (cross-run kontrat uyarıları, gate bulguları, diff, on-demand log) · `False Positives` (Repo/Tool/Tip/URL filtreli read-only audit listesi) · `Memory` · `Project` (Proje tipi, business açıklaması, high-level tag/guardrail + repo bazlı `devUrl`, Sonar/Fortify aç-kapa + `Auto-Extract Info`).

---

## 5. Backend REST & WebSocket Uç Noktaları

- `GET /api/health` · `GET /api/diagnostics` · `POST /api/diagnostics/vscode`
- `GET /api/manifest` · `PUT /api/manifest/project` · `PUT /api/manifest/repos/{repo_key}` · `POST /api/manifest/repos/extract` · `POST /api/manifest/discover` · `POST /api/manifest/apply`
- `POST /api/runs` · `GET /api/runs` · `GET /api/runs/{run_id}` · `GET /api/runs/{run_id}/next` · `GET /api/runs/{run_id}/nodes/{node_id}/logs`
- `POST /api/runs/{run_id}/nodes/{node_id}/status` · `override` · `verify` · `gates` · `pause` · `resume` · `context/{node_id}`
- `GET /api/executions` · `GET /api/reports/false-positives`
- `GET/POST/DELETE /api/pipelines` · `POST /api/pipelines/{id}/pin`
- `GET/POST/DELETE /api/memory` · `POST /api/memory/sync`
- `POST /api/history/import` · `GET/POST /api/tasks/queue` · `POST /api/browser/inspect`
- `WS /ws` (`GRAPH_UPDATE`, `MEMORY_UPDATE`, `MANIFEST_UPDATE`, `TASK_REQUESTED`, `DIAGNOSTICS_UPDATE`)

---

## 6. Windows 11 PowerShell Hızlı Başlatma (Docker'sız)

```powershell
# 1. Backend
cd backend
.\.venv\Scripts\Activate.ps1
pytest -v
uvicorn harness.server:app --host 127.0.0.1 --port 8765 --reload

# 2. UI Build
cd ..\ui
npm run build

# 3. Extension Compile & Install
cd ..\extension
npm run compile
npx --yes @vscode/vsce package
code --install-extension .\vscode-harness-0.2.0.vsix
```
