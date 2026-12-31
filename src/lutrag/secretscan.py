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

# 검사 규칙의 판. 규칙을 바꾸면 올린다. 내려받은 쪽을 모두 다시 받아 다시 검사한다.
RULES_VERSION = "2027-01-01.4"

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

# 마크다운 꾸밈(**굵게**, `코드`)과 표 칸(| 키 | 값 |)으로 쓴 대입.
# Confluence 쪽을 글로 바꾸면 굵은 글씨·코드·표가 이 모양이 된다. 위의 대입 규칙은 이 모양을 놓친다.
# 표에서는 키 뒤에 짧은 말("| DB password (dev) |")이 붙어도 본다.
# 예외는 하나뿐이다: 키가 token·api key 이고 표 칸이며, 값이 코드 이름 모양(purchase_token, refreshTokenExpiry)일 때.
# 표의 "token" 칸에는 필드 이름이 자주 들어가기 때문이다. password·secret·비밀번호, 그리고 `:`·`=` 대입은 늘 걸린다.
# 잘못 걸린 줄은 설정의 allow_lines(줄 지문)로 푼다.
_DECORATED_ASSIGN = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|비밀번호)"
    r"(?:([\"'`* ]*[:=])|[^|\n]{0,24}\|)[\"'`* ]*"
    r"([A-Za-z0-9+/_!@#%^&*-]{12,})"
)
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def _looks_like_name(value: str) -> bool:
    """값이 숫자·기호 없는 코드 이름(낱말 이음)인가. 낱말이 평균 3.5글자 이상이어야 이름으로 본다."""
    if re.search(r"[^A-Za-z_-]", value):
        return False
    words = [w for piece in re.split(r"[_-]+", value) if piece for w in _WORD.findall(piece)]
    return bool(words) and sum(map(len, words)) / len(words) >= 3.5


def _decorated_exempt(m: re.Match) -> bool:
    keyword, assign, value = m.group(1).lower(), m.group(2), m.group(3)
    is_table = assign is None
    return is_table and (keyword == "token" or keyword.startswith("api")) and _looks_like_name(value)


def _decorated_found(line: str) -> bool:
    """꾸민 대입이 있는가. 예외로 넘긴 값 안에서도 다시 찾는다.

    "| token | client_secret | 값 |" 에서 첫 매치(token → client_secret)는 이름이라 넘기지만,
    넘긴 키 바로 뒤부터 다시 찾아 "secret | 값" 을 잡는다. "| token password | 값 |" 의 password 도 같다.
    """
    pos = 0
    while (m := _DECORATED_ASSIGN.search(line, pos)) is not None:
        if not _decorated_exempt(m):
            return True
        pos = m.end(1)
    return False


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
        kinds = {kind for kind, pattern in _PATTERNS if pattern.search(line)}
        if "비밀번호 · 키 대입" not in kinds and _decorated_found(line):
            kinds.add("비밀번호 · 키 대입")
        for kind, _ in _PATTERNS:
            if kind in kinds:
                found.append(Finding(kind, no, line_key(line)))
        m = _KEY_BEGIN.search(line)
        if m and _looks_like_real_key(line[m.end():], lines[no : no + 80]):
            found.append(Finding("개인 키", no, line_key(line)))
    return found


_PEM_HEADER = re.compile(r"^[A-Za-z][A-Za-z-]*:\s")  # Proc-Type: 4,ENCRYPTED / DEK-Info: … 같은 머리 줄
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{16,}")
MIN_BODY_WITH_END = 40  # 끝 표시까지 있으면 이만큼부터 키로 본다 (Ed25519 PKCS#8 본문이 64자)
MIN_BODY_OPEN = 100  # 끝 표시가 없으면 이만큼부터
MAX_PROSE_LINES = 3  # 키 본문이 아닌 줄이 이만큼 이어지면 그만 본다


_DECORATION = "`>|\"',;\\ \t"


def _base64_part(line: str) -> int:
    """줄에서 키 본문으로 볼 base64 글자 수.

    꾸밈(따옴표·쉼표·`>` 등)을 벗긴 줄 전체가 base64 면 길이와 상관없이 다 센다(짧게 끊어 쓴 키).
    다른 글이 섞인 줄은 16자 넘는 base64 덩어리가 줄의 대부분일 때만 센다.
    """
    s = line.strip(_DECORATION)
    if s and re.fullmatch(r"[A-Za-z0-9+/=]+", s):
        return len(s)
    runs = _BASE64_RUN.findall(line)
    chars = sum(len(r) for r in runs)
    visible = len(re.sub(r"\s", "", line))
    return chars if visible and chars >= 0.8 * visible else 0


def _looks_like_real_key(same_line_rest: str, next_lines: list[str]) -> bool:
    """머리말 뒤에 실제 키 본문이 있는가.

    문서에는 "키는 이렇게 생겼다"는 예시로 머리말만 적는 일이 있다. 그것은 비밀값이 아니다.
    - 머리말과 같은 줄, 그 뒤의 줄들을 따로 본다. 머리말 줄에 다른 글이 붙어 있어도 다음 줄을 본다.
    - 따옴표·쉼표·`>` 같은 꾸밈이 붙은 본문 줄도 센다. 본문이 아닌 줄은 건너뛰고, 3줄 이어지면 그만 본다.
    - 설정 파일처럼 줄바꿈을 `\n` 글자로 이어 쓴 키도 줄로 풀어서 본다.
    - 끝 표시까지 있으면 본문 40자, 없으면 100자부터 키로 본다.
    """
    tail = same_line_rest + "\n" + "\n".join(next_lines)
    tail = tail.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    has_end = bool(_KEY_END.search(tail))  # 끝 표시가 창 안에 있으면 본문이 아닌 줄이 이어져도 끝까지 본다
    body = 0
    prose = 0
    for raw in tail.split("\n"):
        end = _KEY_END.search(raw)
        piece = raw[: end.start()] if end else raw
        stripped = piece.strip()
        if stripped and not _PEM_HEADER.match(stripped.lstrip("`>|\"' ")):
            got = _base64_part(piece)
            if got:
                body += got
                prose = 0
            else:
                prose += 1
        if end:
            return body >= MIN_BODY_WITH_END
        if body >= MIN_BODY_OPEN:
            return True
        if prose >= MAX_PROSE_LINES and not has_end:
            break
    return body >= MIN_BODY_OPEN
