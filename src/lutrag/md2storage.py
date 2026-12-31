"""마크다운을 Confluence 저장 형식(XHTML)으로 바꾼다.

파이썬 기본 기능만 쓴다. 마크다운 전체 규격을 따르지 않는다.
이 레포들의 문서가 쓰는 모양을 다룬다: 제목, 문단, 코드 블록, 표, 목록(안쪽 목록 포함),
인용, 가로줄, 그리고 줄 안의 코드 · 굵게 · 기울임 · 취소선 · 링크 · 그림.

정한 것
  - 결과는 항상 올바른 XML 이다. 줄 안의 표시를 바꾸다 틀어지면 그 줄은 글자 그대로 넣는다.
  - 체크 항목(`- [ ]`)은 누를 수 있는 체크 상자로 만들지 않는다. 복사본에서 누르면 원본과 달라지기 때문이다.
  - 레포 안의 다른 파일로 가는 링크는 Confluence 에서 열 수 없다. 글자와 경로만 남긴다.
  - 배지 그림(shields.io)은 뺀다. 다른 그림은 설명 글자와 주소만 남긴다.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from contextvars import ContextVar
from typing import Callable, Optional

__all__ = ["convert", "inline", "plain_text", "is_well_formed", "code_macro", "page_link", "escape", "attr", "LinkResolver"]

# 레포 안의 파일로 가는 링크를 어디로 보낼지 정하는 함수.
#   ("page", 쪽 제목)  같은 공간의 Confluence 쪽으로 보낸다
#   ("url", 주소)      바깥 주소로 보낸다
#   None              보낼 곳이 없다. 글자와 경로만 남긴다
LinkResolver = Callable[[str], Optional[tuple]]
_resolver: ContextVar = ContextVar("lutrag_link_resolver", default=None)
_NS = ' xmlns:ac="urn:ac" xmlns:ri="urn:ri"'

# Confluence 코드 블록이 아는 언어만 넘긴다. 모르는 언어는 표시 없이 넣는다.
_CODE_LANG = {
    "bash": "bash", "sh": "bash", "shell": "bash", "zsh": "bash", "console": "bash",
    "java": "java", "json": "json", "groovy": "groovy", "gradle": "groovy",
    "js": "javascript", "javascript": "javascript", "jsx": "javascript",
    "ts": "typescript", "typescript": "typescript", "tsx": "typescript",
    "yaml": "yaml", "yml": "yaml", "sql": "sql", "xml": "xml", "html": "xml",
    "python": "python", "py": "python", "kotlin": "kotlin", "swift": "swift",
    "css": "css", "diff": "diff",
}

_FENCE = re.compile(r"^(\s{0,3})(`{3,}|~{3,})\s*([^\s`]*)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_HR = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(\s+|$)(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_QUOTE = re.compile(r"^\s{0,3}>\s?")
_TASK = re.compile(r"^\[([ xX])\]\s+(.*)$", re.S)
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

_OPEN, _CLOSE = "\ue000", "\ue001"  # 사용자 영역 글자. 문서에서 들어오면 지운다
_PLACEHOLDER = re.compile(_OPEN + r"(\d+)" + _CLOSE)
_SENTINELS = re.compile("[" + _OPEN + _CLOSE + "]")

_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>~])")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_EMPTY_LINK = re.compile(r"\[\s*\]\(\s*[^)]*\)")
_LINK = re.compile(
    r"\[((?:[^\[\]]|\[[^\[\]]*\])+)\]"
    r"\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))*)(?:\s+\"[^\"]*\"|\s+'[^']*')?\s*\)"
)
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>")
_HTML_LINK = re.compile(r"<a\s+[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_BARE_URL = re.compile(r"(?<![\w\"'=/(])https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]+")
_BR = re.compile(r"<br\s*/?>", re.I)
_HTML_DROP = re.compile(r"<!--.*?-->|</?(?:details|div|p|span|center|picture)(?:\s[^>]*)?>|<img\b[^>]*>", re.I | re.S)
_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.I | re.S)
_KBD = re.compile(r"<(kbd|sub|sup)>(.*?)</\1>", re.I | re.S)

_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_BOLD_U = re.compile(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_ITALIC = re.compile(r"(?<!\*)\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)")
_ITALIC_U = re.compile(r"(?<![A-Za-z0-9_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![A-Za-z0-9_])")


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s: str) -> str:
    return _esc(s).replace('"', "&quot;")


def escape(s: str) -> str:
    """글자를 저장 형식에 그대로 넣을 수 있게 바꾼다."""
    return _esc(_BAD_XML.sub("", s))


def attr(s: str) -> str:
    """글자를 속성 값에 넣을 수 있게 바꾼다."""
    return _attr(_BAD_XML.sub("", s))


def _parses(xml: str) -> bool:
    """XML 로 읽히는가.

    읽는 것은 이 모듈이 스스로 만든 글뿐이다. 문서의 글자는 모두 `_esc` 를 거치거나 CDATA 안에 있다.
    그래도 선언(DOCTYPE, ENTITY)이 들어 있으면 읽지 않는다. 바깥 자료를 끌어오는 선언을 막으려는 것이다.
    """
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        return False
    try:
        ET.fromstring(xml)
        return True
    except ET.ParseError:
        return False


def is_well_formed(storage: str) -> bool:
    """Confluence 에 보내도 되는 올바른 XML 인가."""
    outside_code = re.sub(r"<!\[CDATA\[.*?\]\]>", "", storage, flags=re.S)
    if "<!DOCTYPE" in outside_code or "<!ENTITY" in outside_code:
        return False
    try:
        ET.fromstring("<r" + _NS + ">" + storage + "</r>")
        return True
    except ET.ParseError:
        return False


def code_macro(code: str, lang: str = "") -> str:
    code = _BAD_XML.sub("", code).replace("]]>", "]]]]><![CDATA[>")
    known = _CODE_LANG.get(lang.lower(), "")
    param = f'<ac:parameter ac:name="language">{known}</ac:parameter>' if known else ""
    return (
        '<ac:structured-macro ac:name="code">' + param
        + "<ac:plain-text-body><![CDATA[" + code + "]]></ac:plain-text-body></ac:structured-macro>"
    )


def _cdata(s: str) -> str:
    return "<![CDATA[" + _BAD_XML.sub("", s).replace("]]>", "]]]]><![CDATA[>") + "]]>"


def page_link(title: str, label: str) -> str:
    """같은 공간의 쪽으로 가는 링크. 쪽을 제목으로 가리킨다."""
    return (
        f'<ac:link><ri:page ri:content-title="{_attr(title)}" />'
        f"<ac:plain-text-link-body>{_cdata(label or title)}</ac:plain-text-link-body></ac:link>"
    )


# ---------------------------------------------------------------- 줄 안의 표시


def plain_text(md: str) -> str:
    """제목에 쓸 글자만 남긴다. 표시(굵게, 코드, 링크)를 벗긴다."""
    s = _IMAGE.sub(lambda m: m.group(1), md)
    s = _LINK.sub(lambda m: m.group(1), s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"[`*~]|(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", "", s)
    s = _ESCAPED.sub(lambda m: m.group(1), s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def inline(text: str) -> str:
    """한 줄 안의 마크다운 표시를 바꾼다. 틀어지면 글자 그대로 돌려준다."""
    text = _SENTINELS.sub("", _BAD_XML.sub("", text))
    try:
        out = _Inline().run(text)
    except RecursionError:
        return _esc(text)
    return out if _parses("<r" + _NS + ">" + out + "</r>") else _esc(text)


class _Inline:
    def __init__(self) -> None:
        self.store: list[str] = []

    def keep(self, markup: str) -> str:
        self.store.append(markup)
        return f"{_OPEN}{len(self.store) - 1}{_CLOSE}"

    def run(self, text: str) -> str:
        return self.expand(self.mark(text))

    def expand(self, s: str) -> str:
        """자리표시를 맡겨 둔 조각으로 되돌린다.

        조각은 자기보다 먼저 만든(번호가 작은) 조각만 가리킬 수 있다. 그래서 끝없이 돌지 않는다.
        없는 번호는 지운다.
        """
        done: dict[int, str] = {}

        def piece(i: int) -> str:
            if i not in done:
                done[i] = _PLACEHOLDER.sub(
                    lambda m: piece(int(m.group(1))) if int(m.group(1)) < i else "", self.store[i]
                )
            return done[i]

        return _PLACEHOLDER.sub(
            lambda m: piece(int(m.group(1))) if int(m.group(1)) < len(self.store) else "", s
        )

    @staticmethod
    def _unescape(s: str) -> str:
        """문자 참조(&amp; 등)를 푼다. 자리표시는 건드리지 않고, 풀어서 생긴 자리표시 글자는 지운다."""
        parts = _PLACEHOLDER.split(s)
        out = []
        for k, part in enumerate(parts):
            if k % 2:  # 자리표시의 번호
                out.append(_OPEN + part + _CLOSE)
            else:
                out.append(_SENTINELS.sub("", html.unescape(part)))
        return "".join(out)

    def mark(self, s: str) -> str:
        s = _CODE_SPAN.sub(self._code, s)
        s = _ESCAPED.sub(lambda m: self.keep(_esc(m.group(1))), s)
        s = _IMAGE.sub(self._image, s)
        s = _EMPTY_LINK.sub("", s)
        s = _LINK.sub(self._link, s)
        s = _HTML_LINK.sub(lambda m: self._href(m.group(1), self.mark(m.group(2)), m.group(2)), s)
        s = _AUTOLINK.sub(lambda m: self._href(m.group(1), _esc(re.sub(r"^mailto:", "", m.group(1)))), s)
        s = _BARE_URL.sub(self._bare, s)
        s = _BR.sub(lambda m: self.keep("<br />"), s)
        s = _SUMMARY.sub(lambda m: self.keep("<strong>" + self.mark(m.group(1)) + "</strong>"), s)
        s = _KBD.sub(self._small_tag, s)
        s = _HTML_DROP.sub("", s)
        s = _esc(self._unescape(s))
        s = _BOLD.sub(r"<strong>\1</strong>", s)
        s = _BOLD_U.sub(r"<strong>\1</strong>", s)
        s = _STRIKE.sub(r"<s>\1</s>", s)
        s = _ITALIC.sub(r"<em>\1</em>", s)
        s = _ITALIC_U.sub(r"<em>\1</em>", s)
        return s

    def _code(self, m: re.Match) -> str:
        body = m.group(2)
        if len(body) > 2 and body[0] == " " and body[-1] == " ":
            body = body[1:-1]
        return self.keep("<code>" + _esc(body) + "</code>")

    def _small_tag(self, m: re.Match) -> str:
        tag = m.group(1).lower()
        tag = "code" if tag == "kbd" else tag
        return self.keep(f"<{tag}>" + self.mark(m.group(2)) + f"</{tag}>")

    def _image(self, m: re.Match) -> str:
        alt, url = m.group(1).strip(), m.group(2)
        if "img.shields.io" in url or "badge" in url.lower():
            return ""
        label = _esc("그림: " + alt if alt else "그림")
        if url.startswith(("http://", "https://")):
            return self.keep(f'<a href="{_attr(url)}">[{label}]</a>')
        hit = self._resolve(url)
        if hit and hit[0] == "url":
            return self.keep(f'<a href="{_attr(hit[1])}">[{label}]</a>')
        return self.keep(f"[{label}] (<code>{_esc(url)}</code>)")

    @staticmethod
    def _resolve(target: str):
        resolver = _resolver.get()
        if resolver is None or not target:
            return None
        try:
            return resolver(target)
        except Exception:  # 풀이 함수가 틀어져도 문서 변환은 이어 간다
            return None

    def _link(self, m: re.Match) -> str:
        label, url = m.group(1), m.group(2).strip()
        if url.startswith("<") and url.endswith(">"):
            url = url[1:-1]
        inner = self.mark(label)
        if not inner.strip():
            return ""
        return self._href(url, inner, label)

    def _href(self, url: str, inner: str, label: str = "") -> str:
        if url.startswith(("http://", "https://", "mailto:")):
            return self.keep(f'<a href="{_attr(url)}">{inner}</a>')
        if not url or url.startswith("#"):
            return self.keep(inner)
        # 레포 안의 파일로 가는 링크
        target = url.split("#")[0].split("?")[0]
        hit = self._resolve(target)
        if hit and hit[0] == "page":
            return self.keep(page_link(hit[1], self._plain(label)))
        if hit and hit[0] == "url":
            return self.keep(f'<a href="{_attr(hit[1])}">{inner}</a>')
        # 보낼 곳이 없다. Confluence 에서는 열 수 없어 경로만 남긴다.
        if target and target not in label:
            return self.keep(f"{inner} (<code>{_esc(target)}</code>)")
        return self.keep(inner)

    def _plain(self, label: str) -> str:
        """링크 글자에서 표시를 벗긴다. 앞에서 치워 둔 코드 조각도 글자로 되돌린다."""
        return _SENTINELS.sub("", plain_text(self.expand(label)))

    def _bare(self, m: re.Match) -> str:
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:!?'":
            tail = url[-1] + tail
            url = url[:-1]
        return self.keep(f'<a href="{_attr(url)}">{_esc(url)}</a>') + tail


# ---------------------------------------------------------------- 블록


def convert(md: str, link: Optional[LinkResolver] = None) -> str:
    """마크다운 문서 전체를 저장 형식으로 바꾼다.

    `link` 는 레포 안의 파일로 가는 링크를 어디로 보낼지 정한다 (`LinkResolver`).
    """
    md = _SENTINELS.sub("", _BAD_XML.sub("", md.replace("\r\n", "\n").replace("\r", "\n")))
    token = _resolver.set(link)
    try:
        out = _render([line.expandtabs(4) for line in md.split("\n")])
    finally:
        _resolver.reset(token)
    if not is_well_formed(out):  # 여기까지 오면 변환기의 잘못이다. 그래도 올릴 수 있게 글자 그대로 넣는다
        return code_macro(md)
    return out


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_table(lines: list[str], i: int) -> bool:
    return (
        i + 1 < len(lines)
        and "|" in lines[i]
        and "|" in lines[i + 1]
        and bool(_TABLE_SEP.match(lines[i + 1]))
    )


def _starts_block(lines: list[str], i: int) -> bool:
    """문단을 끊고 새 블록을 시작하는 줄인가."""
    line = lines[i]
    if _FENCE.match(line) or _HEADING.match(line) or _HR.match(line) or _QUOTE.match(line):
        return True
    m = _LIST.match(line)
    if m and m.group(4):
        # 번호 목록은 1 로 시작할 때만 문단을 끊는다. "2026. 12." 같은 줄을 목록으로 읽지 않으려는 것이다.
        marker = m.group(2)
        if not marker[0].isdigit() or marker[:-1] == "1":
            return True
    return _is_table(lines, i)


def _render(lines: list[str]) -> str:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        if stripped.startswith("<!--"):  # 주석은 뺀다
            while i < n and "-->" not in lines[i]:
                i += 1
            i += 1
            continue

        m = _FENCE.match(line)
        if m:
            pad, fence, lang = len(m.group(1)), m.group(2), m.group(3)
            body: list[str] = []
            i += 1
            while i < n:
                c = lines[i].strip()
                if c.startswith(fence[0] * len(fence)) and not c.strip(fence[0]):
                    break
                body.append(lines[i][min(pad, _indent(lines[i])):])
                i += 1
            i += 1
            out.append(code_macro("\n".join(body), lang))
            continue

        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
            i += 1
            continue

        if _HR.match(line):
            out.append("<hr />")
            i += 1
            continue

        if _is_table(lines, i):
            block, i = _table(lines, i)
            out.append(block)
            continue

        if _QUOTE.match(line):
            quoted: list[str] = []
            while i < n and _QUOTE.match(lines[i]):
                quoted.append(_QUOTE.sub("", lines[i], count=1))
                i += 1
            inner = _render(quoted)
            out.append("<blockquote>" + (inner or "<p></p>") + "</blockquote>")
            continue

        if _LIST.match(line) and not _HR.match(line):
            block, i = _list(lines, i)
            out.append(block)
            continue

        # 문단
        para: list[str] = [line]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i])
            i += 1
        out.append(_paragraph(para))
    return "".join(out)


def _paragraph(lines: list[str]) -> str:
    parts: list[str] = []
    for k, line in enumerate(lines):
        hard = line.endswith("  ") or line.endswith("\\")
        text = line.strip()
        if text.endswith("\\"):
            text = text[:-1]
        parts.append(text)
        if k < len(lines) - 1:
            parts.append("<br>" if hard else " ")
    body = inline("".join(parts)).strip()
    return f"<p>{body}</p>" if body else ""


def _split_row(line: str) -> list[str]:
    """표의 한 줄을 칸으로 나눈다. 코드 조각 안의 `|` 와 `\\|` 는 칸을 나누지 않는다."""
    s = line.strip()
    cells: list[str] = []
    cur: list[str] = []
    ticks = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            run = 1
            while i + run < len(s) and s[i + run] == "`":
                run += 1
            if ticks == 0:
                ticks = run
            elif ticks == run:
                ticks = 0
            cur.append("`" * run)
            i += run
            continue
        if ch == "|" and ticks == 0:
            cells.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    if s.startswith("|"):
        cells = cells[1:]
    if s.endswith("|") and cells:
        cells = cells[:-1]
    return cells


def _table(lines: list[str], i: int) -> tuple[str, int]:
    head = _split_row(lines[i])
    width = len(head)
    i += 2
    rows: list[list[str]] = []
    while i < len(lines) and lines[i].strip() and "|" in lines[i]:
        cells = _split_row(lines[i])
        rows.append((cells + [""] * width)[:width])
        i += 1
    out = ["<table><tbody><tr>"]
    out += [f"<th>{inline(c) or '<p></p>'}</th>" for c in head]
    out.append("</tr>")
    for row in rows:
        out.append("<tr>" + "".join(f"<td>{inline(c) or '<p></p>'}</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out), i


def _list(lines: list[str], i: int) -> tuple[str, int]:
    n = len(lines)
    first = _LIST.match(lines[i])
    base = len(first.group(1))
    ordered = first.group(2)[0].isdigit()
    items: list[list[str]] = []

    def same_list(j: int) -> bool:
        m = _LIST.match(lines[j])
        return bool(m) and len(m.group(1)) == base and m.group(2)[0].isdigit() == ordered and not _HR.match(lines[j])

    while i < n and same_list(i):
        m = _LIST.match(lines[i])
        content_indent = base + len(m.group(2)) + max(len(m.group(3)), 1)
        body = [m.group(4)]
        i += 1
        while i < n:
            line = lines[i]
            if not line.strip():
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and _indent(lines[j]) > base:  # 빈 줄 뒤에도 이 항목이 이어진다
                    body.append("")
                    i += 1
                    continue
                break
            if _indent(line) > base:
                body.append(line[min(content_indent, _indent(line)):])
                i += 1
                continue
            break
        items.append(body)
        j = i
        while j < n and not lines[j].strip():
            j += 1
        if j < n and j > i and same_list(j):  # 항목 사이에 빈 줄을 둔 목록
            i = j

    tag = "ol" if ordered else "ul"
    out = [f"<{tag}>"]
    for body in items:
        mark = ""
        task = _TASK.match(body[0])
        if task:
            mark = "☑ " if task.group(1) in "xX" else "☐ "
            body = [task.group(2)] + body[1:]
        while body and not body[-1].strip():
            body.pop()
        if len(body) <= 1:
            content = mark + inline(body[0] if body else "")
        else:
            content = _render(body)
            if content.startswith("<p>"):
                content = "<p>" + mark + content[3:]
            else:
                content = mark + content
            if content.count("<p>") == 1 and content.startswith("<p>") and content.endswith("</p>"):
                content = content[3:-4]  # 문단 하나뿐이면 문단 표시를 벗긴다
        out.append(f"<li>{content or '<p></p>'}</li>")
    out.append(f"</{tag}>")
    return "".join(out), i
