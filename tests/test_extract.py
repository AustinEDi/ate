from __future__ import annotations

import pytest

from ate import FetchResult, FetchStatus, extract, extract_result


def md(html: str, url: str = "https://example.com/post") -> str:
    return extract(html, url).markdown


def test_headings_paragraphs_and_inline_formatting():
    html = (
        "<html><body><h1>Hello</h1>"
        "<p>One <strong>bold</strong> and <em>it</em> and <code>x</code>.</p>"
        "<h3>Sub</h3><p>Two</p></body></html>"
    )
    assert md(html) == "# Hello\n\nOne **bold** and *it* and `x`.\n\n### Sub\n\nTwo"


def test_whitespace_entities_and_nbsp_collapse():
    assert md("<p>a   b\n\n c&nbsp;&nbsp;d &amp; e &lt;f&gt;</p>") == "a b c d & e <f>"


def test_br_becomes_line_break():
    assert md("<p>line one<br>line two<br/><br><br>line three</p>") == (
        "line one\nline two\n\nline three"
    )


def test_strips_scripts_styles_and_chrome():
    html = """<html><head><title>T</title><style>p{}</style></head><body>
    <nav><a href="/home">Home</a></nav>
    <script>alert('x')</script><noscript>Enable JS</noscript>
    <header>Site header</header>
    <p>Real content here.</p>
    <aside>Related stuff</aside><footer>Copyright</footer></body></html>"""
    assert md(html) == "Real content here."


def test_hidden_elements_removed():
    html = (
        '<p>shown</p><p hidden>a</p><p aria-hidden="true">b</p>'
        '<p style="display: none">c</p><p style="visibility:hidden">d</p>'
    )
    assert md(html) == "shown"


def test_prefers_main_over_surrounding_page():
    top = "Top banner text that is long enough to matter. " + "filler " * 40
    story = "The real story text. " * 20
    html = (
        f"<body><div>{top}</div><main><h1>Story</h1><p>{story}</p></main>"
        "<div>Bottom links</div></body>"
    )
    out = md(html)
    assert out.startswith("# Story")
    assert "Top banner" not in out and "Bottom links" not in out


def test_single_article_is_the_content():
    body = "Article words go here. " * 20
    html = f"<body><div>Menu menu menu</div><article><h2>A</h2><p>{body}</p></article></body>"
    out = md(html)
    assert out.startswith("## A") and "Menu" not in out


def test_several_articles_render_the_whole_page():
    html = "<body><article><p>First</p></article><article><p>Second</p></article></body>"
    assert md(html) == "First\n\nSecond"


def test_tiny_main_falls_back_to_body():
    filler = "Substantial page text. " * 40
    html = f"<body><p>{filler}</p><main><p>tiny</p></main></body>"
    assert "Substantial page text." in md(html)


def test_class_hints_remove_boilerplate_in_page_mode():
    html = (
        '<div class="site-sidebar">Sidebar junk</div><div id="cookie-banner">Accept cookies</div>'
        "<p>Actual words.</p>"
    )
    assert md(html) == "Actual words."


def test_class_hints_never_wipe_the_whole_page():
    text = "Useful sentence number one. " * 30
    html = f'<div class="has-menu"><p>{text}</p></div>'
    assert "Useful sentence" in md(html)


def test_unordered_and_ordered_and_nested_lists():
    html = (
        "<ul><li>a<ul><li>a1</li><li>a2</li></ul></li><li>b</li></ul>"
        '<ol start="3"><li>x</li><li>y</li></ol>'
    )
    assert md(html) == "- a\n  - a1\n  - a2\n- b\n\n3. x\n4. y"


def test_unclosed_tags_are_tolerated():
    assert md("<ul><li>one<li>two<li>three</ul><p>para one<p>para two") == (
        "- one\n- two\n- three\n\npara one\n\npara two"
    )


def test_links_are_resolved_deduped_and_filtered():
    html = """<p>
    <a href="/about">About</a>
    <a href="https://other.org/x#frag">Other</a>
    <a href="/about">About again</a>
    <a href="#top">Top</a>
    <a href="javascript:void(0)">JS</a>
    <a href="mailto:a@b.c">Mail</a>
    <a href="https://example.com/post">Self</a>
    </p>"""
    page = extract(html, "https://example.com/post")
    assert [(link.text, link.url) for link in page.links] == [
        ("About", "https://example.com/about"),
        ("Other", "https://other.org/x"),
    ]
    assert "[About](https://example.com/about)" in page.markdown
    assert "[Other](https://other.org/x)" in page.markdown
    assert "Top" in page.markdown and "](#top)" not in page.markdown
    assert "JS" in page.markdown and "javascript" not in page.markdown


def test_relative_links_without_base_url_are_plain_text():
    page = extract('<p><a href="/x">X</a></p>', "")
    assert page.markdown == "X" and page.links == []


def test_image_only_link_uses_aria_label():
    page = extract(
        '<a href="/home" aria-label="Home page"><img src="logo.png"></a>', "https://e.com"
    )
    assert page.markdown == "[Home page](https://e.com/home)"


def test_images_keep_alt_text_only():
    assert md('<p><img src="a.png" alt="A chart of sales"><img src="b.png"></p>') == (
        "[Image: A chart of sales]"
    )


def test_table_becomes_markdown_table():
    html = (
        "<table><tr><th>Name</th><th>Qty</th></tr>"
        "<tr><td>a|b</td><td>2</td></tr><tr><td>c</td></tr></table>"
    )
    assert md(html) == "| Name | Qty |\n| --- | --- |\n| a\\|b | 2 |\n| c |  |"


def test_table_rows_keep_document_order_with_thead_tbody_tfoot():
    html = (
        "<table><thead><tr><th>H1</th><th>H2</th></tr></thead>"
        "<tbody><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></tbody>"
        "<tfoot><tr><td>t1</td><td>t2</td></tr></tfoot></table>"
    )
    assert md(html) == ("| H1 | H2 |\n| --- | --- |\n| a | b |\n| c | d |\n| t1 | t2 |")


def test_layout_table_is_flattened():
    html = "<table><tr><td><p>Just text</p></td></tr></table>"
    assert md(html) == "Just text"


def test_layout_table_around_data_table_keeps_the_inner_table():
    html = "<table><tr><td><table><tr><td>x</td><td>y</td></tr></table></td><td>z</td></tr></table>"
    assert md(html) == "| x | y |\n| --- | --- |\n\nz"


def test_pre_becomes_fenced_code_with_language():
    html = '<pre><code class="language-python">def f():\n    return 1\n</code></pre>'
    assert md(html) == "```python\ndef f():\n    return 1\n```"


def test_pre_containing_backtick_fence_uses_tildes():
    assert md("<pre>a ``` b</pre>") == "~~~~\na ``` b\n~~~~"


def test_blockquote():
    assert md("<blockquote><p>wise</p><p>words</p></blockquote>") == "> wise\n>\n> words"


def test_definition_list_and_hr():
    assert md("<dl><dt>Term</dt><dd>Meaning</dd></dl><hr><p>after</p>") == (
        "**Term**\n\nMeaning\n\n---\n\nafter"
    )


def test_duplicate_adjacent_blocks_collapse():
    assert md("<p>Same</p><p>Same</p><p>Other</p>") == "Same\n\nOther"


def test_metadata_fields():
    html = """<html lang="en"><head>
    <title>Plain title</title>
    <meta property="og:title" content="OG title">
    <meta name="description" content="A summary">
    <meta name="author" content="Jane Roe">
    <meta property="article:published_time" content="2026-12-01T10:00:00Z">
    <meta property="og:site_name" content="The Site">
    <link rel="canonical" href="/canon">
    </head><body><p>Hi</p></body></html>"""
    page = extract(html, "https://example.com/a")
    assert page.title == "OG title"
    assert page.description == "A summary"
    assert page.author == "Jane Roe"
    assert page.published == "2026-12-01T10:00:00Z"
    assert page.language == "en"
    assert page.site_name == "The Site"
    assert page.canonical_url == "https://example.com/canon"


def test_title_falls_back_to_title_tag_then_h1():
    assert extract("<html><head><title> My  page </title></head><body>x</body></html>").title == (
        "My page"
    )
    assert extract("<body><h1>Only heading</h1><p>x</p></body>").title == "Only heading"


def test_published_falls_back_to_time_element():
    html = '<article><time datetime="2026-11-30">Nov 30</time><p>Body</p></article>'
    assert extract(html).published == "2026-11-30"


def test_word_count():
    assert extract("<p>one two three</p>").word_count == 3


@pytest.mark.parametrize(
    "html",
    [
        "",
        "   ",
        "not html at all",
        "<div><p>unterminated <b>bold <i>both",
        "</div></p></span>stray ends",
        "<table><tr><td>a<td>b<tr><td>c",
        "<<<>>><a href=>x</a>",
        '<a href="http://[bad">x</a>',
    ],
)
def test_malformed_html_never_raises(html):
    page = extract(html, "https://example.com")
    assert isinstance(page.markdown, str)


def test_javascript_shell_has_no_text():
    html = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    page = extract(html)
    assert page.markdown == "" and page.word_count == 0


def test_absurdly_deep_nesting_falls_back_to_plain_text():
    html = "<div>" * 3000 + "deep text" + "</div>" * 3000
    assert "deep text" in extract(html).markdown


def _result(body: str, content_type: str = "text/html", **kw) -> FetchResult:
    return FetchResult(
        url="https://example.com/p",
        status=kw.pop("status", FetchStatus.OK),
        tier="http",
        body=body,
        content_type=content_type,
        **kw,
    )


def test_extract_result_html():
    page = extract_result(_result("<h1>Hi</h1>"))
    assert page is not None and page.markdown == "# Hi"


def test_extract_result_uses_final_url_for_links():
    r = _result('<a href="/x">X</a>', final_url="https://moved.example.org/dir/")
    page = extract_result(r)
    assert page is not None and page.links[0].url == "https://moved.example.org/x"


def test_extract_result_plain_text_passes_through():
    page = extract_result(_result("  just text  ", "text/plain"))
    assert page is not None and page.markdown == "just text" and page.word_count == 2


def test_extract_result_sniffs_html_without_content_type():
    page = extract_result(_result("<html><body><p>sniffed</p></body></html>", ""))
    assert page is not None and page.markdown == "sniffed"


@pytest.mark.parametrize("status", [FetchStatus.BLOCKED, FetchStatus.EMPTY, FetchStatus.ERROR])
def test_extract_result_none_when_fetch_failed(status):
    assert extract_result(_result("<p>x</p>", status=status)) is None


def test_to_dict_is_json_friendly():
    import json

    data = extract('<p><a href="https://a.com/x">x</a></p>').to_dict()
    assert data["links"] == [{"text": "x", "url": "https://a.com/x"}]
    json.dumps(data)


def test_image_and_media_links_are_not_listed():
    html = (
        "<html><body><main><p>Read the "
        "<a href='/report.pdf'>report</a>, see the <a href='/photo.JPG'>photo</a>, "
        "the <a href='/clip.mp4'>clip</a> or the <a href='/about'>about page</a>."
        "</p></main></body></html>"
    )
    page = extract(html, "https://example.com/")
    assert [link.url for link in page.links] == [
        "https://example.com/report.pdf",
        "https://example.com/about",
    ]
