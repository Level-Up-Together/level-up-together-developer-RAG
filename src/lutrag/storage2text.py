"""Confluence 저장 형식(XHTML)을 읽기 좋은 마크다운 글로 바꾼다.

검색 색인에 넣을 글을 만드는 것이 목적이다. 모양을 완벽히 살리지 않는다.
제목(#), 목록(-), 표(| 칸 |), 코드 블록(```)을 남긴다. 제목은 나중에 글을 자를 때 쓴다.

복사 도구가 쪽 맨 위에 넣은 안내("원본은 레포에 있다 …")는 뺀다. 검색에 걸리면 안 되는 글이다.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

__all__ = ["to_text"]

_BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol", "hr"}
_SKIP_MACROS = {"toc", "children", "anchor", "recently-updated", "pagetree", "attachments"}
_MIRROR_BANNER = "원본은 레포에 있다"


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.list_stack: list[str] = []  # "ul" / "ol"
        self.ol_counter: list[int] = []
        self.in_pre = 0
        self.code_lang = ""
        self.code_buf: list[str] = []
        self.in_code_macro = 0
        self.in_cdata_body = False
        self.skip_depth = 0  # 건너뛸 매크로 안쪽 깊이
        self.macro_stack: list[str] = []
        self.param_name = ""
        self.row: list[str] = []
        self.cell: list[str] | None = None
        self.in_table = 0
        self.header_row_done: list[bool] = []
        self.current_row_is_header = False
        self.link_title = ""

    # ---- 글자 쌓기
    def emit(self, s: str) -> None:
        if self.skip_depth:
            return
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def newline(self, n: int = 1) -> None:
        if self.skip_depth or self.cell is not None:
            if self.cell is not None:
                self.cell.append(" ")
            return
        tail = "".join(self.out[-3:])
        have = len(tail) - len(tail.rstrip("\n"))
        self.out.append("\n" * max(0, n - have))

    # ---- 태그
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "ac:structured-macro":
            name = a.get("ac:name", "")
            self.macro_stack.append(name)
            if self.skip_depth or name in _SKIP_MACROS:
                self.skip_depth += 1
                return
            if name in ("code", "noformat"):
                self.in_code_macro += 1
                self.code_lang = ""
                self.code_buf = []
            return
        if self.skip_depth:
            if tag.startswith("ac:") or tag.startswith("ri:"):
                pass
            return
        if tag == "ac:parameter":
            self.param_name = a.get("ac:name", "")
            return
        if tag == "ac:plain-text-body":
            self.in_cdata_body = True
            return
        if tag == "ri:page":
            self.link_title = a.get("ri:content-title", "")
            return
        if tag == "time" and a.get("datetime"):
            self.emit(a["datetime"])
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.newline(2)
            self.emit("#" * int(tag[1]) + " ")
        elif tag == "p":
            self.newline(1 if self.list_stack else 2)
        elif tag in ("ul", "ol"):
            self.list_stack.append(tag)
            self.ol_counter.append(0)
            self.newline(1)
        elif tag == "li":
            self.newline(1)
            depth = len(self.list_stack) - 1
            if self.list_stack and self.list_stack[-1] == "ol":
                self.ol_counter[-1] += 1
                self.emit("  " * depth + f"{self.ol_counter[-1]}. ")
            else:
                self.emit("  " * max(depth, 0) + "- ")
        elif tag == "br":
            self.emit("\n" if self.cell is None else " ")
        elif tag == "hr":
            self.newline(2)
            self.emit("---")
            self.newline(2)
        elif tag == "table":
            self.in_table += 1
            self.header_row_done.append(False)
            self.newline(2)
        elif tag == "tr":
            self.row = []
            self.current_row_is_header = True
        elif tag in ("td", "th"):
            if tag == "td":
                self.current_row_is_header = False
            self.cell = []
        elif tag == "pre":
            self.in_pre += 1
            self.code_buf = []
        elif tag == "code" and not self.in_pre:
            self.emit("`")
        elif tag in ("strong", "b"):
            self.emit("**")
        elif tag == "blockquote":
            self.newline(2)
            self.emit("> ")

    def handle_endtag(self, tag):
        if tag == "ac:structured-macro":
            name = self.macro_stack.pop() if self.macro_stack else ""
            if self.skip_depth:
                self.skip_depth -= 1
                return
            if name in ("code", "noformat") and self.in_code_macro:
                self.in_code_macro -= 1
                body = "".join(self.code_buf).strip("\n")
                self.newline(2)
                self.emit(f"```{self.code_lang}\n{body}\n```")
                self.newline(2)
            return
        if self.skip_depth:
            return
        if tag == "ac:parameter":
            self.param_name = ""
            return
        if tag == "ac:plain-text-body":
            self.in_cdata_body = False
            return
        if tag == "ac:link":
            if self.link_title:  # 링크 글자가 따로 없으면 가리키는 쪽 제목을 쓴다
                self.emit(self.link_title)
            self.link_title = ""
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.newline(2)
        elif tag == "p":
            self.newline(1 if self.list_stack else 2)
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
                self.ol_counter.pop()
            self.newline(1 if self.list_stack else 2)
        elif tag in ("td", "th"):
            if self.cell is not None:
                self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip().replace("|", "\\|"))
            self.cell = None
        elif tag == "tr":
            if self.row:
                self.out.append("| " + " | ".join(self.row) + " |\n")
                if self.header_row_done and not self.header_row_done[-1]:
                    if self.current_row_is_header:
                        self.out.append("|" + " --- |" * len(self.row) + "\n")
                    self.header_row_done[-1] = True
            self.row = []
        elif tag == "table":
            self.in_table -= 1
            if self.header_row_done:
                self.header_row_done.pop()
            self.newline(2)
        elif tag == "pre":
            self.in_pre -= 1
            body = "".join(self.code_buf).strip("\n")
            self.newline(2)
            self.emit(f"```\n{body}\n```")
            self.newline(2)
        elif tag == "code" and not self.in_pre:
            self.emit("`")
        elif tag in ("strong", "b"):
            self.emit("**")
        elif tag == "blockquote":
            self.newline(2)

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.param_name:
            if self.param_name == "language" and self.in_code_macro:
                self.code_lang = data.strip()
            return
        if self.in_code_macro or self.in_pre:
            self.code_buf.append(data)
            return
        if self.link_title and not data.strip():
            return
        if self.link_title:
            self.link_title = ""  # 링크 글자가 따로 있으면 제목 대신 그것을 쓴다
        self.emit(re.sub(r"[ \t\r\n]+", " ", data))

    def unknown_decl(self, data):  # CDATA
        if data.startswith("CDATA["):
            self.handle_data(data[6:])


def _drop_mirror_banner(storage: str) -> str:
    m = re.match(r'\s*<ac:structured-macro ac:name="info"[^>]*>.*?</ac:structured-macro>', storage, re.S)
    if m and _MIRROR_BANNER in m.group(0):
        return storage[m.end():]
    return storage


def to_text(storage: str) -> str:
    """저장 형식 본문을 마크다운 글로 바꾼다."""
    storage = _drop_mirror_banner(storage or "")
    # CDATA 는 HTMLParser 가 unknown_decl 로 넘긴다. ]]> 를 나눠 쓴 것(]]]]><![CDATA[>)을 되돌린다
    p = _Parser()
    p.feed(storage)
    p.close()
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"
