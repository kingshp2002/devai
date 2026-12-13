# DevAI

> **English documentation:** [README.md](README.md)

دستیار برنامه‌نویسی هوش مصنوعی، **کاملاً آفلاین و محلی** — نوشته‌شده با Python، متصل به مدل محلی روی Ollama، بهینه‌شده برای یک لپ‌تاپ CPU-only با ۶.۹ گیگابایت RAM.

> وضعیت فعلی: **هسته اجرایی کامل است** — اسکن پروژه، RAG با استناد، Agent با ابزارهای امن،
> حافظه سه‌لایه، CLI و بنچمارک واقعی روی همین دستگاه.
> مدل پیش‌فرض `qwen2.5-coder:0.5b` است: **۲۲.۳ tok/s** و **حدود ۵۶۰ مگابایت RAM** (اندازه‌گیری‌شده).
>
> فاز «گردش‌کار قابل‌اعتماد کدنویسی» اضافه شد: **checkpoint/rollback گیت‌محور**،
> **workflow دوازده‌مرحله‌ای: understand → retrieve → dependencies → plan → propose →
> show-diff → approve → checkpoint → apply → verify → repair → final-diff → report**،
> **context انتخابی وابسته به import graph**، و **quality gate** (syntax، ruff، import، type، Django، pytest).
> نتیجه بنچمارک واقعی روی پروژه Django یک‌بارمصرف در `data/reports/coding-benchmark-*.md`.
>
> فاز ۱۱ («قابلیت اطمینان agent و مهندسی context») هم اضافه شد: ویرایش با **شماره خط**
> (`replace_lines`)، **ادغام چند ویرایش برای یک فایل**، نمایش **کل فایل هدف با شماره خط**،
> اجرای **تست‌های موجود پیش از ویرایش** و تزریق شکست واقعی به context، رد کردن
> **import غلط یا دوری پیش از نوشتن**، و retry وقتی پاسخ مدل در سقف توکن قطع می‌شود.
> نتیجه اندازه‌گیری‌شده روی همان `qwen2.5-coder:0.5b`: **۲ از ۷ تأییدشده** (پیش‌تر ۱ از ۷؛
> هر دو تسک تأییدشده فقط‌خواندنی‌اند، هیچ ویرایش کدی هنوز verifier را پاس نکرده است).
>
> فاز ۱۴ **رابط وب محلی** را اضافه کرد: React + TypeScript روی Vite، با یک API محلی
> (`127.0.0.1`) که همان موتور موجود را صدا می‌زند — بدون بازنویسی موتور. داشبورد، چت
> streaming، مرور پروژه، diff و تأیید/رد، تاریخچهٔ تسک و تنظیمات. هیچ‌چیز بدون تأیید
> نوشته نمی‌شود و سرور فقط روی loopback گوش می‌دهد.

---

## ۱. این نسخه چه کار می‌کند؟

| قابلیت | وضعیت |
|---|---|
| بررسی سخت‌افزار، RAM، سرور و دیتابیس (`devai doctor`) | ✅ آماده |
| اجرای سرور Ollama با «یک مدل هم‌زمان» | ✅ آماده |
| بنچمارک مدل: peak RSS واقعی، TTFT، tokens/s | ✅ آماده |
| اسکن پروژه: زبان‌ها، فریمورک‌ها، وابستگی‌ها، فایل‌های مهم | ✅ آماده |
| ایندکس RAG افزایشی (chunk آگاه به کد + embedding) | ✅ آماده |
| بازیابی با استناد `path:line-line` | ✅ آماده |
| ابزارها: خواندن/نوشتن فایل، جست‌وجو، ترمینال، تست، git، checkpoint، کیفیت کد | ✅ آماده (۱۶ ابزار) |
| سیاست امنیتی: READ/WRITE/EXEC/DANGEROUS + تأیید + audit + snapshot | ✅ آماده |
| Git: تشخیص مخزن، status/diff، checkpoint، rollback، commit با تأیید | ✅ آماده |
| workflow کدنویسی: plan → diff → approve → apply → test → repair → report | ✅ آماده |
| خروجی ساختاریافته: قرارداد Pydantic + قید گرامری JSON Schema در Ollama + retry محدود با دلیل رد شدن | ✅ آماده |
| ویرایش با شماره خط (`replace_lines`) و ادغام چند ویرایش در یک فایل | ✅ آماده |
| context بهینه: حذف تکراری، استخراج تابع/کلاس، همسایه‌های import graph، بودجه توکن | ✅ آماده |
| نمایش کامل فایل هدف با شماره خط، با بودجه توکن مستقل | ✅ آماده |
| تشخیص پیش از ویرایش: اجرای تست‌های موجود و دادن شکست واقعی به مدل | ✅ آماده |
| اعتبارسنجی import محلی پیش از نوشتن (نام ناموجود، import از خودِ فایل) | ✅ آماده |
| retry مشخص وقتی پاسخ مدل در سقف توکن قطع شده است | ✅ آماده |
| پروفایل ایستای جنگو: settings، INSTALLED_APPS، مدل/ویو/URL/سریالایزر، middleware، دیتابیس، migration | ✅ آماده |
| هوش مهاجرت: `--check`، پیشنهاد، تأیید، ساخت، بازرسی AST و اعتبارسنجی وابستگی‌ها | ✅ آماده |
| انتخاب فایل تست بر اساس قرارداد پروژه + اجرای تست هدفمند و کل مجموعه | ✅ آماده |
| هوش import: stdlib با `importlib`، local/relative، اپ جنگو، رد import دوری | ✅ آماده |
| ایمنی مهاجرت: هیچ‌گاه `migrate` اجرا نمی‌شود؛ دیتابیس غیر SQLite رد می‌شود | ✅ آماده |
| quality gate: syntax، ruff، import، type (در صورت نصب)، Django، pytest | ✅ آماده |
| حافظه: گفتگو، واقعیت‌های پروژه، دانش فنی | ✅ آماده |
| Agent با بودجه مرحله/نوشتن و پروتکل یک‌اکشن JSON | ✅ آماده |
| CLI کامل (`devai ...`) | ✅ آماده |
| رابط وب محلی (React، داشبورد، چت streaming، diff و تأیید) | ✅ آماده (فاز ۱۴) |

## ۲. پیش‌نیازها

- Ubuntu/Debian (تست‌شده روی Ubuntu 26.04)
- Python **3.12**
- Ollama (نصب کاربری در `.tools/ollama` یا نصب سیستمی در `/usr/local/bin/ollama`)
- اینترنت **فقط** برای نصب اولیه و دانلود مدل؛ اجرای روزمره آفلاین است

## ۳. نصب

```bash
cd ~/Documents/ai/devai
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev,bench]"   # bench برای تست‌های Django
cp .env.example .env
.venv/bin/python -m pytest          # همه تست‌ها (۳۳۷)
```

## ۴. راه‌اندازی مدل محلی

```bash
scripts/setup_ollama.sh                 # نصب کاربری Ollama (بدون sudo)
scripts/ollama_serve.sh                 # سرور با یک مدل و یک درخواست هم‌زمان
.venv/bin/python scripts/benchmark_models.py --models qwen2.5-coder:0.5b --pull
```

نتایج واقعی: `docs/model-selection.md` و `data/reports/benchmark-*.md`

## ۵. دستورهای روزمره

```bash
.venv/bin/python -m devai doctor                 # سلامت سخت‌افزار، سرور، DB، ایندکس، ابزارها
.venv/bin/python -m devai tools                  # فهرست ۱۶ ابزار و سطح دسترسی هر کدام
.venv/bin/python -m devai project scan           # پروفایل پروژه (زبان‌ها، فریمورک، وابستگی)
.venv/bin/python -m devai project index          # ایندکس افزایشی؛ اجرای دوباره چیزی را تکرار نمی‌کند
.venv/bin/python -m devai status                 # ایندکس، حافظه، audit، git و checkpointها
.venv/bin/python -m devai django                  # اپ‌ها، مدل‌ها، URLها، middleware، دیتابیس
.venv/bin/python -m devai django migrations       # آیا مهاجرت کم است؟ (فقط‌خواندنی)
.venv/bin/python -m devai quality                # syntax + ruff + import + type
.venv/bin/python -m devai quality --tests -y     # همان + pytest (نیازمند تأیید)
.venv/bin/python -m devai checkpoint list
.venv/bin/python -m devai checkpoint create --label "before refactor"
.venv/bin/python -m devai checkpoint rollback <id>
.venv/bin/python -m devai code fix "stock را به Product اضافه کن" --dry-run
.venv/bin/python -m devai code analyze --query "چطور retriever رتبه‌بندی می‌کند؟"
.venv/bin/python -m devai chat                   # REPL با context پروژه
.venv/bin/python -m devai chat --once "سؤال"
.venv/bin/python -m devai -y test tests/test_db.py
.venv/bin/python -m devai memory add test_command "pytest -q"
```

`-y/--yes` عملیات نوشتن/اجرا را بدون پرسش تأیید می‌کند. بدون `-y` و بدون ترمینال
تعاملی، هر عملیات حساس **رد** می‌شود (auto-deny).

### رابط وب محلی

یک فرمان (اگر `web/dist` ساخته نشده باشد، یک‌بار خودش می‌سازد):

```bash
scripts/devai_web.sh                 # http://127.0.0.1:8787
scripts/devai_web.sh --no-open       # مرورگر را باز نکن
scripts/devai_web.sh --port 8899     # پورت دیگر (همان loopback)
```

- سرور فقط روی `127.0.0.1` گوش می‌دهد؛ bind روی هر آدرس دیگر رد می‌شود.
- ساخت دستی باندل: `cd web && npm install && npm run build`.
- در حین توسعهٔ فرانت: `cd web && npm run dev` (پورت ۵۱۷۳، پروکسی `/api` به `8787`).
- تأییدها در بنر بالای صفحه ظاهر می‌شوند؛ بدون تأیید، هیچ نوشتن یا اجرایی انجام نمی‌شود
  و پس از ۳۰۰ ثانیه پاسخ‌ندادن، درخواست **رد** می‌شود.
- سلامت سرویس: `scripts/healthcheck.sh` (پورت، Ollama، مدل، دیتا، دیسک).
- مستند endpointها: [`docs/web-api.md`](docs/web-api.md).
- آمادگی و استقرار: [`docs/production-readiness.md`](docs/production-readiness.md) و
  [`docs/deployment-guide.md`](docs/deployment-guide.md). رابط وب عمداً فقط روی
  `127.0.0.1` گوش می‌دهد؛ دسترسی از راه دور فقط با تونل SSH
  (`ssh -N -L 8787:127.0.0.1:8787 user@server`). هیچ احراز هویت یا TLS وجود ندارد،
  پس روی دامنهٔ عمومی منتشر نمی‌شود.

## ۶. بنچمارک واقعی کدنویسی

`scripts/benchmark_coding.py` هفت تسک را روی یک پروژه Django یک‌بارمصرف اجرا می‌کند:
تحلیل معماری، پیدا کردن باگ، افزودن فیلد مدل + migration، سریالایزر DRF، endpoint،
نوشتن تست و رفع تست شکسته. درستی هر تسک با **اجرای واقعی Django** سنجیده می‌شود
(`manage.py test`، `manage.py check`، test client)، نه با ادعای مدل.

| معیار (`qwen2.5-coder:0.5b`، ۷ تسک) | بدون schema (۲۰۲۶-۱۲-۰۱) | با schema (۲۰۲۶-۱۲-۰۴) | فاز ۱۱ (۲۰۲۶-۱۲-۰۴) |
|---|---|---|---|
| تسک تأییدشده | ۱ از ۷ (۱۴٪) | ۰ از ۷ (۰٪) | **۲ از ۷ (۲۹٪)** |
| میانگین زمان هر تسک | ۴۹.۳ s | ۸۷.۷ s | ۸۴.۰ s |
| توکن prompt / completion | 12,361 / 2,897 | 18,319 / 5,127 | 20,345 / 3,293 |
| peak RSS پایتون | ۴۶.۸ MB | ۴۶.۷ MB | ۴۷.۳ MB |
| peak RSS Ollama | ۷۷۴.۸ MB | ۸۶۲.۰ MB | ۸۳۶.۴ MB |

لایهٔ خروجی ساختاریافته (Pydantic + قید گرامری JSON Schema در Ollama + retry محدود) گلوگاه
«JSON ناتمام» را برطرف کرد: پاسخ هر ۷ تسک ساختاراً معتبر بود و در ۴ تسک ویرایش واقعاً نوشته شد
(قبلاً هرگز). اما محتوای ویرایش‌ها غلط بود — `from decimal import Decimal, models`، import دوری،
`NameError: self`، و پلن‌هایی که `old` را برابر `new` می‌گذاشتند. پس شکست از لایهٔ قالب به لایهٔ
**توان مدل** منتقل شد، نه حل. عدد ۰ از ۷ بدون تعدیل ثبت شده است.

فاز ۱۱ با یک مشاهدهٔ مشخص از همان گزارش شروع شد: مدل برای **یک فایل چند ویرایش کوچک** می‌داد
(import، فیلد، متد) و `prepare_plan` ویرایش دوم به بعد را با «more than one edit for the same file»
رد می‌کرد؛ ۴ تسک از ۷ دقیقاً همین‌جا شکست خوردند. بعد از ادغام ترتیبی ویرایش‌ها، `replace_lines`
(به‌جای کپی‌کردن متن `old` که مدل ۰.۵B نمی‌تواند انجام دهد)، نمایش کل فایل هدف با شماره خط و
اجرای تست‌های موجود پیش از ویرایش، همان بنچمارک **۲ از ۷** داد: `analyze` و `find_bug` تأیید شدند
(هر دو فقط‌خواندنی و با تطبیق واژه‌ای، نه ویرایش کد)، `add_model` فیلد را واقعاً اضافه کرد و quality
پاس شد ولی migration نساخت، و `write_tests` به‌جای فایل تست، `shop/models.py` را ویرایش کرد.
یعنی هنوز **هیچ ویرایش کدی** با verifier اجرایی تأیید نشده؛ این عدد ۲ از ۷ هم بدون تعدیل ثبت شده است.

تشخیص «قطع شدن پاسخ در سقف توکن» بعد از این اجرا اضافه شد و فقط تست واحد دارد، نه اندازه‌گیری بنچمارک.

### فاز ۱۲ — بنچمارک ۹ تسکی (۲۰۲۶-۱۲-۰۵)

دو تسک جدید اضافه شد: «ساخت مهاجرت معتبر» و «تشخیص import نامعتبر». سه اجرا انجام شد:

| اجرا | تأییدشده | تسک‌های پاس |
|---|---|---|
| ۲۳:۵۰ | ۳ از ۹ | analyze، find_bug، add_model |
| ۰۰:۰۵ | ۲ از ۹ | analyze، migration |
| ۰۰:۳۹ | ۳ از ۹ | analyze، find_bug، migration |

`add_model` در یکی از اجراها فیلد و مهاجرت را با Django ساخت و verifier اجرایی پاس کرد؛
`migration` در دو اجرا پاس شد (بعد از اضافه شدن مسیر فقط-مهاجرت). بقیهٔ تسک‌های ویرایش کد
هنوز پاس نشده‌اند و نوسان اجرا بالاست؛ جدول کامل در `docs/roadmap.md` و جزئیات مهندسی در
`docs/django-intelligence.md`.
شواهد هر تسک: `data/reports/coding-benchmark-20261204-224633.md` (فاز ۱۱)،
`data/reports/coding-benchmark-20261204-213037.md` (فقط schema) و
`data/reports/coding-benchmark-20261201-225243.md` (بدون schema).

## ۷. ساختار پروژه

```text
devai/
├── src/devai/
│   ├── cli/          # رابط خط فرمان
│   ├── agent/        # حلقه plan/act + workflow + ویرایش ساختاریافته
│   ├── rag/          # chunker، vector store (SQLite)، retriever، context builder
│   ├── tools/        # ۱۶ ابزار با سطح دسترسی مشخص
│   ├── security/     # policy، audit، snapshot/backup
│   ├── gitops/       # git repo، checkpoint/rollback امن
│   ├── quality/      # syntax، ruff، import، type، Django، pytest
│   ├── memory/       # گفتگو، پروژه، دانش
│   ├── project/      # gitignore-aware scanner + import graph
│   ├── llm/          # قرارداد provider، کلاینت Ollama، embedding، catalog
│   ├── db/           # SQLite + schema نسخه‌دار
│   ├── web/          # API محلی (stdlib HTTP + SSE) روی همان موتور
│   └── utils/        # سخت‌افزار (/proc)، توکن، منابع
├── web/              # فرانت React + TypeScript (Vite) و باندل ساخته‌شده
├── scripts/          # system_check، ollama_serve، benchmark مدل و کدنویسی
├── benchmarks/       # پروژه Django یک‌بارمصرف برای ارزیابی واقعی
├── tests/            # ۳۳۷ تست pytest
├── docs/             # معماری، نقشه راه، انتخاب مدل، گردش‌کار گیت
└── data/             # (git-ignored) DB، لاگ، گزارش، snapshot، checkpoint
```

معماری کامل: [`docs/architecture.md`](docs/architecture.md)

## ۸. قواعد این پروژه

1. هیچ سرویس ابری و هیچ API پولی؛ همه‌چیز روی همین دستگاه.
2. مصرف RAM باید اندازه‌گیری شود، نه حدس زده شود.
3. هیچ قابلیتی بدون تست به فاز بعد نمی‌رود.
4. `.env` هرگز commit نمی‌شود؛ لاگ‌ها رمزها را redact می‌کنند.
5. وابستگی جدید فقط با توجیه فنی و اندازه‌گیری هزینه.

## ۹. امنیت

- دسترسی ابزارها فقط به مسیرهای مجاز (`DEVAI_WORKSPACE_ROOTS`)؛ مسیرهای نسبی
  نسبت به پروژه‌ای که تحلیل می‌شود resolve می‌شوند، نه نسبت به پوشه اجرا.
- مسدودسازی `.env`، کلیدها و فایل‌های سیستمی (هم در مسیر و هم در متن نوشته‌شده).
- دستورهای خطرناک (`sudo`، `mkfs`، `shutdown`، `curl | sh`، …) **همیشه** بلاک می‌شوند؛
  دستورهای نوشتنی تأیید می‌خواهند؛ فقط دستورهای خواندنی بدون تأیید اجرا می‌شوند.
- ثبت audit برای هر عملیات و snapshot قبل از هر تغییر فایل (قابل rollback).
- **checkpoint** پیش از هر ویرایش: کپی بایت‌به‌بایت فایل‌های هدف + `git stash create`
  برای تغییرات tracked (بدون دست‌زدن به working tree). rollback فایلی را که بعد از
  ویرایش DevAI خودتان تغییر داده‌اید **بازنویسی نمی‌کند** مگر با `--force`.
- فایل‌های ساخته‌شده فقط وقتی حذف می‌شوند که محتوای آن‌ها هنوز دقیقاً همان نوشته DevAI باشد.
- commit فقط با تأیید صریح (`git_commit`) و فقط روی مسیرهای مشخص؛ هیچ‌گاه push نمی‌شود.
- محدودیت زمان (timeout) و محیط پاک‌سازی‌شده (بدون کلیدها) برای اجرای کد.
- **اجرای بدون shell**: دستور ابتدا با اسکنر نقل‌قول‌آگاه و `shlex.split` به argv تبدیل
  می‌شود و همان argv با `shell=False` اجرا می‌شود؛ `;`، `|`، `>`، backtick، `$(`، `${`،
  دستور چندخطی، مسیر مطلق اجرایی (`/tmp/x/ls`) و انتساب متغیر محیطی رد می‌شوند. پس
  اعتبارسنجی و اجرا هرگز دو چیز متفاوت نیستند.
- **محتوای پروژه داده است، نه دستور**: README، کد بازیابی‌شده و حافظه داخل
  `<<<UNTRUSTED-PROJECT-DATA>>>` بسته می‌شوند و پرامپت سیستمی می‌گوید از آن‌ها پیروی
  نکن. متن شبیه تزریق تشخیص داده و در audit نام‌گذاری می‌شود؛ اجازه فقط در پایتون صادر
  می‌شود، پس هیچ متنی نمی‌تواند تأیید بگیرد.
- **گزارش صادق**: `status=done` فقط وقتی است که یک check واقعاً اجرا و پاس شده باشد
  (`QualityReport.verified`)؛ هر مسیر خروج یک `outcome` صریح دارد
  (`completed`، `verification_failed`، `no_changes`، `approval_denied`،
  `execution_error`، `timeout`، `dry_run`).
