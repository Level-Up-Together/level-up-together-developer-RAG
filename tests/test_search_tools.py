import io
import json
import os
import tempfile
import unittest

from lutrag import chunk, evaluate, mcp_server, search, storage2text
from lutrag.fetch import _front_matter, fetch, read_page, status_of


class Storage2TextTest(unittest.TestCase):
    def test_headings_lists_and_marks(self):
        out = storage2text.to_text("<h2>제목</h2><p>글 <strong>굵게</strong> <code>a&lt;b</code></p>"
                                   "<ul><li>하나<ul><li>안쪽</li></ul></li><li>둘</li></ul><ol><li>첫째</li></ol>")
        self.assertIn("## 제목", out)
        self.assertIn("글 **굵게** `a<b`", out)
        self.assertIn("- 하나", out)
        self.assertIn("  - 안쪽", out)
        self.assertIn("1. 첫째", out)

    def test_table(self):
        out = storage2text.to_text("<table><tbody><tr><th>이름</th><th>값</th></tr>"
                                   "<tr><td>a|b</td><td><p>1</p><p>2</p></td></tr></tbody></table>")
        self.assertIn("| 이름 | 값 |\n| --- | --- |\n| a\\|b | 1 2 |", out)

    def test_code_macro_keeps_text(self):
        out = storage2text.to_text('<ac:structured-macro ac:name="code"><ac:parameter ac:name="language">bash'
                                   '</ac:parameter><ac:plain-text-body><![CDATA[echo "<hi>" && ls]]>'
                                   '</ac:plain-text-body></ac:structured-macro>')
        self.assertIn('```bash\necho "<hi>" && ls\n```', out)

    def test_mirror_banner_and_toc_are_dropped(self):
        out = storage2text.to_text('<ac:structured-macro ac:name="info"><ac:rich-text-body><p>원본은 레포에 있다. 여기서 고치지 않는다.'
                                   '</p></ac:rich-text-body></ac:structured-macro><ac:structured-macro ac:name="toc" />'
                                   '<p>본문</p>')
        self.assertEqual(out, "본문\n")

    def test_other_info_box_stays(self):
        out = storage2text.to_text('<ac:structured-macro ac:name="info"><ac:rich-text-body><p>알아 둘 것'
                                   '</p></ac:rich-text-body></ac:structured-macro><p>본문</p>')
        self.assertIn("알아 둘 것", out)

    def test_page_link_uses_link_text_or_title(self):
        out = storage2text.to_text('<p><ac:link><ri:page ri:content-title="다른 쪽" /></ac:link> 와 '
                                   '<ac:link><ri:page ri:content-title="숨은 제목" /><ac:plain-text-link-body>'
                                   '<![CDATA[보이는 글]]></ac:plain-text-link-body></ac:link></p>')
        self.assertIn("다른 쪽 와 보이는 글", out)
        self.assertNotIn("숨은 제목", out)

    def test_date(self):
        self.assertIn("2026-12-31", storage2text.to_text('<p>날짜 <time datetime="2026-12-31" /></p>'))


class ChunkTest(unittest.TestCase):
    def test_split_by_heading_with_path(self):
        body = "머리말 글이 충분히 길다. " * 10 + "\n\n## 가\n\n" + "가의 글. " * 30 + "\n\n### 나\n\n" + "나의 글. " * 30
        parts = chunk.split(body)
        self.assertEqual([p.heading for p in parts], [[], ["가"], ["가", "나"]])

    def test_hash_in_code_is_not_heading(self):
        body = "## 가\n\n```\n# 주석\n" + "x\n" * 60 + "```\n"
        parts = chunk.split(body)
        self.assertEqual(len(parts), 1)
        self.assertIn("# 주석", parts[0].text)

    def test_long_section_is_cut_on_blank_lines_not_inside_code(self):
        code = "```\n" + "\n".join(f"line {i}" for i in range(50)) + "\n```"
        body = "## 가\n\n" + "\n\n".join(["문단 " * 60] * 4) + "\n\n" + code
        parts = chunk.split(body, max_chars=500)
        self.assertGreater(len(parts), 2)
        self.assertTrue(any(p.text.startswith("```") and p.text.endswith("```") for p in parts))

    def test_short_section_is_carried_to_next(self):
        parts = chunk.split("## 짧음\n\n한 줄\n\n## 긴 것\n\n" + "글 " * 100)
        self.assertEqual(len(parts), 1)
        self.assertIn("**짧음**", parts[0].text)
        self.assertEqual(parts[0].heading, ["긴 것"])


class TokensTest(unittest.TestCase):
    def test_korean_bigrams_and_first_letter(self):
        self.assertEqual(search.tokens("결제의"), ["결", "결제", "제의"])
        self.assertEqual(search.tokens("결제의", query=True), ["결제", "제의"])
        self.assertEqual(search.tokens("탑"), ["탑"])

    def test_identifiers(self):
        self.assertEqual(search.tokens("MissionGrantKeys"), ["missiongrantkeys", "mission", "grant", "keys"])
        self.assertEqual(search.tokens("app_setting"), ["appsetting", "app", "setting"])
        self.assertEqual(search.tokens("LUT-1025"), ["lut1025", "lut", "1025"])

    def test_query_drops_question_words_and_weights_exact_terms(self):
        q = search._fts_query("오류 121019 는 무슨 뜻인가")
        self.assertEqual(q.count('"121019"'), 3)
        self.assertNotIn('"인가"', q)
        self.assertNotIn('"는"', q)
        self.assertNotIn('"무슨"', q)


def _write_page(pages_dir, pid, title, body, status="current", labels=()):
    meta = {"id": pid, "title": title, "space": "S", "path": "S › 폴더", "url": f"https://x/{pid}",
            "status": status, "labels": list(labels), "version": 1, "updated": "2026-12-31"}
    with open(os.path.join(pages_dir, f"{pid}.md"), "w", encoding="utf-8") as f:
        f.write(_front_matter(meta) + f"# {title}\n\n{body}\n")


class IndexAndSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        pages = os.path.join(self.data, "pages")
        os.makedirs(pages)
        _write_page(pages, "1", "상점", "## 선물\n\n환불된 결제의 핑크로는 선물할 수 없다. 오류 `121019` 를 낸다.\n" + "덧붙임 " * 20)
        _write_page(pages, "2", "왜 Prettier 인가?", "## 이유\n\n코드 모양을 맞춘다. 코드 코드 코드.\n" + "덧붙임 " * 20)
        _write_page(pages, "3", "옛 설계", "## 옛것\n\n선물은 예전에 블루 다이아로 했다.\n" + "덧붙임 " * 20, status="archived")
        _write_page(pages, "4", "비밀", "password = Hunter2Hunter2Hunter2\n")  # secret-check:allow (검사용 가짜 값)
        self.n_docs, self.n_chunks = search.build_index(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_page_with_secret_is_not_indexed(self):
        self.assertEqual(self.n_docs, 3)

    def test_exact_code_beats_common_title_words(self):
        s = search.Searcher(self.data)
        self.assertEqual(s.pages("오류 코드 121019 는 무슨 뜻인가", k=1), ["1"])

    def test_archived_is_hidden_unless_asked(self):
        s = search.Searcher(self.data)
        self.assertNotIn("3", s.pages("블루 다이아 선물", k=5))
        self.assertIn("3", s.pages("블루 다이아 선물", k=5, include_archived=True))

    def test_format_hits(self):
        s = search.Searcher(self.data)
        out = search.format_hits(s.search("121019", k=1))
        self.assertIn("[1] 상점 › 선물", out)
        self.assertIn("지금 문서 · 2026-12-31 · 쪽 1", out)


class EvaluateTest(unittest.TestCase):
    def test_rank_is_first_matching_title(self):
        class Fake:
            def pages(self, q, k=5, mode="lexical"):
                return ["a", "b"]

            def page(self, pid):
                return {"title": {"a": "다른 쪽", "b": "정답 쪽"}[pid]}

        rows = evaluate.score(Fake(), [{"q": "질문", "expect": ["정답"]}, {"q": "없음", "expect": ["없는"]}])
        self.assertEqual([r["rank"] for r in rows], [2, 0])


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pages = os.path.join(self.tmp.name, "pages")
        os.makedirs(pages)
        _write_page(pages, "7", "결정 기록", "## 결론\n\n" + "탑 채팅은 금칙어를 가린 문장을 번역한다. " * 60)
        search.build_index(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *msgs):
        out = io.StringIO()
        mcp_server.serve(self.tmp.name, io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
        return [json.loads(x) for x in out.getvalue().splitlines()]

    def test_initialize_list_and_call(self):
        replies = self._run(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "search_docs", "arguments": {"query": "탑 채팅 번역"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "read_doc", "arguments": {"page_id": "7", "max_chars": 1000}}},
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])  # 알림에는 답이 없다
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(replies[1]["result"]["tools"]), 3)
        self.assertIn("결정 기록", replies[2]["result"]["content"][0]["text"])
        self.assertIn("이어 읽으려면 offset=1000", replies[3]["result"]["content"][0]["text"])

    def test_unknown_version_and_errors(self):
        replies = self._run(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
            {"jsonrpc": "2.0", "id": 2, "method": "nope"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "read_doc", "arguments": {"page_id": "x"}}},
        )
        self.assertEqual(replies[0]["result"]["protocolVersion"], mcp_server.PROTOCOL_VERSIONS[0])
        self.assertEqual(replies[1]["error"]["code"], -32601)
        self.assertTrue(replies[2]["result"]["isError"])

    def test_bad_json_line(self):
        out = io.StringIO()
        mcp_server.serve(self.tmp.name, io.StringIO("{깨진\n"), out)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], -32700)


class _FakeClient:
    """fetch 가 부르는 Confluence 호출만 흉내 낸다."""

    def __init__(self, pages, versions):
        self.pages, self.versions, self.bodies = pages, versions, 0

    def space(self, key):
        return {"id": "9", "homepageId": "0"}

    def paged(self, path, query=None):
        if path.endswith("/labels"):
            pid = path.split("/")[-2]
            return iter([{"name": "doc-current"}] if pid == "1" else [])
        return iter([{"id": pid, "title": t, "parentId": "0", "parentType": "page",
                      "version": {"number": self.versions[pid]}} for pid, t in self.pages.items()])

    def _call(self, method, path, query=None):
        pid = path.split("/")[-1]
        self.bodies += 1
        body = "<p>password = Hunter2Hunter2Hunter2</p>" if pid == "3" else f"<p>{self.pages[pid]} 본문</p>"  # secret-check:allow (검사용 가짜 값)
        return {"body": {"storage": {"value": body}}, "_links": {"webui": f"/spaces/S/pages/{pid}"},
                "version": {"createdAt": "2026-12-31T01:02:03Z"}}


class FetchTest(unittest.TestCase):
    def test_fetch_downloads_changed_only_and_blocks_secrets(self):
        with tempfile.TemporaryDirectory() as data:
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"]}}
            client = _FakeClient({"1": "가", "2": "나", "3": "다"}, {"1": 1, "2": 1, "3": 1})
            r = fetch(cfg, data, client)
            self.assertEqual((r.downloaded, len(r.blocked)), (3, 1))
            self.assertFalse(os.path.exists(os.path.join(data, "pages", "3.md")))
            meta, body = read_page(os.path.join(data, "pages", "1.md"))
            self.assertEqual((meta["status"], meta["updated"]), ("current", "2026-12-31"))
            self.assertIn("가 본문", body)

            client.versions["2"] = 2
            del client.pages["1"], client.versions["1"]
            client.bodies = 0
            r = fetch(cfg, data, client)
            self.assertEqual((r.downloaded, r.same, r.removed, client.bodies), (1, 1, 1, 1))
            self.assertFalse(os.path.exists(os.path.join(data, "pages", "1.md")))

    def test_status_of(self):
        self.assertEqual(status_of(["doc-archived", "doc-current"]), "archived")
        self.assertEqual(status_of([]), "record")


if __name__ == "__main__":
    unittest.main()


class SecurityFixesTest(unittest.TestCase):
    def test_decorated_and_table_assignments_are_caught(self):
        from lutrag import secretscan
        fake = "Hq7Zp2Lx9Wv4Ty8R"  # secret-check:allow (검사용 가짜 값)
        for line in [f"**password**: {fake}", f"password: `{fake}`", f"| DB password (dev) | `{fake}` |",  # secret-check:allow
                     f"| 비밀번호 | {fake} |"]:  # secret-check:allow (검사용 가짜 값)
            self.assertTrue(secretscan.scan(line), line.replace(fake, "<가짜>"))
        for line in ["| token | `purchase_token` |", "| token | refreshTokenExpiry |", "| 비밀번호 | SSM 에 둔다 |"]:
            self.assertFalse(secretscan.scan(line), line)

    def test_front_matter_value_cannot_add_keys(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "5.md")
            meta = {"id": "5", "title": "제목\rstatus: current\nid: 99", "status": "archived", "version": 3}
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(_front_matter(meta) + "본문\n")
            got, body = read_page(path)
            self.assertEqual((got["id"], got["status"], got["version"]), ("5", "archived", 3))
            self.assertEqual(got["title"], "제목\rstatus: current\nid: 99")
            self.assertEqual(body, "본문\n")

    def test_page_whose_folder_cannot_be_read_is_not_kept(self):
        class FolderFails(_FakeClient):
            def paged(self, path, query=None):
                if path.endswith("/labels"):
                    return iter([])
                return iter([{"id": "1", "title": "가", "parentId": "f1", "parentType": "folder", "version": {"number": 1}}])

            def _call(self, method, path, query=None):
                if "/folders/" in path:
                    from lutrag.confluence import ConfluenceError
                    raise ConfluenceError(500, method, path, "실패")
                return super()._call(method, path, query)

        with tempfile.TemporaryDirectory() as data:
            os.makedirs(os.path.join(data, "pages"))
            open(os.path.join(data, "pages", "1.md"), "w").write("옛 파일")
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"], "exclude": ["개인 공간"]}}
            r = fetch(cfg, data, FolderFails({"1": "가"}, {"1": 1}))
            self.assertEqual((r.downloaded, len(r.failed)), (0, 1))
            self.assertFalse(os.path.exists(os.path.join(data, "pages", "1.md")))

    def test_secret_in_title_is_blocked_and_hidden(self):
        class SecretTitle(_FakeClient):
            pass

        with tempfile.TemporaryDirectory() as data:
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"]}}
            title = "메모 password = Hq7Zp2Lx9Wv4Ty8R"  # secret-check:allow (검사용 가짜 값)
            r = fetch(cfg, data, SecretTitle({"1": title}, {"1": 1}))
            self.assertEqual(len(r.blocked), 1)
            self.assertNotIn("Hq7Zp2", r.blocked[0][1])
            self.assertFalse(os.path.exists(os.path.join(data, "pages", "1.md")))


class SecurityFixes2Test(unittest.TestCase):
    def test_name_exemption_only_for_token_table_cells(self):
        from lutrag import secretscan
        self.assertFalse(secretscan.scan("| token | refreshTokenExpiry |"))
        self.assertTrue(secretscan.scan("| password | SignupPasswordField |"))
        self.assertTrue(secretscan.scan("**token**: refreshTokenExpiry"))

    def test_quoted_secret_in_title_is_caught_before_json_escaping(self):
        with tempfile.TemporaryDirectory() as data:
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"]}}
            title = 'password = "Hq7Zp2Lx9Wv4Ty8R"'  # secret-check:allow (검사용 가짜 값)
            r = fetch(cfg, data, _FakeClient({"1": title}, {"1": 1}))
            self.assertEqual(len(r.blocked), 1)
            self.assertNotIn("Hq7Zp2", r.blocked[0][1])


class SecurityFixes3Test(unittest.TestCase):
    def test_keyword_inside_exempt_value_is_scanned_again(self):
        from lutrag import secretscan
        fake = "Hq7Zp2Lx9Wv4Ty8R"  # secret-check:allow (검사용 가짜 값)
        self.assertTrue(secretscan.scan(f"| token | client_secret | {fake} |"))  # secret-check:allow (검사용 가짜 값)
        self.assertTrue(secretscan.scan(f"| api_key | client_secret | {fake} |"))  # secret-check:allow (검사용 가짜 값)
        self.assertFalse(secretscan.scan("| token | client_secret_name | 설명 |"))

    def test_rules_change_refetches_and_stale_file_is_rescanned(self):
        with tempfile.TemporaryDirectory() as data:
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"]}}
            client = _FakeClient({"1": "가"}, {"1": 1})
            fetch(cfg, data, client)
            path = os.path.join(data, "pages", "1.md")
            with open(path, "a", encoding="utf-8") as f:
                f.write("**password**: Hq7Zp2Lx9Wv4Ty8R\n")  # secret-check:allow (검사용 가짜 값)
            client.bodies = 0
            r = fetch(cfg, data, client)  # 버전은 같지만 파일이 지금 규칙에 걸려 다시 받는다
            self.assertEqual((r.same, r.downloaded, client.bodies), (0, 1, 1))
            with open(path, encoding="utf-8") as f:
                self.assertNotIn("Hq7Zp2", f.read())
            manifest = os.path.join(data, "pages", "manifest.json")
            m = json.load(open(manifest, encoding="utf-8"))
            m["rules"] = "옛 규칙"
            json.dump(m, open(manifest, "w", encoding="utf-8"))
            client.bodies = 0
            r = fetch(cfg, data, client)
            self.assertEqual((r.same, r.downloaded), (0, 1))


class SecurityFixes4Test(unittest.TestCase):
    def test_later_keyword_in_key_cell_is_checked(self):
        from lutrag import secretscan
        self.assertTrue(secretscan.scan("| token password | SignupPasswordField |"))
        self.assertTrue(secretscan.scan("| API key / secret | SignupPasswordField |"))
        self.assertFalse(secretscan.scan("| token | SignupTokenField |"))

    def test_flagged_file_is_removed_even_if_refetch_fails(self):
        with tempfile.TemporaryDirectory() as data:
            cfg = {"confluence": {"site": "x.atlassian.net", "spaces": ["S"]}}
            client = _FakeClient({"1": "가"}, {"1": 1})
            fetch(cfg, data, client)
            path = os.path.join(data, "pages", "1.md")
            with open(path, "a", encoding="utf-8") as f:
                f.write("**password**: Hq7Zp2Lx9Wv4Ty8R\n")  # secret-check:allow (검사용 가짜 값)

            class Broken(_FakeClient):
                def _call(self, method, p, query=None):
                    from lutrag.confluence import ConfluenceError
                    raise ConfluenceError(500, method, p, "실패")

            r = fetch(cfg, data, Broken({"1": "가"}, {"1": 1}))
            self.assertEqual(len(r.failed), 1)
            self.assertFalse(os.path.exists(path))

    def test_index_respects_allow_lines(self):
        with tempfile.TemporaryDirectory() as data:
            pages = os.path.join(data, "pages")
            os.makedirs(pages)
            line = "password = Hq7Zp2Lx9Wv4Ty8R"  # secret-check:allow (검사용 가짜 값)
            _write_page(pages, "1", "쪽", line)
            from lutrag import secretscan
            self.assertEqual(search.build_index(data)[0], 0)
            self.assertEqual(search.build_index(data, allow_lines={secretscan.line_key(line)})[0], 1)


class _FakeEmbedder:
    """낱말 몇 개로 뜻을 흉내 내는 가짜 임베딩. "길드장"과 "길드 마스터"를 같은 뜻으로 본다."""

    model_id = "fake:1"
    AXES = [("길드장", "마스터"), ("구독", "결제"), ("탑",)]

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        from lutrag.embed import normalize
        self.calls += 1
        return [normalize([1.0 if any(w in t for w in axis) else 0.01 for axis in self.AXES]) for t in texts]

    def close(self):
        pass


class SemanticTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pages = os.path.join(self.tmp.name, "pages")
        os.makedirs(pages)
        _write_page(pages, "1", "승계 규칙", "## 규칙\n\n마스터가 오래 쉬면 다른 사람에게 넘긴다. " * 3)
        _write_page(pages, "2", "구독 원장", "## 원장\n\n구독 결제를 한 줄씩 적는다. " * 3)

    def tearDown(self):
        self.tmp.cleanup()

    def test_vectors_are_built_and_cached(self):
        emb = _FakeEmbedder()
        search.build_index(self.tmp.name, embedder=emb)
        self.assertEqual(emb.calls, 1)
        emb2 = _FakeEmbedder()
        logs = []
        search.build_index(self.tmp.name, embedder=emb2, log=logs.append)
        self.assertEqual(emb2.calls, 0)  # 글이 같으면 다시 만들지 않는다
        self.assertIn("새로 만든 임베딩 0개", logs[-1])

    def test_semantic_finds_synonym_that_lexical_misses(self):
        search.build_index(self.tmp.name, embedder=_FakeEmbedder())
        s = search.Searcher(self.tmp.name, _FakeEmbedder())
        self.assertEqual(s.pages("길드장", k=1, mode="lexical"), [])
        self.assertEqual(s.pages("길드장", k=1, mode="semantic"), ["1"])
        self.assertEqual(s.pages("길드장", k=1, mode="auto"), ["1"])  # 뜻 색인이 있으면 합쳐 찾는다

    def test_auto_without_embedder_is_lexical(self):
        search.build_index(self.tmp.name, embedder=_FakeEmbedder())
        s = search.Searcher(self.tmp.name)
        self.assertEqual(s._mode("auto"), "lexical")

    def test_mcp_falls_back_to_lexical_when_embedding_fails(self):
        from lutrag.embed import EmbedError
        search.build_index(self.tmp.name, embedder=_FakeEmbedder())

        class Down(_FakeEmbedder):
            def embed(self, texts):
                raise EmbedError("꺼짐")

        server = mcp_server.Server(self.tmp.name, Down())
        out = server.search_docs({"query": "구독 결제"})
        self.assertIn("낱말로만 찾았다", out)
        self.assertIn("구독 원장", out)


class SecurityFixes5Test(unittest.TestCase):
    def test_embedding_failure_still_publishes_new_lexical_index(self):
        from lutrag.embed import EmbedError
        with tempfile.TemporaryDirectory() as data:
            pages = os.path.join(data, "pages")
            os.makedirs(pages)
            _write_page(pages, "1", "괜찮은 쪽", "본문 " * 30)
            _write_page(pages, "2", "나중에 걸릴 쪽", "본문 " * 30)
            search.build_index(data, embedder=_FakeEmbedder())
            with open(os.path.join(pages, "2.md"), "a", encoding="utf-8") as f:
                f.write("**password**: Hq7Zp2Lx9Wv4Ty8R\n")  # secret-check:allow (검사용 가짜 값)
            _write_page(pages, "3", "새 쪽", "새 본문 " * 30)  # 새 임베딩이 필요하다

            class Down(_FakeEmbedder):
                def embed(self, texts):
                    raise EmbedError("꺼짐")

            logs = []
            search.build_index(data, embedder=Down(), log=logs.append)
            s = search.Searcher(data)
            self.assertIsNone(s.page("2"))
            self.assertIsNotNone(s.page("1"))
            self.assertIsNotNone(s.page("3"))
            self.assertFalse(s.has_vectors())
            self.assertTrue(any("뜻 색인을 만들지 못했다" in x for x in logs))
            s.close()

    def test_embedder_uses_private_unix_socket(self):
        from lutrag.embed import Embedder
        e = Embedder("/없는/모델.gguf")
        self.assertEqual((e.sock_dir, e.sock_path), ("", ""))
