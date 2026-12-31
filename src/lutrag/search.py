"""낱말 색인을 만들고 찾는다.

색인은 SQLite 파일 하나(`<data>/index.sqlite`)다. 전문 검색(FTS5)의 BM25 점수를 쓴다.

낱말을 나누는 법 (`tokens`) — 형태소 분석기 없이 한국어와 식별자를 찾는다.
  - 한글·한자·가나는 2글자씩 겹쳐 자른다. "결제의" → 결제, 제의
    조사가 붙어도("결제의", "결제를") 앞 두 글자가 같아서 걸린다.
    3글자로 자르면 "선물", "구독" 같은 두 글자 낱말을 찾지 못한다.
  - 한 글자 낱말("탑")을 찾으려고, 글 쪽에서는 낱말의 첫 글자도 하나 더 넣는다.
  - 영문·숫자는 낱말 그대로 소문자로 넣는다. 붙여 쓴 이름은 쪼갠 것도 넣는다.
    MissionGrantKeys → missiongrantkeys, mission, grant, keys
    app_setting → appsetting, app, setting / LUT-1025 → lut, 1025, lut1025

FTS5 에는 나눈 낱말을 빈칸으로 이어 넣는다. 그러면 FTS5 의 기본 낱말 나누기가 그대로 쓴다.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass

from . import chunk as chunker
from . import secretscan
from .fetch import PAGES_DIR, raw_values, read_page

__all__ = ["tokens", "build_index", "Searcher", "Hit", "format_hits", "INDEX_FILE"]

INDEX_FILE = "index.sqlite"
SCHEMA = "2"

_CJK = r"぀-ヿ㐀-䶿一-鿿가-힣"
_RUN = re.compile(rf"[{_CJK}]+|[A-Za-z0-9]+(?:[_\-.][A-Za-z0-9]+)*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_IS_CJK = re.compile(rf"[{_CJK}]")

# 너무 흔해 점수를 흐리는 영어 낱말
_STOP = {"the", "a", "an", "of", "to", "in", "is", "and", "or", "for", "on", "it", "be", "as", "at", "by"}


# 질문에만 흔히 붙는 말. 무엇을 찾는지와 상관없어서 질문에서 뺀다.
# 문서 제목에도 이런 말("왜 Prettier 인가?")이 있어서, 그대로 두면 엉뚱한 쪽이 위로 온다.
_QUERY_STOP = {
    "는", "은", "이", "가", "을", "를", "의", "에", "도", "로", "와", "과", "만", "좀", "왜", "뭐", "다", "요", "꼭", "몇", "안",
    "에서", "에게", "으로", "하는", "하고", "하면", "해야", "했나", "했어", "해서", "하나", "있나", "있어", "없어", "되나",
    "돼요", "나요", "까요", "는지", "인지", "인가", "는가", "무엇", "엇을", "엇이", "무슨", "어디", "디서", "디에", "디야",
    "어떻", "떻게", "어떤", "언제", "누가", "얼마", "마로", "마나", "알려", "려줘", "나는", "경우", "방법", "법은", "이유",
    "유는", "대해", "관해", "할때", "때는", "려면", "는데", "인데", "니까", "건가", "거야", "할까",
}


def _terms(text: str, *, query: bool = False) -> list[tuple[str, int]]:
    """(낱말, 무게). 무게는 질문에서만 쓴다: 숫자가 든 낱말·붙여 쓴 이름은 3, 그 밖은 1."""
    text = unicodedata.normalize("NFKC", text or "")
    out: list[tuple[str, int]] = []
    for m in _RUN.finditer(text):
        run = m.group(0)
        if _IS_CJK.match(run):
            if len(run) == 1:
                out.append((run, 1))
                continue
            if not query:
                out.append((run[0], 1))
            out.extend((run[i:i + 2], 1) for i in range(len(run) - 1))
            continue
        whole = re.sub(r"[_\-.]", "", run).lower()
        parts: list[str] = []
        for piece in re.split(r"[_\-.]", run):
            parts.extend(p.lower() for p in _CAMEL.findall(piece))
        exact = any(ch.isdigit() for ch in whole) or len(set(parts)) > 1
        seen = set()
        for i, t in enumerate([whole] + parts):
            if t and t not in seen and t not in _STOP:
                seen.add(t)
                out.append((t, 3 if (i == 0 and exact) else 1))
    if query:
        out = [(t, w) for t, w in out if t not in _QUERY_STOP]
    return out


def tokens(text: str, *, query: bool = False) -> list[str]:
    return [t for t, _ in _terms(text, query=query)]


def _fts_query(q: str) -> str:
    weights: dict[str, int] = {}
    for t, w in _terms(q, query=True):
        weights[t] = max(weights.get(t, 0), w)
    return " OR ".join(" OR ".join([f'"{t}"'] * w) for t, w in weights.items())


@dataclass
class Hit:
    chunk_id: int
    page_id: str
    title: str
    heading: list[str]
    text: str
    status: str
    updated: str
    url: str
    path: str
    score: float


def embed_text(title: str, heading: list[str], text: str) -> str:
    """임베딩에 넣는 글. 쪽 제목과 위의 제목들을 앞에 붙인다. 너무 길면 자른다."""
    head = " › ".join([title] + [h for h in heading if h not in title])
    return f"{head}\n\n{text}"[:4000]


EMBED_CACHE = "embeddings.sqlite"


def _embed_chunks(data_dir: str, con: sqlite3.Connection, embedder, *, batch: int = 16, log=None) -> tuple[int, int]:
    """조각마다 임베딩을 만들어 색인의 vectors 표에 넣는다. 전에 만든 것은 캐시에서 다시 쓴다.

    캐시 열쇠는 (모델, 글)의 해시다. 바뀐 조각만 새로 만든다.
    """
    cache = sqlite3.connect(os.path.join(data_dir, EMBED_CACHE))
    try:
        return _embed_with_cache(con, cache, embedder, batch=batch, log=log)
    finally:
        cache.close()


def _embed_with_cache(con, cache, embedder, *, batch: int, log) -> tuple[int, int]:
    import hashlib
    from . import embed as E

    cache.execute("CREATE TABLE IF NOT EXISTS emb(key TEXT PRIMARY KEY, vec BLOB)")
    rows = con.execute("SELECT c.id, p.title, c.heading, c.text FROM chunks c JOIN pages p ON p.id = c.page_id").fetchall()
    todo: list[tuple[int, str, str]] = []
    keys: dict[int, str] = {}
    for cid, title, heading, text in rows:
        t = embed_text(title, json.loads(heading), text)
        key = hashlib.sha256(f"{embedder.model_id}\0{t}".encode("utf-8")).hexdigest()
        keys[cid] = key
        todo.append((cid, key, t))
    have = {k for (k,) in cache.execute("SELECT key FROM emb")}
    missing = [(cid, key, t) for cid, key, t in todo if key not in have]
    done = 0
    for i in range(0, len(missing), batch):
        part = missing[i:i + batch]
        vecs = embedder.embed([t for _, _, t in part])
        cache.executemany("INSERT OR REPLACE INTO emb VALUES (?, ?)", [(k, E.to_blob(v)) for (_, k, _), v in zip(part, vecs)])
        cache.commit()
        done += len(part)
        if log and (done % 320 < batch or done == len(missing)):
            log(f"  임베딩 {done}/{len(missing)}")
    con.execute("CREATE TABLE vectors(chunk_id INTEGER PRIMARY KEY, vec BLOB)")
    for cid, key in keys.items():
        (blob,) = cache.execute("SELECT vec FROM emb WHERE key = ?", (key,)).fetchone()
        con.execute("INSERT INTO vectors VALUES (?, ?)", (cid, blob))
    used = set(keys.values())
    stale = [k for k in have if k not in used]  # 지금 색인에서 쓰지 않는 임베딩은 지운다
    cache.executemany("DELETE FROM emb WHERE key = ?", [(k,) for k in stale])
    cache.commit()
    con.execute("INSERT OR REPLACE INTO meta VALUES ('embed_model', ?)", (embedder.model_id,))
    return len(missing), len(rows) - len(missing)


def _has_secret(text: str, allow_lines: set[str]) -> bool:
    return any(f.key not in allow_lines for f in secretscan.scan(text))


def build_index(data_dir: str, *, max_chars: int = 1500, embedder=None, log=None,
                allow_lines: set[str] | None = None) -> tuple[int, int]:
    pages_dir = os.path.join(data_dir, PAGES_DIR)
    tmp = os.path.join(data_dir, INDEX_FILE + ".tmp")
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE pages(id TEXT PRIMARY KEY, title TEXT, path TEXT, status TEXT, updated TEXT,
                           url TEXT, origin TEXT, labels TEXT, version INTEGER, body TEXT);
        CREATE TABLE chunks(id INTEGER PRIMARY KEY, page_id TEXT, seq INTEGER, heading TEXT, text TEXT);
        CREATE VIRTUAL TABLE fts USING fts5(title, body, tokenize="unicode61 remove_diacritics 0");
        """
    )
    n_docs = n_chunks = skipped = 0
    allow = allow_lines or set()
    names = sorted(n for n in os.listdir(pages_dir) if n.endswith(".md")) if os.path.isdir(pages_dir) else []
    for name in names:
        path = os.path.join(pages_dir, name)
        with open(path, encoding="utf-8", newline="") as f:
            if _has_secret(f.read(), allow):  # 내려받을 때 걸렀지만, 색인 전에 머리 정보까지 한 번 더 본다
                skipped += 1
                continue
        meta, body = read_page(path)
        if _has_secret(raw_values(meta), allow):  # JSON 을 푼 머리 정보 값도 본다
            skipped += 1
            continue
        pid = name[:-3]
        title = meta.get("title") or ""
        # 본문 맨 위의 "# 쪽 제목" 은 조각마다 제목으로 따로 넣으므로 뺀다
        body_wo_title = re.sub(r"^#\s+.*\n+", "", body, count=1)
        con.execute(
            "INSERT INTO pages VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pid, title, meta.get("path", ""), meta.get("status", "record"), meta.get("updated", ""),
             meta.get("url", ""), meta.get("origin", ""), json.dumps(meta.get("labels") or [], ensure_ascii=False),
             int(meta.get("version") or 0) if str(meta.get("version") or "0").isdigit() else 0, body),
        )
        n_docs += 1
        for c in chunker.split(body_wo_title, max_chars=max_chars) or [chunker.Chunk(text=title)]:
            cur = con.execute("INSERT INTO chunks(page_id, seq, heading, text) VALUES (?,?,?,?)",
                              (pid, c.seq, json.dumps(c.heading, ensure_ascii=False), c.text))
            head = " ".join([title] + c.heading)
            con.execute("INSERT INTO fts(rowid, title, body) VALUES (?,?,?)",
                        (cur.lastrowid, " ".join(tokens(head)), " ".join(tokens(c.text))))
            n_chunks += 1
    con.execute("INSERT INTO meta VALUES ('schema', ?), ('built_at', ?)", (SCHEMA, time.strftime("%Y-%m-%dT%H:%M:%S")))
    if skipped and log:
        log(f"비밀값 검사에 걸려 색인에서 뺀 쪽 {skipped}개")
    con.commit()  # 낱말 색인은 먼저 확정한다. 뜻 색인이 실패해도 새 낱말 색인은 나간다
    if embedder is not None:
        try:
            made, reused = _embed_chunks(data_dir, con, embedder, log=log)
            if log:
                log(f"뜻 색인: 새로 만든 임베딩 {made}개 · 다시 쓴 것 {reused}개")
        except Exception as e:  # 뜻 색인 실패가 지운 쪽·걸린 쪽을 옛 색인에 남기면 안 된다
            con.rollback()
            con.execute("DROP TABLE IF EXISTS vectors")
            if log:
                log(f"뜻 색인을 만들지 못했다 ({type(e).__name__}: {e}). 낱말 색인만 새로 만든다")
    con.commit()
    con.close()
    os.replace(tmp, os.path.join(data_dir, INDEX_FILE))
    return n_docs, n_chunks


# 상태에 따른 점수 배율 (docs/design.md "문서에 상태를 붙인다")
STATUS_BOOST = {"current": 1.15, "record": 1.0, "archived": 0.7}


RRF_K = 60  # 두 순위를 합칠 때 쓰는 값 (Reciprocal Rank Fusion 의 흔한 값)


class Searcher:
    """mode: lexical(낱말) · semantic(뜻) · hybrid(둘을 합침) · auto(뜻 색인이 있으면 hybrid)"""

    def __init__(self, data_dir: str, embedder=None):
        self.path = os.path.join(data_dir, INDEX_FILE)
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"색인이 없다: {self.path}. 먼저 `scripts/rag index` 를 돈다.")
        self.con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
        self.embedder = embedder
        self._vectors: list | None = None

    def has_vectors(self) -> bool:
        return bool(self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'vectors'").fetchone()) and bool(
            self.con.execute("SELECT 1 FROM vectors LIMIT 1").fetchone())

    def _mode(self, mode: str) -> str:
        if mode == "auto":
            return "hybrid" if self.embedder is not None and self.has_vectors() else "lexical"
        return mode

    def _load_vectors(self) -> list:
        if self._vectors is None:
            from .embed import from_blob
            self._vectors = [(cid, from_blob(b), st) for cid, b, st in self.con.execute(
                "SELECT v.chunk_id, v.vec, p.status FROM vectors v JOIN chunks c ON c.id = v.chunk_id "
                "JOIN pages p ON p.id = c.page_id")]
        return self._vectors

    def _hits(self, ids_scores: list[tuple[int, float]]) -> list[Hit]:
        if not ids_scores:
            return []
        q = ",".join("?" * len(ids_scores))
        rows = {r[0]: r for r in self.con.execute(
            f"SELECT c.id, c.page_id, p.title, c.heading, c.text, p.status, p.updated, p.url, p.path "
            f"FROM chunks c JOIN pages p ON p.id = c.page_id WHERE c.id IN ({q})", [i for i, _ in ids_scores])}
        return [Hit(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5], r[6], r[7], r[8], s)
                for i, s in ids_scores if (r := rows.get(i))]

    def semantic(self, query: str, *, limit: int = 50, include_archived: bool = False) -> list[Hit]:
        if self.embedder is None or not self.has_vectors():
            return []
        from .embed import dot
        qv = self.embedder.embed([query])[0]
        scored = [(cid, dot(qv, v) * STATUS_BOOST.get(st, 1.0)) for cid, v, st in self._load_vectors()
                  if include_archived or st != "archived"]
        scored.sort(key=lambda x: -x[1])
        return self._hits(scored[:limit])

    def hybrid(self, query: str, *, limit: int = 50, include_archived: bool = False) -> list[Hit]:
        """두 순위를 RRF 로 합친다: 점수 = Σ 1 / (60 + 순위). 한쪽에만 있어도 들어간다."""
        lex = self.lexical(query, limit=limit, include_archived=include_archived)
        sem = self.semantic(query, limit=limit, include_archived=include_archived)
        fused: dict[int, float] = {}
        for ranked in (lex, sem):
            for rank, h in enumerate(ranked, 1):
                fused[h.chunk_id] = fused.get(h.chunk_id, 0.0) + 1.0 / (RRF_K + rank)
        order = sorted(fused.items(), key=lambda x: -x[1])[:limit]
        return self._hits(order)

    def ranked(self, query: str, *, limit: int = 50, include_archived: bool = False, mode: str = "auto") -> list[Hit]:
        mode = self._mode(mode)
        if mode == "semantic":
            return self.semantic(query, limit=limit, include_archived=include_archived)
        if mode == "hybrid":
            return self.hybrid(query, limit=limit, include_archived=include_archived)
        return self.lexical(query, limit=limit, include_archived=include_archived)

    def close(self) -> None:
        self.con.close()

    def lexical(self, query: str, *, limit: int = 50, include_archived: bool = False) -> list[Hit]:
        fq = _fts_query(query)
        if not fq:
            return []
        rows = self.con.execute(
            """
            SELECT c.id, c.page_id, p.title, c.heading, c.text, p.status, p.updated, p.url, p.path,
                   bm25(fts, 3.0, 1.0) AS s
            FROM fts JOIN chunks c ON c.id = fts.rowid JOIN pages p ON p.id = c.page_id
            WHERE fts MATCH ? AND (? OR p.status != 'archived')
            ORDER BY s LIMIT ?
            """,
            (fq, 1 if include_archived else 0, limit * 3),
        ).fetchall()
        hits = [Hit(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5], r[6], r[7], r[8],
                    -r[9] * STATUS_BOOST.get(r[5], 1.0)) for r in rows]
        hits.sort(key=lambda h: -h.score)
        return hits[:limit]

    def search(self, query: str, *, k: int = 5, include_archived: bool = False, per_page: int = 2,
               mode: str = "auto") -> list[Hit]:
        """상위 조각. 한 쪽에서 `per_page` 개까지만 고른다."""
        out: list[Hit] = []
        count: dict[str, int] = {}
        for h in self.ranked(query, limit=max(50, k * 6), include_archived=include_archived, mode=mode):
            if count.get(h.page_id, 0) >= per_page:
                continue
            count[h.page_id] = count.get(h.page_id, 0) + 1
            out.append(h)
            if len(out) >= k:
                break
        return out

    def pages(self, query: str, *, k: int = 5, include_archived: bool = False, mode: str = "auto") -> list[str]:
        """상위 쪽 ID (채점용)."""
        seen: list[str] = []
        for h in self.ranked(query, limit=200, include_archived=include_archived, mode=mode):
            if h.page_id not in seen:
                seen.append(h.page_id)
            if len(seen) >= k:
                break
        return seen

    def page(self, page_id: str) -> dict | None:
        r = self.con.execute("SELECT id, title, path, status, updated, url, origin, body FROM pages WHERE id = ?",
                             (str(page_id),)).fetchone()
        if not r:
            return None
        return dict(zip(("id", "title", "path", "status", "updated", "url", "origin", "body"), r))

    def find_title(self, text: str) -> list[tuple[str, str]]:
        return self.con.execute("SELECT id, title FROM pages WHERE title LIKE ? ORDER BY title LIMIT 20",
                                (f"%{text}%",)).fetchall()


_STATUS_NAME = {"current": "지금 문서", "record": "그때 기록", "archived": "보관"}


def format_hits(hits: list[Hit], *, max_text: int = 1200) -> str:
    out = []
    for i, h in enumerate(hits, 1):
        where = " › ".join(x for x in h.heading if x not in h.title)  # 쪽 제목에 이미 든 제목은 빼고
        date = f" · {h.updated}" if h.updated else ""
        text = h.text if len(h.text) <= max_text else h.text[:max_text].rstrip() + " …"
        out.append(f"[{i}] {h.title}" + (f" › {where}" if where else "")
                   + f"\n    {_STATUS_NAME.get(h.status, h.status)}{date} · 쪽 {h.page_id} · {h.url}\n\n{text}\n")
    return "\n".join(out)
