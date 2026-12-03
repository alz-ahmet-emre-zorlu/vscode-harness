# VS Code Autonomous Harness

Çoklu-repo (veya tek-repo) projeler için VS Code Copilot (`vscode.lm`) üzerinden çalışan otonom DAG orkestratörü, proje/repo kapsamlı Neo4j hafıza yöneticisi, canlı React Flow graf arayüzü, dinamik MCP güvenlik/kalite kapıları ve headless tarayıcı doğrulayıcısı.

> Ekstra OpenAI/Anthropic HTTP API endpoint'i gerektirmez; doğrudan VS Code içindeki Copilot Chat (`vscode.lm`) oturumunu **max 1–2 eşzamanlı istek** ve **200k input (`160k` soft cap) / 32k output** sınırları içinde kullanır.

---

## Öne Çıkan Özellikler

- **Esnek 1..N Repo Topolojisi, Üst Klasör Seçimi & Dış Bağımlılıklar (`@harness /init`):** Sabit `ui/bff/core` zorunluluğu olmadan 1, 2 veya N repoyla çalışır. Aynı üst klasördeki projeler içinden istenen repolar seçilebilir (`@harness /init apply folderA=ui folderB=bff` veya UI **Project** sekmesi). `AGENTS.md`, `SKILL.md`, `DESIGN.md`, `package.json`, `pom.xml`/`build.gradle`, `pyproject.toml`, `sonar-project.properties`, `application.yml`, `angular.json` ve `.env.example` (yalnızca anahtar isimleri) otomatik okunur; `dep scan` / `dep add` ile `db2`, `redis`, `kafka` gibi dış bağımlılıklar Architecture grafına bağlanır.
- **Hibrit Model Seçimi (`request.model` / `workerModelId`) & Global Copilot Instructions Fallback:** Chat picker'da seçili aktif modeli (custom/enterprise modeller dahil) izler veya `Harness: Select Model` ile sabitlenir; node yürütme ve kuyruk işleri için ayrı işçi modeli (`vscodeHarness.workerModelId`, ör. `gpt-6 luna`) seçilebilir. Proje/repoda `.github/copilot-instructions.md` yoksa kullanıcı düzeyindeki global Copilot talimatları otomatik algılanır.
- **`PLANNED` Yaşam Döngüsü, Copilot Agent Handoff, Canlı Steering & FIFO Kuyruk:** Yeni görevler önce `PLANNED` DAG olarak oluşturulur; aktif iş yoksa otomatik başlar, çalışan iş varsa **Copilot Agent'a Handoff** (`@harness /plan` veya butonlar) ya da **FIFO Kuyruk** seçilir. Aktif koşuya `@harness /steer` (veya düz mesaj) ile ekran görüntüsü (`LanguageModelDataPart.image`) ve integrated browser bağlamıyla anlık yönlendirme yapılır; `<<<SUMMARY>>>`/`<<<FILE>>>`/`<<<META_JSON>>>` blok protokolü JSON kaçış hatalarını önler ve `429` limitinde hata yerine 10 saniyelik akıllı bekleme sonrası `PLANNED` + kuyruğa alınır.
- **Akıllı Hafıza Yönetimi (Neo4j 5.26 + Offline JSON Auto-Flush):** Hafıza `project` ve repo anahtarlarına göre izole edilir. `@harness /absorb project` (veya UI **Scan Repos**) tüm repoların `AGENTS.md`/dokümanlarını tek tıkla Neo4j'e yazar; node bitişlerinde otomatik hafıza çıkarılır ve Neo4j kapalıyken `.harness/memory.json`'a yazılan kayıtlar Neo4j açıldığında otomatik senkronize edilir.
- **Dinamik MCP Keşfi & Güvenlik Kapıları (Sonar / Fortify):** Çalışma anında `vscode.lm.tools` üzerinden aktif MCP'ler bulunur (fallback: `vscode.languages.getDiagnostics()` + CLI). Sonar Major+ / Quality Gate bulguları çözülüp regresyon doğrulaması tekrarlanır; read-only Fortify ve Sonar false-positive'leri gerekçe ve URL ile **False Positives** raporuna kaydedilir. Repo bazlı `enabled` ve `changed_files_only` kapsamı ile büyük legacy yığınlarına takılmaz.
- **Git Bağımsız Pipelines, Parametreli Blueprint'ler, Scorecard, Executions & Architecture:** Değişkenli hazır DAG şablonları (`Instantiate PLANNED` — `0` LLM planlama token'ı), model/repo kıyaslamalı **Scorecard** paneli, filtreli/sayfalı Executions, aramalı/gruplu Diagnostics, config'den düzenlenebilir `taskTemplates`, kontrat odaklı Architecture yerleşimi ve `@harness /absorb` komutu.
- **Read-Only Jira (`stdio`) + Fortify (`http`) MCP Intake & Denetim:** `@harness /ticket <JIRA-KEY>` aktif Python/stdio Jira MCP üzerinden bileti read-only okuyup `PLANNED` DAG kurar (MCP kapalı/hatalıysa akışı kırmadan güvenle skip eder); `@harness /audit fortify` ise HTTP Fortify MCP + IDE Diagnostics özetini çıkarır.

Detaylı komut listesi için [COMMANDS.md](./COMMANDS.md), mimari kararlar için [AGENTS.md](./AGENTS.md) dosyalarına bakın.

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

1. `.env` dosyasını açıp ortamınıza göre düzenleyin (`HARNESS_UI_URL`, `HARNESS_LDAP_USER`/`PASS`, varsa `NEO4J_URI`/`NEO4J_PASSWORD` ve `POSTGRES_RO_URI`).
2. `architecture.manifest.json` varsayılan şablondur (git takibindedir). Yerel yol ve URL değişiklikleriniz otomatik olarak `.gitignore` içindeki **`architecture.manifest.local.json`** dosyasına yazılır ve varsa öncelikli okunur (`@harness /init apply` veya UI'dan kaydettiğinizde otomatik oluşur).
3. Önyüzdeki **Project** sekmesinden proje tipi, business açıklaması, high-level tag'ler ve her repo için ayrı `devUrl`, Sonar/Fortify URL ve aç/kapa ayarlarını düzenleyebilirsiniz.

---

## Adım 2 — (Opsiyonel) Lokal Neo4j 5.26 Community Başlatma (Docker'sız)

Neo4j olmadan da harness sorunsuz çalışır (`.harness\memory.json` otomatik devreye girer). Neo4j 5.26 Community kullanmak isterseniz:
- **Neo4j Desktop** üzerinden `5.26` veritabanını **Start** edin, **veya**
- Windows ZIP kurulumunda Neo4j klasöründe PowerShell ile çalıştırın:

```powershell
cd C:\neo4j-community-5.26
.\bin\neo4j.bat console
```

---

## Adım 3 — Python Backend Kurulumu, Testi ve Başlatılması (PowerShell)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

> **Not:** PowerShell `running scripts is disabled on this system` hatası verirse aynı pencerede şu komutu çalıştırıp tekrar aktifleştirin:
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

*(Opsiyonel — Local UI'da tarayıcı testi ve ekran görüntüsü almak için)* aynı `.venv` içinde Playwright ekleyin:

```powershell
pip install -e ".[browser]"
playwright install chromium
```

---

## Adım 4 — React Flow Canlı Graph UI Build (PowerShell)

**Yeni bir PowerShell penceresi** açın:

```powershell
cd C:\Projects\vscode-harness\ui
npm install
npm run build
```

`ui\dist` oluşturulduğunda çalışan Python backend arayüzü otomatik olarak **`http://127.0.0.1:8765`** adresinden sunar.

---

## Adım 5 — VS Code Eklentisini Derle ve VS Code'a Ekle (PowerShell)

```powershell
cd C:\Projects\vscode-harness\extension
npm install
npm run compile
```

### Yöntem A — Kalıcı Kurulum (`.vsix` paketi ile, önerilen)

```powershell
cd C:\Projects\vscode-harness\extension
npx --yes @vscode/vsce package
code --install-extension .\vscode-harness-0.3.5.vsix --force
```

VS Code içinden `Ctrl+Shift+P` → **`Developer: Reload Window`** çalıştırın.

### Yöntem B — Geliştirme / Debug Modu (`F5`)

```powershell
cd C:\Projects\vscode-harness\extension
code .
```

Açılan VS Code penceresinde **`F5`** tuşuna basarak **Extension Development Host** penceresini başlatın.

---

## Adım 6 — Multi-Root Workspace ve Günlük Kullanım

Repolarınızı (`ui`, `bff`, `core` veya kendi repo adlarınız) tek VS Code penceresinde açmak için bir `project.code-workspace` dosyası oluşturun:

```json
{
  "folders": [
    { "name": "ui", "path": "C:\\Projects\\ui" },
    { "name": "bff", "path": "C:\\Projects\\bff" },
    { "name": "core", "path": "C:\\Projects\\core" }
  ]
}
```

### Temel Kullanım
- Repo keşfi & seçimi: `@harness /init` → `@harness /init apply` (veya tek üst klasörden `@harness /init apply folderA=ui folderB=bff`)
- Dış bağımlılık keşfi: `@harness /init dep scan` veya `@harness /init dep add db2 | IBM DB2 | as400-mcp | AS400 sorguları`
- `AGENTS.md` / proje hafızası yükleme: `@harness /absorb project` (veya sohbet özeti/JSON için `@harness /absorb`)
- Sadece plan üretme (`PLANNED` -> Handoff veya Kuyruk): `@harness /plan [repo:ui] ...` veya `@harness /plan blueprint:full-stack-feature feature=Auth endpoint=/api/auth`
- Jira bileti & güvenlik denetimi (read-only MCP): `@harness /ticket LP-142` · `@harness /audit fortify`
- Tek repo / grup / proje görevi: `@harness /run [repo:ui] ...` veya `@harness /run [group:core+bff] ...`
- Canlı yönlendirme (ekran görüntüsü / browser ile) & kuyruk: `@harness /steer ...` · `@harness /queue ...`
- Canlı UI & Diagnostics: `Ctrl+Shift+P` → **`Harness: Open Live Execution Graph`** / **`Harness: Select Model`** / **`Harness: Select Worker Model`** veya **`http://127.0.0.1:8765`**
- Tüm komutlar ve görev şablonları: [COMMANDS.md](./COMMANDS.md)

---

## Fork & Upstream Güncelleme (Konfigürasyonları Bozmadan)

`.env`, `architecture.manifest.local.json`, `.harness/pipelines.json`, `.harness/memory.json` ve `.harness/runs/` `.gitignore` içindedir; UI/CLI'dan yaptığınız tüm yerel ayarlar bu dosyalarda kalır ve git takibindeki `architecture.manifest.json` şablonuna dokunulmaz. Forkunuzu upstream `main` ile çakışmasız güncellemek için:

```powershell
git remote add upstream https://github.com/dEMonaRE/vscode-harness.git
git fetch upstream
git rebase upstream/main
```
