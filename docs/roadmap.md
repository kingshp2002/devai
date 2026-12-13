# نقشه راه اجرایی DevAI

قاعده کلی: **هیچ فازی شروع نمی‌شود تا فاز قبلی خروجی اجراشدنی و تست‌شده داشته باشد.** برای هر فاز، «معیار پذیرش» قابل اندازه‌گیری است.

## وضعیت واقعی (۲۰۲۶-۱۲-۰۳)

| فاز | وضعیت | مدرک |
|---|---|---|
| ۱ — آماده‌سازی سیستم | ✅ | بنچمارک واقعی: ۲۲.۳ tok/s، peak RSS ۵۶۰MB |
| ۲ — هسته (DB/کاتالوگ/doctor) | ✅ | `devai doctor`، schema v1، تست idempotent |
| ۳ — چت | ✅ | `devai chat` و `--once` با ذخیره گفتگو |
| ۴ — حافظه | ✅ | سه لایه با scope پروژه، تست‌شده |
| ۵ — RAG | ✅ | ۸۰ فایل / ۵۹۰ چانک در ۱.۹ ثانیه، پاسخ با citation |
| ۶ — Agent | ✅ | حلقه bounded با بودجه نوشتن، تست با provider ساختگی |
| ۷ — ابزارهای توسعه | ✅ | ۱۳ ابزار + snapshot + audit (rollback CLI هنوز ندارد) |
| ۸ — درک پروژه | ✅ | اسکنر + گراف import |
| ۹ — GitHub (read-only) | ⏳ | فقط `git` محلی پیاده شده |
| ۱۰ — گردش‌کار قابل‌اعتماد کدنویسی | ✅ | checkpoint/rollback + workflow ۱۲ مرحله‌ای + خروجی ساختاریافته |
| ۱۱ — قابلیت اطمینان agent و مهندسی context | ✅ | `replace_lines` + ادغام ویرایش‌ها + تست پیش‌اجرا + context فایل کامل |
| ۱۲ — هوش مهندسی جنگو | ✅ | پروفایل، مهاجرت، انتخاب تست، هوش import؛ بنچمارک ۹ تسکی |
| ۱۳ — رابط گرافیکی | ✅ | در فاز ۱۴ انجام شد: React + stdlib HTTP؛ `docs/web-api.md` |
| ۱۴ — رابط وب محلی | ✅ | داشبورد، چت streaming، مرور پروژه، تأیید/رد، rollback |
| ۱۴٫۲ — بازبینی نهایی و آمادگی استقرار | ✅ | ۲۵۶ تست، `ruff` تمیز، build فرانت، `docs/production-readiness.md` |
| ۱۵ — ممیزی امنیت، اطمینان و ایندکس (۲۰۲۶-۱۲-۱۳) | ✅ | ۳۳۷ تست (۸۱ تست جدید)، اجرای argv بدون shell، محتوای پروژه به‌عنوان داده، outcome صادق، schema v2 |
| ۱۶ — بسته‌بندی انتشار ۰.۱.۰ (۲۰۲۶-۱۲-۱۴) | ✅ | آرشیو بازسازی‌شده + SHA256، نصب تمیز تست‌شده، `docs/production-readiness.md` §۸ |

۳۳۷ تست pytest سبز؛ `ruff check` تمیز؛ باندل فرانت ساخته می‌شود.

---

## Phase 1 — System Preparation ✅

**هدف:** شناخت دقیق سخت‌افزار، نصب runtime محلی، انتخاب مدل بر اساس اندازه‌گیری.

خروجی‌ها:
- `scripts/system_check.py` → گزارش JSON سخت‌افزار در `data/reports/`
- `scripts/setup_ollama.sh` → نصب کاربری Ollama در `.tools/ollama`
- `scripts/ollama_serve.sh` → سرور با `MAX_LOADED_MODELS=1`, `NUM_PARALLEL=1`
- `scripts/benchmark_models.py` → TTFT، tokens/s، peak RSS برای هر مدل
- `docs/model-selection.md` → تصمیم مستند مدل

**معیار پذیرش:** تست‌های pytest سبز؛ پاسخ مدل 0.5B با RAM اندازه‌گیری‌شده زیر بودجه؛ عدد tokens/s ثبت‌شده.

---

## Phase 2 — Core Engine

**هدف:** هسته پایدار: DB، مهاجرت‌ها، کاتالوگ مدل و سیاست انتخاب مدل.

- `db/connection.py` + `db/schema.sql` (WAL، foreign_keys، نسخه‌بندی schema)
- `llm/catalog.py`: فهرست مدل‌های مجاز با `ram_estimate_mb`, `speed_class`, `quality_class`
- `ram_guard`: رد کردن درخواست وقتی RAM کافی نیست
- CLI حداقلی: `devai models list`, `devai doctor`

**معیار پذیرش:** `devai doctor` روی سیستم تمیز کار می‌کند؛ تست مهاجرت idempotent؛ DB در دو اجرا خراب نمی‌شود.

---

## Phase 3 — Chat System

**هدف:** مکالمه واقعی با مدیریت context.

- `chat/session.py` (ذخیره پیام‌ها، هرس و خلاصه‌سازی)
- `chat/context_builder.py` (بودجه توکن، تزریق system prompt، حذف تکراری‌ها)
- `cli/main.py`: REPL با streaming، دستورهای `/model`, `/ctx`, `/clear`, `/stats`

**معیار پذیرش:** چت ۲۰ پیامی بدون خطای context overflow؛ نمایش tokens/s و زمان پاسخ در هر نوبت.

---

## Phase 4 — Memory

**هدف:** حافظه Short-Term / Long-Term / Project.

- `memory/store.py` + `short_term.py` + `retriever.py`
- دستورهای `devai memory add|list|search|edit|delete`
- جداسازی اجباری `project_id`

**معیار پذیرش:** دو پروژه ساختگی؛ جست‌وجو در یکی هرگز نتیجه دیگری را برنگرداند (تست خودکار).

---

## Phase 5 — RAG

**هدف:** دانش اختصاصی با استناد.

- `rag/chunker.py` (AST برای پایتون)، `embedder.py`, `vector_store.py`, `pipeline.py`
- `scripts/ingest.py --path ... --project ...`، `scripts/benchmark_rag.py`
- دستورهای `devai kb add|remove|search|sources`

**معیار پذیرش:** پرسش درباره یک تابع مشخص پروژه، پاسخ با `path:line` درست؛ حذف فایل ⇒ حذف چانک‌ها و بردارها؛ RAM اضافه‌شده < ۲۰۰MB.

---

## Phase 6 — Agent

**هدف:** تصمیم‌گیری و مدیریت ابزار.

- `agent/router.py`, `agent/loop.py` (max_steps=6), `agent/permissions.py`
- `tools/base.py` + AuditLog + PermissionGate

**معیار پذیرش:** سه سناریو (پرسش ساده، خواندن فایل، تغییر فایل) با مسیر درست؛ تلاش برای نوشتن بدون تأیید رد شود؛ حلقه بی‌پایان ممکن نباشد.

---

## Phase 7 — Developer Tools

**هدف:** ابزارهای واقعی مهندسی.

- `fs` (read/write/patch/list با sandbox)، `python_exec` (timeout + RLIMIT)، `tests_runner`، `analyzer` (AST، import cycle، پیچیدگی)، `git` (read-only)
- Snapshot + `devai rollback`

**معیار پذیرش:** اجرای pytest یک پروژه نمونه و گزارش خلاصه؛ rollback فایل تغییر‌یافته را دقیقاً به حالت قبل برگرداند؛ تست امنیتی: `../../etc/passwd` رد شود.

---

## Phase 8 — Project Intelligence

**هدف:** درک پروژه Django/Python.

- `project/inspector.py`: کشف `manage.py`, `settings.py`, `INSTALLED_APPS`, URLها، مدل‌ها، وابستگی‌ها، ساختار کلی
- تولید «کارت پروژه» و ذخیره در Project Memory

**معیار پذیرش:** روی یک پروژه Django نمونه، لیست appها/مدل‌ها/مسیرها درست استخراج شود.

---

## Phase 9 — GitHub Integration (Read-Only)

**هدف:** تحلیل Open Source با شواهد.

- `integrations/github/client.py` با `RepoSource` interface
- کش محلی، محدودیت نرخ، بررسی License
- تمام خروجی اینترنت = داده غیرقابل‌اعتماد

**معیار پذیرش:** با توکن در `.env` فقط GET انجام شود؛ هیچ نوشتنی ممکن نباشد؛ گزارش شامل license و لینک شواهد باشد.

---

## Phase 10 — Reliable Coding Workflow ✅

**هدف:** DevAI بتواند روی یک پروژه واقعی تغییر مطمئن بدهد، نه اینکه فقط کد پیشنهاد بدهد.

- `gitops/`: کشف مخزن، `status`/`diff`، checkpoint با `git stash create` + کپی بایت‌به‌بایت فایل‌های هدف،
  rollback امن (فقط فایل‌هایی را برمی‌گرداند که هش فعلی‌شان با چیزی که DevAI نوشته یکی است)،
  prune خودکار، commit فقط با تأیید و هرگز push.
- `agent/edits.py`: پلن JSON ساختاریافته (`path`/`action`/`old`/`new`) → اعتبارسنجی مسیر، secret،
  یکتایی، وجود `old` و syntax قبل از هر نوشتن؛ نوشتن فقط با `ApprovalGrant` که digest آن با
  diff تأییدشده برابر باشد. استنادهای مدل (`file.py:6-10 (...)`) به مسیر واقعی تبدیل می‌شوند.
- `agent/workflow.py`: understand → retrieve → dependencies → plan → propose → show-diff →
  approve → checkpoint → apply → verify → repair → final-diff → report؛ تعداد repair محدود و
  توقف در تکرار همان خطا.
- `rag/context.py`: context انتخابی با بودجه توکن، حذف هم‌پوشانی، سقف هر فایل، و امضای
  همسایه‌های import graph.
- `quality/`: syntax، ruff، import، type، Django و pytest؛ هیچ نتیجه‌ای بدون اجرای واقعی گزارش نمی‌شود.
- `checkpoint` و `quality_check` به‌عنوان ابزار مدل؛ `devai code fix`, `devai checkpoint`, `devai quality`.

**معیار پذیرش:** همه تست‌ها سبز؛ بنچمارک واقعی روی پروژه Django با verifier های اجرایی.

**نتیجه اندازه‌گیری‌شده (`qwen2.5-coder:0.5b`، ۷ تسک، ۱ repair):**

| معیار | بدون schema (۲۰۲۶-۱۲-۰۱) | با schema (۲۰۲۶-۱۲-۰۴) |
|---|---|---|
| تسک‌های تأییدشده | ۱ از ۷ (۱۴٪) | ۰ از ۷ (۰٪) |
| میانگین زمان هر تسک | ۴۹.۳ ثانیه | ۸۷.۷ ثانیه |
| توکن prompt / completion | ۱۲٬۳۶۱ / ۲٬۸۹۷ | ۱۸٬۳۱۹ / ۵٬۱۲۷ |
| peak RSS پایتون | ۴۶.۸ مگابایت | ۴۶.۷ مگابایت |
| peak RSS Ollama | ۷۷۴.۸ مگابایت | ۸۶۲.۰ مگابایت |

خروجی ساختاریافته (Pydantic + قید گرامری + retry) JSON ناتمام را حذف کرد و در ۴ تسک ویرایش
واقعاً نوشته شد، ولی محتوای ویرایش‌ها غلط بود (import غلط، `NameError: self`، پلن `old == new`).
یعنی گلوگاه به توان مدل منتقل شد؛ ۰ از ۷ ثبت می‌شود.
گزارش‌ها: `data/reports/coding-benchmark-20261201-225243.md`، `data/reports/coding-benchmark-20261204-213037.md`.

**یافته‌ها و اصلاحات پس از بنچمارک:**
- مدل گاهی رشته استناد را به‌جای مسیر می‌داد و فایل زائد می‌ساخت ⇒ `clean_edit_path` اضافه شد.
- پیام خطای «no edit passed validation» دلایل رد شدن را نشان نمی‌دهد ⇒ حالا فهرست می‌شود.
- promoter با شکست تست‌های پروژهٔ بدون `manage.py` یا بدون ruff باید صادقانه skip گزارش کند.

---

## Phase 11 — Agent Reliability & Context Engineering ✅

**هدف:** قبل از هر ارتقای مدل، همان ۰.۵B را قابل‌اعتمادتر کنیم؛ هیچ قابلیتی حذف نشد و
مدل/Ollama دست نخورد.

مبنای شروع، شواهد همان بنچمارک قبلی بود: مدل برای یک فایل **چند ویرایش کوچک** می‌داد و
`prepare_plan` ویرایش دوم را رد می‌کرد؛ ۴ تسک از ۷ همان‌جا شکست خوردند.

تغییرات:

- `agent/schemas.py`: اکشن سوم `replace_lines` با `start_line`/`end_line`؛ مدل ۰.۵B لازم نیست
  متن `old` را عیناً کپی کند، فقط شماره خط را از context شماره‌دار بردارد.
- `agent/edits.py`: چند ویرایش برای یک فایل **به‌ترتیب روی یک کپی** اعمال می‌شود؛ اگر یکی
  نامعتبر باشد کل آن فایل نوشته نمی‌شود (بدون اعمال نیمه‌کاره).
- `agent/workflow.py`:
  - `diagnose`: روی تسک‌های تست/باگ/خطا، تست‌های موجود **واقعاً** اجرا و خروجی شکست وارد
    پرامپت می‌شود (قبلاً تست فقط بعد از ویرایش اجرا می‌شد).
  - `expand-context`: فایل هدف (از نام فایل یا symbol موجود در تسک/پلن) **کامل و با شماره خط**
    به context اضافه می‌شود؛ بودجهٔ جدا: `DEVAI_WORKFLOW_EXPAND_TOKENS`.
  - اگر `done_reason` مدل `length` باشد، retry با پیام «پاسخ در سقف توکن قطع شد».
- `quality/checks.py`: `check_local_import_names` پیش از نوشتن بررسی می‌کند نام import شده در
  ماژول محلی تعریف شده باشد و ماژول از خودش import نکند (import دوری).
- پرامپت‌های `EDIT_PROMPT`/`EDIT_RETRY_PROMPT` برای مدل کوچک بازنویسی شدند (نمونهٔ کوتاه،
  سه اکشن، قواعد صریح).

**نتیجه اندازه‌گیری‌شده (`qwen2.5-coder:0.5b`، ۷ تسک، ۱ repair):**

| معیار | بدون schema | با schema | فاز ۱۱ |
|---|---|---|---|
| تسک تأییدشده | ۱ از ۷ | ۰ از ۷ | **۲ از ۷ (۲۹٪)** |
| میانگین زمان هر تسک | ۴۹.۳ s | ۸۷.۷ s | ۸۴.۰ s |
| توکن prompt / completion | 12,361 / 2,897 | 18,319 / 5,127 | 20,345 / 3,293 |
| peak RSS پایتون | ۴۶.۸ MB | ۴۶.۷ MB | ۴۷.۳ MB |
| peak RSS Ollama | ۷۷۴.۸ MB | ۸۶۲.۰ MB | ۸۳۶.۴ MB |

**تفسیر صادقانه:** دو تسک تأییدشده (`analyze`, `find_bug`) فقط‌خواندنی‌اند و verifier آن‌ها
تطبیق واژه‌ای است؛ **هیچ ویرایش کدی** هنوز با اجرای Django تأیید نشده. `add_model` فیلد را
واقعاً اضافه کرد و quality gate پاس شد ولی migration نساخت و verifier رد کرد؛ `write_tests`
فایل مدل را به‌جای فایل تست ویرایش کرد. تشخیص قطع‌شدن پاسخ بعد از این اجرا اضافه شد و فعلاً
فقط تست واحد دارد. گزارش: `data/reports/coding-benchmark-20261204-224633.md`.

**گام بعدی این فاز (پیاده‌سازی نشده):** ابزار migration جنگو برای تسک‌های مدل، تأیید نام‌های
import کتابخانه‌های نصب‌شده، و انتخاب هدفمند فایل تست برای تسک‌های تست‌نویسی.

---

## Phase 12 — Django Engineering Intelligence ✅

**هدف:** DevAI روی پروژهٔ واقعی جنگو کار درست انجام دهد: مدل، مهاجرت، تست، import.
مدل و نصب Ollama تغییر نکردند (فقط `qwen2.5-coder:0.5b`).

- `project/django.py`: پروفایل ایستای پروژه (settings، INSTALLED_APPS، اپ‌های محلی، مدل‌ها،
  ویوها، سریالایزرها، URLها، permissionها، middleware، دیتابیس، پوشه‌های مهاجرت) +
  نقشهٔ وابستگی بین اپ‌ها. بدون import کردن جنگو یا settings.
- `django_migrations.py`: `makemigrations --check` → پیشنهاد `--dry-run` → تأیید WRITE →
  ساخت فایل → بازرسی AST (`operations`/`dependencies`) → اعتبارسنجی وابستگی‌ها و `manage.py check`.
  `_manage()` فقط `makemigrations` و `check` را می‌پذیرد؛ **`migrate` غیرممکن است**.
- `agent/workflow.py`: مرحلهٔ `migrations` بعد از verify؛ برای تسک‌های فقط-مهاجرت حتی وقتی
  مدل هیچ ویرایش کدی نمی‌دهد، مهاجرت ساخته و اعتبارسنجی می‌شود (بدون ادعای موفقیت کد).
- `testintel.py`: انتخاب فایل تست از قرارداد موجود پروژه، تزریق مستقیم در پرامپت، اجرای
  تست هدفمند پیش از کل مجموعه.
- `quality/checks.py` + `project/imports.py`: بررسی نام‌های stdlib با `importlib`، مسیرهای
  local/relative/اپ جنگو، رد import از خود فایل و چرخهٔ سطح ماژول (تست‌شده).
- CLI: `devai django inspect` و `devai django migrations`.

**نتیجه اندازه‌گیری‌شده (۹ تسک، ۱ repair، همان ۰.۵B، سه اجرا):**

| معیار | اجرا ۱ (۲۳:۵۰) | اجرا ۲ (۰۰:۰۵) | اجرا ۳ (۰۰:۳۹) |
|---|---|---|---|
| تسک تأییدشده | ۳ از ۹ (۳۳٪) | ۲ از ۹ (۲۲٪) | ۳ از ۹ (۳۳٪) |
| میانگین زمان هر تسک | ۵۶.۷ s | ۶۹.۱ s | ۶۳.۵ s |
| توکن prompt / completion | 23,219 / 2,854 | 26,829 / 4,018 | 26,478 / 3,180 |
| peak RSS پایتون | ۴۷.۹ MB | ۴۷.۸ MB | ۴۷.۹ MB |
| peak RSS Ollama | ۸۸۷.۱ MB | ۹۵۱.۴ MB | ۹۴۱.۱ MB |

نتیجهٔ هر تسک در سه اجرا:

| تسک | تأییدشده | توضیح |
|---|---|---|
| analyze | ۳/۳ | فقط‌خواندنی، تطبیق واژه‌ای |
| find_bug | ۲/۳ | فقط‌خواندنی؛ جواب همیشه عدد `1000` را ندارد |
| add_model | **۱/۳** | در اجرای اول فیلد + مهاجرت واقعی ساخت و verifier پاس شد؛ دو اجرای بعد مدل هیچ ویرایش معتبری نداد |
| migration | **۲/۳** | از وقتی fallback تسک فقط-مهاجرت اضافه شد؛ اجرای اول (قبل از آن) شکست خورد |
| serializer | ۰/۳ | مدل فایل اشتباه (`admin.py`) را ویرایش کرد یا پاسخ را قطع کرد |
| endpoint | ۰/۳ | ویرایش‌ها syntax غلط داشتند |
| write_tests | ۰/۳ | مدل هنوز فایل تستِ تعیین‌شده را رعایت نکرد |
| fix_test | ۰/۳ | مدل import جعلی (`django.db.models.Decimal`) ساخت |
| import_check | ۰/۳ | مدل import اشتباه (`decimal`) را به‌جای `shop.helpers` نام برد |

**تفسیر:** ابزار جدید کار می‌کند (در دو اجرا مهاجرت با Django ساخته و اعتبارسنجی شد؛ در یک اجرا
کل مسیر مدل+مهاجرت verifier را پاس کرد)، ولی محتوای ویرایش‌های ۰.۵B ناپایدار است: موفقیت
ویرایش کد بین ۰ و ۱ تسک در هر اجرا نوسان دارد. این عدد بدون تعدیل ثبت می‌شود.
گزارش‌ها: `data/reports/coding-benchmark-20261204-235026.md`،
`coding-benchmark-20261205-000502.md`، `coding-benchmark-20261205-002927.md`.
جزئیات: `docs/django-intelligence.md`.

---

## Phase 14 — Local Web Interface ✅

**هدف:** رابط React روی همان موتور، بدون بازنویسی موتور و با همان `qwen2.5-coder:0.5b`.

طرح اولیهٔ این فاز FastAPI بود؛ به‌جای آن از `ThreadingHTTPServer` استاندارد پایتون استفاده شد
تا هیچ وابستگی و مصرف RAM اضافه‌ای به پروژه تحمیل نشود (FastAPI + uvicorn چند ده مگابایت بیشتر).

- `web/app.py` — لایهٔ سرویس: `WebApp` تمام وضعیت و همهٔ مسیرها. تسک = اجرای واقعی
  `CodingWorkflow` روی یک thread؛ چت = همان `OllamaClient` و `MemoryStore`؛ فایل‌ها از
  همان helperهای پروژه؛ جست‌وجو از همان `CodeSearchTool`.
- `web/server.py` — آداپتر HTTP: مسیرها، JSON، SSE، فایل‌های استاتیک `web/dist`،
  و رد کردن هر `Origin` غیرمحلی برای POST.
- `web/__init__.py` و `devai web --port 8787 [--host] [--no-open]`.
- پل تأیید: `SecurityPolicy` یک approver همگام می‌خواهد؛ درخواست به‌صورت `PendingApproval`
  منتشر می‌شود، thread روی `threading.Event` می‌ایستد و `POST /api/approvals/{id}` آن را
  آزاد می‌کند. timeout ۳۰۰ ثانیه = **رد**؛ هیچ auto-approve وجود ندارد.
- دامنهٔ فایل: `settings.workspace_roots` روی پروژهٔ انتخاب‌شده باریک می‌شود، پس همان
  بررسی مسیرِ ابزارها اعمال می‌گردد؛ به‌علاوهٔ رد مسیر خارج از ریشه و رد فایل‌های مخفی.
- فرانت `web/src`: داشبورد، چت (streaming SSE)، مرور پروژه و جست‌وجو، تغییرات (diff،
  تأیید/رد، rollback)، تاریخچهٔ تسک، تنظیمات. Vite + TypeScript، CSS ساده، تم
  زغالی/نقره‌ای/طلایی، بدون انیمیشن اضافه.
- `scripts/devai_web.sh` — تک‌فرمانِ مستندشده برای اجرا (ساخت یک‌بارهٔ باندل در صورت نبودن).
- مستندات: `docs/web-api.md` (همهٔ endpointها، SSE، امنیت).

**تست‌شده (واقعی، روی همین دستگاه):** `tests/test_web.py` — ۱۵ تست (وضعیت، انتخاب پروژه،
path traversal، درخت فایل صفحه‌بندی‌شده، رد فایل مخفی، جست‌وجو، تسک تأیید→verify→rollback، رد
تأیید، SSE تسک، چت streaming و ذخیره‌سازی، رد cross-origin، ورودی نامعتبر، id ناشناخته، رد
bind غیر loopback، fallback استاتیک). `pytest tests/test_web.py` سبز و `ruff` تمیز.
هم‌چنین سرور واقعی بالا آمد، `/api/status` اولاما و مدل را دید و چت واقعی از طریق
`/api/chat/stream` توکن‌به‌توکن پاسخ داد (۲ توکن، ۴۱ tok/s، TTFT ۱۴.۷ s روی CPU).

**تبصره:** این فاز قابلیت کدنویسی مدل را تغییر نداد. نرخ تأیید تسک‌های ویرایشی همان
۳ از ۱۸ (فاز ۱۳) است؛ رابط وب فقط اجرای همان گردش‌کار را قابل مشاهده و قابل تأیید می‌کند.

---

## Phase 14.2 — Final reliability audit and release preparation ✅

**هدف:** پیش از تثبیت نسخه، بازبینی مستقل رفتار واقعی — بدون تغییر مدل، Ollama،
وابستگی‌ها یا افزودن قابلیت جدید.

- **تشخیص UTF-8/دودویی:** هیوریستیک قبلی فقط ۴ کیلوبایت اول را می‌دید و یک NUL پس از
  آن را «متن» می‌داد. حالا یک سیاست متمرکز در `project/ignore.py` هست
  (`decode_utf8` با `allow_partial`، `has_control_chars`، `looks_binary`) و
  `scanner.read_text_file` کل پنجرهٔ خوانده‌شده را یک‌بار و سخت‌گیرانه decode می‌کند؛ BOM،
  متن فارسی و کاراکتر بریده‌شده در مرز نمونه/سقف حجم درست مدیریت می‌شوند و هر سه
  مسیر decode تکراری حذف شد.
- **قفل تسک گیرکرده (بحرانی):** اگر اجرای تسک پیش از شروع کامل شکست می‌خورد،
  `_current_task` پاک نمی‌شد و همهٔ تسک‌های بعدی `409` می‌گرفتند تا ری‌استارت. حالا در
  همهٔ مسیرهای خروج پاک می‌شود و `start_task` نشانهٔ کهنه را هم درمان می‌کند.
- **SSE برای تسک ناشناخته:** پاسخ `200` + خطای JSON داخل استریم بود. حالا وجود تسک پیش از
  فرستادن هدرها بررسی می‌شود و پاسخ تمیز `404` است.
- **طول عمر استریم:** سقف ۱۲۰ ثانیه‌ای کوتاه‌تر از انتظار تأیید (۳۰۰ ثانیه) بود؛ به ۱۸۰۰
  ثانیه رسید و صفحهٔ چت تا رسیدن تسک به وضعیت نهایی polling می‌کند.
- **حافظهٔ تسک‌ها:** وضعیت تسک‌های تمام‌شده برای همیشه در RAM می‌ماند؛ حالا ۳۰ مورد آخر
  نگه داشته می‌شود (history و checkpoint روی دیسک باقی می‌مانند).
- **هدرهای امنیتی:** `nosniff`، `no-referrer`، `X-Frame-Options: DENY`.
- **آمادگی استقرار:** `docs/production-readiness.md`، `docs/deployment-guide.md`،
  `scripts/healthcheck.sh`، README و `.gitignore` به‌روز شدند. هیچ احراز هویت یا TLS اضافه
  نشد و سرور همان‌طور فقط روی `127.0.0.1` گوش می‌دهد؛ برای دسترسی از راه دور تونل SSH
  توصیه می‌شود.
