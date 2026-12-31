import random
import unittest

from lutrag import md2storage as m


class ConvertTest(unittest.TestCase):
    def test_heading_and_paragraph(self):
        out = m.convert("# 제목\n\n첫 줄\n둘째 줄\n\n## 작은 제목 ##\n")
        self.assertEqual(out, "<h1>제목</h1><p>첫 줄 둘째 줄</p><h2>작은 제목</h2>")

    def test_inline_marks(self):
        out = m.convert("**굵게** *기울임* ~~지움~~ `a<b>` snake_case_name")
        self.assertEqual(
            out,
            "<p><strong>굵게</strong> <em>기울임</em> <s>지움</s> <code>a&lt;b&gt;</code> snake_case_name</p>",
        )

    def test_special_characters_are_escaped(self):
        self.assertEqual(m.convert("a < b && c > d"), "<p>a &lt; b &amp;&amp; c &gt; d</p>")

    def test_code_block_keeps_text_and_language(self):
        out = m.convert("```bash\necho \"<hi>\" && ls\n```\n")
        self.assertIn('<ac:parameter ac:name="language">bash</ac:parameter>', out)
        self.assertIn('<![CDATA[echo "<hi>" && ls]]>', out)

    def test_code_block_unknown_language_has_no_parameter(self):
        out = m.convert("```mermaid\ngraph TD\n```\n")
        self.assertNotIn("ac:parameter", out)
        self.assertIn("graph TD", out)

    def test_code_block_with_cdata_end_is_still_valid(self):
        out = m.convert("```\na ]]> b\n```\n")
        self.assertTrue(m.is_well_formed(out))
        self.assertIn("a ]]", out)

    def test_heading_inside_code_block_is_not_a_heading(self):
        out = m.convert("```\n# 주석\n```\n")
        self.assertNotIn("<h1>", out)

    def test_table(self):
        out = m.convert("| 이름 | 값 |\n|---|---|\n| `a|b` | 1 \\| 2 |\n| 하나만 |\n")
        self.assertIn("<th>이름</th><th>값</th>", out)
        self.assertIn("<td><code>a|b</code></td><td>1 | 2</td>", out)
        self.assertIn("<td>하나만</td><td><p></p></td>", out)  # 모자란 칸은 빈칸으로 채운다

    def test_nested_list(self):
        out = m.convert("- 가\n  - 나\n  - 다\n- 라\n")
        self.assertEqual(out, "<ul><li><p>가</p><ul><li>나</li><li>다</li></ul></li><li>라</li></ul>")

    def test_ordered_list_and_code_inside_item(self):
        out = m.convert("1. 첫째\n\n   ```sh\n   ls\n   ```\n2. 둘째\n")
        self.assertTrue(out.startswith("<ol><li><p>첫째</p><ac:structured-macro"))
        self.assertIn("<![CDATA[ls]]>", out)
        self.assertTrue(out.endswith("<li>둘째</li></ol>"))

    def test_task_items_become_plain_marks(self):
        out = m.convert("- [x] 끝남\n- [ ] 남음\n")
        self.assertEqual(out, "<ul><li>☑ 끝남</li><li>☐ 남음</li></ul>")

    def test_blockquote_and_rule(self):
        out = m.convert("> 인용 **굵게**\n> 둘째 줄\n\n---\n")
        self.assertEqual(out, "<blockquote><p>인용 <strong>굵게</strong> 둘째 줄</p></blockquote><hr />")

    def test_number_line_in_paragraph_is_not_a_list(self):
        out = m.convert("기준일은\n2026. 12. 31 이다\n")
        self.assertNotIn("<ol>", out)

    def test_html_comment_is_dropped(self):
        self.assertEqual(m.convert("앞\n\n<!-- 숨김\n여러 줄 -->\n\n뒤"), "<p>앞</p><p>뒤</p>")

    def test_line_break_tag(self):
        self.assertEqual(m.convert("가<br>나"), "<p>가<br />나</p>")

    def test_broken_emphasis_falls_back_to_plain_text(self):
        out = m.convert("**굵게 *섞임** 끝*")
        self.assertTrue(m.is_well_formed(out))
        self.assertIn("굵게", out)

    def test_placeholder_characters_from_input_are_removed(self):
        for text in ["\ue0000\ue001 `코드` \ue0000\ue001", "&#xe000;0&#xE001; `x`", "&#57344;1&#57345;",
                     "&#&#xe000;xe000;0&#&#xe001;xe001; `x`", "[`a` &#xe000;0&#xe001;](docs/a.md)",
                     "`\ue0000\ue001`", "**\ue0005\ue001**"]:
            out = m.convert(text)
            self.assertTrue(m.is_well_formed(out), repr(text))
            self.assertNotIn("\ue000", out)
            self.assertNotIn("\ue001", out)

    def test_output_is_always_well_formed(self):
        rnd = random.Random(7)
        pieces = ["*", "**", "_", "`", "``", "[", "]", "(", ")", "<", ">", "&", "|", "#", "- ", "1. ", "> ",
                  "\n", "\n\n", "```", "~~", "!", "글자", "a", " ", "<br>", "<a href='x'>", "</a>", "---", "]]>",
                  "\ue000", "\ue001", "0", "7", "&#xe000;", "&#57345;"]
        for _ in range(400):
            text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 60)))
            self.assertTrue(m.is_well_formed(m.convert(text)), repr(text))


class LinkTest(unittest.TestCase):
    def test_outside_link(self):
        self.assertEqual(m.convert("[글](https://a.io/x?y=1&z=2)"), '<p><a href="https://a.io/x?y=1&amp;z=2">글</a></p>')

    def test_bare_url_becomes_link(self):
        out = m.convert("주소 https://a.io/x.")
        self.assertEqual(out, '<p>주소 <a href="https://a.io/x">https://a.io/x</a>.</p>')

    def test_anchor_link_keeps_only_text(self):
        self.assertEqual(m.convert("[위로](#top)"), "<p>위로</p>")

    def test_repo_link_without_resolver_keeps_path(self):
        self.assertEqual(m.convert("[기능](docs/F.md)"), "<p>기능 (<code>docs/F.md</code>)</p>")

    def test_repo_link_to_page(self):
        out = m.convert("[기능 `문서`](docs/F.md#a)", link=lambda t: ("page", "repo › " + t))
        self.assertIn('<ri:page ri:content-title="repo › docs/F.md" />', out)
        self.assertIn("<![CDATA[기능 문서]]>", out)
        self.assertTrue(m.is_well_formed(out))

    def test_repo_link_to_url(self):
        out = m.convert("[코드](src/A.java)", link=lambda t: ("url", "https://git/x/" + t))
        self.assertEqual(out, '<p><a href="https://git/x/src/A.java">코드</a></p>')

    def test_resolver_error_does_not_break_conversion(self):
        def boom(_):
            raise ValueError("x")
        self.assertEqual(m.convert("[가](a.md)", link=boom), "<p>가 (<code>a.md</code>)</p>")

    def test_badge_image_is_dropped_and_other_image_becomes_text(self):
        self.assertEqual(m.convert("![build](https://img.shields.io/badge/a-b-green)"), "")
        out = m.convert("![구조도](docs/a.png)")
        self.assertEqual(out, "<p>[그림: 구조도] (<code>docs/a.png</code>)</p>")

    def test_resolver_is_cleared_after_convert(self):
        m.convert("[가](a.md)", link=lambda t: ("page", "T"))
        self.assertEqual(m.convert("[가](a.md)"), "<p>가 (<code>a.md</code>)</p>")


class HelperTest(unittest.TestCase):
    def test_plain_text(self):
        self.assertEqual(m.plain_text("**레벨업 탑** (`towerservice`, [문서](a.md))"), "레벨업 탑 (towerservice, 문서)")

    def test_well_formed_rejects_declarations(self):
        self.assertFalse(m.is_well_formed("<!DOCTYPE a><p>x</p>"))
        self.assertFalse(m.is_well_formed("<p>x"))


if __name__ == "__main__":
    unittest.main()
