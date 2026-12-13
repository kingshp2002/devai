"""Code-aware chunking.

Splitting on blank lines is useless for code retrieval: it separates a
signature from its body.  This splitter keeps Python classes/functions whole
(and JS/TS-ish top-level declarations), splits oversized blocks on line
boundaries with overlap, and falls back to paragraph windows for prose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from devai.utils.tokens import estimate_tokens

_PY_BLOCK = re.compile(r"^(?:class|def|async\s+def)\s+([A-Za-z_]\w*)", re.MULTILINE)
_JS_BLOCK = re.compile(
    r"^(?:export\s+)?(?:async\s+)?(?:class|function)\s+([A-Za-z_$][\w$]*)"
    r"|^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(",
    re.MULTILINE,
)
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)

CODE_LANGUAGES = {
    "Python",
    "JavaScript",
    "TypeScript",
    "Go",
    "Rust",
    "Java",
    "Kotlin",
    "Ruby",
    "PHP",
    "C",
    "C++",
    "C#",
}


@dataclass(slots=True)
class Chunk:
    """One retrievable unit with a precise source citation."""

    ordinal: int
    content: str
    start_line: int
    end_line: int
    kind: str = "code"  # code | class | function | doc | text
    symbol: str = ""

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.content)

    def citation(self, path: str) -> str:
        return f"{path}:{self.start_line}-{self.end_line}"


def _split_blocks(text: str, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    """``(start_line, symbol)`` for each top-level block match."""
    blocks: list[tuple[int, str]] = []
    for match in pattern.finditer(text):
        line = text.count("\n", 0, match.start())
        # The last group is the name (markdown: heading text, code: identifier).
        symbol = next((g for g in reversed(match.groups()) if g), "")
        blocks.append((line, symbol))
    return blocks


def _line_bounds(text: str) -> list[int]:
    """Character offset of the start of every line."""
    offsets = [0]
    for index, char in enumerate(text):
        if char == "\n":
            offsets.append(index + 1)
    return offsets


def _slice_lines(text: str, start_line: int, end_line: int) -> str:
    lines = text.splitlines()
    return "\n".join(lines[start_line:end_line])


def _window(
    text: str,
    *,
    start_line: int,
    end_line: int,
    max_chars: int,
    overlap_chars: int,
    kind: str,
    symbol: str,
    ordinal_start: int,
) -> list[Chunk]:
    """Split a line range into overlapping character windows."""
    chunks: list[Chunk] = []
    lines = text.splitlines()[start_line:end_line]
    if not lines:
        return chunks
    ordinal = ordinal_start
    buffer: list[str] = []
    buffer_lines = 0
    current_start = start_line

    def flush(end_line: int) -> None:
        nonlocal buffer, buffer_lines, ordinal, current_start
        content = "\n".join(buffer).strip("\n")
        if content.strip():
            chunks.append(
                Chunk(
                    ordinal=ordinal,
                    content=content,
                    start_line=current_start + 1,
                    end_line=max(current_start + 1, end_line),
                    kind=kind,
                    symbol=symbol,
                )
            )
            ordinal += 1
        buffer = []
        buffer_lines = 0

    for offset, line in enumerate(lines):
        buffer.append(line)
        buffer_lines += len(line) + 1
        if buffer_lines >= max_chars:
            # Keep the last lines before flushing: the next window starts with
            # them, so a symbol split across a boundary is still readable.
            tail = "\n".join(buffer[-2:]) if overlap_chars and buffer else ""
            flush(start_line + offset + 1)
            if tail:
                buffer = [tail]
                buffer_lines = len(tail)
                current_start = start_line + offset
            else:
                current_start = start_line + offset + 1
    if buffer:
        flush(start_line + len(lines))
    return chunks


def chunk_python(text: str, *, max_chars: int, overlap_chars: int) -> list[Chunk]:
    blocks = _split_blocks(text, _PY_BLOCK)
    total_lines = len(text.splitlines())
    chunks: list[Chunk] = []
    ordinal = 0

    first_block_line = blocks[0][0] if blocks else total_lines
    if first_block_line > 0:
        header = _slice_lines(text, 0, first_block_line).strip()
        if header:
            chunks.append(
                Chunk(
                    ordinal=ordinal,
                    content=header,
                    start_line=1,
                    end_line=first_block_line,
                    kind="doc" if header.lstrip().startswith(('"""', "'''", "#")) else "code",
                    symbol="<module>",
                )
            )
            ordinal += 1

    for index, (start, symbol) in enumerate(blocks):
        end = blocks[index + 1][0] if index + 1 < len(blocks) else total_lines
        body = _slice_lines(text, start, end)
        kind = "class" if body.lstrip().startswith("class") else "function"
        if len(body) <= max_chars:
            if body.strip():
                chunks.append(Chunk(ordinal, body.strip("\n"), start + 1, end, kind, symbol))
                ordinal += 1
        else:
            produced = _window(
                text,
                start_line=start,
                end_line=end,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
                kind=kind,
                symbol=symbol,
                ordinal_start=ordinal,
            )
            chunks.extend(produced)
            ordinal += len(produced)
    return chunks


def chunk_markdown(text: str, *, max_chars: int, overlap_chars: int) -> list[Chunk]:
    headings = _split_blocks(text, _MD_HEADING)
    total_lines = len(text.splitlines())
    if not headings:
        return _window(
            text,
            start_line=0,
            end_line=total_lines,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
            kind="doc",
            symbol="",
            ordinal_start=0,
        )
    chunks: list[Chunk] = []
    ordinal = 0
    for index, (start, symbol) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else total_lines
        body = _slice_lines(text, start, end)
        if len(body) <= max_chars:
            if body.strip():
                chunks.append(Chunk(ordinal, body.strip("\n"), start + 1, end, "doc", symbol))
                ordinal += 1
        else:
            produced = _window(
                text,
                start_line=start,
                end_line=end,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
                kind="doc",
                symbol=symbol,
                ordinal_start=ordinal,
            )
            chunks.extend(produced)
            ordinal += len(produced)
    return chunks


def chunk_generic_code(text: str, *, max_chars: int, overlap_chars: int) -> list[Chunk]:
    blocks = _split_blocks(text, _JS_BLOCK)
    total_lines = len(text.splitlines())
    if not blocks:
        return _window(
            text,
            start_line=0,
            end_line=total_lines,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
            kind="code",
            symbol="",
            ordinal_start=0,
        )
    chunks: list[Chunk] = []
    ordinal = 0
    for index, (start, symbol) in enumerate(blocks):
        end = blocks[index + 1][0] if index + 1 < len(blocks) else total_lines
        body = _slice_lines(text, start, end)
        if len(body) <= max_chars:
            if body.strip():
                chunks.append(Chunk(ordinal, body.strip("\n"), start + 1, end, "code", symbol))
                ordinal += 1
        else:
            produced = _window(
                text,
                start_line=start,
                end_line=end,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
                kind="code",
                symbol=symbol,
                ordinal_start=ordinal,
            )
            chunks.extend(produced)
            ordinal += len(produced)
    return chunks


def chunk_file(
    text: str,
    *,
    language: str = "Python",
    max_chars: int = 1400,
    overlap_chars: int = 120,
) -> list[Chunk]:
    """Chunk one file according to its language."""
    if not text.strip():
        return []
    if language == "Python":
        chunks = chunk_python(text, max_chars=max_chars, overlap_chars=overlap_chars)
    elif language in {"Markdown", "text"}:
        chunks = chunk_markdown(text, max_chars=max_chars, overlap_chars=overlap_chars)
    elif language in CODE_LANGUAGES:
        chunks = chunk_generic_code(text, max_chars=max_chars, overlap_chars=overlap_chars)
    else:
        total_lines = len(text.splitlines())
        chunks = _window(
            text,
            start_line=0,
            end_line=total_lines,
            max_chars=max_chars,
            overlap_chars=overlap_chars,
            kind="text",
            symbol="",
            ordinal_start=0,
        )
    # Re-number so ordinals are contiguous per file (UNIQUE(document_id, ordinal)).
    for index, chunk in enumerate(chunks):
        chunk.ordinal = index
    return chunks
