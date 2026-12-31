"""레포 문서를 Confluence 에 복사한다.

    scripts/mirror                 계획만 본다. 네트워크를 쓰지 않는다
    scripts/mirror --remote        Confluence 와 견줘 무엇이 바뀔지 본다. 읽기만 한다
    scripts/mirror --apply         실제로 올린다

정한 것 (docs/design.md "복사 규칙")
  - 레포에서 Confluence 로만 간다. 복사본 맨 위에 "원본은 레포다"라고 적는다.
  - 작업 폴더가 아니라 기준 브랜치(origin/<branch>)의 내용을 읽는다.
  - 올리기 전에 비밀값 검사를 한다. 걸린 파일은 올리지 않는다.
  - 쪽마다 내용 지문(해시)을 적어 둔다. 지문이 같으면 다시 올리지 않는다.
  - 쪽은 제목으로 찾는다. 제목은 "<레포> › <파일 경로>" 다.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import os
import posixpath
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

from . import md2storage, miniyaml, secretscan
from .confluence import Confluence, ConfluenceError

FORMAT_VERSION = "1"  # 쪽을 만드는 방식이 바뀌면 올린다. 그러면 모든 쪽을 다시 올린다
SEP = " › "
H1_SEP = " · "  # 제목을 문서 첫 제목으로 쓰는 쪽: "<레포> · <첫 제목>"
TITLE_MAX = 250
_FINGERPRINT = re.compile(r"지문 ([0-9a-f]{16})")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


# ---------------------------------------------------------------- 자료 모양


@dataclass
class Repo:
    name: str
    path: str
    branch: str
    folder_id: str
    include: list[str]
    exclude: list[str]
    keep: list[str]
    web_url: str = ""  # https://github.com/<org>/<repo>
    files: frozenset = frozenset()  # 기준 브랜치에 있는 모든 파일
    github: str = ""  # <org>/<repo>. CI 에서 레포를 받을 때 쓴다


@dataclass
class Doc:
    repo: Repo
    path: str
    text: str
    commit: str = ""
    date: str = ""


@dataclass
class Page:
    title: str
    doc: Doc
    markdown: str
    folder_id: str  # 맨 위 쪽이 들어갈 폴더
    parent: Optional["Page"] = None
    heading: str = ""  # 나눈 쪽이면 그 부분의 제목
    children: list["Page"] = field(default_factory=list)
    content: str = ""  # 저장 형식으로 바꾼 본문 (머리 안내는 뺀 것)
    digest: str = ""
    archived: bool = False  # 대체·폐기된 결정 기록이다. 라벨을 doc-archived 로 단다


@dataclass
class Blocked:
    repo: str
    path: str
    findings: list[secretscan.Finding]


@dataclass
class Plan:
    pages: list[Page] = field(default_factory=list)  # 부모가 자식보다 앞에 온다
    docs: list[Doc] = field(default_factory=list)
    blocked: list[Blocked] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    repos: list[Repo] = field(default_factory=list)
    all_titles: set = field(default_factory=set)  # 일부만 올릴 때도 전체 제목을 안다
    partial: bool = False  # 일부만 봤다. 이때는 사라진 문서를 치우지 않는다


class ConfigError(ValueError):
    pass


# ---------------------------------------------------------------- 파일 고르기


def glob_to_regex(pattern: str) -> re.Pattern:
    """`**` 는 폴더 여러 개, `*` 는 한 폴더 안의 글자들, `?` 는 글자 하나."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _matches(path: str, patterns: list[str]) -> bool:
    return any(glob_to_regex(p).match(path) for p in patterns)


def select_files(files: list[str], include: list[str], exclude: list[str], keep: list[str]) -> list[str]:
    """include 에 맞는 파일에서 exclude 를 뺀다. keep 에 맞으면 exclude 여도 남긴다."""
    picked = []
    for f in files:
        if not _matches(f, include):
            continue
        if _matches(f, exclude) and not _matches(f, keep):
            continue
        picked.append(f)
    return sorted(picked)


# ---------------------------------------------------------------- git 읽기


def _git(repo_path: str, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", repo_path, "-c", "core.quotepath=false", *args],
        capture_output=True,
    )
    if res.returncode != 0:
        lines = res.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "git 명령이 실패했다")
    return res.stdout.decode("utf-8", "replace")


def web_url_of(remote: str) -> str:
    """git 원격 주소에서 웹 주소를 만든다. GitHub 만 안다."""
    m = re.match(r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)([^/]+)/(.+?)(?:\.git)?/?$", remote.strip())
    return f"https://github.com/{m.group(1)}/{m.group(2)}" if m else ""


def read_docs(repo: Repo, fetch: bool = False) -> list[Doc]:
    ref = f"origin/{repo.branch}"
    if fetch:
        _git(repo.path, "fetch", "--quiet", "origin", repo.branch)
    try:
        repo.web_url = web_url_of(_git(repo.path, "remote", "get-url", "origin"))
    except RuntimeError:
        repo.web_url = ""
    files = [f for f in _git(repo.path, "ls-tree", "-r", "--name-only", ref).split("\n") if f]
    repo.files = frozenset(files)
    docs = []
    for path in select_files(files, repo.include, repo.exclude, repo.keep):
        text = _git(repo.path, "show", f"{ref}:{path}")
        last = _git(repo.path, "log", "-1", "--format=%H%x09%cs", ref, "--", path).strip().split("\t")
        docs.append(Doc(repo, path, text, last[0][:10] if last else "", last[1] if len(last) > 1 else ""))
    return docs


def _sparse_patterns(include: list[str]) -> list[str]:
    """include 모양에서 받을 경로를 만든다. 'docs/**/*.md' → '/docs/', 'README.md' → '/README.md'."""
    out = []
    for g in include:
        head = g.split("*", 1)[0]
        if "*" in g:
            head = head.rsplit("/", 1)[0] + "/" if "/" in head else "/"
        out.append("/" + head.lstrip("/") if head != "/" else "/")
    return sorted(set(out)) or ["/"]


GITHUB_BASE = "https://github.com"


def clone_or_fetch(repo: Repo, token: str, include: list[str], base_url: str = "") -> None:
    """CI 용: GitHub 에서 레포를 받거나 새로 받는다.

    문서 경로만 받는다(부분 받기 + 일부만 꺼내기). 토큰은 명령 인자로만 넘기고
    git 설정 파일이나 원격 주소에 남기지 않는다.
    """
    if not repo.github:
        raise RuntimeError("설정에 github 가 없다 (예: org/repo)")
    header = "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    auth = ["-c", f"http.extraheader={header}"] if token else []
    url = f"{(base_url or GITHUB_BASE).rstrip('/')}/{repo.github}.git"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    def run(*args: str) -> None:
        res = subprocess.run(["git", *auth, *args], capture_output=True, env=env)
        if res.returncode != 0:
            lines = res.stderr.decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(lines[-1] if lines else "git 명령이 실패했다")

    if os.path.isdir(os.path.join(repo.path, ".git")):
        run("-C", repo.path, "fetch", "--quiet", "origin", f"+refs/heads/{repo.branch}:refs/remotes/origin/{repo.branch}")
    else:
        os.makedirs(os.path.dirname(repo.path), exist_ok=True)
        run("clone", "--quiet", "--filter=blob:none", "--no-checkout", "--branch", repo.branch, url, repo.path)
    run("-C", repo.path, "sparse-checkout", "set", "--no-cone", *_sparse_patterns(include))
    run("-C", repo.path, "checkout", "--quiet", "--detach", f"origin/{repo.branch}")


# ---------------------------------------------------------------- 문서 안에서 읽는 것


def first_heading(md: str) -> str:
    """코드 블록 밖의 첫 `# ` 제목. 없으면 빈 글자."""
    fence = ""
    for line in md.split("\n"):
        m = _FENCE.match(line)
        if m:
            token = m.group(1)
            if not fence:
                fence = token[0] * len(token)
            elif line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            continue
        if not fence and line.startswith("# "):
            return md2storage.plain_text(line[2:])
    return ""


_STATUS_LINE = re.compile(r"^\W*(?:status|상태)\W*[:：]\W*(.*)$", re.I)
_STATUS_HEADING = re.compile(r"^#{2,4}\s*(?:status|상태)\s*$", re.I)
_ENDED = re.compile(r"^(?:superseded|deprecated|rejected|obsolete|대체|폐기|기각)", re.I)


def is_superseded(md: str) -> bool:
    """결정 기록(ADR)의 상태가 대체·폐기·기각인가.

    문서 앞쪽의 `Status:`·`상태:` 줄(또는 `## Status` 제목 다음 줄)의 첫 낱말만 본다.
    "Accepted — 일부 폐기" 처럼 뒤에 붙은 설명은 보지 않는다.
    """
    lines = md.split("\n")[:80]
    for i, line in enumerate(lines):
        value = None
        m = _STATUS_LINE.match(line)
        if m:
            value = m.group(1)
        elif _STATUS_HEADING.match(line.strip()):
            value = next((l for l in lines[i + 1:] if l.strip()), "")
        if value is not None:
            return bool(_ENDED.match(value.strip().strip("*_` ")))
    return False


# ---------------------------------------------------------------- 긴 문서 나누기


def split_sections(md: str, level: int) -> tuple[str, list[tuple[str, str]]]:
    """`level` 단계 제목에서 글을 나눈다. (제목 앞의 글, [(제목, 그 부분의 글)]) 을 준다.

    코드 블록 안의 `#` 줄은 제목으로 보지 않는다.
    """
    mark = "#" * level + " "
    intro: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    fence = ""
    for line in md.split("\n"):
        m = _FENCE.match(line)
        if m:
            token = m.group(1)
            if not fence:
                fence = token[0] * len(token)
            elif line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        if not fence and line.startswith(mark):
            sections.append((md2storage.plain_text(line[len(mark):]), [line]))
        elif sections:
            sections[-1][1].append(line)
        else:
            intro.append(line)
    return "\n".join(intro), [(h, "\n".join(body)) for h, body in sections]


def _short(heading: str, limit: int = 70) -> str:
    heading = heading.replace("›", ">").strip() or "(제목 없음)"
    return heading if len(heading) <= limit else heading[: limit - 1].rstrip() + "…"


def build_pages(doc: Doc, title: str, markdown: str, folder_id: str, limit: int,
                level: int = 2, parent: Optional[Page] = None, heading: str = "") -> list[Page]:
    """문서 하나를 쪽으로 만든다. `limit` 바이트를 넘으면 제목에서 나눈다."""
    page = Page(title[:TITLE_MAX], doc, markdown, folder_id, parent, heading)
    if parent is not None:
        parent.children.append(page)
    pages = [page]
    if len(markdown.encode("utf-8")) <= limit:
        return pages
    while level <= 4:
        intro, sections = split_sections(markdown, level)
        if len(sections) >= 2:
            break
        level += 1
    else:
        return pages  # 나눌 제목이 없다. 한 쪽으로 둔다
    page.markdown = intro
    seen: dict[str, int] = {}
    for head, body in sections:
        name = _short(head)
        seen[name.lower()] = seen.get(name.lower(), 0) + 1
        if seen[name.lower()] > 1:
            name = f"{name} ({seen[name.lower()]})"
        pages += build_pages(doc, title + SEP + name, body, folder_id, limit, level + 1, page, head)
    return pages


# ---------------------------------------------------------------- 계획 세우기


def load_config(path: str) -> dict:
    try:
        config = miniyaml.load(path)
    except FileNotFoundError:
        raise ConfigError(f"설정 파일이 없다: {path}. sources.example.yml 을 복사해서 만든다.")
    if not isinstance(config, dict) or not isinstance(config.get("mirror"), dict):
        raise ConfigError(f"{path} 에 mirror 부분이 없다.")
    return config


def repos_of(config: dict, config_dir: str, repos_dir: str = "") -> list[Repo]:
    m = config["mirror"]
    include = list(m.get("include_globs") or ["CLAUDE.md", "README.md", "docs/**/*.md"])
    exclude = list(m.get("exclude_globs") or [])
    repos = []
    for r in m.get("repos") or []:
        if not r.get("name") or not r.get("path"):
            raise ConfigError("mirror.repos 의 항목마다 name 과 path 가 있어야 한다.")
        if not r.get("folder_id"):
            raise ConfigError(
                f"mirror.repos 의 {r['name']} 에 folder_id 가 없다. "
                "Confluence 에 그 레포의 폴더를 만들고, 폴더 주소 끝의 숫자를 적는다."
            )
        if repos_dir:
            path = os.path.join(os.path.abspath(repos_dir), str(r["name"]))
        else:
            path = os.path.normpath(os.path.join(config_dir, str(r["path"])))
        repos.append(Repo(
            name=str(r["name"]),
            path=path,
            github=str(r.get("github") or ""),
            branch=str(r.get("branch") or "main"),
            folder_id=str(r["folder_id"]),
            include=include + list(r.get("include_globs") or []),
            exclude=exclude + list(r.get("exclude_globs") or []),
            keep=list(r.get("keep_globs") or []),
        ))
    if not repos:
        raise ConfigError("mirror.repos 가 비어 있다.")
    return repos


def make_plan(config: dict, config_dir: str, *, fetch: bool = False,
              only_repo: str = "", only_glob: str = "", repos_dir: str = "",
              clone_token: Optional[str] = None) -> Plan:
    m = config["mirror"]
    limit = int(m.get("split_over_kb") or 100) * 1000
    routes = [dict(r) for r in (m.get("routes") or [])]
    for r in routes:
        if not r.get("glob") or not r.get("folder_id"):
            raise ConfigError("mirror.routes 의 항목마다 glob 과 folder_id 가 있어야 한다.")
    allowed = {str(k) for k in (m.get("allow_lines") or [])}
    plan = Plan(repos=repos_of(config, config_dir, repos_dir))

    for repo in plan.repos:
        if only_repo and repo.name != only_repo:
            continue
        try:
            if clone_token is not None:
                clone_or_fetch(repo, clone_token, repo.include)
            docs = read_docs(repo, fetch and clone_token is None)
        except RuntimeError as e:
            plan.notes.append(f"{repo.name}: 읽지 못해 건너뛴다 ({e})")
            continue
        for doc in docs:
            findings = [f for f in secretscan.scan(doc.text) if f.key not in allowed]
            if findings:
                plan.blocked.append(Blocked(repo.name, doc.path, findings))
                continue
            plan.docs.append(doc)

    for doc in plan.docs:
        route = next((r for r in routes
                      if (not r.get("repo") or str(r["repo"]) == doc.repo.name)
                      and _matches(doc.path, [str(r["glob"])])), {})
        folder = str(route.get("folder_id") or doc.repo.folder_id)
        title = doc.repo.name + SEP + doc.path
        if route.get("title") == "h1" and first_heading(doc.text):
            title = doc.repo.name + H1_SEP + first_heading(doc.text)
        pages = build_pages(doc, title, doc.text, folder, limit)
        if route.get("status") == "from_text" and is_superseded(doc.text):
            for page in pages:
                page.archived = True
        plan.pages += pages

    titles: dict[str, Page] = {}
    for page in plan.pages:
        key = page.title.lower()
        if key in titles:
            raise ConfigError(f"제목이 겹친다: {page.title}")
        titles[key] = page

    by_file = {(p.doc.repo.name, p.doc.path): p for p in plan.pages if p.parent is None}
    for page in plan.pages:
        try:
            page.content = render_content(page, by_file)
        except Exception:  # 변환기의 잘못이 문서 하나에 걸려도 전체를 멈추지 않는다. 글자 그대로 넣는다
            page.content = md2storage.code_macro(page.markdown)
        parts = [FORMAT_VERSION, page.title, page.content] + (["archived"] if page.archived else [])
        page.digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]
    plan.all_titles = {p.title for p in plan.pages}
    if only_glob:  # 링크와 지문은 전체로 만든 뒤에 거른다. 그래야 일부만 올려도 결과가 같다
        plan.partial = True
        plan.pages = [p for p in plan.pages if _matches(p.doc.path, [only_glob])]
        plan.docs = [d for d in plan.docs if _matches(d.path, [only_glob])]
    return plan


# ---------------------------------------------------------------- 쪽 만들기


def _blob_url(repo: Repo, path: str) -> str:
    """레포 안의 파일 · 폴더를 웹에서 보는 주소. 그런 파일 · 폴더가 없으면 빈 글자."""
    if not repo.web_url or not path or path == ".":
        return ""
    if path in repo.files:
        kind = "blob"
    elif any(f.startswith(path + "/") for f in repo.files):
        kind = "tree"
    else:
        return ""
    return f"{repo.web_url}/{kind}/{urllib.parse.quote(repo.branch)}/{urllib.parse.quote(path)}"


def render_content(page: Page, by_file: dict) -> str:
    """쪽의 본문. 머리 안내(복사한 시각이 들어간다)는 뺀다."""
    doc = page.doc
    base = posixpath.dirname(doc.path)

    def link(target: str):
        target = urllib.parse.unquote(target)
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join(base, target))
        if path.startswith(".."):
            return None
        path = path.rstrip("/")
        hit = by_file.get((doc.repo.name, path))
        if hit is not None:
            return ("page", hit.title)
        url = _blob_url(doc.repo, path)
        return ("url", url) if url else None

    out = md2storage.convert(page.markdown, link=link)
    if page.children:
        items = "".join(f"<li>{md2storage.page_link(c.title, c.heading or c.title)}</li>" for c in page.children)
        out += f"<h2>나눈 쪽</h2><p>이 글은 길어서 제목마다 쪽을 나눴다. 차례대로 적었다.</p><ol>{items}</ol>"
    return out


def render_banner(page: Page, now: str) -> str:
    doc = page.doc
    where = f"<code>{md2storage.escape(doc.repo.name + '/' + doc.path)}</code>"
    url = _blob_url(doc.repo, doc.path)
    if url:
        where += f' (<a href="{md2storage.attr(url)}">원본 보기</a>)'
    part = ""
    if page.parent is not None:
        top = page
        while top.parent is not None:
            top = top.parent
        part = f" 이 쪽은 긴 글의 한 부분이다. 전체는 {md2storage.page_link(top.title, top.title)} 에 있다."
    return (
        '<ac:structured-macro ac:name="info"><ac:rich-text-body>'
        f"<p><strong>원본은 레포에 있다. 이 쪽은 자동으로 만든 복사본이다. 여기서 고치지 않는다.</strong>{part}</p>"
        f"<p>원본 {where} · 브랜치 <code>{md2storage.escape(doc.repo.branch)}</code>"
        f" · 복사할 때 원본의 마지막 커밋 <code>{doc.commit or '모름'}</code> ({doc.date or '날짜 모름'})"
        f" · 복사한 때 {md2storage.escape(now)} · 지문 {page.digest}</p>"
        "</ac:rich-text-body></ac:structured-macro>"
    )


def render_page(page: Page, now: str) -> str:
    storage = render_banner(page, now) + page.content
    if not md2storage.is_well_formed(storage):
        raise RuntimeError(f"만든 쪽이 올바른 XML 이 아니다: {page.title}")
    return storage


# ---------------------------------------------------------------- 올리기


@dataclass
class SyncResult:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    same: list[str] = field(default_factory=list)
    failed: list[tuple] = field(default_factory=list)  # (제목, 까닭, HTTP 상태 — 모르면 0)
    orphans: list[tuple[str, str]] = field(default_factory=list)  # (id, 제목)
    trashed: list[str] = field(default_factory=list)


def sync(plan: Plan, client: Confluence, config: dict, *, apply: bool, prune: bool = False,
         limit: int = 0, log=print) -> SyncResult:
    m = config["mirror"]
    label = str(m.get("label") or "repo-mirror")
    labels = [label] + [str(x) for x in (m.get("extra_labels") or [])]

    def labels_of(page: Page) -> tuple[list[str], list[str]]:
        """(붙일 라벨, 뗄 라벨). 대체된 결정은 doc-current 대신 doc-archived 를 단다."""
        if not page.archived:
            return labels, ["doc-archived"]
        add = [x for x in labels if x != "doc-current"] + ["doc-archived"]
        return add, ["doc-current"]
    space_id = str(m.get("space_id") or "") or client.space_id(str(m["space"]))
    now = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    result = SyncResult()
    ids: dict[str, str] = {}  # 제목 → 쪽 id
    written = 0

    for page in plan.pages:
        try:
            found = client.find_page(space_id, page.title)
            if found is not None:
                ids[page.title] = str(found["id"])
                body = ((found.get("body") or {}).get("storage") or {}).get("value") or ""
                old = _FINGERPRINT.search(body)
                if old and old.group(1) == page.digest:
                    result.same.append(page.title)
                    continue
            if limit and written >= limit:
                continue
            if found is None:
                parent_id = ids.get(page.parent.title) if page.parent else page.folder_id
                if not parent_id:
                    raise RuntimeError("부모 쪽이 아직 없다")
                if apply:
                    made = client.create_page(space_id, parent_id, page.title, render_page(page, now))
                    ids[page.title] = str(made["id"])
                    client.add_labels(ids[page.title], labels_of(page)[0])
                elif page.children:
                    ids[page.title] = "(아직 없음)"
                result.created.append(page.title)
            else:
                if apply:
                    client.update_page(found, page.title, render_page(page, now),
                                       f"lutrag: {page.doc.repo.name}@{page.doc.commit} 지문 {page.digest}")
                    add, drop = labels_of(page)
                    client.add_labels(ids[page.title], add)
                    for name in drop:
                        client.remove_label(ids[page.title], name)
                result.updated.append(page.title)
            written += 1
            if apply:
                log(f"  올림 {written}: {page.title}")
        except (ConfluenceError, RuntimeError) as e:
            result.failed.append((page.title, str(e), getattr(e, "status", 0)))
            log(f"  실패: {page.title} — {e}")

    # 레포에서 사라진 문서의 복사본을 찾는다. 이번에 읽은 레포의 것만 본다.
    read_repos = {d.repo.name for d in plan.docs} | {b.repo for b in plan.blocked}
    planned = plan.all_titles or {p.title for p in plan.pages}
    try:
        cql = f'space = "{m["space"]}" and label = "{label}" and type = page'
        for content in client.search(cql):
            title = content.get("title") or ""
            if title in planned:
                continue
            if any(title.startswith(name + SEP) or title.startswith(name + H1_SEP) for name in read_repos):
                result.orphans.append((str(content.get("id")), title))
    except ConfluenceError as e:
        log(f"  사라진 문서를 찾지 못했다 — {e}")

    if prune and apply and result.orphans:
        too_many = len(result.orphans) > max(10, len(plan.pages) // 5)
        partial = bool(plan.notes) or bool(limit) or plan.partial
        if too_many or partial:
            log("  치울 쪽이 너무 많거나, 이번에 다 읽지 못했다. 치우지 않는다.")
        else:
            for page_id, title in result.orphans:
                try:
                    client.trash_page(page_id)
                    result.trashed.append(title)
                except ConfluenceError as e:
                    result.failed.append((title, str(e), e.status))
    return result


# ---------------------------------------------------------------- 명령


def report_plan(plan: Plan, out=print) -> None:
    per_repo: dict[str, list[Page]] = {}
    for page in plan.pages:
        per_repo.setdefault(page.doc.repo.name, []).append(page)
    out(f"문서 {len(plan.docs)}개 → 쪽 {len(plan.pages)}개")
    for name, pages in per_repo.items():
        files = sum(1 for p in pages if p.parent is None)
        kb = sum(len(p.content.encode("utf-8")) for p in pages) // 1000
        out(f"  {name}: 문서 {files}개, 쪽 {len(pages)}개, {kb}KB")
    split = [p for p in plan.pages if p.parent is None and p.children]
    if split:
        out("나눈 문서")
        for p in split:
            count = sum(1 for q in plan.pages if q.doc is p.doc) - 1
            out(f"  {p.title}: {count}쪽으로 나눔")
    if plan.blocked:
        out("비밀값 검사에 걸려 올리지 않는 문서 (걸린 글은 보여 주지 않는다)")
        for b in plan.blocked:
            out(f"  {b.repo}/{b.path}")
            for f in b.findings:
                out(f"    {f.line}번째 줄 · {f.kind} · 줄 지문 {f.key}")
    for note in plan.notes:
        out("알림: " + note)


def write_preview(plan: Plan, folder: str) -> None:
    os.makedirs(folder, exist_ok=True)
    index = []
    for n, page in enumerate(plan.pages, 1):
        name = f"{n:03d}.xml"
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(render_page(page, "(미리 보기)"))
        index.append(f"{name}\t{len(page.content.encode('utf-8'))}\t{page.digest}\t{page.title}")
    with open(os.path.join(folder, "index.tsv"), "w", encoding="utf-8") as f:
        f.write("\n".join(index) + "\n")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="mirror", description="레포 문서를 Confluence 에 복사한다.")
    ap.add_argument("--config", default="sources.yml", help="설정 파일 (기본: sources.yml)")
    ap.add_argument("--remote", action="store_true", help="Confluence 와 견줘 무엇이 바뀔지 본다. 쓰지 않는다")
    ap.add_argument("--apply", action="store_true", help="실제로 올린다")
    ap.add_argument("--prune", action="store_true", help="레포에서 사라진 문서의 복사본을 휴지통으로 보낸다 (--apply 와 함께)")
    ap.add_argument("--fetch", action="store_true", help="읽기 전에 git fetch 를 한다")
    ap.add_argument("--repo", default="", help="이 레포만 본다")
    ap.add_argument("--only", default="", help="이 모양의 파일만 본다 (예: docs/FEATURES.md)")
    ap.add_argument("--limit", type=int, default=0, help="쪽을 이 수만큼만 올린다 (처음 시험할 때)")
    ap.add_argument("--preview", default="", help="만든 쪽을 이 폴더에 파일로 쓴다")
    ap.add_argument("--repos-dir", default="", help="레포를 설정의 path 대신 이 폴더 아래 <이름> 에서 찾는다 (CI)")
    ap.add_argument("--clone", action="store_true",
                    help="--repos-dir 아래로 레포를 GitHub 에서 받는다. 토큰은 LUTRAG_GITHUB_TOKEN 환경 변수 (CI)")
    ap.add_argument("--quiet", action="store_true", help="쪽 제목·계정 이름을 찍지 않고 수만 찍는다 (공개 CI 기록용)")
    args = ap.parse_args(argv)
    if args.clone and not args.repos_dir:
        print("--clone 은 --repos-dir 과 함께 쓴다.", file=sys.stderr)
        return 2
    out = (lambda *a, **k: None) if args.quiet else print
    if args.quiet:
        # 공개 실행 기록용. 문서 제목·레포 이름·서버 응답이 섞인 글은 찍지 않는다
        try:
            return _main(args, out)
        except Exception as e:  # 예상하지 못한 오류도 자세한 글(문서 내용이 섞일 수 있다) 없이 끝낸다
            print(f"멈췄다: {type(e).__name__}. 자세한 내용은 내 컴퓨터에서 scripts/mirror 로 본다.", file=sys.stderr)
            return 1
    return _main(args, out)


def _main(args: argparse.Namespace, out) -> int:
    try:
        config = load_config(args.config)
        plan = make_plan(config, os.path.dirname(os.path.abspath(args.config)),
                         fetch=args.fetch, only_repo=args.repo, only_glob=args.only,
                         repos_dir=args.repos_dir,
                         clone_token=os.environ.get("LUTRAG_GITHUB_TOKEN", "") if args.clone else None)
    except (ConfigError, miniyaml.YamlError) as e:
        print("설정 오류." if args.quiet else f"설정 오류: {e}", file=sys.stderr)
        return 2

    if args.quiet:
        print(f"문서 {len(plan.docs)}개 → 쪽 {len(plan.pages)}개 · 비밀값 검사에 걸린 문서 {len(plan.blocked)}개 · 읽지 못한 레포 {len(plan.notes)}개")
    else:
        report_plan(plan)
    if args.preview:
        write_preview(plan, args.preview)
        out(f"미리 보기를 썼다: {args.preview}")
    if not (args.remote or args.apply):
        out("계획만 봤다. Confluence 와 견주려면 --remote, 올리려면 --apply 를 붙인다.")
        return 3 if plan.blocked else 0

    c = config.get("confluence") or {}
    email = os.environ.get(str(c.get("email_env") or "CONFLUENCE_EMAIL"), "")
    token = os.environ.get(str(c.get("token_env") or "CONFLUENCE_TOKEN"), "")
    if not (c.get("site") and email and token):
        print("Confluence 에 들어갈 값이 없다. 설정의 confluence.site 와, 이메일 · 토큰 환경 변수를 준다.",
              file=sys.stderr)
        return 2
    client = Confluence(str(c["site"]), email, token)
    try:
        try:
            name = client.whoami()
            out(f"Confluence 에 들어갔다: {name}")
        except ConfluenceError as e:
            if e.status in (401, 403):
                print("Confluence 가 들여보내지 않았다. 이메일과 토큰을 확인한다.", file=sys.stderr)
                return 1
            out("들어간 계정의 이름은 읽지 못했다. 이어서 한다.")
        result = sync(plan, client, config, apply=args.apply, prune=args.prune, limit=args.limit, log=out)
    except ConfluenceError as e:
        print(f"멈췄다: Confluence 응답 {e.status}." if args.quiet else f"멈췄다: {e}", file=sys.stderr)
        return 1

    did = "올렸다" if args.apply else "올릴 것이다"
    print(f"새 쪽 {len(result.created)}개, 바뀐 쪽 {len(result.updated)}개를 {did}. 같아서 둔 쪽 {len(result.same)}개.")
    if result.orphans:
        print(f"레포에서 사라진 문서의 복사본 {len(result.orphans)}개 (치운 것 {len(result.trashed)}개)")
        for _, title in result.orphans[:30]:
            out(f"  {title}")
    if plan.notes:
        print(f"읽지 못한 레포 {len(plan.notes)}개")
        for note in plan.notes:
            out(f"  {note}")
    if result.failed:
        if args.quiet:
            codes = sorted({str(status) for _, _, status in result.failed})
            print(f"실패 {len(result.failed)}개 (HTTP 상태: {', '.join(codes)})")
        else:
            print(f"실패 {len(result.failed)}개")
            for title, why, _ in result.failed[:30]:
                print(f"  {title} — {why}")
        return 1
    if plan.blocked:
        print("비밀값 검사에 걸린 문서가 있어 그 문서는 올리지 않았다. 내 컴퓨터에서 scripts/mirror 로 어느 문서인지 본다.")
        return 3
    return 1 if plan.notes else 0


if __name__ == "__main__":
    sys.exit(main())
