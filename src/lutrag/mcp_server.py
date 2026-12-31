"""Claude Code 가 부르는 검색 도구 (MCP 서버, 표준 입출력).

MCP(Model Context Protocol)는 Claude Code 가 바깥 도구를 부르는 약속이다.
한 줄에 JSON 하나씩 주고받는다(JSON-RPC 2.0). 로그는 표준 오류로만 쓴다. 표준 출력에 다른 글을 쓰면 연결이 깨진다.

도구 세 개
  search_docs  질문으로 문서 조각을 찾는다
  read_doc     쪽 하나를 통째로 읽는다 (길면 나눠 읽는다)
  find_docs    쪽 제목으로 찾는다

색인 파일이 바뀌면(scripts/rag index) 다음 호출부터 새 색인을 쓴다. 서버를 다시 켤 필요가 없다.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, Callable, Optional

from .embed import EmbedError, stop_on_signal
from .search import INDEX_FILE, Searcher, format_hits

__all__ = ["serve", "Server"]

SERVER_NAME = "lut-docs"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "Level Up Together 개발 문서(Confluence)를 찾는다. 레포 문서의 복사본, 운영 절차, 설계 결정, 릴리스 노트, 기획 문서가 들어 있다. "
    "결과마다 상태가 붙는다: '지금 문서'는 지금 동작을, '그때 기록'은 적은 날짜의 사실을 적은 것이다. "
    "기록 문서의 내용은 날짜를 함께 말하고, 지금 동작은 코드와 설정으로 다시 확인한다. "
    "찾은 쪽을 더 읽으려면 read_doc 에 쪽 번호를 넘긴다."
)

TOOLS = [
    {
        "name": "search_docs",
        "title": "개발 문서 찾기",
        "description": (
            "Level Up Together 내부 개발 문서를 질문으로 찾는다. 한국어·영어 질문, 오류 코드, 클래스 이름, 설정 키, 티켓 번호 모두 된다. "
            "결과는 문서 조각이고, 쪽 제목·위치·상태(지금 문서/그때 기록)·날짜·쪽 번호·주소가 붙는다. "
            "Search Level Up Together internal developer docs (Confluence: repo docs, runbooks, ADRs, release notes, specs)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "찾을 내용. 질문 그대로 써도 된다."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 6,
                          "description": "돌려줄 조각 수"},
                "include_archived": {"type": "boolean", "default": False,
                                     "description": "보관(끝난) 문서도 찾을지"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_doc",
        "title": "문서 읽기",
        "description": "쪽 번호로 쪽 하나를 읽는다. 길면 offset 으로 이어 읽는다. Read one page by its page id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "page_id": {"type": "string", "description": "search_docs·find_docs 가 준 쪽 번호"},
                "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "몇 번째 글자부터 읽을지"},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 60000, "default": 20000},
            },
            "required": ["page_id"],
        },
    },
    {
        "name": "find_docs",
        "title": "문서 제목으로 찾기",
        "description": "쪽 제목의 일부로 쪽을 찾는다. 예: 'README', 'ADR-007', 'Release Notes] v1.2'. Find pages by title.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string", "description": "쪽 제목의 일부"}},
            "required": ["title"],
        },
    },
]


class ToolError(Exception):
    pass


class Server:
    def __init__(self, data_dir: str, embedder=None):
        self.data_dir = data_dir
        self.embedder = embedder
        self._searcher: Optional[Searcher] = None
        self._mtime = 0.0

    def searcher(self) -> Searcher:
        path = os.path.join(self.data_dir, INDEX_FILE)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            raise ToolError("색인이 아직 없다. 레포 폴더에서 `scripts/rag update` 를 먼저 돈다.")
        if self._searcher is None or mtime != self._mtime:
            if self._searcher is not None:
                self._searcher.close()
            self._searcher = Searcher(self.data_dir, self.embedder)
            self._mtime = mtime
        return self._searcher

    # ---- 도구
    def search_docs(self, args: dict) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("query 가 비었다.")
        limit = max(1, min(15, int(args.get("limit") or 6)))
        searcher = self.searcher()
        note = ""
        try:
            hits = searcher.search(query, k=limit, include_archived=bool(args.get("include_archived")))
        except EmbedError as e:  # 임베딩 서버가 안 뜨면 낱말 색인만으로 찾는다
            print(f"뜻 색인을 쓰지 못함: {e}", file=sys.stderr)
            hits = searcher.search(query, k=limit, include_archived=bool(args.get("include_archived")), mode="lexical")
            note = "(뜻 색인을 쓰지 못해 낱말로만 찾았다)\n\n"
        if not hits:
            return note + "찾은 것이 없다. 다른 낱말(영어 이름, 오류 코드, 화면 이름)로 다시 찾아본다."
        return note + format_hits(hits)

    def read_doc(self, args: dict) -> str:
        page = self.searcher().page(str(args.get("page_id") or "").strip())
        if not page:
            raise ToolError("그런 쪽 번호가 없다. search_docs·find_docs 가 준 번호를 쓴다.")
        offset = max(0, int(args.get("offset") or 0))
        size = max(1000, min(60000, int(args.get("max_chars") or 20000)))
        body = page["body"]
        part = body[offset:offset + size]
        status = {"current": "지금 문서", "record": "그때 기록", "archived": "보관"}.get(page["status"], page["status"])
        head = (f"{page['title']}\n{status}" + (f" · {page['updated']}" if page["updated"] else "")
                + f" · 위치 {page['path']}\n{page['url']}\n")
        if page.get("origin"):
            head += f"원본: {page['origin']} (레포 문서의 복사본)\n"
        tail = ""
        if offset + size < len(body):
            tail = f"\n\n… (전체 {len(body)}자 중 {offset + len(part)}자까지. 이어 읽으려면 offset={offset + len(part)})"
        return head + "\n" + part + tail

    def find_docs(self, args: dict) -> str:
        text = str(args.get("title") or "").strip()
        if not text:
            raise ToolError("title 이 비었다.")
        rows = self.searcher().find_title(text)
        if not rows:
            return "제목에 그 글자가 든 쪽이 없다."
        return "\n".join(f"- {title} (쪽 {pid})" for pid, title in rows)

    # ---- JSON-RPC
    def handle(self, msg: dict) -> Optional[dict]:
        mid = msg.get("id")
        method = msg.get("method")
        if method is None:  # 응답이나 알 수 없는 것
            return None
        if mid is None:  # 알림에는 답하지 않는다
            return None
        try:
            result = self._dispatch(method, msg.get("params") or {})
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except _RpcError as e:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": e.code, "message": e.message}}

    def _dispatch(self, method: str, params: dict) -> Any:
        if method == "initialize":
            asked = str(params.get("protocolVersion") or "")
            return {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            name = params.get("name")
            fn: Optional[Callable[[dict], str]] = {
                "search_docs": self.search_docs, "read_doc": self.read_doc, "find_docs": self.find_docs,
            }.get(str(name))
            if fn is None:
                raise _RpcError(-32602, f"모르는 도구: {name}")
            try:
                text = fn(params.get("arguments") or {})
                return {"content": [{"type": "text", "text": text}], "isError": False}
            except ToolError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
            except Exception as e:  # 도구 안의 오류는 연결을 끊지 않고 결과로 돌려준다
                print(traceback.format_exc(), file=sys.stderr)
                return {"content": [{"type": "text", "text": f"도구 오류: {type(e).__name__}: {e}"}], "isError": True}
        raise _RpcError(-32601, f"모르는 메서드: {method}")


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def serve(data_dir: str, stdin=None, stdout=None, embedder=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    server = Server(data_dir, embedder)
    if embedder is not None:
        stop_on_signal(embedder)
        # 첫 질문을 기다리게 하지 않으려고 임베딩 서버를 미리 띄운다
        import threading

        def warm():
            try:
                embedder.start()
            except EmbedError as e:
                print(f"뜻 색인을 쓰지 못함: {e}", file=sys.stderr)
        threading.Thread(target=warm, daemon=True).start()
    try:
        return _loop(server, stdin, stdout)
    finally:
        if embedder is not None:
            embedder.close()


def _loop(server: Server, stdin, stdout) -> int:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON 을 읽지 못했다"}}
        else:
            if isinstance(msg, list):  # 묶음 요청
                replies = [r for r in (server.handle(m) for m in msg if isinstance(m, dict)) if r]
                reply = replies or None
            else:
                reply = server.handle(msg) if isinstance(msg, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
