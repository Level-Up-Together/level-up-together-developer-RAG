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
        m = _KEY_BEGIN.search(line)
        if m and _looks_like_real_key(line[m.end():], lines[no : no + 80]):
            found.append(Finding("개인 키", no, line_key(line)))
    return found


_PEM_HEADER = re.compile(r"^[A-Za-z][A-Za-z-]*:\s")  # Proc-Type: 4,ENCRYPTED / DEK-Info: … 같은 머리 줄
_EDGE = "`>|\"',;\\ \t"
MIN_KEY_BODY = 100


def _looks_like_real_key(same_line_rest: str, next_lines: list[str]) -> bool:
    """머리말 뒤에 실제 키 본문이 있는가.

    문서에는 "키는 이렇게 생겼다"는 예시로 머리말만 적는 일이 있다. 그것은 비밀값이 아니다.
    머리말 뒤(같은 줄 포함)에 base64 글자가 100자 넘게 이어지면 진짜 키로 본다.
    설정 파일처럼 줄바꿈을 `\n` 글자로 이어 쓴 키도 줄로 풀어서 본다.
    """
    tail = same_line_rest + "\n" + "\n".join(next_lines)
    tail = tail.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    body = 0
    for raw in tail.split("\n"):
        end = _KEY_END.search(raw)
        piece = raw[: end.start()] if end else raw
        s = piece.strip(_EDGE)
        if s and _PEM_HEADER.match(s):
            continue
        if s and not re.fullmatch(r"[A-Za-z0-9+/=]+", s):
            if body == 0:
                return False  # 머리말 바로 뒤가 보통 글이면 예시다
            break
        body += len(s)
        if end or body >= MIN_KEY_BODY:
            break
    return body >= MIN_KEY_BODY
