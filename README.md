# VS Code Autonomous Harness

Multi-repo (UI, BFF, Core, Neo4j + PostgreSQL) projeler için VS Code Copilot (`vscode.lm`) üzerinden çalışan otonom DAG orkestratörü, kapsamlı hafıza yöneticisi, canlı React Flow graf arayüzü ve headless tarayıcı doğrulayıcısı.

> Ekstra OpenAI/Anthropic HTTP API endpoint'i gerektirmez; doğrudan VS Code içindeki Copilot Chat (`vscode.lm`) oturumunu **max 1–2 eşzamanlı istek** ve **200k input (`160k` soft cap) / 32k output** sınırları içinde kullanır.

---

## Mimari ve Varsayılan Hedef Stack (`architecture.manifest.json`)

- **UI**: Angular 22, Node `26.13.1` (LDAP login, chat, dependency graph, admin paneli)
- **BFF**: Java 25, Spring Boot `4.1.3` (Core ↔ UI router, Swagger/OpenAPI)
- **Core**: Python `3.14` (yerel venv `3.11`), Flask API, LLM/embeddings/chat completion, LangGraph + custom Langfuse
- **Veritabanları**: Neo4j `5.26` (graf ve bağımlılıklar) + PostgreSQL (loglar, chat detayları, kullanım)

### Bileşenler
1. **Python Backend (`backend/`)**: FastAPI + WebSocket (`http://127.0.0.1:8765`)
   - `DagEngine`: Bağımlılık çözümleme, self-healing retry (`maxRetries`), manuel prompt müdahalesi ve `core`/`db` kontratı değiştiğinde `bff`/`ui` node'larını otomatik `INVALIDATED` işaretleme.
   - `MemoryStore`: Neo4j `5.26` üzerinde `project`, `ui`, `bff`, `core` kapsamlı hafıza ve `DagRun`/`DagNode` kaydı (Neo4j kapalıysa otomatik `.harness\memory.json` fallback'i).
   - `HierarchicalContextBuilder`: İlgisiz repo kodlarını gizleyip yalnızca proje hafızası + ilgili kontrat + hedef repo bağlamını `160k` soft cap içinde toplar.
   - `Verifier` & `BrowserInspector`: Repo build/test komutlarını çalıştırır; Playwright kuruluysa local Angular rotalarını (`/chat`, `/graph`, `/admin`) LDAP ile login olup tarayıcıda kontrol eder.
2. **React Flow Canlı Graph UI (`ui/`)**: Çift katmanlı canlı graf (**Execution DAG** + **Architecture**), tıklanabilir Node Inspector (loglar, diff, browser sonucu, manuel override/retry, pause/resume) ve scoped Memory sekmesi.
3. **İnce VS Code Extension (`extension/`)**: `@harness` Chat Participant (`/run`, `/browser`, `/memory`, `/status`, `/stop`), `ConcurrencyGate` (sert 1–2 eşzamanlı istek limiti) ve Webview paneli.

---

## Gereksinimler (Windows 11 — Docker Gerekmez)

- **Git** (`git --version`)
- **Node.js `26.13.1` & npm** (`node -v`, `npm -v`)
- **Python `3.11` – `3.14`** (`python --version`) *(isteğe bağlı olarak `uv`)*
- **VS Code `>= 1.95`** (`code --version`) + **GitHub Copilot Chat** eklentisi (oturum açılmış olmalı)
- *(Opsiyonel)* **Neo4j Community `5.26`** (Windows ZIP veya Neo4j Desktop — Docker kullanmadan çalışır; kapalıysa harness otomatik `.harness\memory.json` kullanır)

---

## Adım 1 — Repoyu Klonla ve Ortamı Yapılandır (PowerShell)

```powershell
git clone https://github.com/dEMonaRE/vscode-harness.git
cd vscode-harness
Copy-Item .env.example .env
```

1. `.env` dosyasını açıp ortamınıza göre düzenleyin:
   - `HARNESS_UI_URL=http://localhost:4200`
   - `HARNESS_LDAP_USER` ve `HARNESS_LDAP_PASS` (tarayıcı doğrulaması için test kullanıcısı)
   - Neo4j kullanacaksanız `NEO4J_URI=bolt://localhost:7687`, `NEO4J_USER=neo4j`, `NEO4J_PASSWORD=...`
   - PostgreSQL read-only bağlantısı varsa `POSTGRES_RO_URI=...`
2. `architecture.manifest.json` içinde `repos.ui.path`, `repos.bff.path`, `repos.core.path` yollarını (örn. `..\ui`, `..\bff`, `..\core` veya tam Windows yolları `C:\Projects\...`) ve varsa `verifyCommands` / `auth` CSS seçicilerini kendi projelerinize göre güncelleyin.

---

## Adım 2 — (Opsiyonel) Lokal Neo4j 5.26 Community Başlatma (Docker'sız)

Neo4j olmadan da harness sorunsuz çalışır (`.harness\memory.json` otomatik devreye girer). Neo4j 5.26 Community kullanmak isterseniz:
- **Neo4j Desktop** üzerinden `5.26` veritabanını **Start** edin, **veya**
- Windows ZIP kurulumunda Neo4j klasöründe PowerShell ile çalıştırın:

```powershell
cd C:\neo4j-community-5.26
.\bin\neo4j.bat console
```

Varsayılan Bolt adresi `bolt://localhost:7687` olarak `.env` içindeki `NEO4J_URI` ile eşleşir.

---

## Adım 3 — Python Backend Kurulumu, Testi ve Başlatılması (PowerShell)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

> **Not:** PowerShell `running scripts is disabled on this system` hatası verirse aynı pencerede sadece geçerli oturum için şu komutu çalıştırıp tekrar aktifleştirin:
> ```powershell
> Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
> .\.venv\Scripts\Activate.ps1
> ```

Bağımlılıkları kurun, testleri çalıştırın ve sunucuyu başlatın:

```powershell
pip install -e ".[dev]"
pytest -v
uvicorn harness.server:app --host 127.0.0.1 --port 8765 --reload
```

*(Opsiyonel — Local Angular UI'da tarayıcı testi ve ekran görüntüsü almak için)* aynı `.venv` içinde Playwright ekleyin:

```powershell
pip install -e ".[browser]"
playwright install chromium
```

Bu terminal penceresini backend açık kalacak şekilde bırakın.

---

## Adım 4 — React Flow Canlı Graph UI Build (PowerShell)

**Yeni bir PowerShell penceresi** açın:

```powershell
cd C:\Projects\vscode-harness\ui
npm install
npm run build
```

`ui\dist` oluşturulduğunda çalışan Python backend arayüzü otomatik olarak **`http://127.0.0.1:8765`** adresinden sunar (hem tarayıcıdan hem VS Code Webview içinden erişilir).

---

## Adım 5 — VS Code Eklentisini Derle ve VS Code'a Ekle (PowerShell)

Önce TypeScript eklentisini derleyin:

```powershell
cd C:\Projects\vscode-harness\extension
npm install
npm run compile
```

Ardından aşağıdaki iki yöntemden birini seçin:

### Yöntem A — Kalıcı Kurulum (`.vsix` paketi ile, önerilen)

```powershell
cd C:\Projects\vscode-harness\extension
npx --yes @vscode/vsce package
code --install-extension .\vscode-harness-0.1.0.vsix
```

VS Code içinden `Ctrl+Shift+P` → **`Developer: Reload Window`** çalıştırın. Artık eklenti tüm VS Code pencerelerinizde kalıcı olarak yüklüdür.

### Yöntem B — Geliştirme / Debug Modu (`F5`)

```powershell
cd C:\Projects\vscode-harness\extension
code .
```

Açılan VS Code penceresinde **`F5`** tuşuna basarak **Extension Development Host** penceresini başlatın.

---

## Adım 6 — Multi-Root Workspace Kurulumu ve Günlük Kullanım

3 reponuzu (`ui`, `bff`, `core`) tek VS Code penceresinde görmek için bir `project.code-workspace` dosyası oluşturup açabilirsiniz:

```json
{
  "folders": [
    { "name": "ui", "path": "C:\\Projects\\ui" },
    { "name": "bff", "path": "C:\\Projects\\bff" },
    { "name": "core", "path": "C:\\Projects\\core" }
  ]
}
```

> Klasör adlarının `ui`, `bff`, `core` olması, eklentinin dosya değişikliklerini doğru repoya yazmasını sağlar.

### Önerilen VS Code Ayarları (`Ctrl+,` → `vscodeHarness`)
- `vscodeHarness.backendUrl`: `http://127.0.0.1:8765`
- `vscodeHarness.maxConcurrentRequests`: `1` *(sistem sert olarak `[1, 2]` aralığına sınırlar; 3. eşzamanlı istek hatasını önler)*
- `vscodeHarness.inputTokenSoftCap`: `160000` *(200k limit içinde güvenli tampon)*
- `vscodeHarness.maxOutputTokens`: `32000`
- `vscodeHarness.modelFamily`: Boş bırakılırsa aktif ilk Copilot modeli seçilir (isteğe bağlı model ailesi yazılabilir)

### Copilot Chat Komutları (`@harness`)
VS Code Chat panelini açın (`Ctrl+Alt+I`) ve şu komutları kullanın:

- **Otonom DAG başlatma (bitene kadar devam eder):**
  ```text
  @harness /run Angular dependency graph sayfasını React Flow ile interaktif hale getir ve localde browser ile doğrula
  ```
- **Local UI'ı Playwright ile kontrol etme (LDAP login + console/HTTP hata taraması):**
  ```text
  @harness /browser /chat /graph /admin
  ```
- **Proje ve repo bazlı hafızayı yönetme:**
  ```text
  @harness /memory
  @harness /memory ui
  @harness /memory add ui | Graph | Dependency graph sayfasında @xyflow/react wrapper kullanılıyor
  @harness /memory add core | LangGraph | Custom Langfuse trace ID header x-trace-id zorunlu
  ```
- **Aktif koşuyu kontrol etme veya duraklatma:**
  ```text
  @harness /status
  @harness /stop
  ```

### Canlı Graph Panelini Açma
- VS Code içinde: `Ctrl+Shift+P` → **`Harness: Open Live Execution Graph`**
- Tarayıcıda: **`http://127.0.0.1:8765`**
- Panel üzerinden **Execution DAG** / **Architecture** görünümleri arasında geçebilir, herhangi bir node'a tıklayıp log/diff/browser çıktısını inceleyebilir, **Pause/Resume** veya **Override & Queue Node** ile manuel yönlendirme yapabilirsiniz.
