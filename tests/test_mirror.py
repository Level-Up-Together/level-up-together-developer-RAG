"""복사 도구의 검사. 임시 git 저장소와 가짜 Confluence 로 처음부터 끝까지 돌려 본다."""

import os
import re
import subprocess
import tempfile
import unittest

from lutrag import mirror
from lutrag.confluence import ConfluenceError


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True)


class FakeConfluence:
    """쪽을 메모리에 들고 있는 가짜. 실제 클라이언트와 같은 이름의 함수를 가진다."""

    def __init__(self):
        self.pages = {}  # id → {id, title, parentId, version, body, labels}
        self.next_id = 1000
        self.trashed = []

    def whoami(self):
        return "가짜"

    def space_id(self, key):
        return "1"

    def find_page(self, space_id, title, with_body=True):
        for page in self.pages.values():
            if page["title"] == title:
                return {"id": page["id"], "title": title, "version": {"number": page["version"]},
                        "body": {"storage": {"value": page["body"]}}}
        return None

    def create_page(self, space_id, parent_id, title, storage):
        if any(p["title"] == title for p in self.pages.values()):
            raise ConfluenceError(400, "POST", "/api/v2/pages", "같은 제목의 쪽이 있다")
        self.next_id += 1
        page = {"id": str(self.next_id), "title": title, "parentId": parent_id, "version": 1,
                "body": storage, "labels": set()}
        self.pages[page["id"]] = page
        return {"id": page["id"]}

    def update_page(self, page, title, storage, message):
        mine = self.pages[page["id"]]
        assert page["version"]["number"] == mine["version"]
        mine.update(title=title, body=storage, version=mine["version"] + 1, message=message)
        return {"id": mine["id"]}

    def add_labels(self, page_id, labels):
        self.pages[page_id]["labels"].update(labels)

    def remove_label(self, page_id, name):
        self.pages[page_id]["labels"].discard(name)

    def search(self, cql):
        label = re.search(r'label = "([^"]+)"', cql).group(1)
        for page in list(self.pages.values()):
            if label in page["labels"]:
                yield {"id": page["id"], "title": page["title"], "type": "page"}

    def trash_page(self, page_id):
        self.trashed.append(self.pages.pop(page_id)["title"])


class GlobTest(unittest.TestCase):
    def test_globs(self):
        ok = lambda pattern, path: bool(mirror.glob_to_regex(pattern).match(path))
        self.assertTrue(ok("docs/**/*.md", "docs/a.md"))
        self.assertTrue(ok("docs/**/*.md", "docs/x/y/a.md"))
        self.assertFalse(ok("docs/*.md", "docs/x/a.md"))
        self.assertTrue(ok("README.md", "README.md"))
        self.assertFalse(ok("README.md", "sub/README.md"))
        self.assertTrue(ok("**/node_modules/**", "a/node_modules/b/c.md"))
        self.assertTrue(ok("docs/archive/**", "docs/archive/old.md"))
        self.assertFalse(ok("docs/a?.md", "docs/a.md"))

    def test_select_files_exclude_and_keep(self):
        files = ["README.md", "src/a.md", "docs/a.md", "docs/archive/b.md",
                 "docs/terms/t.md", "docs/terms/i18n/README.md"]
        picked = mirror.select_files(files, ["README.md", "docs/**/*.md"],
                                     ["docs/archive/**", "docs/terms/**"], ["docs/terms/i18n/README.md"])
        self.assertEqual(picked, ["README.md", "docs/a.md", "docs/terms/i18n/README.md"])

    def test_web_url(self):
        want = "https://github.com/acme/demo"
        for remote in ("git@github.com:acme/demo.git", "https://github.com/acme/demo.git",
                       "https://github.com/acme/demo", "ssh://git@github.com/acme/demo.git\n"):
            self.assertEqual(mirror.web_url_of(remote), want)
        self.assertEqual(mirror.web_url_of("https://gitlab.com/acme/demo.git"), "")


class CloneTest(unittest.TestCase):
    """CI 에서 레포를 받는 부분. GitHub 대신 이 컴퓨터의 빈 저장소(bare)로 시험한다."""

    def test_sparse_patterns(self):
        self.assertEqual(mirror._sparse_patterns(["CLAUDE.md", "README.md", "docs/**/*.md"]),
                         ["/CLAUDE.md", "/README.md", "/docs/"])
        self.assertEqual(mirror._sparse_patterns(["*.md"]), ["/"])

    def test_clone_then_fetch_reads_only_doc_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(os.path.join(src, "docs"))
            os.makedirs(os.path.join(src, "app"))
            for path, text in {"README.md": "# 처음\n", "docs/a.md": "# A\n", "app/big.txt": "x" * 1000}.items():
                with open(os.path.join(src, path), "w", encoding="utf-8") as f:
                    f.write(text)
            git(tmp, "init", "-q", "-b", "main", src)
            git(src, "config", "user.email", "t@example.com")
            git(src, "config", "user.name", "t")
            git(src, "add", "-A")
            git(src, "commit", "-q", "-m", "처음")
            bare = os.path.join(tmp, "org", "demo.git")
            git(tmp, "clone", "-q", "--bare", src, bare)
            git(bare, "config", "uploadpack.allowFilter", "true")

            repo = mirror.Repo("demo", os.path.join(tmp, "repos", "demo"), "main", "F",
                               ["README.md", "docs/**/*.md"], [], [], github="org/demo")
            base = "file://" + tmp
            mirror.clone_or_fetch(repo, "", repo.include, base_url=base)
            self.assertTrue(os.path.exists(os.path.join(repo.path, "docs", "a.md")))
            self.assertFalse(os.path.exists(os.path.join(repo.path, "app", "big.txt")))  # 문서 밖은 꺼내지 않는다
            self.assertEqual([d.path for d in mirror.read_docs(repo)], ["README.md", "docs/a.md"])

            with open(os.path.join(src, "docs", "b.md"), "w", encoding="utf-8") as f:
                f.write("# B\n")
            git(src, "add", "-A")
            git(src, "commit", "-q", "-m", "둘째")
            git(src, "push", "-q", bare, "main")
            mirror.clone_or_fetch(repo, "", repo.include, base_url=base)  # 두 번째는 받은 것을 새로 고친다
            self.assertEqual([d.path for d in mirror.read_docs(repo)], ["README.md", "docs/a.md", "docs/b.md"])

    def test_clone_needs_github_name(self):
        repo = mirror.Repo("demo", "/nowhere", "main", "F", [], [], [])
        with self.assertRaises(RuntimeError):
            mirror.clone_or_fetch(repo, "", [])


class DocTextTest(unittest.TestCase):
    def test_first_heading_skips_code(self):
        self.assertEqual(mirror.first_heading("```\n# 주석\n```\n# ADR-001: **결정**\n## 둘"), "ADR-001: 결정")
        self.assertEqual(mirror.first_heading("## 둘째 단계만"), "")

    def test_is_superseded(self):
        self.assertTrue(mirror.is_superseded("# A\n\n**상태**: Superseded by [ADR-002](x.md)"))
        self.assertTrue(mirror.is_superseded("# A\n## Status\n\nDeprecated\n"))
        self.assertTrue(mirror.is_superseded("# A\n- Status: 폐기 (2026-10-29)"))
        self.assertFalse(mirror.is_superseded("# A\n**Status:** Accepted — 2026-10-29 일부 폐기"))
        self.assertFalse(mirror.is_superseded("# A\n상태 이야기만 있고 줄 모양이 아님"))
        self.assertFalse(mirror.is_superseded("# A\n본문"))


class SplitTest(unittest.TestCase):
    def test_split_ignores_headings_in_code(self):
        md = "# 문서\n머리말\n## 가\n글\n```\n## 코드 안\n```\n## 나\n끝"
        intro, sections = mirror.split_sections(md, 2)
        self.assertEqual(intro, "# 문서\n머리말")
        self.assertEqual([h for h, _ in sections], ["가", "나"])
        self.assertIn("## 코드 안", sections[0][1])

    def test_build_pages_splits_only_when_too_long(self):
        repo = mirror.Repo("r", ".", "main", "F", [], [], [])
        doc = mirror.Doc(repo, "A.md", "")
        md = "# 문서\n머리말\n## 가\n" + "글 " * 50 + "\n## 가\n둘째\n## `나` 다\n셋째"
        self.assertEqual(len(mirror.build_pages(doc, "r › A.md", md, "F", 10_000)), 1)
        pages = mirror.build_pages(doc, "r › A.md", md, "F", 100)
        self.assertEqual([p.title for p in pages],
                         ["r › A.md", "r › A.md › 가", "r › A.md › 가 (2)", "r › A.md › 나 다"])
        self.assertEqual(pages[0].markdown, "# 문서\n머리말")
        self.assertIs(pages[1].parent, pages[0])
        self.assertEqual(len(pages[0].children), 3)

    def test_build_pages_goes_deeper_when_a_section_is_still_long(self):
        repo = mirror.Repo("r", ".", "main", "F", [], [], [])
        doc = mirror.Doc(repo, "A.md", "")
        md = "## 큰 부분\n### 하나\n" + "글 " * 80 + "\n### 둘\n" + "글 " * 80 + "\n## 작은 부분\n끝"
        titles = [p.title for p in mirror.build_pages(doc, "T", md, "F", 300)]
        self.assertEqual(titles, ["T", "T › 큰 부분", "T › 큰 부분 › 하나", "T › 큰 부분 › 둘", "T › 작은 부분"])


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "demo")
        os.makedirs(os.path.join(self.repo, "docs", "adr"))
        os.makedirs(os.path.join(self.repo, "docs", "archive"))
        os.makedirs(os.path.join(self.repo, "src"))
        self.write("README.md", "# 데모\n\n[기능](docs/FEATURES.md) · [결정](docs/adr/ADR-001.md) · [코드](src/App.java) · [없음](docs/none.md)\n")
        self.write("docs/FEATURES.md", "# 기능\n\n## 가\n" + "글 " * 400 + "\n\n## 나\n[처음으로](../README.md)\n")
        self.write("docs/adr/ADR-001.md", "# ADR-001: 결정\n")
        self.write("docs/adr/ADR-000.md", "# ADR-000: 옛 결정\n\n**상태**: Superseded by ADR-001\n")
        self.write("docs/archive/old.md", "# 옛 문서\n")
        self.write("docs/SECRET.md", "# 설정\n\n" + "pass" + "word: " + "abcdefghijkl1234\n")
        self.write("src/App.java", "class App {}\n")
        git(self.tmp.name, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "remote", "add", "origin", "git@github.com:acme/demo.git")
        self.commit("처음")
        self.config = {
            "confluence": {"site": "x.atlassian.net"},
            "mirror": {
                "space": "ENG", "space_id": "1", "label": "repo-mirror", "extra_labels": ["doc-current"],
                "split_over_kb": 1,
                "include_globs": ["README.md", "docs/**/*.md"], "exclude_globs": ["docs/archive/**"],
                "routes": [{"glob": "docs/adr/*.md", "folder_id": "ADR", "title": "h1", "status": "from_text"}],
                "repos": [{"name": "demo", "path": self.repo, "branch": "main", "folder_id": "DEMO"}],
            },
        }

    def write(self, path, text):
        with open(os.path.join(self.repo, path), "w", encoding="utf-8") as f:
            f.write(text)

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")  # push 한 것으로 친다

    def plan(self, **kw):
        return mirror.make_plan(self.config, self.tmp.name, **kw)

    def sync(self, client, **kw):
        return mirror.sync(self.plan(), client, self.config, log=lambda *_: None, **kw)

    def test_plan(self):
        plan = self.plan()
        titles = [p.title for p in plan.pages]
        self.assertEqual(titles, ["demo › README.md", "demo › docs/FEATURES.md", "demo › docs/FEATURES.md › 가",
                                  "demo › docs/FEATURES.md › 나", "demo · ADR-000: 옛 결정", "demo · ADR-001: 결정"])
        self.assertEqual([(b.repo, b.path, b.findings[0].kind) for b in plan.blocked],
                         [("demo", "docs/SECRET.md", "비밀번호 · 키 대입")])
        by = {p.title: p for p in plan.pages}
        self.assertEqual(by["demo · ADR-001: 결정"].folder_id, "ADR")
        self.assertEqual((by["demo · ADR-000: 옛 결정"].archived, by["demo · ADR-001: 결정"].archived), (True, False))
        self.assertEqual(by["demo › README.md"].folder_id, "DEMO")
        readme = by["demo › README.md"].content
        self.assertIn('ri:content-title="demo › docs/FEATURES.md"', readme)  # 올리는 문서는 쪽으로
        self.assertIn('ri:content-title="demo · ADR-001: 결정"', readme)
        self.assertIn('href="https://github.com/acme/demo/blob/main/src/App.java"', readme)  # 그 밖의 파일은 GitHub 로
        self.assertIn("없음 (<code>docs/none.md</code>)", readme)  # 없는 파일은 경로만
        self.assertIn('ri:content-title="demo › README.md"', by["demo › docs/FEATURES.md › 나"].content)
        self.assertIn("<h2>나눈 쪽</h2>", by["demo › docs/FEATURES.md"].content)
        for page in plan.pages:
            self.assertTrue(mirror.render_page(page, "지금"))

    def test_working_tree_changes_are_not_read(self):
        self.write("README.md", "# 아직 push 하지 않은 글\n")
        self.assertIn("데모", {p.title: p for p in self.plan().pages}["demo › README.md"].content)

    def test_only_keeps_digests_and_marks_partial(self):
        full = {p.title: p.digest for p in self.plan().pages}
        part = self.plan(only_glob="README.md")
        self.assertEqual([p.title for p in part.pages], ["demo › README.md"])
        self.assertEqual(part.pages[0].digest, full["demo › README.md"])
        self.assertTrue(part.partial)
        self.assertEqual(part.all_titles, set(full))

    def test_sync_create_then_same_then_update(self):
        client = FakeConfluence()
        dry = self.sync(client, apply=False)
        self.assertEqual((len(dry.created), len(client.pages), dry.failed), (6, 0, []))

        first = self.sync(client, apply=True)
        self.assertEqual((len(first.created), first.updated, first.failed), (6, [], []))
        by = {p["title"]: p for p in client.pages.values()}
        self.assertEqual(by["demo › README.md"]["parentId"], "DEMO")
        self.assertEqual(by["demo · ADR-001: 결정"]["parentId"], "ADR")
        self.assertEqual(by["demo · ADR-000: 옛 결정"]["labels"], {"repo-mirror", "doc-archived"})
        self.assertEqual(by["demo › docs/FEATURES.md › 가"]["parentId"], by["demo › docs/FEATURES.md"]["id"])
        self.assertEqual(by["demo › README.md"]["labels"], {"repo-mirror", "doc-current"})
        self.assertIn("원본은 레포에 있다", by["demo › README.md"]["body"])

        again = self.sync(client, apply=True)
        self.assertEqual((again.created, again.updated, len(again.same)), ([], [], 6))

        self.write("docs/adr/ADR-001.md", "# ADR-001: 결정\n\n고친 글\n")
        self.commit("고침")
        third = self.sync(client, apply=True)
        self.assertEqual((third.created, third.updated, len(third.same)), ([], ["demo · ADR-001: 결정"], 5))
        page = next(p for p in client.pages.values() if p["title"] == "demo · ADR-001: 결정")
        self.assertEqual(page["version"], 2)
        self.assertIn("고친 글", page["body"])

    def test_status_change_swaps_label(self):
        client = FakeConfluence()
        self.sync(client, apply=True)
        self.write("docs/adr/ADR-001.md", "# ADR-001: 결정\n\n**Status:** Superseded by ADR-002\n")
        self.commit("대체됨")
        result = self.sync(client, apply=True)
        self.assertEqual(result.updated, ["demo · ADR-001: 결정"])
        page = next(p for p in client.pages.values() if p["title"] == "demo · ADR-001: 결정")
        self.assertEqual(page["labels"], {"repo-mirror", "doc-archived"})

    def test_removed_document_is_reported_and_pruned_only_when_asked(self):
        client = FakeConfluence()
        self.sync(client, apply=True)
        other = client.create_page("1", "X", "demo 가 아닌 사람이 쓴 쪽", "<p>x</p>")
        client.add_labels(other["id"], ["repo-mirror"])
        os.remove(os.path.join(self.repo, "docs", "adr", "ADR-001.md"))
        self.commit("지움")

        seen = self.sync(client, apply=True)
        self.assertEqual([t for _, t in seen.orphans], ["demo · ADR-001: 결정"])
        self.assertEqual(client.trashed, [])

        pruned = self.sync(client, apply=True, prune=True)
        self.assertEqual(pruned.trashed, ["demo · ADR-001: 결정"])
        self.assertIn("demo 가 아닌 사람이 쓴 쪽", [p["title"] for p in client.pages.values()])

    def test_prune_refuses_when_only_part_was_read(self):
        client = FakeConfluence()
        self.sync(client, apply=True)
        os.remove(os.path.join(self.repo, "docs", "adr", "ADR-001.md"))
        self.commit("지움")
        plan = self.plan(only_glob="README.md")
        result = mirror.sync(plan, client, self.config, apply=True, prune=True, log=lambda *_: None)
        self.assertEqual((len(result.orphans), result.trashed, client.trashed), (1, [], []))

    def test_limit_writes_only_that_many(self):
        client = FakeConfluence()
        result = mirror.sync(self.plan(), client, self.config, apply=True, limit=2, log=lambda *_: None)
        self.assertEqual((len(result.created), len(client.pages)), (2, 2))

    def test_unreadable_repo_is_skipped_with_a_note(self):
        self.config["mirror"]["repos"].append({"name": "gone", "path": "no-such-folder", "folder_id": "G"})
        plan = self.plan()
        self.assertEqual(len(plan.pages), 6)
        self.assertTrue(any(n.startswith("gone:") for n in plan.notes))

    def test_route_can_be_limited_to_one_repo(self):
        self.config["mirror"]["routes"].insert(0, {"glob": "docs/FEATURES.md", "folder_id": "OTHER", "repo": "다른레포"})
        self.config["mirror"]["routes"].insert(0, {"glob": "README.md", "folder_id": "TOP", "repo": "demo"})
        by = {p.title: p for p in self.plan().pages}
        self.assertEqual(by["demo › README.md"].folder_id, "TOP")  # 이 레포의 규칙은 걸린다
        self.assertEqual(by["demo › docs/FEATURES.md"].folder_id, "DEMO")  # 다른 레포의 규칙은 걸리지 않는다

    def test_repos_dir_overrides_path(self):
        self.config["mirror"]["repos"][0]["path"] = "somewhere/else"
        plan = mirror.make_plan(self.config, "/", repos_dir=self.tmp.name)
        self.assertEqual(len(plan.pages), 6)  # repos_dir/demo 에서 읽었다

    def test_main_quiet_prints_counts_only(self):
        import contextlib, io
        cfg = os.path.join(self.tmp.name, "sources.yml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write("mirror:\n  repos:\n    - name: demo\n      path: demo\n      folder_id: \"1\"\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = mirror.main(["--config", cfg, "--quiet"])
        self.assertEqual(code, 3)  # 비밀값 검사에 걸린 문서(docs/SECRET.md)가 있으면 3
        printed = buf.getvalue()
        self.assertIn("비밀값 검사에 걸린 문서 1개", printed)
        self.assertNotIn("SECRET.md", printed)
        self.assertNotIn("README.md", printed)

    def test_main_quiet_hides_details_on_errors(self):
        import contextlib, io
        cfg = os.path.join(self.tmp.name, "bad.yml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write("mirror:\n  repos:\n    - name: secret-repo-name\n      path: demo\n")  # folder_id 없음
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mirror.main(["--config", cfg, "--quiet"]), 2)
            self.assertEqual(mirror.main(["--config", cfg]), 2)
        quiet, loud = err.getvalue().splitlines()[0], err.getvalue().splitlines()[1]
        self.assertNotIn("secret-repo-name", quiet)
        self.assertIn("secret-repo-name", loud)

    def test_one_bad_document_does_not_stop_the_plan(self):
        from unittest import mock
        with mock.patch.object(mirror, "render_content", side_effect=[RuntimeError("x")] + [""] * 10):
            plan = self.plan()
        self.assertEqual(len(plan.pages), 6)
        self.assertIn('ac:name="code"', plan.pages[0].content)

    def test_missing_folder_id_is_a_config_error(self):
        del self.config["mirror"]["repos"][0]["folder_id"]
        with self.assertRaises(mirror.ConfigError):
            self.plan()


if __name__ == "__main__":
    unittest.main()
