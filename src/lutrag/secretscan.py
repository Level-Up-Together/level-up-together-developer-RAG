"""글에서 비밀값처럼 생긴 것을 찾는다.

`scripts/check-secrets.sh` 와 같은 종류를 본다. 그 스크립트는 이 레포에 커밋할 때 쓰고,
이 모듈은 문서를 Confluence 에 올리기 전에 쓴다.

걸린 글 자체는 돌려주지 않는다. 종류, 줄 번호, 그 줄의 지문(짧은 해시)만 돌려준다.
지문은 "이 줄은 비밀값이 아니다"라고 설정에 적어 둘 때 쓴다.
줄에 `secret-check:allow` 가 있으면 그 줄은 보지 않는다.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

__all__ = ["Finding", "scan", "line_key"]

ALLOW_MARK = "secret-check:allow"

_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("AWS 액세스 키", re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}")),
    ("Google API 키", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("GitHub 토큰", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("Slack 토큰", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("Anthropic · OpenAI 키", re.compile(r"sk-(?:ant-)?[A-Za-z0-9_-]{24,}")),
    ("Notion 토큰", re.compile(r"(?:secret_|ntn_)[A-Za-z0-9]{40,}")),
    ("Atlassian 토큰", re.compile(r"ATATT[A-Za-z0-9_=-]{20,}")),
    ("Slack 웹훅 주소", re.compile(r"hooks\.slack\.com/services/[A-Za-z0-9/]{20,}")),
    ("암호문", re.compile(r"\{cipher\}[0-9a-fA-F]{32,}")),
    (
        "주소 안의 비밀번호",
        re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@${}<>]{4,}@"),
    ),
    (
        "비밀번호 · 키 대입",
        re.compile(
            r"(?i)(?:password|passwd|secret|token|api[_-]?key)[\"' ]*[:=][\"' ]*"
            r"[A-Za-z0-9+/_!@#%^&*-]{12,}"
        ),
    ),
]

_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")
_BASE64_LINE = re.compile(r"^[A-Za-z0-9+/=]{40,}$")


@dataclass(frozen=True)
class Finding:
    kind: str
    line: int
    key: str  # 그 줄의 지문. 값이 아니다


def line_key(line: str) -> str:
    """줄의 지문. 앞뒤 공백을 뺀 줄의 SHA-256 앞 12자리다."""
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()[:12]


def scan(text: str) -> list[Finding]:
    lines = text.splitlines()
    found: list[Finding] = []
    for no, line in enumerate(lines, 1):
        if ALLOW_MARK in line:
            continue
        for kind, pattern in _PATTERNS:
            if pattern.search(line):
                found.append(Finding(kind, no, line_key(line)))
        if _KEY_BEGIN.search(line) and _looks_like_real_key(lines, no - 1):
            found.append(Finding("개인 키", no, line_key(line)))
    return found


def _looks_like_real_key(lines: list[str], i: int) -> bool:
    """머리말 뒤에 실제 키 본문이 있는가.

    문서에는 "키는 이렇게 생겼다"는 예시로 머리말 한 줄만 적는 일이 있다. 그것은 비밀값이 아니다.
    머리말 뒤에 base64 줄이 이어지거나, 끝 표시까지의 글자가 충분히 길면 진짜 키로 본다.
    """
    tail = lines[i + 1 : i + 80]
    body_chars = 0
    base64_lines = 0
    for line in tail:
        s = line.strip().strip("`>|\"' ")
        if _KEY_END.search(s):
            return body_chars >= 100
        if _BASE64_LINE.match(s):
            base64_lines += 1
            body_chars += len(s)
        elif s and base64_lines == 0 and not re.fullmatch(r"[A-Za-z0-9+/=]+", s):
            # 머리말 바로 뒤가 보통 글이면 예시다
            return False
        else:
            body_chars += len(re.sub(r"[^A-Za-z0-9+/=]", "", s))
    return base64_lines >= 3
