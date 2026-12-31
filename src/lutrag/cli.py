"""검색 도구의 명령.

    scripts/rag update              fetch 와 index 를 차례로 돈다
    scripts/rag fetch               Confluence 에서 바뀐 쪽만 내려받는다
    scripts/rag index               내려받은 쪽을 잘라 색인을 만든다
    scripts/rag search "질문"        찾는다
    scripts/rag eval                시험 질문으로 채점한다
    scripts/rag serve               Claude Code 가 부르는 검색 도구(MCP 서버)로 뜬다
"""

from __future__ import annotations

import argparse
import os
import sys

from . import miniyaml

__all__ = ["main"]


def _config(path: str) -> dict:
    try:
        return miniyaml.load(path) or {}
    except FileNotFoundError:
        print(f"설정 파일이 없다: {path}. sources.example.yml 을 복사해서 만든다.", file=sys.stderr)
        raise SystemExit(2)


def _data_dir(config: dict, config_path: str) -> str:
    base = os.path.dirname(os.path.abspath(config_path))
    return os.path.normpath(os.path.join(base, str((config.get("search") or {}).get("data_dir") or "data")))


def _embedder(config: dict, config_path: str, data_dir: str, *, want: bool = True):
    if not want:
        return None
    from .embed import from_config
    return from_config(config, os.path.dirname(os.path.abspath(config_path)), data_dir)


def _client(config: dict):
    from .confluence import Confluence
    c = config.get("confluence") or {}
    email = os.environ.get(str(c.get("email_env") or "CONFLUENCE_EMAIL"), "")
    token = os.environ.get(str(c.get("token_env") or "CONFLUENCE_TOKEN"), "")
    if not (c.get("site") and email and token):
        print("Confluence 에 들어갈 값이 없다. 설정의 confluence.site 와, 이메일 · 토큰 환경 변수를 준다.", file=sys.stderr)
        raise SystemExit(2)
    return Confluence(str(c["site"]), email, token)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rag", description="Level Up Together 개발 문서 검색 도구")
    ap.add_argument("--config", default="sources.yml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update", help="fetch 와 index 를 차례로 돈다")
    up.add_argument("--no-embed", action="store_true", help="뜻 색인을 만들지 않는다")
    sub.add_parser("fetch", help="Confluence 에서 바뀐 쪽만 내려받는다")
    ix = sub.add_parser("index", help="내려받은 쪽으로 색인을 만든다")
    ix.add_argument("--no-embed", action="store_true", help="뜻 색인을 만들지 않는다")
    s = sub.add_parser("search", help="찾는다")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--all", action="store_true", help="보관(doc-archived) 문서도 찾는다")
    s.add_argument("--mode", default="auto", choices=["auto", "lexical", "semantic", "hybrid"])
    e = sub.add_parser("eval", help="시험 질문으로 채점한다")
    e.add_argument("--questions", default="", help="시험 질문 파일 (기본: <data>/eval/questions.yml)")
    e.add_argument("-k", type=int, default=5)
    e.add_argument("-v", "--verbose", action="store_true", help="틀린 질문을 자세히 본다")
    e.add_argument("--mode", default="all", choices=["all", "lexical", "semantic", "hybrid"],
                   help="all = 세 방식을 모두 채점해 견준다")
    sub.add_parser("serve", help="MCP 서버로 뜬다 (표준 입출력)")
    args = ap.parse_args(argv)

    config = _config(args.config)
    data_dir = _data_dir(config, args.config)

    if args.cmd in ("fetch", "update"):
        from .fetch import fetch
        allow = {str(x) for x in ((config.get("mirror") or {}).get("allow_lines") or [])}
        r = fetch(config, data_dir, _client(config), allow_lines=allow)
        print(f"공간 {', '.join(r.spaces)} · 쪽 {r.total}개 · 새로 받음 {r.downloaded} · 같음 {r.same} · 지움 {r.removed} · 뺌 {r.excluded}")
        for pid, title, kinds in r.blocked:
            print(f"  비밀값 검사에 걸려 두지 않음: {title} ({pid}) — {', '.join(kinds)}")
        for title, why in r.failed:
            print(f"  실패: {title} — {why}")
        if args.cmd == "fetch":
            return 1 if r.failed else 0
        # 일부가 실패해도 색인은 다시 만든다. 지운 쪽·걸린 쪽이 옛 색인에 남지 않게 하려는 것이다
        failed = bool(r.failed)
    else:
        failed = False

    if args.cmd in ("index", "update"):
        from .search import build_index
        emb = _embedder(config, args.config, data_dir, want=not args.no_embed)
        try:
            allow = {str(x) for x in ((config.get("mirror") or {}).get("allow_lines") or [])}
            n_docs, n_chunks = build_index(data_dir, embedder=emb, log=print, allow_lines=allow)
        finally:
            if emb:
                emb.close()
        print(f"색인을 만들었다: 문서 {n_docs}개 · 조각 {n_chunks}개" + ("" if emb else " · 뜻 색인 없음 (낱말 색인만)"))
        return 1 if failed else 0

    if args.cmd == "search":
        from .search import Searcher, format_hits
        emb = _embedder(config, args.config, data_dir, want=args.mode != "lexical")
        try:
            hits = Searcher(data_dir, emb).search(args.query, k=args.k, include_archived=args.all, mode=args.mode)
        finally:
            if emb:
                emb.close()
        print(format_hits(hits) if hits else "찾은 것이 없다.")
        return 0

    if args.cmd == "eval":
        from .evaluate import run_eval
        path = args.questions or os.path.join(data_dir, "eval", "questions.yml")
        emb = _embedder(config, args.config, data_dir, want=args.mode != "lexical")
        try:
            return run_eval(data_dir, path, k=args.k, verbose=args.verbose, mode=args.mode, embedder=emb)
        finally:
            if emb:
                emb.close()

    if args.cmd == "serve":
        from .mcp_server import serve
        return serve(data_dir, embedder=_embedder(config, args.config, data_dir))
    return 2


if __name__ == "__main__":
    sys.exit(main())
