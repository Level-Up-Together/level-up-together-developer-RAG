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
        self.assertEqual(self.kinds(begin + "\n" + "Ab3+/9" * 40 + "\n" + end), ["개인 키"])

    def test_private_key_hidden_shapes_are_caught(self):
        begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
        end = "-----END " + "RSA PRIVATE KEY-----"
        body = "Ab3+/9" * 40
        one_line = begin + body + end  # 줄바꿈 없이 붙인 키
        self.assertEqual(self.kinds("앞 글\n" + one_line + "\n뒤 글"), ["개인 키"])
        escaped = 'private-key: "' + begin + "\\n" + body[:64] + "\\n" + body[64:] + "\\n" + end + '\\n"'
        self.assertEqual(self.kinds(escaped), ["개인 키"])  # 설정 파일처럼 \n 글자로 이어 쓴 키
        pem = "\n".join([begin, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0011", "", body[:64], body[64:128], body[128:], end])
        self.assertEqual(self.kinds(pem), ["개인 키"])  # PEM 머리 줄이 있어도
        (found,) = secretscan.scan("첫 줄\n" + one_line)
        self.assertEqual(found.line, 2)
        self.assertNotIn("Ab3", repr(found))

    def test_more_key_shapes_are_caught(self):
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        ed25519 = "MC4CAQAwBQYDK2VwBCIEI" + "Ab3x9Zq7" * 5 + "Kq1"  # 64자, 끝 표시까지 있는 짧은 키
        self.assertEqual(len(ed25519), 64)
        self.assertEqual(self.kinds(begin + "\n" + ed25519 + "\n" + end), ["개인 키"])
        body = "Ab3+/9" * 40
        after_text = begin + " (테스트 서버용)\n" + body[:64] + "\n" + body[64:] + "\n" + end
        self.assertEqual(self.kinds(after_text), ["개인 키"])  # 머리말 줄에 글이 붙어 있어도
        decorated = "\n".join([begin, '    "' + body[:64] + '",', "    # 줄 사이 설명", '    "' + body[64:] + '",', end])
        self.assertEqual(self.kinds(decorated), ["개인 키"])  # 꾸밈이 붙은 본문 줄, 사이의 설명 한 줄

    def test_key_wrapped_in_short_lines_is_caught(self):
        begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
        end = "-----END " + "RSA PRIVATE KEY-----"
        body = "Ab3+/9xQ" * 30
        for width in (8, 10, 15):
            lines = [body[i:i + width] for i in range(0, len(body), width)]
            self.assertEqual(self.kinds("\n".join([begin] + lines + [end])), ["개인 키"], width)
        spaced = "\n".join([begin, "설명 한 줄", "또 한 줄", "세 번째 설명", "넷째 줄", body[:64], body[64:128], end])
        self.assertEqual(self.kinds(spaced), ["개인 키"])  # 끝 표시가 있으면 설명 줄이 이어져도 끝까지 본다

    def test_short_key_like_text_is_not_a_key(self):
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        self.assertEqual(self.kinds("(" + begin + " 형식)"), [])
        self.assertEqual(self.kinds(begin + "...\n" + end), [])
        self.assertEqual(self.kinds(begin + "\nMIIEv...\n" + end), [])


if __name__ == "__main__":
    unittest.main()
