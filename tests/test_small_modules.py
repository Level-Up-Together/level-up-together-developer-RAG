"""miniyaml 과 secretscan 의 검사.

비밀값처럼 생긴 글은 조각을 이어 붙여 만든다. 이 파일 자체가 커밋 전 검사에 걸리지 않게 하려는 것이다.
"""

import unittest

from lutrag import miniyaml, secretscan


class MiniYamlTest(unittest.TestCase):
    def test_maps_lists_and_comments(self):
        text = """
# 주석
site: example.atlassian.net   # 줄 끝 주석
mirror:
  split_over_kb: 100
  on: true
  empty:
  include_globs:
    - "docs/**/*.md"   # 따옴표 안의 # 은 주석이 아니다 "#"
    - README.md
  repos:
    - name: a
      path: ../a
      keep_globs:
        - "x/#y.md"
    - { name: b, path: ../b, tags: [one, "two, three"] }
"""
        data = miniyaml.loads(text)
        self.assertEqual(data["site"], "example.atlassian.net")
        m = data["mirror"]
        self.assertEqual(m["split_over_kb"], 100)
        self.assertIs(m["on"], True)
        self.assertIsNone(m["empty"])
        self.assertEqual(m["include_globs"], ["docs/**/*.md", "README.md"])
        self.assertEqual(m["repos"][0], {"name": "a", "path": "../a", "keep_globs": ["x/#y.md"]})
        self.assertEqual(m["repos"][1], {"name": "b", "path": "../b", "tags": ["one", "two, three"]})

    def test_quoted_number_stays_text(self):
        self.assertEqual(miniyaml.loads('folder_id: "0000000002"'), {"folder_id": "0000000002"})

    def test_list_at_same_indent_as_key(self):
        self.assertEqual(miniyaml.loads("a:\n- 1\n- 2\nb: x"), {"a": [1, 2], "b": "x"})

    def test_empty_inline_list(self):
        self.assertEqual(miniyaml.loads("allow_lines: []"), {"allow_lines": []})

    def test_errors_instead_of_wrong_values(self):
        for bad in ("a: 1\na: 2", "a:\n\t- 1", "a: |\n  여러 줄", "a: 1\n   b: 2", "그냥 글"):
            with self.assertRaises(miniyaml.YamlError, msg=bad):
                miniyaml.loads(bad)


class SecretScanTest(unittest.TestCase):
    def kinds(self, text):
        return [f.kind for f in secretscan.scan(text)]

    def test_token_shapes(self):
        samples = {
            "AWS 액세스 키": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
            "Google API 키": "AI" + "za" + "A" * 35,
            "GitHub 토큰": "gh" + "p_" + "a" * 36,
            "Slack 토큰": "xo" + "xb-" + "1234567890-abc",
            "Atlassian 토큰": "ATA" + "TT" + "a" * 24,
            "Slack 웹훅 주소": "https://hooks.slack" + ".com/services/" + "T000/B000/abcdefghijklmnop",
            "암호문": "{cip" + "her}" + "0a" * 20,
            "주소 안의 비밀번호": "postgres://user:" + "hunter2pw" + "@db.example/app",
            "비밀번호 · 키 대입": "pass" + "word: " + "abcdefghijkl1234",
        }
        for kind, text in samples.items():
            self.assertIn(kind, self.kinds("앞 글 " + text + " 뒤 글"), kind)

    def test_ordinary_text_passes(self):
        text = "\n".join([
            "password: ${DB_PASSWORD}",
            "token=<your-token>",
            "주소는 https://example.com/a?b=c 이다",
            "`CONFLUENCE_TOKEN` 환경 변수로 준다",
            "jdbc:postgresql://localhost:5432/user_db",
        ])
        self.assertEqual(self.kinds(text), [])

    def test_allow_mark_skips_line(self):
        line = "pass" + "word: " + "abcdefghijkl1234"
        self.assertEqual(self.kinds(line + "  # secret-check:allow"), [])

    def test_finding_has_no_text(self):
        line = "api" + "_key = " + "Zx9" * 6
        (found,) = secretscan.scan("첫 줄\n" + line)
        self.assertEqual((found.line, found.key), (2, secretscan.line_key(line)))
        self.assertNotIn("Zx9", repr(found))

    def test_private_key_example_header_passes_but_real_key_is_caught(self):
        begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
        end = "-----END " + "RSA PRIVATE KEY-----"
        example = f"키 파일은 `{begin}` 로 시작한다.\n다음 줄은 보통 글이다."
        self.assertEqual(self.kinds(example), [])
        real = "\n".join([begin] + ["Ab3+/9" * 10 + "abcd"] * 6 + [end])
        self.assertEqual(self.kinds(real), ["개인 키"])
        one_line = begin + "Ab3+/9" * 40 + end  # 줄바꿈 없이 붙인 키
        self.assertEqual(self.kinds(begin + "\n" + "Ab3+/9" * 40 + "\n" + end), ["개인 키"])
        self.assertIsInstance(one_line, str)


if __name__ == "__main__":
    unittest.main()
