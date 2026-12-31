"""Confluence Cloud REST API 를 부르는 작은 클라이언트.

파이썬 기본 기능(urllib)만 쓴다. 이메일과 API 토큰으로 들어간다.
토큰은 환경 변수로 받는다. 파일에 적지 않는다. 오류를 낼 때도 토큰과 요청 본문은 찍지 않는다.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator, Optional

__all__ = ["Confluence", "ConfluenceError"]


class ConfluenceError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, detail: str):
        super().__init__(f"Confluence 가 {status} 로 답했다: {method} {path} — {detail}")
        self.status = status


class Confluence:
    def __init__(self, site: str, email: str, token: str, *, timeout: int = 60, pause: float = 0.15):
        site = site.replace("https://", "").strip("/")
        self.base = f"https://{site}/wiki"
        self._auth = "Basic " + base64.b64encode(f"{email}:{token}".encode("utf-8")).decode("ascii")
        self.timeout = timeout
        self.pause = pause  # 쓰는 요청 사이에 쉬는 시간(초)

    # ------------------------------------------------------------ 낮은 층

    def _call(self, method: str, path: str, query: Optional[dict] = None, body: Any = None) -> Any:
        url = self.base + path
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode("utf-8")
        shown = path.split("?")[0]
        for attempt in range(6):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", self._auth)
            req.add_header("Accept", "application/json")
            if data is not None:
                req.add_header("Content-Type", "application/json; charset=utf-8")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as res:
                    raw = res.read()
                if method != "GET":
                    time.sleep(self.pause)
                return json.loads(raw) if raw.strip() else None
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 5:
                    wait = e.headers.get("Retry-After", "")
                    time.sleep(min(float(wait) if wait.isdigit() else 2.0 * (attempt + 1), 60.0))
                    continue
                raise ConfluenceError(e.code, method, shown, _error_text(e)) from None
            except urllib.error.URLError as e:
                if attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise ConfluenceError(0, method, shown, f"연결하지 못했다 ({e.reason})") from None
        raise ConfluenceError(0, method, shown, "여러 번 다시 해도 되지 않았다")

    # ------------------------------------------------------------ 읽기

    def whoami(self) -> str:
        """들어간 계정의 이름. 토큰이 맞는지 볼 때 쓴다."""
        me = self._call("GET", "/rest/api/user/current")
        return (me or {}).get("displayName") or (me or {}).get("publicName") or "(이름 없음)"

    def space_id(self, key: str) -> str:
        res = self._call("GET", "/api/v2/spaces", {"keys": key})
        results = (res or {}).get("results") or []
        if not results:
            raise ConfluenceError(404, "GET", "/api/v2/spaces", f"공간 '{key}' 를 찾지 못했다")
        return str(results[0]["id"])

    def find_page(self, space_id: str, title: str, *, with_body: bool = True) -> Optional[dict]:
        """제목이 같은 쪽 하나. 없으면 None."""
        query = {"space-id": space_id, "title": title, "status": "current", "limit": 5}
        if with_body:
            query["body-format"] = "storage"
        res = self._call("GET", "/api/v2/pages", query)
        for page in (res or {}).get("results") or []:
            if page.get("title") == title:
                return page
        return None

    def paged(self, path: str, query: Optional[dict] = None) -> Iterator[dict]:
        """v2 목록 API 를 끝까지 넘기며 결과를 하나씩 준다."""
        while path:
            res = self._call("GET", path, query) or {}
            yield from res.get("results") or []
            nxt = (res.get("_links") or {}).get("next") or ""
            path, query = (nxt[len("/wiki"):] if nxt.startswith("/wiki") else nxt), None

    def space(self, key: str) -> dict:
        res = self._call("GET", "/api/v2/spaces", {"keys": key})
        results = (res or {}).get("results") or []
        if not results:
            raise ConfluenceError(404, "GET", "/api/v2/spaces", f"공간 '{key}' 를 찾지 못했다")
        return results[0]

    def search(self, cql: str) -> Iterator[dict]:
        """CQL 로 찾는다. 결과의 content 부분(id, title, type)을 차례로 준다."""
        path, query = "/rest/api/search", {"cql": cql, "limit": 100}
        while path:
            res = self._call("GET", path, query) or {}
            for item in res.get("results") or []:
                if item.get("content"):
                    yield item["content"]
            nxt = (res.get("_links") or {}).get("next")
            path, query = (nxt, None) if nxt else ("", None)

    # ------------------------------------------------------------ 쓰기

    def create_page(self, space_id: str, parent_id: str, title: str, storage: str) -> dict:
        body = {
            "spaceId": str(space_id),
            "status": "current",
            "title": title,
            "parentId": str(parent_id),
            "body": {"representation": "storage", "value": storage},
        }
        return self._call("POST", "/api/v2/pages", None, body)

    def update_page(self, page: dict, title: str, storage: str, message: str) -> dict:
        body = {
            "id": str(page["id"]),
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": storage},
            "version": {"number": int(page["version"]["number"]) + 1, "message": message[:250]},
        }
        return self._call("PUT", f"/api/v2/pages/{page['id']}", None, body)

    def add_labels(self, page_id: str, labels: list[str]) -> None:
        if labels:
            body = [{"prefix": "global", "name": name} for name in labels]
            self._call("POST", f"/rest/api/content/{page_id}/label", None, body)

    def remove_label(self, page_id: str, name: str) -> None:
        """라벨을 뗀다. 처음부터 없던 라벨이면 아무것도 하지 않는다."""
        try:
            self._call("DELETE", f"/rest/api/content/{page_id}/label", {"name": name})
        except ConfluenceError as e:
            if e.status != 404:
                raise

    def trash_page(self, page_id: str) -> None:
        """쪽을 휴지통으로 보낸다. 휴지통에서 되살릴 수 있다."""
        self._call("DELETE", f"/api/v2/pages/{page_id}")


def _error_text(e: urllib.error.HTTPError) -> str:
    """Confluence 가 준 오류 글에서 사람이 읽을 부분만 뽑는다."""
    try:
        raw = e.read().decode("utf-8", "replace")
    except Exception:
        return e.reason or ""
    try:
        data = json.loads(raw)
    except ValueError:
        return " ".join(raw.split())[:300]
    parts: list[str] = []
    for err in data.get("errors") or []:
        if isinstance(err, dict):
            parts.append(str(err.get("title") or err.get("detail") or err.get("code") or ""))
    if data.get("message"):
        parts.append(str(data["message"]))
    return "; ".join(p for p in parts if p)[:300] or (e.reason or "")
