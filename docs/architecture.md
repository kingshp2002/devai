# معماری DevAI

نسخه سند: 1.0 — فاز 1

این سند «قرارداد» پروژه است: هر کدی که بعداً نوشته می‌شود باید داخل همین مرزها بماند. هدف، دستیار چت‌بات‌گونه نیست؛ یک **سیستم مهندسی نرم‌افزار محلی** است که می‌تواند پروژه را بخواند، تحلیل کند، ابزار اجرا کند و در صورت تأیید، تغییر بدهد.

---

## ۱. اصول طراحی

| اصل | معنی عملی در کد |
|---|---|
| **Local-first** | هیچ درخواست شبکه‌ای در مسیر اجرای روزمره وجود ندارد. تنها نقطه اتصال، `127.0.0.1:11434` (Ollama) است. |
| **RAM-first** | هر قابلیت جدید باید در بودجه RAM سند §۱۰ جا شود؛ در غیر این صورت رد می‌شود. |
| **Modular & swappable** | مدل، embedding، vector store، ابزارها و حافظه همه پشت interface هستند. |
| **Secure by default** | ابزارها بدون مجوز صریح کار نمی‌کنند؛ نوشتن/اجرا نیاز به تأیید کاربر دارد. |
| **Testable** | منطق در `src/devai` و بدون I/O است؛ اسکریپت‌ها فقط لایه نازک اجرا هستند. |
| **No magic frameworks** | LangChain/LangGraph/LlamaIndex در نسخه اول استفاده نمی‌شوند (دلیل: §۱۲). |

## ۲. نمای کلی لایه‌ها

```text
┌──────────────────────────────────────────────────────────────┐
│  Interface                                                     │
│  Phase 3: CLI (rich/typer-less, stdlib) → Phase 10: React     │
├──────────────────────────────────────────────────────────────┤
│  Orchestration (Phase 6)                                       │
│  TaskRouter → AgentLoop (plan/act/observe, max_steps)          │
│  PermissionGate + AuditLog + SnapshotManager                   │
├──────────────────────────────────────────────────────────────┤
│  Capabilities                                                  │
│  Chat (Phase 3) │ Memory (Phase 4) │ RAG (Phase 5) │ Tools (7) │
├──────────────────────────────────────────────────────────────┤
│  Core                                                          │
│  LLMProvider ── OllamaClient   │  Config  │  Hardware/RAM      │
│  Storage: SQLite (sqlite3 stdlib) + vector index on BLOB       │
├──────────────────────────────────────────────────────────────┤
│  Runtime: Ollama (local) → Qwen2.5-Coder (0.5B / 1.5B, Q4_K_M) │
└──────────────────────────────────────────────────────────────┘
```

قاعده جهت وابستگی: **همیشه به سمت پایین**. `core` هیچ‌چیز از `capabilities` نمی‌شناسد؛ `capabilities` از `orchestration` مستقل است.

## ۳. ساختار پوشه‌ها (کامل، با فاز هر ماژول)

```text
devai/
├── pyproject.toml
├── .env.example
├── README.md
├── docs/                                   # این سند + roadmap + model-selection
├── scripts/                                # لایه نازک اجرا
│   ├── system_check.py                     # Phase 1 ✅
│   ├── setup_ollama.sh                     # Phase 1 ✅
│   ├── ollama_serve.sh                     # Phase 1 ✅
│   ├── benchmark_models.py                 # Phase 1 ✅
│   ├── ingest.py                           # Phase 5
│   └── benchmark_rag.py                    # Phase 5
├── src/devai/
│   ├── config.py                           # ✅ تنظیمات
│   ├── logging_setup.py                    # ✅ لاگ + redact
│   ├── utils/hardware.py                   # ✅ RAM/CPU از /proc
│   ├── llm/
│   │   ├── base.py                         # ✅ LLMProvider, ChatMessage, GenerationResult
│   │   ├── ollama_client.py                # ✅ چت استریمی، pull، unload
│   │   └── catalog.py                      # Phase 2: کاتالوگ مدل‌ها + سیاست انتخاب
│   ├── db/
│   │   ├── connection.py                   # Phase 2: sqlite3 + PRAGMA + migrations
│   │   └── schema.sql                      # Phase 2
│   ├── chat/
│   │   ├── session.py                      # Phase 3: مدیریت context و هرس پیام‌ها
│   │   └── context_builder.py              # Phase 3: ساخت prompt با بودجه توکن
│   ├── memory/
│   │   ├── store.py                        # Phase 4: CRUD حافظه
│   │   ├── short_term.py                   # Phase 4
│   │   └── retriever.py                    # Phase 4: جست‌وجوی حافظه
│   ├── rag/
│   │   ├── chunker.py                      # Phase 5: چانک آگاه از AST پایتون
│   │   ├── embedder.py                     # Phase 5: interface + backend محلی
│   │   ├── vector_store.py                 # Phase 5: SQLite + cosine با numpy
│   │   └── pipeline.py                     # Phase 5: ingest → search → cite
│   ├── agent/
│   │   ├── loop.py                         # Phase 6
│   │   ├── router.py                       # Phase 6: تشخیص نوع وظیفه
│   │   └── permissions.py                  # Phase 6
│   ├── tools/
│   │   ├── base.py                         # Phase 7: Tool ABC + manifest JSON
│   │   ├── fs.py                           # read/write/list با sandbox
│   │   ├── python_exec.py                  # اجرا با timeout + RLIMIT
│   │   ├── tests_runner.py                 # pytest runner
│   │   ├── analyzer.py                     # AST/import cycle/complexity
│   │   └── git.py                          # Git Analyzer (read-only)
│   ├── project/                            # Phase 8: شناخت پروژه Django/Python
│   │   └── inspector.py
│   ├── integrations/github/                # Phase 9: فقط-read
│   │   └── client.py
│   └── cli/main.py                         # Phase 3
└── tests/
```

## ۴. قراردادهای اصلی (Interfaces)

### ۴.۱ LLM

```python
class LLMProvider(Protocol):
    def is_running(self) -> bool: ...
    def list_models(self) -> list[dict]: ...
    def chat(self, messages: Sequence[ChatMessage], *, model: str | None = None,
             options: dict | None = None, on_token: Callable[[str], None] | None = None
             ) -> GenerationResult: ...
    def unload(self, model: str | None = None) -> None: ...
```

`GenerationResult` علاوه بر متن، آمار واقعی Ollama را نگه می‌دارد (`prompt_tokens`, `eval_duration_ns`, `ttft_seconds`, `tokens_per_second`). به این ترتیب «سرعت» همیشه یک عدد اندازه‌گیری‌شده است، نه ادعا.

### ۴.۲ Tool

```python
class Tool(ABC):
    name: str
    description: str
    schema: dict            # JSON Schema برای آرگومان‌ها
    permission: Permission  # READ | WRITE | EXEC | DANGEROUS

    @abstractmethod
    def run(self, **kwargs) -> ToolResult: ...
```

هر Tool باید: (۱) ورودی را اعتبارسنجی کند، (۲) در `AuditLog` ثبت شود، (۳) اگر `WRITE` است snapshot بگیرد، (۴) خروجی را truncate‌شده برگرداند (تا context منفجر نشود).

### ۴.۳ Retriever

```python
class Retriever(Protocol):
    def upsert(self, documents: list[Document]) -> None: ...
    def search(self, query: str, *, k: int = 6, project_id: str | None = None) -> list[Hit]: ...
```

RAG به مدل زبانی وابسته نیست: `Embedder` جدا از `LLMProvider` است؛ می‌توان embedding را از Ollama یا از یک مدل ONNX کوچک گرفت.

## ۵. مدل داده (SQLite)

یک فایل: `data/db/devai.sqlite3`. حالت `WAL`، `foreign_keys=ON`، `synchronous=NORMAL`.

| جدول | فیلدهای کلیدی | کاربرد |
|---|---|---|
| `projects` | id, name, root_path, stack_json, created_at | تفکیک دانش هر پروژه |
| `conversations` | id, project_id, title, created_at | نشست‌ها |
| `messages` | id, conversation_id, role, content, tokens, created_at | Short-Term Memory |
| `memories` | id, scope(global/project), project_id, kind(preference/decision/fact/issue), content, importance, embedding BLOB, created_at, updated_at | Long-Term + Project Memory |
| `knowledge_files` | id, project_id, path, sha256, mtime, size, status | فایل‌های ایندکس‌شده |
| `chunks` | id, file_id, ordinal, start_line, end_line, text, content_hash | واحد بازیابی |
| `chunk_vectors` | chunk_id, model, dim, vector BLOB | embedding (float32) |
| `tool_audit` | id, ts, tool, args_json, permission, approved, ok, duration_ms, result_summary | ثبت عملیات |
| `file_snapshots` | id, ts, path, sha256_before, sha256_after, blob_path | Rollback |
| `settings_kv` | key, value | تنظیمات runtime |

**چرا SQLite به‌جای ChromaDB؟** ChromaDB وابستگی‌هایی (duckdb/onnxruntime/tokenizers) با مصرف RAM و حجم نصب بالا اضافه می‌کند؛ برای چند هزار چانک، جست‌وجوی brute-force با numpy سریع‌تر از سرباری است که آن سرویس تحمیل می‌کند. لایه `vector_store.py` پشت interface است، پس اگر بعداً حجم دانش بزرگ شد، می‌توان FAISS یا Chroma را جایگزین کرد بدون تغییر بقیه کد.

## ۶. جریان یک درخواست (Agent)

```text
user input
   │
   ▼
ContextBuilder ── memories (top-k) + RAG hits (top-k) + last N messages
   │
   ▼
TaskRouter ── classify: question | code_change | test_run | project_analysis | knowledge
   │
   ▼
AgentLoop (max_steps=6, budget: tokens, seconds)
   ├─ LLM proposes tool call (JSON)  ◄──────────────┐
   ├─ PermissionGate: READ→ok | WRITE/EXEC→needs approval
   ├─ Tool.run() → ToolResult
   ├─ AuditLog + Snapshot (before write)
   └─ observe result → next step or final answer ───┘
   │
   ▼
Answer + citations (file:line) + list of executed actions
```

قواعد سخت: حداکثر ۶ گام؛ در هر گام فقط **یک** tool call؛ اگر مدل خروجی نامعتبر داد، دو بار retry و سپس توقف با گزارش خطا (بدون حلقه بی‌پایان).

## ۷. RAG (Phase 5)

1. **کشف فایل**: با احترام به `.gitignore` و فیلتر پسوندها (`.py .html .js .css .md .toml .yml .txt`)، با سقف حجم هر فایل.
2. **چانک‌بندی آگاه از کد**: برای `.py` با `ast` روی مرز `FunctionDef/ClassDef` برش می‌زنیم (به‌همراه سطرها و نام ماژول)؛ اگر تکه بزرگ‌تر از بودجه بود، پنجره ۶۰ سطری با ۱۵ سطر هم‌پوشانی. برای بقیه فایل‌ها همان پنجره سطری.
3. **Embedding محلی**: backend پیش‌فرض `nomic-embed-text` روی همان Ollama (بارگذاری کوتاه، سپس unload)؛ backend جایگزین ONNX کوچک. ابعاد و نام مدل کنار هر بردار ذخیره می‌شود تا تغییر مدل، بردارهای قبلی را خراب نکند.
4. **ذخیره**: BLOB از `float32` + نرمال‌سازی L2 در زمان نوشتن ⇒ شباهت = dot product.
5. **بازیابی**: ترکیب dense (cosine) و lexical (BM25 ساده روی `text`) با وزن قابل تنظیم؛ فیلتر اجباری `project_id` تا دانش پروژه‌ها مخلوط نشود.
6. **استناد**: هر پاسخ باید `path:start_line-end_line` منابع بازیابی‌شده را نشان دهد.
7. **کلید سند `(root, path)` است** (schema v2): یک دیتابیس می‌تواند چند پروژه را نگه دارد و `app.py` در دو پروژه همدیگر را بازنویسی نمی‌کند. مهاجرت از v1 در `db/connection.py` انجام می‌شود.
8. **بدون کهنگی**: فایل تغییرکرده‌ای که خواندنی نیست یا چانک ندارد، چانک‌های قدیمی‌اش حذف می‌شوند؛ متن حذف‌شده از دیسک سرو نمی‌شود.

## ۸. حافظه سه‌گانه

| نوع | محل | سیاست |
|---|---|---|
| **Short-Term** | جدول `messages` + پنجره توکنی | هرس تدریجی: خلاصه‌سازی پیام‌های قدیمی با مدل، نگه‌داشتن N پیام آخر |
| **Long-Term** | جدول `memories` با `scope=global` | فقط چیزهای پایدار: ترجیحات سبک کد، تصمیم‌های معماری، درس‌های حل مشکل. نوشتن فقط با تأیید کاربر یا دستور صریح |
| **Project** | `memories` با `scope=project` | به `projects.id` قفل است؛ هیچ جست‌وجویی بدون `project_id` به آن دست نمی‌زند |

هر رکورد حافظه: `content` کوتاه و یک‌جمله‌ای، `kind`، `importance` (۰-۱)، و embedding برای جست‌وجوی معنایی. عملیات `list/search/update/delete` در CLI موجود خواهد بود.

## ۹. امنیت

| تهدید | کنترل |
|---|---|
| خواندن/نوشتن خارج از پروژه | `resolve()` + `is_relative_to(allowed_roots)`؛ symlink هم resolve می‌شود |
| افشای رمز | مسدودسازی `.env*`, `*.pem`, `*.key`, `id_rsa`, `.git/` و redact در لاگ‌ها |
| اجرای دستور خطرناک | لیست سیاه (`rm -rf /`, `mkfs`, `dd of=/dev/*`, `shutdown`, `curl | sh`)؛ همیشه تأیید کاربر |
| ناهم‌خوانی اعتبارسنجی و اجرا | یک اسکنر نقل‌قول‌آگاه + `shlex.split` → argv؛ همان argv با `shell=False` اجرا می‌شود. `;`، `|`، `>`، backtick، `$(`، `${`، چندخطی و مسیر مطلق اجرایی رد می‌شوند |
| دستور ناشناخته به‌جای ابزار شناخته‌شده | نام برنامه باید نام ساده باشد (`ls`، نه `/tmp/evil/ls`)؛ ارجاع به فایل مخفی ممنوع |
| دستور داخل محتوای پروژه (prompt injection) | هر متن پروژه داخل `<<<UNTRUSTED-PROJECT-DATA>>>` بسته می‌بندد و قاعدهٔ سیستمی می‌گوید داده است؛ الگوهای مشکوک در audit ثبت می‌شوند؛ مجوز فقط در پایتون صادر می‌شود |
| گزارش موفقیت بدون تأیید | `QualityReport.verified` فقط وقتی true است که یک check واقعاً اجرا و پاس شده باشد؛ `outcome` صریح هر مسیر خروج |
| فرار حافظه/CPU | `timeout`, `RLIMIT_AS`, `RLIMIT_CPU`, حد خروجی stdout، محیط پاک‌شده |
| تغییر غیرقابل بازگشت | snapshot قبل از نوشتن در `data/snapshots/` + دستور `devai rollback <id>` |
| بی‌ردّی | `tool_audit` برای هر فراخوانی ابزار (زمان، آرگومان، نتیجه، تأییدکننده) |
| محتوای نامعتبر از اینترنت (Phase 9) | خروجی GitHub به‌عنوان داده غیرقابل‌اعتماد: بدون اجرای دستور، بدون دنبال‌کردن دستور داخل فایل‌ها، سقف حجم/تعداد |

هر ابزار دقیقاً یک `Permission` دارد و `PermissionGate` تنها جایی است که این تصمیم را می‌گیرد — نه خود ابزار.

## ۱۰. مدیریت RAM (بودجه واقعی)

اندازه‌گیری‌شده روی این دستگاه (۶.۹ GiB کل، ~۲.۱ GiB آزاد در حالت idle):

| مصرف‌کننده | حدود |
|---|---|
| سیستم‌عامل + دسکتاپ | ۲.۵ – ۳.۵ GB |
| `ollama serve` (بدون مدل) | ~۵۰ MB |
| Qwen2.5-Coder 0.5B Q4_K_M (وزن‌ها روی دیسک) | ~۳۵۰–۴۰۰ MB |
| Qwen2.5-Coder 1.5B Q4_K_M | ~۱.۰–۱.۱ GB |
| KV cache با `num_ctx=4096` | ~۱۰۰ MB (0.5B) – ~۳۰۰ MB (1.5B) |
| پروسه Python (FastAPI + کد ما) | ۶۰–۱۲۰ MB |
| مدل embedding کوچک | ۹۰–۱۵۰ MB |

قواعد الزامی:

1. **یک مدل هم‌زمان**: `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`.
2. **`num_ctx` کوچک**: ۲۰۴۸ برای پرسش‌های کوتاه، ۴۰۹۶ برای تحلیل فایل؛ هرگز 8k+ بدون اندازه‌گیری.
3. **Unload صریح** بعد از کارهای سنگین (`keep_alive=0`)؛ قبل از ایندکس‌کردن، مدل زبانی آزاد می‌شود.
4. **RAM guard**: اگر `MemAvailable < DEVAI_MIN_FREE_RAM_MB` باشد، عملیات سنگین با پیام روشن رد می‌شود (نه swap thrash).
5. **بدون numpy سنگین در مسیر چت**: numpy فقط داخل RAG استفاده می‌شود.
6. **پرهیز از سرویس دائمی اضافه**: هیچ دیتابیس/بروکر جداگانه‌ای اجرا نمی‌شود.

Swap فقط به‌عنوان ترمز اضطراری است؛ اگر مدلی باعث swap فعال شود، آن مدل برای این دستگاه مناسب نیست.

## ۱۱. آمادگی برای GitHub (Phase 9 — پیاده‌سازی نمی‌شود، فقط جای آن باز است)

```python
class RepoSource(Protocol):
    def search_repos(self, query: str, limit: int) -> list[RepoSummary]: ...
    def tree(self, repo: str, ref: str | None) -> list[TreeEntry]: ...
    def read_file(self, repo: str, path: str, ref: str | None) -> str: ...
    def license_info(self, repo: str) -> LicenseInfo: ...
```

سه پیاده‌سازی آینده: `LocalRepoSource` (پوشه روی دیسک)، `GitHubApiSource` (توکن در `.env`، فقط GET)، `CachedSource` (ذخیره در SQLite تا سهمیه API مصرف نشود). تحلیل همیشه با مدل محلی انجام می‌شود و خروجی با «شواهد» (path/line) همراه است.

## ۱۲. تصمیم‌های فنی و گزینه‌های رد‌شده

| تصمیم | دلیل |
|---|---|
| Ollama به‌جای llama.cpp خام | مدیریت مدل/کوانتیزاسیون/جریان token آماده است؛ هزینه RAM سرویس ~۵۰MB است. |
| Qwen2.5-Coder 0.5B به‌عنوان پیش‌فرض | تنها مدل کدنویسی‌ای که با ~۲GB آزاد جا می‌شود؛ تصمیم نهایی بر اساس بنچمارک `docs/model-selection.md`. |
| SQLite + brute-force vector | بدون سرویس اضافه، صفر RAM اضافی، کافی برای ۱۰⁴ چانک. |
| بدون LangChain / LangGraph / LlamaIndex | برای این مقیاس، سربار انتزاع و وابستگی بیشتر از سود است؛ حلقه Agent ~۲۰۰ خط کد قابل تست است. |
| بدون Docker | محدودیت صریح پروژه؛ همه‌چیز در venv و `.tools/`. |
| Python 3.12 به‌جای 3.14 سیستم | چرخ‌های آماده برای کل اکوسیستم (pydantic/numpy/pytest) تضمین‌شده است. |
