"""설정 파일을 읽는 작은 YAML 읽개.

PyYAML 을 깔지 않으려고 만들었다. YAML 전체를 읽지 않는다.
이 레포의 설정 파일(`sources.yml`)이 쓰는 모양만 읽는다.

읽는 모양
  - 키와 값            `site: example.atlassian.net`
  - 안쪽 키            `mirror:` 다음 줄을 들여 쓴다
  - 목록               `- docs/**/*.md`
  - 목록 안의 키 묶음   `- name: a` 다음 줄에 `path: b`
  - 한 줄 묶음          `- { name: a, path: b }`, `[a, b]`
  - 주석               `# ...`

읽지 못하는 모양을 만나면 틀린 값을 돌려주지 않고 오류를 낸다.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["loads", "load", "YamlError"]


class YamlError(ValueError):
    """읽지 못하는 모양을 만났다."""


_KEY = re.compile(r"^([A-Za-z0-9_.\-/]+)\s*:(?:\s+(.*))?$")


def load(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


def loads(text: str) -> Any:
    lines: list[tuple[int, str, int]] = []
    for no, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError(f"{no}번째 줄: 탭으로 들여 쓰지 않는다")
        s = _strip_comment(raw).rstrip()
        if not s.strip():
            continue
        lines.append((len(s) - len(s.lstrip(" ")), s.strip(), no))
    if not lines:
        return None
    value, pos = _block(lines, 0)
    if pos != len(lines):
        raise YamlError(f"{lines[pos][2]}번째 줄: 들여쓰기가 맞지 않는다")
    return value


def _strip_comment(line: str) -> str:
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def _is_item(text: str) -> bool:
    return text == "-" or text.startswith("- ")


def _block(lines: list, pos: int) -> tuple[Any, int]:
    indent, text, _ = lines[pos]
    if _is_item(text):
        return _seq(lines, pos, indent)
    return _map(lines, pos, indent)


def _map(lines: list, pos: int, indent: int) -> tuple[dict, int]:
    out: dict[str, Any] = {}
    while pos < len(lines):
        ind, text, no = lines[pos]
        if ind < indent or _is_item(text):
            break
        if ind > indent:
            raise YamlError(f"{no}번째 줄: 들여쓰기가 맞지 않는다")
        m = _KEY.match(text)
        if not m:
            raise YamlError(f"{no}번째 줄: '키: 값' 모양이 아니다")
        key, rest = m.group(1), (m.group(2) or "").strip()
        if key in out:
            raise YamlError(f"{no}번째 줄: 키 '{key}' 가 두 번 나온다")
        pos += 1
        if rest:
            out[key] = _scalar(rest, no)
            continue
        # 값이 다음 줄에 있다
        if pos < len(lines):
            n_ind, n_text, _ = lines[pos]
            if n_ind > indent or (n_ind == indent and _is_item(n_text)):
                out[key], pos = _block(lines, pos)
                continue
        out[key] = None
    return out, pos


def _seq(lines: list, pos: int, indent: int) -> tuple[list, int]:
    out: list[Any] = []
    while pos < len(lines):
        ind, text, no = lines[pos]
        if ind < indent or not _is_item(text):
            break
        if ind > indent:
            raise YamlError(f"{no}번째 줄: 들여쓰기가 맞지 않는다")
        item = text[1:].strip()
        if not item:
            pos += 1
            if pos >= len(lines) or lines[pos][0] <= indent:
                out.append(None)
                continue
            value, pos = _block(lines, pos)
        elif item[0] not in "\"'{[" and _KEY.match(item):
            # 목록 안의 키 묶음. 첫 키가 시작하는 칸을 이 묶음의 들여쓰기로 본다.
            sub_indent = indent + (len(text) - len(text[1:].lstrip()))
            lines[pos] = (sub_indent, item, no)
            value, pos = _map(lines, pos, sub_indent)
        else:
            value = _scalar(item, no)
            pos += 1
        out.append(value)
    return out, pos


def _scalar(s: str, no: int) -> Any:
    s = s.strip()
    if s in ("", "~", "null"):
        return None
    if s[0] == "{":
        if s[-1] != "}":
            raise YamlError(f"{no}번째 줄: 한 줄 묶음이 닫히지 않았다")
        out: dict[str, Any] = {}
        for part in _split_flow(s[1:-1]):
            m = _KEY.match(part)
            if not m:
                raise YamlError(f"{no}번째 줄: 한 줄 묶음 안이 '키: 값' 모양이 아니다")
            out[m.group(1)] = _scalar(m.group(2) or "", no)
        return out
    if s[0] == "[":
        if s[-1] != "]":
            raise YamlError(f"{no}번째 줄: 한 줄 목록이 닫히지 않았다")
        return [_scalar(part, no) for part in _split_flow(s[1:-1])]
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if s[0] in "&*!|>%@`":
        raise YamlError(f"{no}번째 줄: 이 읽개가 읽지 못하는 모양이다 ({s[0]})")
    return s


def _split_flow(s: str) -> list[str]:
    parts: list[str] = []
    depth, quote, start = 0, "", 0
    for i, ch in enumerate(s):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(s[start:i].strip())
            start = i + 1
    last = s[start:].strip()
    if last:
        parts.append(last)
    return [p for p in parts if p]
