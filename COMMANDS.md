# VS Code Harness — Komut Referansı (`COMMANDS.md`)

Bu doküman `@harness` Copilot Chat komutlarını, VS Code Command Palette komutlarını, görev şablonlarını, Graph UI görünümlerini ve Backend REST/WebSocket uç noktalarını tek yerde toplar.

---

## 1. Copilot Chat Komutları (`@harness`)

VS Code Chat panelinde (`Ctrl+Alt+I`) doğrudan kullanılır:

| Komut | Ne İşe Yarar? | Örnek Kullanım |
|---|---|---|
| `@harness /init` | Açık workspace klasörlerini (`AGENTS.md`, `package.json`, `pom.xml`, `pyproject.toml`, `sonar-project.properties`, `application.yml`, `angular.json`) tarar ve repo rollerini önerir. | `@harness /init` |
| `@harness /init apply [seçim]` | Seçilen repo etiketlerini (`folderA=ui folderB=bff` gibi) `architecture.manifest.local.json` dosyasına kaydeder. | `@harness /init apply` |
| `@harness /init dep scan` | Repolardaki `AGENTS.md`, `README.md`, `requirements.txt`, `pyproject.toml`, `package.json`, `pom.xml`, `application.yml` ve `.env.example` anahtarlarından dış bağımlılıkları (`db2`, `neo4j`, `postgres`, `redis`, `kafka` vb.) otomatik bulur. | `@harness /init dep scan` |
| `@harness /init dep add <key> \| <Label> \| <repo> \| <açıklama>` | Kod içinde doğrudan görülmeyen dış bağımlılıkları (`as400-mcp -> db2` gibi) ve kontratlarını manifeste ekler. | `@harness /init dep add db2 \| IBM DB2 \| as400-mcp \| AS400 DB2 sorguları` |
| `@harness /plan <görev \| blueprint:<id> k=v>` | Görevi veya parametreli Factory Blueprint'i (`0 LLM plan token`) `PLANNED` DAG olarak dönüştürür; `🤝 Copilot Agent'a Handoff Yap` veya `📥 Harness FIFO Kuyruğuna At` butonlarını sunar. | `@harness /plan blueprint:full-stack-feature feature=Auth endpoint=/api/auth` |
| `@harness /ticket <JIRA-KEY>` | Aktif `stdio` Jira MCP aracından ticket'ı read-only okur (hata/timeoutta güvenle skip eder) ve `PLANNED` DAG oluşturur. | `@harness /ticket LP-142` |
| `@harness /audit [fortify]` | Aktif HTTP Fortify MCP araçları ve IDE Diagnostics üzerinden salt-okunur güvenlik/kalite denetim özeti çıkarır. | `@harness /audit fortify` |
| `@harness /run <görev>` | Görevi önce `PLANNED` DAG'a çevirir; aktif iş yoksa otomatik başlatır, önceki oturum/iş devam ediyorsa Copilot Agent Handoff veya FIFO Kuyruk seçeneklerini sunar (`429` gelirse 10s bekleyip otomatik `PLANNED` + kuyruğa alır). | `@harness /run [repo:ui] ...` |
| `@harness /steer <yönlendirme>` | Aktif veya hatalı (`FAILED`/`PAUSED`) koşuya canlı yönlendirme, ekran görüntüsü ve integrated browser referansı enjekte eder (aktif koşu varken düz `@harness <mesaj>` da otomatik steer eder). | `@harness /steer bunu da kontrol et` |
| `@harness /queue [görev]` | Görevi FIFO kuyruğuna ekler (`@harness /queue` parametresiz mevcut kuyruğu listeler); aktif koşu bitince otomatik sıradan çalışır. | `@harness /queue [repo:bff] Testleri ekle` |
| `@harness /absorb project` | Manifestteki tüm repoların `AGENTS.md`, `DESIGN.md`, `SKILL.md`, `README.md` ve stack profillerini okuyup doğrudan Neo4j/JSON hafızasına yazar. | `@harness /absorb project` |
| `@harness /absorb [odak veya özet/JSON]` | Mevcut Copilot Chat geçmişinin son kısmını, yapıştırılan bir özet metni veya doğrudan `{memories, pipelines, databases, contracts}` JSON'unu okuyup Neo4j + Pipelines + Architecture bağımlılıklarına aktarır. | `@harness /absorb` veya `@harness /absorb ldap` |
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
- **`Harness: Refresh Diagnostics to Backend`** (`vscode-harness.syncDiagnostics`) — Aktif `vscode.lm.tools` MCP'lerini, global Copilot instruction dosyalarını, workspace klasörlerini ve limitleri anlık olarak backend Diagnostics ekranına gönderir.
- **`Harness: Select Model`** (`vscode-harness.selectModel`) — Hibrit model politikasını seçer: `Auto (Follow Copilot Chat Picker)` ile Chat penceresindeki seçili modeli (custom modeller dahil) izler veya listeden tek bir modeli `pinnedModelId` olarak sabitler.
- **`Harness: Select Worker Model (e.g. gpt-6 luna)`** (`vscode-harness.selectWorkerModel`) — Planlama dışındaki node yürütme ve kuyruk işleri için ayrı işçi modelini (`workerModelId`) seçer.
- **`Harness: Handoff Planned Run to Copilot Agent`** (`vscode-harness.handoffRunToAgent`) — `PLANNED` durumundaki koşuyu bağlamı/adımlarıyla VS Code Copilot Agent penceresine taşır.

---

## 3.5 VS Code Ayarları (`vscodeHarness.*`)

VS Code `Settings` (`Ctrl+,`) ekranından yapılandırılır:

| Ayar | Varsayılan | Ne İşe Yarar? |
|---|---|---|
| `vscodeHarness.backendUrl` | `http://127.0.0.1:8765` | Extension'ın bağlanacağı Python FastAPI backend URL'i. |
| `vscodeHarness.maxConcurrentRequests` | `1` | Eşzamanlı Copilot LM çağrı limiti (`[1, 2]` aralığına sert kilitlidir; 3. istek hatasını engeller). |
| `vscodeHarness.inputTokenSoftCap` | `160000` | 200k girdi penceresi içinde prompt kırpma soft sınırı. |
| `vscodeHarness.maxOutputTokens` | `32000` | Hedef çıktı token bütçesi. |
| `vscodeHarness.pinnedModelId` | `""` | Boş bırakılırsa `@harness` çağrıları o an VS Code Chat dropdown'ında seçili modeli (`request.model`, custom modeller dahil) kullanır. Doldurulursa (veya `Harness: Select Model` ile seçilirse) o tam model ID'si sabitlenir. |
| `vscodeHarness.workerModelId` | `""` | Opsiyonel işçi modeli ID/adı (ör. `gpt-6 luna`); tanımlıysa node yürütme ve kuyruk işleri bu modelle çalışır, boşsa `pinnedModelId`/Chat picker izlenir. |
| `vscodeHarness.modelFamily` | `""` | `pinnedModelId` boşsa ve Chat picker modeli alınamadığında (`auto-fallback`) kullanılacak opsiyonel model ailesi filtresi (ör. `gpt-4o`, `claude-3.5-sonnet`). |

---

## 4. Graph UI Görünümleri (`http://127.0.0.1:8765`)

- **Görev Şablonları:** Üstteki `Repo` / `Group` / `Project` şablon butonları artık manifestteki (`manifest.project.taskTemplates`) şablonları yükler ve **Project** sekmesinden özelleştirilebilir (`{repo}`, `{group}` değişkenleri desteklenir).
- **Üst Bar Görünümleri:** `Execution DAG` · `Architecture` (kontrat odaklı yerleşim: `db.*` bağımlılıkları bağlı oldukları reponun tam üstüne/altına koyu pill kenar etiketleriyle hizalanır) · `Pipelines` (Factory Blueprint parametreleri + `Instantiate PLANNED`, arama, 📌 pinleme, Chat Export/JSON import) · `Executions` (All/Planned/Passed/Failed/Running filtre, 10–15/sayfa, on-demand log) · `Scorecard` (Model kıyaslama tablosu, first-pass % ve repo sağlık metrikleri) · `Diagnostics` (Backend, Neo4j, Playwright, VS Code Extension model kaynağı, Active Skills + global fallback, Jira/Fortify/Sonar/Standards MCP durumu, aramalı/gruplu MCP Tools).
- **Çoklu Koşu Çubuğu:** Birden fazla paralel koşu aktifken üstte **`Active Parallel Runs`** butonları çıkar; tek tıkla koşular arasında geçiş yapılır.
- **Sağ Çekmece Sekmeleri:** `Inspector` (Save Blueprint, cross-run kontrat uyarıları, gate bulguları, diff, on-demand log) · `False Positives` (Repo/Tool/Tip/URL filtreli read-only audit listesi) · `Memory` (`Scan Repos (AGENTS.md)` butonu dahil) · `Project` (Proje tipi, business açıklaması, taskTemplates, dış bağımlılık ekleme/tarama, repo bazlı `devUrl`, Sonar/Fortify aç-kapa + `Auto-Extract Info`).

---

## 5. Backend REST & WebSocket Uç Noktaları

- `GET /api/health` · `GET /api/diagnostics` · `POST /api/diagnostics/vscode`
- `GET /api/manifest` · `PUT /api/manifest/project` · `PUT /api/manifest/repos/{repo_key}` · `DELETE /api/manifest/repos/{repo_key}` · `POST /api/manifest/repos/extract` · `POST /api/manifest/discover` · `POST /api/manifest/apply`
- `POST /api/manifest/dependencies` · `DELETE /api/manifest/dependencies/{db_key}` · `POST /api/manifest/dependencies/discover` · `POST /api/manifest/contracts` · `DELETE /api/manifest/contracts/{idx}`
- `POST /api/runs` · `GET /api/runs` · `GET /api/runs/{run_id}` · `GET /api/runs/{run_id}/next` · `GET /api/runs/{run_id}/nodes/{node_id}/logs`
- `POST /api/runs/{run_id}/nodes/{node_id}/status` · `override` · `verify` · `gates` · `pause` · `resume` · `start` · `plan_hold` · `steer` · `GET /handoff` · `context/{node_id}`
- `GET /api/executions` · `GET /api/metrics/scorecard` · `GET /api/reports/false-positives`
- `GET/POST/DELETE /api/pipelines` · `POST /api/pipelines/{id}/pin` · `POST /api/pipelines/{id}/instantiate` · `POST /api/runs/{id}/save-blueprint`
- `GET/POST/DELETE /api/memory` · `POST /api/memory/sync` · `POST /api/memory/bootstrap`
- `POST /api/history/import` · `GET/POST/DELETE /api/tasks/queue` · `POST /api/tasks/queue/{id}/claim|complete` · `POST /api/browser/inspect`
- `WS /ws` (`GRAPH_UPDATE`, `MEMORY_UPDATE`, `MANIFEST_UPDATE`, `TASK_REQUESTED`, `QUEUE_UPDATE`, `DIAGNOSTICS_UPDATE`)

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
code --install-extension .\vscode-harness-0.3.5.vsix --force
```
