# Git، checkpoint و گردش‌کار ویرایش

این سند رفتار واقعی کد را توصیف می‌کند، نه ایده‌آل. هر ادعا با تست پوشش داده شده است
(`tests/test_git_integration.py`، `tests/test_workflow.py`).

## ۱. لایه Git (`src/devai/gitops/repo.py`)

| قابلیت | پیاده‌سازی |
|---|---|
| تشخیص مخزن | `git rev-parse --show-toplevel` از مسیر پروژه (worktree و bare هم کار می‌کند) |
| وضعیت | `git status --porcelain=v1 -z` با تجزیه rename و untracked |
| diff | `git diff --no-color --no-ext-diff`، اختیاری روی مسیر مشخص، سقف ۲۰k کاراکتر |
| HEAD/branch | `rev-parse` و `rev-parse --abbrev-ref` |
| محتوای فایل در یک revision | `git show <rev>:<path>` |
| checkpoint تغییرات tracked | `git stash create` — commit می‌سازد ولی **index و working tree را تغییر نمی‌دهد** |
| commit | فقط از ابزار `git_commit` و پس از تأیید؛ هرگز push نمی‌کند |

`GitRepo` هر دستور را با `git -C <toplevel>` اجرا می‌کند و به cwd پروسه وابسته نیست.

## ۲. checkpoint (`src/devai/gitops/checkpoints.py`)

هر checkpoint یک پوشه در `data/checkpoints/<id>/` است:

```text
<id>/
├── manifest.json      # مسیرها، هش‌ها، git head/branch/stash، فایل‌های ساخته‌شده
└── files/<path>       # کپی بایت‌به‌بایت فایل‌های هدف
```

نکات امنیتی:

1. **قبل** از نوشتن ساخته می‌شود (workflow قبل از apply).
2. مسیرهای خارج از پروژه و فایل‌های secret (`.env`، کلیدها) هرگز کپی/بازگردانی نمی‌شوند.
3. بعد از نوشتن، `note_written()` هش محتوای نوشته‌شده را ثبت می‌کند.
4. rollback فقط وقتی فایل را برمی‌گرداند که محتوای فعلی همان چیزی باشد که DevAI نوشته
   است. اگر کاربر بعد از آن فایل را تغییر داده باشد، آن فایل **skip** می‌شود مگر
   `--force`.
5. فایل‌های ساخته‌شده فقط وقتی حذف می‌شوند که هش فعلی با هش نوشته‌شده برابر باشد.
   فایل‌های جدیدی که DevAI نساخته در rollback دست‌نخورده می‌مانند.

پیش‌فرض ۳۰ checkpoint نگه داشته می‌شود (`DEVAI_CHECKPOINT_LIMIT`).

## ۳. گردش‌کار ویرایش (`src/devai/agent/workflow.py`)

```text
understand → retrieve → dependencies → plan → propose → show-diff → approve
          → checkpoint → apply → verify (syntax/ruff/import/type/django/tests)
          → [repair → re-verify] × N → final-diff → report
```

قواعد غیرقابل‌عبور:

- مدل فایل را مستقیم نمی‌نویسد؛ فقط `{"edits": [...]}` پیشنهاد می‌دهد.
- `prepare_plan()` قبل از هر نوشتن: مسیر مجاز، عدم secret، وجود پوشه والد، یکتایی
  `old`، و **صحت syntax پایتون** را بررسی می‌کند. خطای syntax => هیچ نوشتنی.
- diff کامل به کاربر نشان داده می‌شود و یک تأیید برای همان diff گرفته می‌شود.
- `apply_prepared()` بدون `ApprovalGrant` با digest برابر، `SecurityError` می‌دهد —
  یعنی نه CLI و نه هیچ کد دیگری نمی‌تواند بررسی مجوز را دور بزند.
- اگر فایل بین plan و apply روی دیسک تغییر کرده باشد، نوشتن انجام نمی‌شود.
- اجرای تست/Django check مجوز EXEC جداگانه می‌خواهد؛ بدون تأیید، در گزارش
  «skipped» ثبت می‌شود (نه «passed»).
- حداکثر N دور تعمیر (پیش‌فرض ۲)؛ اگر همان خطا تکرار شود، متوقف می‌شود.
- وضعیت نهایی فقط `done` است اگر همه checkهای اجراشده سبز باشند.

## ۴. پایه‌گذاری Git برای خود DevAI (پیشنهاد امن)

این مخزن در حال حاضر `.git` ندارد. `.gitignore` از قبل `data/`، `.tools/`، `.venv/`
و `*.tar.zst` را کنار می‌گذارد، بنابراین آرشیوهای ۶۶۹MB و ۱.۶GB وارد تاریخ نمی‌شوند.

برنامه پیشنهادی (نیازمند تأیید شما؛ اجرا نشده است):

```bash
cd ~/Documents/ai/devai
git init -b main
git add -A
git status                      # بازبینی: نباید .env، data/، .venv/ یا *.tar.zst باشد
git commit -m "Initial DevAI snapshot: core engine, tools, RAG, workflow"
```

سپس:

- یک ریموت خصوصی اضافه کنید و فقط با `git push` دستی (نه از طرف DevAI) push کنید.
- قلاب محلی (اختیاری):

```bash
cat > .git/hooks/pre-commit <<'EOF'
#!/bin/sh
.venv/bin/ruff check src tests scripts || exit 1
.venv/bin/python -m pytest -q || exit 1
EOF
chmod +x .git/hooks/pre-commit
```

- commit از داخل DevAI فقط با `git_commit` و تأیید صریح انجام می‌شود؛ push هیچ‌جا
  پیاده نشده است.
