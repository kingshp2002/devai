"""Token accounting without a tokenizer dependency.

The real counts always come from the model (``prompt_eval_count`` /
``eval_count``).  These estimates are only used to *budget* context before a
request, where a ~10% error is harmless.
"""

from __future__ import annotations

import math

#: Conservative chars-per-token for English/code.
CHARS_PER_TOKEN = 3.6
#: Persian/CJK text packs fewer characters per token.
CHARS_PER_TOKEN_DENSE = 2.0


def estimate_tokens(text: str) -> int:
    """Estimate BPE tokens; never returns 0 for non-empty text."""
    if not text:
        return 0
    stripped = text.strip()
    if not stripped:
        return 0
    ascii_chars = sum(1 for ch in stripped if ord(ch) < 128)
    dense_chars = len(stripped) - ascii_chars
    ratio = CHARS_PER_TOKEN * (ascii_chars / len(stripped)) + CHARS_PER_TOKEN_DENSE * (
        dense_chars / len(stripped)
    )
    return max(1, math.ceil(len(stripped) / ratio))


def estimate_messages_tokens(contents: list[str], *, per_message: int = 4) -> int:
    """Chat overhead is small but not zero (role markers, separators)."""
    return sum(estimate_tokens(c) for c in contents) + per_message * len(contents)


def truncate_to_tokens(text: str, max_tokens: int, *, suffix: str = "\n... [truncated]") -> str:
    """Cut ``text`` so its estimate stays within ``max_tokens``."""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    budget_chars = max(1, int(max_tokens * CHARS_PER_TOKEN))
    suffix_tokens = estimate_tokens(suffix)
    budget_chars = max(1, int((max_tokens - suffix_tokens) * CHARS_PER_TOKEN))
    return text[:budget_chars] + suffix


def fit_to_budget(texts: list[str], max_tokens: int) -> list[str]:
    """Keep items in order until the token budget is exhausted."""
    kept: list[str] = []
    used = 0
    for text in texts:
        cost = estimate_tokens(text)
        if used + cost > max_tokens:
            break
        kept.append(text)
        used += cost
    return kept
