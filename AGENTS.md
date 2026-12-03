# AGENTS.md — `vscode-harness` Proje Anayasası ve Mimari Kararlar

## 1. Bu Projeyi Neden Yaptık ve Ne İşimize Yarar?
Kurumsal ortamlarda birden fazla repodan (**ör. Angular 22 UI, Java 25 / Spring 4.1.3 BFF, Python Flask/LangGraph/Langfuse Core, Neo4j 5.26 + PostgreSQL**) oluşan projelerde geliştirme yaparken iki temel darboğaz vardır:
1. Harici OpenAI/Anthropic HTTP API anahtarına izin verilmez; yalnızca VS Code Copilot Chat (`vscode.lm`) kullanılabilir ve sert limitler vardır (**200k input / 32k output**, **max 1–2 eşzamanlı istek**, 3. istek fail olur).
2. Normal sohbet ajanları tek adımda durur, repolar arası kontrat değişikliklerini unutur, eski kod/hata birikiminde bağlamı şişirir ve canlı yürütmeyi görselleştirmez.

`vscode-harness`, mevcut Copilot oturumunu **iş bitene kadar durmayan**, repo-bazlı bağlam izole eden, kalite/güvenlik ve tarayıcı kapılarından geçiren **otonom bir çoklu-repo (veya tek-repo) orkestratörü**dür.

---

## 2. Temel Mimari Kararlar

1. **Harici LLM API Yok — Yalnızca `vscode.lm`:**
   - Python backend hiçbir dış LLM isteği yapmaz. Tüm planlama, kod üretimi ve `/absorb` çağrıları `extension/src/llmClient.ts` içindeki `CopilotLlmClient` üzerinden geçer.
   - `ConcurrencyGate` eşzamanlı çağrıyı sert biçimde `[1, 2]` aralığına kilitler (varsayılan `1`). `TokenBudgetGuard` ve `HierarchicalContextBuilder` girdi bağlamını `160k` soft cap içinde tutar.
2. **İnce Extension + Python Backend (FastAPI/WS) + React Flow UI:**
   - VS Code extension yalnızca `vscode.lm`, `vscode.lm.tools`, `vscode.languages.getDiagnostics()`, `vscode.workspace.fs` ve `simpleBrowser.show` köprülerini tutar.
   - Tüm DAG state makinesi, hafıza, context bütçesi, repo keşfi, pipeline/execution geçmişi ve Playwright tarayıcı kontrolü `backend/harness/` altındadır.
3. **Esnek 1..N Repo Topolojisi & Otomatik Keşif:**
   - Sabit `ui/bff/core` kısıtı yoktur; `architecture.manifest.json` 1, 2 veya N repo tanımını destekler.
   - `repo_discovery.py` (`@harness /init` ve `Auto-Extract Info`) repolardaki `AGENTS.md`, `SKILL.md`, `DESIGN.md`, `package.json`, `pom.xml`/`build.gradle`, `pyproject.toml`, `sonar-project.properties`, `application.yml`, `angular.json` ve `.env.example` anahtarlarını otomatik okur (secret değerleri okunmaz).
4. **Hafıza Yönetimi (Neo4j 5.26 + Offline JSON Auto-Flush):**
   - Hafıza `project` ve repo anahtarına göre izole edilir (`MemoryStore`).
   - Neo4j kapalıyken kayıtlar `.harness/memory.json` dosyasına `synced_to_neo4j=false` olarak yazılır; Neo4j erişilebilir olduğunda bir sonraki yazmada veya `POST /api/memory/sync` ile otomatik olarak Neo4j'e `MERGE` edilir ve `(scope, title)` ile tekilleştirilir.
   - Node tamamlandığında ekstra LLM çağrısı yapmadan `learnedMemories` alanından otomatik hafıza çıkarılır.
5. **Dinamik MCP Keşfi & Güvenlik Kapıları (Sonar / Fortify):**
   - `extension/src/toolDiscovery.ts` çalışma anında `vscode.lm.tools` üzerinden aktif MCP'leri keşfeder; MCP yoksa `vscode.languages.getDiagnostics()` (SonarLint/ESLint/Checkstyle/Ruff) ve CLI'a düşer.
   - **Sonar:** Major+ bulgular ve Quality Gate geçene kadar düzeltilir; düzeltme sonrası fonksiyonel akışın bozulmadığından emin olmak için build/test/browser **regresyon doğrulaması** tekrarlanır.
   - **Fortify (Read-Only MCP):** Uzaktaki Fortify bulgularını kapatma yetkisi yoktur; false positive olanlar kural ID, dosya:satır, URL ve gerekçesiyle audit listesine (`GET /api/reports/false-positives`) kaydedilir.
   - Büyük legacy issue yığınlarına takılmamak için repo bazlı `enabled` anahtarı ve varsayılan `changed_files_only` kapsamı kullanılır.
6. **Git Bağımsız Pipelines & Sayfalı Executions + Tail-First `/absorb`:**
   - `.harness/pipelines.json` ve `.harness/runs/*.json` git reposu olmadan çalışır.
   - `/absorb` komutu eski sohbetin **son kısmına** (son karar ve kalan işlere) odaklanır; kullanıcı konu belirtirse ilgili bölümleri süzer.
7. **Tek Pencerede Paralel Çoklu-Chat Güvenliği:**
   - Aynı VS Code penceresindeki paralel `@harness` sohbetleri tekil `ConcurrencyGate`'i paylaşır (Copilot eşzamanlı istek sınırı korunur) ve `activeRuns` haritasıyla bağımsız yönetilir.
   - `[repo:x]` ve `[group:x+y]` etiketleri backend'de sert `allowed_repos` kısıtına çevrilir; aynı repoyu hedefleyen iki koşu `next_ready_with_locks` ile sıraya alınır (`waiting_on_lock`).
   - Upstream kontrat değiştiğinde diğer aktif koşulara `Cross-run contract drift` uyarısı ve `INVALIDATED` işareti yayılır; `resolveWorkspaceFolder` çoklu workspace'te eşleşmeyen repoda sessizce ilk klasöre yazmaz.
8. **Fork-Güvenli Yerel Konfigürasyon İzolasyonu:**
   - `architecture.manifest.json` git takibindeki şablondur; `HARNESS_MANIFEST_PATH` açıkça verilmedikçe `load_settings()` varsa `architecture.manifest.local.json` dosyasını okur ve tüm UI/API/`@harness /init apply` yazımları `.gitignore` içindeki `architecture.manifest.local.json`'a yapılır (`.harness/pipelines.json` da git takibi dışındadır). Böylece fork'larda `upstream/main` güncellemesi yerel ayarları bozmaz ve PR'lara sızmaz.
9. **Hibrit Model Seçimi & Global Copilot Talimat Fallback'i:**
   - `CopilotLlmClient` tüm `vscode.lm.selectChatModels({})` sağlayıcılarını (custom/enterprise modeller dahil) destekler; varsayılan olarak aktif Chat picker modelini (`request.model`) izler ve `vscodeHarness.pinnedModelId` (`Harness: Select Model`) ile sabitlenebilir. Model nesnesi istek ömrü dışında tutulmaz, yalnızca metin metadata'sı Diagnostics'e aktarılır.
   - Proje veya repoda `.github/copilot-instructions.md` yoksa `find_global_copilot_instructions` kullanıcı düzeyindeki global VS Code / `~/.copilot` talimatlarını otomatik bağlama ve Diagnostics'e ekler.
10. **Özelleştirilebilir Görev Şablonları & Kontrat-Odaklı Architecture:**
   - `manifest.project.taskTemplates` görev çubuğu şablonlarını config üzerinden yönetir; `discover_dependencies_from_repos` (`@harness /init dep scan`) ve `POST /api/manifest/dependencies` dış bağımlılıkları (`db2`, `redis` vb.) okuyup Architecture grafında bağlı oldukları reponun üst/alt eksenine hizalar.
11. **Canlı Steering, Multimodal Ekler, Blok Çıktı Protokolü & FIFO Kuyruk:**
   - Chat ekleri (`request.references` — dosya, URL/integrated browser bağlamı ve `LanguageModelDataPart.image(...)` ekran görüntüleri) hem ilk planlamaya hem de canlı `@harness /steer` (veya aktif koşu varken düz `@harness <yönlendirme>`) çağrılarına aktarılır.
   - Node yürütmesi JSON string kaçış kırılganlığını önlemek için `<<<SUMMARY>>>` / `<<<FILE path="...">>>` / `<<<META_JSON>>>` blok protokolünü kullanır ve fallback'te JSON string/fence onarımını uygular.
   - `maxConcurrentRequests` (`1` veya `2`) dolu olduğunda yeni görevler `POST /api/tasks/queue` ile FIFO kuyruğuna alınır (`@harness /queue` veya otomatik) ve aktif koşu bitince sıradan yürütülür.
   - Yeni görevler önce `PLANNED` (`initial_status="PLANNED"`) DAG olarak oluşturulur: aktif iş yoksa otomatik başlar (`POST /api/runs/{id}/start`); aktif iş varsa Copilot Agent Handoff (`GET /api/runs/{id}/handoff`) veya Harness FIFO Kuyruğu seçeneği sunulur. İşçi yürütme ayrı bir `vscodeHarness.workerModelId` (`gpt-6 luna` vb.) kullanabilir ve `429` limitinde hata yerine 10 saniyelik akıllı bekleme sonrası `PLANNED` + FIFO kuyruğa park edilir.
12. **Software Factory Katmanı (`Scorecard`, `Blueprints`, Read-Only `Jira`/`Fortify` MCP):**
   - `GET /api/metrics/scorecard` `.harness/runs/*.json` verilerinden model (`model_id`, `planner_model`), repo ve gate bazlı first-pass oranları ile token metriklerini üretir.
   - `PipelineStore` parametreli hazır DAG Blueprint'lerini (`variables`, `nodes_template`, `POST /api/pipelines/{id}/instantiate`, `POST /api/runs/{id}/save-blueprint`) destekler (`0` LLM plan token).
   - `toolDiscovery.ts` `jira` ve `fortify` kategorilerini sınıflandırır; `invokeMcpToolSafe` timeout + try/catch korumasıyla `stdio` Python Jira `.exe` hatalarında akışı kırmadan skip eder ve her zaman read-only çalışır.

---

## 3. Dizin Yapısı ve Doğrulama Komutları

- `architecture.manifest.json`: Proje profili, business açıklaması, `skills`, `gates`, repo tanımları ve kontrat kuralları.
- `backend/harness/`: FastAPI sunucusu, `DagEngine`, `MemoryStore`, `PipelineStore`, `HierarchicalContextBuilder`, `repo_discovery`, `Verifier`, `BrowserInspector`.
- `ui/`: React 19 + `@xyflow/react` canlı graf, Pipelines, Executions, Diagnostics, False Positives, Memory ve Project ekranları.
- `extension/`: TypeScript VS Code eklentisi (`@harness` chat participant + Webview + MCP/Diagnostics köprüsü).

Bu repo üzerinde değişiklik yaparken **her zaman** şu 3 doğrulamayı çalıştırın:
```bash
cd backend && .venv/bin/pytest -v
cd ../ui && npm run build
cd ../extension && npm run compile
```

---

## 4. Ajanlar İçin Çalışma Kuralları
- Harici OpenAI/Anthropic SDK veya key gerektiren kod ekleme.
- Eşzamanlı `vscode.lm` çağrı sınırını (`maxAllowedConcurrent: 2`) aşma.
- Dosya yazımlarında `applyWorkspaceFile` içindeki path-traversal korumasını asla gevşetme.
- `.env` veya gerçek kimlik bilgilerini loglama / repoya ekleme; keşifte yalnızca `.env.example` anahtar adlarını oku.
- Runtime manifest yazımlarında git takibindeki `architecture.manifest.json` şablonunu kirletme; `cfg.manifest_write_path` (`architecture.manifest.local.json`) üzerinden yaz.
- Extension kodu (`extension/`) her değiştiğinde `extension/package.json` versiyonunu artır: küçük hata/iyileştirme güncellemelerinde patch (`0.2.1`, `0.3.1`), yeni özellik veya köklü değişikliklerde minor (`0.3.0`) yükselt.
