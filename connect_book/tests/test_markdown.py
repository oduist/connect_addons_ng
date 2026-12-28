# -*- coding: utf-8 -*-
from odoo.tests.common import BaseCase
from odoo.tests import tagged

from odoo.addons.connect_book.models.markdown import md_to_html


@tagged("post_install", "-at_install", "connect_book")
class TestMarkdown(BaseCase):
    def test_heading_and_paragraph(self):
        html = md_to_html("# Title\n\nHello world\n")
        self.assertIn('<h1 id="title">Title</h1>', html)
        self.assertIn("<p>Hello world</p>", html)

    def test_unordered_list(self):
        html = md_to_html("- one\n- two\n")
        self.assertIn("<ul>", html)
        self.assertEqual(html.count("<li>"), 2)

    def test_fenced_code_block_is_not_interpreted(self):
        html = md_to_html("```python\n# not a heading\n```\n")
        self.assertIn("<pre>", html)
        self.assertNotIn("<h1>", html)

    def test_table(self):
        html = md_to_html("| a | b |\n| --- | --- |\n| 1 | 2 |\n")
        self.assertIn("<table>", html)
        self.assertIn("<th>", html)

    def test_html_is_escaped(self):
        html = md_to_html("<script>alert(1)</script>\n")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_javascript_url_is_neutralised(self):
        html = md_to_html("[click](javascript:alert(1))\n")
        self.assertNotIn("javascript:", html)
        self.assertIn('href="#"', html)

    def test_https_url_is_kept(self):
        html = md_to_html("[docs](https://oduist.com/docs)\n")
        self.assertIn('href="https://oduist.com/docs"', html)

    def test_list_switches_from_unordered_to_ordered_at_same_indent(self):
        html = md_to_html("- a\n- b\n1. c\n2. d\n")
        for item in ("a", "b", "c", "d"):
            self.assertIn("<li>%s</li>" % item, html)
        self.assertIn("<ul>", html)
        self.assertIn("<ol>", html)

    def test_list_switches_from_ordered_to_unordered_at_same_indent(self):
        html = md_to_html("1. a\n2. b\n- c\n- d\n")
        for item in ("a", "b", "c", "d"):
            self.assertIn("<li>%s</li>" % item, html)
        self.assertIn("<ol>", html)
        self.assertIn("<ul>", html)

    def test_nested_list_is_not_broken_by_the_kind_switch_fix(self):
        html = md_to_html("- a\n  - b\n  - c\n- d\n")
        # "a" is followed by a nested <ul>, not a closing </li>, so match on
        # its text boundaries rather than assuming an immediate </li>.
        self.assertIn(">a<", html)
        self.assertIn("<li>b</li>", html)
        self.assertIn("<li>c</li>", html)
        self.assertIn("<li>d</li>", html)
        self.assertEqual(html.count("<ul>"), 2)

    def test_blank_lines_between_items_keep_one_list(self):
        # The documentation writes its procedures this way. Splitting here
        # would restart an ordered list at 1 on every step.
        html = md_to_html("1. one\n\n2. two\n\n3. three\n")
        self.assertEqual(html.count("<ol>"), 1)
        self.assertEqual(html.count("<li>"), 3)

    def test_indented_code_block_stays_inside_its_item(self):
        html = md_to_html(
            "1. Install it:\n"
            "\n"
            "    ```bash\n"
            "    pip install odoo\n"
            "    ```\n"
            "\n"
            "2. Restart.\n"
        )
        self.assertEqual(html.count("<ol>"), 1)
        self.assertIn("<pre><code", html)
        # Dedented by one level, so the snippet is not shown indented.
        self.assertIn(">pip install odoo<", html)
        self.assertIn("</pre></li>", html)

    def test_list_ends_at_a_following_paragraph(self):
        html = md_to_html("- a\n\n- b\n\nSomething else.\n")
        self.assertEqual(html.count("<ul>"), 1)
        self.assertTrue(html.rstrip().endswith("<p>Something else.</p>"))

    def test_list_ends_at_an_unindented_block_construct(self):
        for tail, marker in (("```\ncode\n```\n", "<pre>"), ("## Next\n", "<h2")):
            html = md_to_html("- a\n" + tail)
            self.assertIn("<ul><li>a</li></ul>", html)
            self.assertIn(marker, html)

    def test_single_line_item_stays_tight(self):
        html = md_to_html("- plain\n")
        self.assertIn("<li>plain</li>", html)
        self.assertNotIn("<p>plain</p>", html)

    # -- Shared extensions -------------------------------------------------

    def test_admonition_with_title(self):
        html = md_to_html('!!! warning "Careful"\n    Do not do this.\n')
        self.assertIn("o_book_admonition_warning", html)
        self.assertIn(
            '<p class="o_book_admonition_title">Careful</p>', html
        )
        self.assertIn("<p>Do not do this.</p>", html)

    def test_admonition_without_title_uses_the_kind(self):
        html = md_to_html("!!! note\n    Just so you know.\n")
        self.assertIn('<p class="o_book_admonition_title">Note</p>', html)

    def test_admonition_body_is_rendered_as_markdown(self):
        html = md_to_html(
            '!!! info "Scope"\n'
            "    Only **customer** invoices:\n"
            "\n"
            "    - posted\n"
            "    - unpaid\n"
        )
        self.assertIn("<strong>customer</strong>", html)
        self.assertIn("<li>posted</li>", html)
        self.assertIn("<li>unpaid</li>", html)

    def test_admonition_ends_at_the_next_unindented_line(self):
        html = md_to_html("!!! note\n    Inside.\n\nOutside.\n")
        self.assertIn("<p>Inside.</p></div>", html)
        self.assertTrue(html.rstrip().endswith("<p>Outside.</p>"))

    def test_unknown_admonition_kind_falls_back_to_note(self):
        html = md_to_html('!!! quote "Someone"\n    Words.\n')
        self.assertIn("o_book_admonition_note", html)

    def test_content_tabs_are_grouped(self):
        html = md_to_html(
            '=== "Twilio"\n'
            "    Use `/twilio/webhook`.\n"
            "\n"
            '=== "Telnyx"\n'
            "    Use `/telnyx/webhook`.\n"
        )
        self.assertEqual(html.count('<div class="o_book_tabs">'), 1)
        self.assertEqual(html.count('<div class="o_book_tab">'), 2)
        self.assertIn('<p class="o_book_tab_label">Twilio</p>', html)
        self.assertIn("<code>/telnyx/webhook</code>", html)

    def test_content_tabs_stop_at_following_content(self):
        html = md_to_html('=== "One"\n    First.\n\nAfter the tabs.\n')
        self.assertIn("</div></div>", html)
        self.assertTrue(html.rstrip().endswith("<p>After the tabs.</p>"))

    def test_escaped_pipe_in_table(self):
        result = md_to_html("| Route | Strip |\n| --- | --- |\n| " + chr(96) + r"112\|911" + chr(96) + " | 0 |")
        self.assertIn("<code>112|911</code>", result)
        self.assertEqual(result.count("<td>"), 2)

    def test_backslash_escapes_are_literal(self):
        self.assertIn("<strong>*43</strong>", md_to_html(r"Dial **\*43**."))
        self.assertIn("<code>\\*</code>", md_to_html(r"`\*`"))
        self.assertIn('href="#"', md_to_html(r"[x](javascript\:alert)"))

    def test_url_asterisks_are_not_emphasis(self):
        html = md_to_html("[a](https://example.org/*b*)")
        self.assertIn('href="https://example.org/*b*"', html)

    def test_keyboard_keys(self):
        self.assertIn("<kbd>Enter</kbd>", md_to_html("Press <kbd>Enter</kbd>."))
        self.assertIn("<code>&lt;kbd&gt;</code>", md_to_html("`<kbd>`"))

    def test_character_references_are_decoded(self):
        self.assertEqual(md_to_html("Call from &lt;caller&gt; &amp; co &#8212; x"),
                         "<p>Call from &lt;caller&gt; &amp; co — x</p>")
        self.assertIn("<code>&amp;lt;</code>", md_to_html("`&lt;`"))
        html = md_to_html("&lt;script&gt;alert(1)&lt;/script&gt; &lt;kbd&gt;x&lt;/kbd&gt;")
        self.assertNotIn("<script", html)
        self.assertNotIn("<kbd", html)
        self.assertIn('href="https://example.org/?a=1&amp;b=2"',
                      md_to_html("[a](https://example.org/?a=1&amp;b=2)"))

    def test_disguised_script_urls_are_neutralised(self):
        for url in ("java&Tab;script:x", "javascript&#58;x", "&#1;javascript:x", "\x01javascript:x"):
            self.assertIn('href="#"', md_to_html("[a](%s)" % url), url)

    def test_heading_keeps_an_attached_hash(self):
        self.assertIn(">C#</h2>", md_to_html("## C#"))
        self.assertIn(">Title</h2>", md_to_html("## Title ##"))

    def test_nested_content_keeps_relative_indentation(self):
        html = md_to_html("- a\n  - b\n    - c\n")
        self.assertEqual(html.count("<ul>"), 3)
        html = md_to_html("- a\n\n  ```yaml\n  x:\n    y: 1\n  ```\n")
        self.assertIn("x:\n  y: 1</code>", html)
        self.assertIn(">code</code>", md_to_html("- a\n\n\t```\n\tcode\n\t```\n"))

    def test_resumed_ordered_list_keeps_its_number(self):
        self.assertIn('<ol start="4"><li>four</li></ol>', md_to_html("4. four\n"))

    def test_quote_ends_a_list(self):
        self.assertIn("</ul>\n<blockquote>", md_to_html("- a\n> quote\n"))

    def test_fence_length_and_options(self):
        html = md_to_html("````md\n```\nx\n```\n````\nAfter\n")
        self.assertEqual(html.count("<pre>"), 1)
        self.assertIn("<p>After</p>", html)
        html = md_to_html('```yaml title="a.yml"\nx: 1\n```\nAfter\n')
        self.assertIn('class="language-yaml">x: 1</code>', html)
        self.assertIn("<p>After</p>", html)

    def test_detached_asterisks_are_not_emphasis(self):
        for text in ("Dial *43 or *44 now.", "Dial *43/*44 now.", "2 * 3 * 4"):
            self.assertEqual(md_to_html(text), "<p>%s</p>" % text)
        self.assertEqual(md_to_html("a *b*, *c d*."), "<p>a <em>b</em>, <em>c d</em>.</p>")

    def test_italic_inside_bold(self):
        self.assertIn("<strong>a <em>b</em> c</strong>", md_to_html("**a *b* c**"))
        self.assertIn("<strong><em>a</em></strong>", md_to_html("***a***"))
        self.assertIn("<em>a <strong>b</strong> c</em>", md_to_html("*a **b** c*"))

    def test_wrapped_number_does_not_start_a_list(self):
        self.assertEqual(md_to_html("Released in\n2026. Next."), "<p>Released in 2026. Next.</p>")
        self.assertIn("<ol><li>one</li></ol>", md_to_html("Steps:\n1. one"))

    def test_code_in_a_list_keeps_blank_lines(self):
        self.assertIn("x\n\n\ny</code>", md_to_html("- a\n\n  ```\n  x\n\n\n  y\n  ```\n"))

    def test_link_target_with_parentheses(self):
        self.assertIn('href="https://example.org/SIP_(protocol)"',
                      md_to_html("[a](https://example.org/SIP_(protocol))"))
