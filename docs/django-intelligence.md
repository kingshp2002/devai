# هوش مهندسی جنگو در DevAI (فاز ۱۲)

این سند رفتار واقعی کد را ثبت می‌کند: هیچ‌کدام از این قابلیت‌ها بدون اجرای واقعی
`manage.py` یا تست pytest ادعا نشده‌اند.

## ۱. پروفایل پروژهٔ جنگو — `src/devai/project/django.py`

کاملاً **ایستا** (AST): نه `manage.py` را import می‌کند، نه settings را اجرا می‌کند و نه
به دیتابیس وصل می‌شود.

استخراج می‌شود:

| مورد | روش |
|---|---|
| ماژول settings | regex روی `manage.py` (`DJANGO_SETTINGS_MODULE`) و مسیرهای رایج |
| `INSTALLED_APPS` | `ast.literal_eval` روی تخصیص سطح ماژول |
| اپ‌های محلی | هر app که پوشه‌اش داخل پروژه است (django/rest_framework بیرون می‌مانند) |
| مدل‌ها | کلاس‌های `models.py` یا پکیج `models/` |
| ویوها و مجوزها | توابع/کلاس‌های `views.py` + `permission_classes` |
| سریالایزرها | کلاس‌هایی با والد `*Serializer` |
| URLها | رشتهٔ اول `path()`/`re_path()` |
| Middleware | `MIDDLEWARE` (حتی وقتی عناصر غیر literal هستند) |
| دیتابیس | `DATABASES[*].ENGINE` حتی وقتی `NAME` یک عبارتش است |
| مهاجرت‌ها | پوشهٔ `migrations/` هر اپ و فایل‌های آن |
| نقشهٔ وابستگی | یال‌های import graph بین اپ‌های محلی |

دستور: `devai django inspect [--json]` و `devai django migrations`.

## ۲. هوش مهاجرت — `src/devai/django_migrations.py`

جریان مدل‌تغییر در workflow:

1. `makemigrations --check --dry-run` (فقط‌خواندنی) — آیا مهاجرت کم است؟
2. `makemigrations --dry-run --verbosity 3` — **پیشنهاد** محتوا به کاربر.
3. `policy.require(WRITE)` — تأیید صریح پیش از ساخت فایل.
4. `makemigrations --noinput` — فقط ساخت فایل، بدون `migrate`.
5. بازرسی AST فایل تولیدشده: `dependencies` و `operations` (`AddField`, `CreateModel`, …).
6. اعتبارسنجی: وابستگی‌ها به فایل موجود اشاره کنند، `makemigrations --check` تمیز شود،
   `manage.py check` پاس شود.

قواعد ایمنی که در کد اعمال می‌شوند (و تست دارند):

- `_manage()` فقط `makemigrations` و `check` را می‌پذیرد؛ درخواست `migrate` استثنا می‌دهد.
  یعنی DevAI هیچ‌گاه مهاجرت را روی دیتابیس اعمال نمی‌کند.
- پیش از هر اجرا، اگر دیتابیس غیر SQLite باشد (سرور راه دور)، مرحله با status=`skipped`
  متوقف می‌شود؛ حتی history-check هم روی آن اجرا نمی‌شود.
- `makemigrations` ممکن است فایل خالی sqlite بسازد (history check)، اما جدول
  `django_migrations` ساخته نمی‌شود؛ تست این را بررسی می‌کند.
- checkpoint و rollback فاز ۱۰ دست‌نخورده باقی مانده‌اند؛ فایل مهاجرت هم مثل بقیه
  فایل‌ها در `files_changed` و در checkpoint ثبت می‌شود.

## ۳. هوش import — `src/devai/quality/checks.py` + `src/devai/project/imports.py`

`check_local_import_names()` پیش از نوشتن فایل اجرا می‌شود و این‌ها را پوشش می‌دهد:

| نوع import | بررسی |
|---|---|
| ماژول محلی (`from shop.models import Product`) | نام باید در آن فایل تعریف شده باشد |
| اپ جنگو | همان import محلی است (پکیج داخل پروژه) |
| relative (`from .models import X`) | با `level` حل می‌شود |
| stdlib (`from decimal import Decimal, models`) | نام‌ها با `importlib` روی ماژول واقعی بررسی می‌شوند |
| third-party (`from django.db.models import …`) | **حدس زده نمی‌شود**؛ اجرای کد پکیج نصب‌شده ریسک دارد، پس رد نمی‌شود |
| import از خود فایل | رد می‌شود (چرخهٔ قطعی) |
| چرخهٔ سطح ماژول | گراف AST فقط با importهای سطح ماژول ساخته می‌شود؛ اگر مقصد به فایل جاری برگردد، رد می‌شود |

importهای داخل تابع عمداً وارد گراف چرخه نمی‌شوند، چون روش متعارف شکستن چرخه‌اند و
رد کردنشان false positive می‌شد.

## ۴. هوش تست — `src/devai/testintel.py`

- فایل تست از **قرارداد موجود پروژه** انتخاب می‌شود، نه از مدل:
  `app/tests/test_<module>.py` → `app/tests_<module>.py` → `app/tests.py` →
  `tests/<app>/test_<module>.py` → `tests/test_<module>.py`.
- runner و label هم تعیین می‌شوند: `manage.py test shop.tests.test_models` برای جنگو،
  `pytest -q tests/test_x.py` برای بقیه.
- متن دستور به پرامپت تزریق می‌شود («فقط این فایل را تغییر بده») و محتوای تست‌های موجود
  هم به مدل نشان داده می‌شود تا سبک را رعایت کند.
- بعد از apply، ابتدا تست هدفمند و سپس کل مجموعه اجرا می‌شود؛ هر دو در گزارش می‌آیند.

## ۵. محدودیت‌های صادقانه

- پروفایل ایستا است: `INSTALLED_APPS` ساخته‌شده در زمان اجرا (مثلاً از env) دیده نمی‌شود.
- نام‌های third-party بررسی نمی‌شوند؛ خطای `from django.db.models import Decimal` فقط
  در زمان اجرا (quality gate) گرفته می‌شود، نه پیش از نوشتن.
- مهاجرت‌های data migration با عملیات `RunPython` فقط بازرسی می‌شوند؛ محتوای تابع اجرا نمی‌شود.
- تست جنگو فقط زمانی اجرا می‌شود که دیتابیس SQLite باشد؛ Django خودش دیتابیس موقت
  `test_*` می‌سازد، اما اجازهٔ اتصال به سرور نامعلوم داده نمی‌شود.
