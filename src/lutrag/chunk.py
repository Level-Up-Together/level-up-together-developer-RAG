"""내려받은 쪽을 제목 단위로 자른다.

- 제목(#, ##, ###, ####)마다 자른다. 조각마다 위의 제목들을 함께 적는다(`heading`).
- 한 조각이 길면(`max_chars`) 빈 줄에서 더 자른다. 코드 블록 가운데서는 자르지 않는다.
- 제목 뒤 글이 아주 짧으면(`min_chars`) 다음 조각에 붙인다. 제목만 있는 조각을 만들지 않으려는 것이다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Chunk", "split"]

_HEADING = re.compile(r"^(#{1,4})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Chunk:
    heading: list[str] = field(default_factory=list)  # 위의 제목들 (쪽 제목은 빼고)
    text: str = ""
    seq: int = 0


def _sections(body: str) -> list[tuple[list[str], str]]:
    """(제목 경로, 그 아래 글) 목록. 코드 블록 안의 # 은 제목이 아니다."""
    out: list[tuple[list[str], str]] = []
    path: list[tuple[int, str]] = []
    buf: list[str] = []
    in_code = False

    def flush():
        text = "\n".join(buf).strip()
        out.append(([t for _, t in path], text))
        buf.clear()

    for line in body.split("\n"):
        if _FENCE.match(line):
            in_code = not in_code
            buf.append(line)
            continue
        m = None if in_code else _HEADING.match(line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2).strip()
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, title))
            continue
        buf.append(line)
    flush()
    return out


def _blocks(text: str) -> list[str]:
    """빈 줄로 나눈 덩어리. 코드 블록은 한 덩어리로 둔다."""
    blocks: list[str] = []
    cur: list[str] = []
    in_code = False
    for line in text.split("\n"):
        if _FENCE.match(line):
            in_code = not in_code
        if not line.strip() and not in_code:
            if cur:
                blocks.append("\n".join(cur))
                cur = []
            continue
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))
    return blocks


def _pack(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    cur = ""
    for b in _blocks(text):
        if len(b) > max_chars and not _FENCE.match(b.lstrip().split("\n", 1)[0]):
            # 긴 덩어리(긴 표·긴 목록)는 줄에서 자른다
            for line in b.split("\n"):
                if cur and len(cur) + len(line) + 1 > max_chars:
                    parts.append(cur)
                    cur = ""
                cur = f"{cur}\n{line}" if cur else line
            continue
        if cur and len(cur) + len(b) + 2 > max_chars:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        parts.append(cur)
    return parts


def split(body: str, *, max_chars: int = 1500, min_chars: int = 80) -> list[Chunk]:
    chunks: list[Chunk] = []
    carry = ""  # 너무 짧아 다음 조각에 붙일 글
    carry_heading: list[str] | None = None
    for heading, text in _sections(body):
        if carry:
            text = f"{carry}\n\n{text}".strip()
            carry, carry_heading = "", None
        if not text.strip():
            continue
        if len(text) < min_chars:
            label = " › ".join(heading)
            carry = f"{('**' + label + '**') if label else ''}\n{text}".strip()
            carry_heading = heading
            continue
        for part in _pack(text, max_chars):
            chunks.append(Chunk(heading=list(heading), text=part.strip()))
    if carry:
        if chunks:
            chunks[-1].text = f"{chunks[-1].text}\n\n{carry}"
        else:
            chunks.append(Chunk(heading=list(carry_heading or []), text=carry))
    for i, c in enumerate(chunks):
        c.seq = i
    return chunks
