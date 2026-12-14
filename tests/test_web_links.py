"""验证缺协议网页链接可打开，旧缓存回源，真实附件和代码示例不被误改。"""
import unittest

from scripts.export_search_results import markdown_attachments_complete
from scripts.restructure_obsidian_vault import rewrite_markdown_link_targets
from scripts.sync_to_obsidian import enml_to_markdown, html_to_md
from scripts.web_links import normalize_web_href, normalize_web_links_in_html
from tests.support import workspace_temp_dir
from tests.test_export_multi_domain import FakeNoteStore, full_note, metadata
from tests.test_incremental_export import run


class WebLinkTests(unittest.TestCase):
    def test_qualified_websites_and_protocol_relative_links(self):
        for raw, expected in (
            ("base.org/names/", "https://base.org/names/"),
            ("EXAMPLE.COM/a?x=1&y=2#part", "https://EXAMPLE.COM/a?x=1&y=2#part"),
            ("//example.org/a", "https://example.org/a"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_web_href(raw), expected)
                self.assertEqual(normalize_web_href(expected), expected)

    def test_local_paths_schemes_and_ambiguous_domains_remain_unchanged(self):
        for raw in (
            "../_attachments/a.pdf", "images/a.png", "/absolute/file", "#part",
            "notes.md/chapter", "example.org", "https://example.org/a", "mailto:a@example.org",
            "javascript:alert(1)", "example.org@other.com/a", "base.org:99999/a",
            "-invalid.org/a", "example.invalid/a", "C:/docs/a.pdf",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_web_href(raw), raw)

    def test_html_normalization_preserves_markup_and_code(self):
        content = (
            "<en-note>\r\n<a class='x' href='base.org/names/?x=1&amp;y=2'>链接</a>\n"
            '<pre><code><a href="base.org/names/">代码</a></code></pre>'
            '<a data-href="base.org/names/" href="../_attachments/a.pdf">附件</a>'
            '&lt;a href="base.org/names/"&gt;文字&lt;/a&gt;</en-note>'
        )
        expected = content.replace(
            "href='base.org/names/?x=1&amp;y=2'",
            'href="https://base.org/names/?x=1&amp;y=2"', 1,
        )
        self.assertEqual(normalize_web_links_in_html(content), expected)
        self.assertEqual(normalize_web_links_in_html(expected), expected)

    def test_both_conversion_routes_normalize_real_anchor(self):
        content = '<en-note><a href="base.org/names/">BaseName</a></en-note>'
        for markdown in (enml_to_markdown(content), html_to_md(content, {})):
            self.assertEqual(markdown, "[BaseName](https://base.org/names/)")

    def test_literal_markdown_saved_as_enml_text_is_normalized(self):
        content = '<en-note>域名系统，在 [BaseName](base.org/names/) 注册。</en-note>'
        for markdown in (enml_to_markdown(content), html_to_md(content, {})):
            self.assertIn("[BaseName](https://base.org/names/)", markdown)

    def test_literal_markdown_source_and_bad_cache_are_both_repaired(self):
        with workspace_temp_dir() as vault:
            item = metadata("literal", "AI 文字链接", 1780000000000)
            store = FakeNoteStore({"AI": [item]}, {
                "literal": full_note(item, '<en-note>正文 [BaseName](base.org/names/)</en-note>'),
            })
            self.assertTrue(run(vault, store)["ok"])
            note = next((vault / "30_精选资料").rglob("AI 文字链接.md"))
            self.assertIn("[BaseName](https://base.org/names/)", note.read_text("utf8"))
            note.write_text(note.read_text("utf8").replace("https://base.org/", "base.org/"), "utf8")
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(report["materialization"]["written"], 1)
            self.assertTrue(markdown_attachments_complete(note))

    def test_markdown_rewrite_preserves_offsets_titles_images_and_code(self):
        source = (
            "```markdown\r\n[示例](base.org/names/)\r\n```\r\n"
            '正文 [外链](<base.org/names/?x=(a)> "标题")，'
            "`[行内代码](base.org/names/)`\n"
            "![图片](base.org/names/) [本地](../_attachments/file.pdf)\n"
            "    [缩进代码](base.org/names/)\n"
            "[后续链接](example.com/page)\n"
        )
        expected = source.replace(
            '<base.org/names/?x=(a)>', '<https://base.org/names/?x=(a)>',
        ).replace('(example.com/page)', '(https://example.com/page)')
        self.assertEqual(rewrite_markdown_link_targets(source, normalize_web_href), expected)
        self.assertEqual(rewrite_markdown_link_targets(expected, normalize_web_href), expected)

    def test_url_contents_are_not_parsed_as_overlapping_markdown_links(self):
        source = (
            "![图片](base.org/image?ref=[参数](example.com/a))\n"
            "[外链](base.org/names/?ref=[参数](example.com/a))"
        )
        expected = source.replace("[外链](base.org/", "[外链](https://base.org/")
        self.assertEqual(rewrite_markdown_link_targets(source, normalize_web_href), expected)

    def test_existing_bad_link_requires_rematerialization(self):
        with workspace_temp_dir() as vault:
            item = metadata("website", "AI 网站", 1780000000000)
            store = FakeNoteStore({"AI": [item]}, {
                "website": full_note(item, '<en-note><a href="base.org/names/">BaseName</a></en-note>'),
            })
            self.assertTrue(run(vault, store)["ok"])
            note = next((vault / "30_精选资料").rglob("AI 网站.md"))
            note.write_text(note.read_text("utf8").replace("https://base.org/", "base.org/"), "utf8")
            self.assertFalse(markdown_attachments_complete(note))
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(report["materialization"]["written"], 1)
            self.assertIn("[BaseName](https://base.org/names/)", note.read_text("utf8"))

    def test_real_missing_attachment_is_still_rejected_and_code_is_ignored(self):
        with workspace_temp_dir() as vault:
            note = vault / "example.md"
            note.write_text("[PDF](../_attachments/missing.pdf)\n", "utf8")
            self.assertFalse(markdown_attachments_complete(note))
            note.write_text("```markdown\n[示例](base.org/names/)\n```\n", "utf8")
            self.assertTrue(markdown_attachments_complete(note))
