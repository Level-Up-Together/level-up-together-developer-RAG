"""시험 질문으로 검색을 채점한다 (docs/design.md "채점").

재는 값
  - 맞힘: 정답 쪽이 상위 k 개 쪽 안에 든 질문의 비율 (k 기본 5)
  - 첫 정답 순위의 역수 평균(MRR): 정답이 1등이면 1, 2등이면 0.5, 못 찾으면 0

질문 파일 모양 (questions.yml)
  questions:
    - q: "질문"
      kind: exact | concept
      expect: ["정답 쪽 제목의 일부", ...]
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict

from . import miniyaml
from .search import Searcher

__all__ = ["run_eval", "score"]


def _match(title: str, expect: list[str]) -> bool:
    return any(e in title for e in expect)


def score(searcher, questions: list[dict], *, k: int = 5, mode: str = "lexical") -> list[dict]:
    rows = []
    for item in questions:
        q, expect = str(item["q"]), [str(e) for e in item.get("expect") or []]
        ids = searcher.pages(q, k=k, mode=mode)
        titles = [searcher.page(i)["title"] for i in ids]
        rank = next((n for n, t in enumerate(titles, 1) if _match(t, expect)), 0)
        rows.append({"q": q, "kind": str(item.get("kind") or "-"), "rank": rank, "titles": titles, "expect": expect})
    return rows


def _summary(rows: list[dict], k: int) -> str:
    by = defaultdict(list)
    for r in rows:
        by[r["kind"]].append(r)
        by["전체"].append(r)
    out = []
    for kind in ["전체"] + sorted(x for x in by if x != "전체"):
        rs = by[kind]
        hit = sum(1 for r in rs if r["rank"])
        mrr = sum(1 / r["rank"] for r in rs if r["rank"]) / len(rs)
        out.append(f"  {kind:8} 맞힘 {hit}/{len(rs)} ({hit / len(rs):.0%}) · MRR {mrr:.2f}")
    return "\n".join(out)


def run_eval(data_dir: str, path: str, *, k: int = 5, verbose: bool = False, mode: str = "all",
             embedder=None) -> int:
    if not os.path.exists(path):
        print(f"시험 질문 파일이 없다: {path}", file=sys.stderr)
        return 2
    questions = (miniyaml.load(path) or {}).get("questions") or []
    searcher = Searcher(data_dir, embedder)
    modes = ["lexical", "semantic", "hybrid"] if mode == "all" else [mode]
    if embedder is None or not searcher.has_vectors():
        if mode != "lexical":
            print("뜻 색인이 없어 낱말 색인만 채점한다 (모델 파일과 `scripts/rag index` 가 필요하다)")
        modes = ["lexical"]
    rows = []
    for m in modes:
        rows = score(searcher, questions, k=k, mode=m)
        print(f"시험 질문 {len(rows)}개 · 상위 {k}개 쪽 · 방식 {m}")
        print(_summary(rows, k))
    # 아래 자세한 목록은 마지막 방식의 것이다
    misses = [r for r in rows if not r["rank"]]
    if misses:
        print(f"\n못 찾은 질문 {len(misses)}개")
        for r in misses:
            print(f"  - {r['q']}")
            if verbose:
                for t in r["titles"]:
                    print(f"      · {t[:90]}")
    if verbose:
        late = [r for r in rows if r["rank"] > 1]
        if late:
            print("\n2등 이하로 찾은 질문")
            for r in late:
                print(f"  - {r['rank']}등: {r['q']}")
    return 0
