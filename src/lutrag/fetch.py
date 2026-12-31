"""Confluence 에서 쪽을 내려받아 `data/pages/` 에 마크다운 파일로 둔다.

- 쪽마다 `<쪽 ID>.md` 하나. 맨 위에 출처·경로·상태·버전을 적는다(`---` 사이).
- 쪽 버전을 `data/pages/manifest.json` 에 적어 두고, 버전이 같은 쪽은 다시 받지 않는다.
- 받을 때마다 비밀값 검사를 한다. 걸린 쪽은 파일로 두지 않는다(목록에만 걸렸다고 적는다).
- Confluence 에서 사라진 쪽의 파일은 지운다.

상태는 라벨로 정한다 (docs/design.md "문서에 상태를 붙인다").
  doc-archived → archived (기본 검색에서 뺀다)
  doc-current  → current  (위로 올린다)
  그 밖        → record   (작성 시점의 기록)
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from . import secretscan, storage2text
from .confluence import Confluence, ConfluenceError

__all__ = ["fetch", "FetchResult", "status_of", "read_page", "PAGES_DIR", "raw_values"]

PAGES_DIR = "pages"
FORMAT = "2"  # 파일 모양이 바뀌면 올린다. 그러면 모든 쪽을 다시 만든다 (2: 머리 정보 값을 JSON 으로)


@dataclass
class FetchResult:
    spaces: list[str] = field(default_factory=list)
    total: int = 0
    downloaded: int = 0
    same: int = 0
    removed: int = 0
    excluded: int = 0
    blocked: list[tuple[str, str, list[str]]] = field(default_factory=list)  # (id, 제목, 종류)
    failed: list[tuple[str, str]] = field(default_factory=list)


def status_of(labels: list[str]) -> str:
    if "doc-archived" in labels:
        return "archived"
    if "doc-current" in labels:
        return "current"
    return "record"


def _origin_of(storage: str) -> str:
    """복사본 쪽이면 원본 레포 경로. 아니면 빈 글자."""
    head = storage[:3000]
    if "원본은 레포에 있다" not in head:
        return ""
    m = re.search(r"원본 <code>([^<]+)</code>", head)
    return m.group(1) if m else ""


HIDDEN = "(비밀값 검사에 걸려 숨김)"


def raw_values(meta: dict) -> str:
    """머리 정보의 원래 값들 (비밀값 검사용)."""
    vals = []
    for k in ("title", "path", "origin", "url", "labels"):
        v = meta.get(k)
        vals.extend(v if isinstance(v, list) else [v])
    return "\n".join(str(v) for v in vals if v)


def _front_matter(meta: dict) -> str:
    """맨 위 머리 정보. 값은 JSON 으로 쓴다.

    값에 줄바꿈(\r 포함)이 들어 있어도 한 줄에 남는다. 그래서 제목에 든 글이 다른 머리 정보처럼 읽히지 않는다.
    """
    lines = ["---"]
    for k in ("id", "title", "space", "path", "url", "status", "labels", "version", "updated", "origin"):
        v = meta.get(k)
        if v in (None, "", []):
            continue
        lines.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def read_page(path: str) -> tuple[dict, str]:
    """내려받은 쪽 파일을 읽는다. (머리 정보, 본문). 쪽 번호는 파일 이름에서 정한다."""
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    meta: dict = {}
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            for line in text[4:end].split("\n"):
                k, sep, v = line.partition(": ")
                k = k.strip()
                if not sep or k in meta:  # 같은 키가 또 오면 처음 것을 쓴다
                    continue
                try:
                    meta[k] = json.loads(v)
                except ValueError:
                    continue
            text = text[end + 5:]
    meta["id"] = os.path.basename(path)[:-3] if path.endswith(".md") else meta.get("id", "")
    if not isinstance(meta.get("labels"), list):
        meta["labels"] = []
    return meta, text.lstrip("\n")


def _file_has_secret(path: str, allow_lines: set[str]) -> bool:
    with open(path, encoding="utf-8", newline="") as f:
        content = f.read()
    meta, body = read_page(path)
    found = secretscan.scan(content) + secretscan.scan(raw_values(meta) + "\n" + body)
    return any(f.key not in allow_lines for f in found)


def _load_manifest(path: str) -> dict:
    """받은 쪽 목록. 파일 모양이나 비밀값 검사 규칙이 바뀌었으면 비운다(모든 쪽을 다시 받아 다시 검사한다)."""
    fresh = {"format": FORMAT, "rules": secretscan.RULES_VERSION, "pages": {}}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError):
        return fresh
    if data.get("format") != FORMAT or data.get("rules") != secretscan.RULES_VERSION:
        return fresh
    return data


def fetch(config: dict, data_dir: str, client: Confluence, *, allow_lines: set[str] | None = None,
          log=print) -> FetchResult:
    c = config.get("confluence") or {}
    keys = [str(k) for k in (c.get("spaces") or [])]
    exclude = [str(x) for x in (c.get("exclude") or [])]
    site = str(c.get("site") or "").replace("https://", "").strip("/")
    allow_lines = allow_lines or set()

    pages_dir = os.path.join(data_dir, PAGES_DIR)
    os.makedirs(pages_dir, exist_ok=True)
    manifest_path = os.path.join(pages_dir, "manifest.json")
    manifest = _load_manifest(manifest_path)
    known: dict = manifest["pages"]
    result = FetchResult(spaces=keys)
    seen: set[str] = set()
    folders: dict[str, dict] = {}

    for key in keys:
        space = client.space(key)
        space_id, home = str(space["id"]), str(space.get("homepageId") or "")
        listing = {str(p["id"]): p for p in client.paged(f"/api/v2/spaces/{space_id}/pages",
                                                          {"limit": 250, "status": "current"})}

        def title_path(pid: str) -> tuple[list[str], bool]:
            """쪽 위의 폴더·쪽 제목들 (공간 첫 쪽은 뺀다)과, 끝까지 읽었는지."""
            out: list[str] = []
            cur = listing.get(pid)
            for _ in range(30):
                parent, ptype = str(cur.get("parentId") or ""), cur.get("parentType") or "page"
                if not parent or parent == home:
                    return list(reversed(out)), True
                if ptype == "folder":
                    if parent not in folders:
                        try:
                            folders[parent] = client._call("GET", f"/api/v2/folders/{parent}") or {}
                        except ConfluenceError:
                            return [], False  # 오류를 빈 폴더로 기억하지 않는다. 다음에 다시 읽는다
                    cur = folders[parent]
                else:
                    cur = listing.get(parent)
                if not cur or not cur.get("title"):
                    return [], False
                out.append(cur["title"])
            return [], False

        for pid, page in listing.items():
            if pid == home:
                continue
            result.total += 1
            title = page.get("title") or ""
            shown = HIDDEN if secretscan.scan(title) else title  # 화면·목록에 찍는 제목
            crumbs, whole = title_path(pid)
            if not whole:
                # 위치를 모르면 "뺄 쪽"인지 판단할 수 없다. 두지 않는다(전에 받은 파일도 아래에서 지운다)
                result.failed.append((shown, "쪽 위치(폴더)를 다 읽지 못했다"))
                continue
            if any(x in t for x in exclude for t in crumbs + [title]):
                result.excluded += 1
                continue
            seen.add(pid)
            version = int((page.get("version") or {}).get("number") or 0)
            path_str = " › ".join([key] + crumbs)
            old = known.get(pid) or {}
            file_path = os.path.join(pages_dir, f"{pid}.md")
            if old.get("version") == version and old.get("path") == path_str and (
                    old.get("blocked") or os.path.exists(file_path)):
                if not old.get("blocked") and _file_has_secret(file_path, allow_lines):
                    # 받아 둔 파일이 지금 규칙에 걸린다. 먼저 지우고 다시 받아 다시 판단한다.
                    # 다시 받기가 실패해도 걸린 글이 남지 않는다
                    os.remove(file_path)
                    known.pop(pid, None)
                else:
                    result.same += 1
                    continue
            try:
                full = client._call("GET", f"/api/v2/pages/{pid}", {"body-format": "storage"}) or {}
                storage = ((full.get("body") or {}).get("storage") or {}).get("value") or ""
                labels = sorted({str(l.get("name")) for l in client.paged(f"/api/v2/pages/{pid}/labels", {"limit": 100})})
            except ConfluenceError as e:
                result.failed.append((shown, str(e)))
                continue
            text = storage2text.to_text(storage)
            meta = {
                "id": pid, "title": title, "space": key, "path": path_str,
                "url": f"https://{site}/wiki" + str(((full.get("_links") or {}).get("webui")) or f"/spaces/{key}/pages/{pid}"),
                "status": status_of(labels), "labels": labels, "version": version,
                "updated": str((full.get("version") or {}).get("createdAt") or "")[:10],
                "origin": _origin_of(storage),
            }
            content = _front_matter(meta) + f"# {title}\n\n" + text
            # 파일 그대로(JSON 으로 감싼 머리 정보)와 머리 정보의 원래 값을 둘 다 본다.
            # JSON 은 따옴표 앞에 역슬래시를 넣어서, 원래 값에서는 걸릴 대입이 파일에서는 안 걸릴 수 있다.
            findings = [f for f in secretscan.scan(content) + secretscan.scan(raw_values(meta) + "\n" + text)
                        if f.key not in allow_lines]
            entry = {k: meta[k] for k in ("title", "space", "path", "status", "version", "updated")}
            if findings:
                if secretscan.scan(raw_values(meta)):
                    entry["title"] = entry["path"] = HIDDEN
                result.blocked.append((pid, entry["title"], sorted({f.kind for f in findings})))
                entry["blocked"] = sorted({f"{f.kind}@{f.line}:{f.key}" for f in findings})
                if os.path.exists(file_path):
                    os.remove(file_path)
            else:
                with open(file_path, "w", encoding="utf-8", newline="") as f:
                    f.write(content)
            known[pid] = entry
            result.downloaded += 1

    for pid in list(known):
        if pid not in seen:
            known.pop(pid)
            fp = os.path.join(pages_dir, f"{pid}.md")
            if os.path.exists(fp):
                os.remove(fp)
            result.removed += 1
    for name in os.listdir(pages_dir):  # 목록에 없는 남은 파일
        if name.endswith(".md") and name[:-3] not in known:
            os.remove(os.path.join(pages_dir, name))

    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1, sort_keys=True)
    return result
