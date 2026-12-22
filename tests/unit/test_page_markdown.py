"""Whole-page Markdown, and a fit_markdown that is never near-empty."""

import lxml.html

from omniscrape.client import build_scrape_result
from omniscrape.content.page import page_markdown
from omniscrape.models import FetchResult

URL = "https://shop.test/"


def scrape(html: str):
    return build_scrape_result(FetchResult(url=URL, status_code=200, html=html))


def grid(n: int = 30) -> str:
    cards = "".join(f'<div class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3><a href="/p/{i}">Grid product {i:02d} name</a></h3>'
                    f'<span class="price">${i + 5}.00</span></div>' for i in range(n))
    nav = "".join(f'<li><a href="/c/{i}">Category {i}</a></li>' for i in range(12))
    return (f'<html><head><title>Shop</title></head><body><header><nav><ul>{nav}</ul></nav></header>'
            f'<main><div class="results">{cards}</div></main><footer><a href="/about">About the shop</a></footer></body></html>')


def test_markdown_is_the_whole_page_without_navigation_and_footer():
    page = scrape(grid())
    assert all(f"Grid product {i:02d} name" in page.markdown for i in range(30))
    assert "Category 3" not in page.markdown and "About the shop" not in page.markdown


def test_listing_pages_keep_their_items_in_fit_markdown():
    page = scrape(grid())
    assert page.metadata["fit_method"] == "listing"
    assert all(f"Grid product {i:02d} name" in page.fit_markdown for i in range(30))
    assert page.fit_markdown.startswith("# Shop")


def test_an_article_keeps_main_content_as_fit_markdown_and_the_page_as_markdown():
    para = "".join(f"<p>Paragraph {i}: the committee met on Tuesday and approved the budget after a long and careful debate.</p>" for i in range(14))
    html = (f"<html><head><title>News</title></head><body><nav><a href='/a'>Home page</a></nav><article><h1>Budget approved</h1>{para}</article>"
            f"<footer>Copyright holders</footer></body></html>")
    page = scrape(html)
    assert page.metadata["fit_method"] == "main"
    assert "Paragraph 7" in page.fit_markdown and "Home page" not in page.fit_markdown
    assert "Paragraph 7" in page.markdown and "Copyright holders" not in page.markdown


def test_page_markdown_keeps_asides_and_tab_panels_and_never_modifies_its_input():
    html = ('<html><body><nav>Skip nav links</nav><aside>Specs aside text</aside>'
            '<div role="tabpanel" hidden>Hidden tab description</div><dialog>Cookie banner text</dialog><p>Body text</p></body></html>')
    root = lxml.html.fromstring(html)
    before = lxml.html.tostring(root)
    md = page_markdown(root, URL)
    assert "Specs aside text" in md and "Hidden tab description" in md and "Body text" in md
    assert "Skip nav links" not in md and "Cookie banner text" not in md
    assert lxml.html.tostring(root) == before
    assert "Body text" in page_markdown(html, URL)


# ----------------------------------------------------------------------------------------- review fixes (Phase 2)
from omniscrape.client import _choose_fit, _text_chars  # noqa: E402

ARTICLE = "".join(f"<p>Paragraph {i}: the committee met on Tuesday and approved the budget after a long and careful debate "
                  f"about schools, roads and the winter plan for the whole city and its surrounding villages.</p>" for i in range(10))


def related_cards(n: int = 24) -> str:
    return "".join(f'<div class="story"><a href="/s/{i}"><img src="/s{i}.jpg"></a><h3><a href="/s/{i}">Related story headline {i:02d}</a></h3>'
                   f'<p>Short blurb for related story number {i}.</p></div>' for i in range(n))


def test_an_article_with_a_related_stories_grid_keeps_the_article_and_adds_the_list():
    page = scrape(f"<html><head><title>News</title></head><body><article><h1>Budget approved</h1>{ARTICLE}</article>"
                  f'<section class="related"><h2>More stories</h2>{related_cards()}</section></body></html>')
    assert page.metadata["fit_method"] == "main+listing"
    assert "Paragraph 7" in page.fit_markdown and "Related story headline 11" in page.fit_markdown


def test_a_product_with_a_description_and_related_microdata_products_keeps_the_description():
    related = "".join(f'<div itemscope itemtype="https://schema.org/Product"><a itemprop="url" href="/k/{i}"><span itemprop="name">Related kettle {i}</span></a>'
                      f'<span itemprop="offers" itemscope itemtype="https://schema.org/Offer"><meta itemprop="price" content="{20 + i}.00">$ {20 + i}.00</span></div>' for i in range(6))
    desc = "".join(f"<p>Description sentence {i}: this stainless kettle boils a full litre in ninety seconds and switches itself off.</p>" for i in range(6))
    page = scrape(f'<html><head><title>Kettle</title></head><body><div itemscope itemtype="https://schema.org/Product"><h1 itemprop="name">Steel kettle</h1>'
                  f'<div itemprop="description">{desc}</div><span itemprop="offers" itemscope itemtype="https://schema.org/Offer"><meta itemprop="price" content="39.00"></span></div>'
                  f'<section><h2>Customers also viewed</h2>{related}</section></body></html>')
    assert "Description sentence 3" in page.fit_markdown


def test_a_long_comment_section_does_not_replace_an_intact_article_with_the_whole_page():
    comments = "".join(f'<div class="comment"><b>user{i}</b><p>I think the committee got this one right, and I said so in my reply number {i} as well.</p></div>' for i in range(120))
    page = scrape(f"<html><head><title>News</title></head><body><article><h1>Budget approved</h1>{ARTICLE}</article><div id='comments'>{comments}</div></body></html>")
    assert page.metadata["fit_method"] == "main"
    assert len(page.fit_markdown) < 1.5 * len(ARTICLE) and "user77" not in page.fit_markdown
    assert "user77" in page.markdown


def test_choose_fit_branches():
    page_md = "word " * 2000                                  # a long page: 10,000 characters
    root = lxml.html.fromstring("<html><body><p>x</p></body></html>")
    assert _choose_fit(root, URL, "T", "# T\n\nTiny.", page_md, "other")[1] == "page"
    assert _choose_fit(root, URL, "T", "# T\n\n" + "real content " * 80, page_md, "other")[1] == "main"     # 600+ chars: kept
    assert _choose_fit(root, URL, "T", "# T\n\nShort.", "short page", "other")[1] == "main"                  # short page: whole page anyway
    assert _choose_fit(root, URL, "T", "# T", page_md, "listing")[1] == "page"                               # no records: falls through
    image_page = "![alt text](https://x.test/a.jpg) " + "word " * 2000
    assert "![alt" not in _choose_fit(root, URL, "T", "# T", image_page, "other")[0]                         # images dropped like main/listing


def test_text_chars_counts_what_a_reader_sees():
    assert _text_chars("| a | b |\n| --- | --- |\n| c | d |") == len("a b c d")
    assert _text_chars("- [Home](https://x.test/h)\n- **Bold** ![img](https://x.test/i.jpg) text") == len("Home Bold text")


def test_cards_straight_under_body_and_hidden_quick_views_do_not_leak_into_the_list():
    cards = "".join(f'<li class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Card product {i:02d}</h3><span class="price">${i + 3}.00</span>'
                    f'<div hidden>Quick view panel {i}</div><span aria-hidden="true">Hidden label {i}</span></li>' for i in range(12))
    page = scrape(f'<html><head><title>S</title></head><body><nav>{"".join(f"<a href=/c/{i}>Navcat {i}</a>" for i in range(30))}</nav><ul>{cards}</ul>'
                  f'<footer>Footer legal text</footer></body></html>')
    assert all(f"Card product {i:02d}" in page.fit_markdown for i in range(12))
    assert "Quick view" not in page.fit_markdown and "Hidden label" not in page.fit_markdown
    body_cards = "".join(f'<div class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Body card {i:02d}</h3><span class="price">${i + 3}.00</span></div>' for i in range(12))
    page = scrape(f'<html><head><title>S</title></head><body><nav>{"".join(f"<a href=/c/{i}>Navcat {i}</a>" for i in range(30))}</nav>{body_cards}'
                  f'<footer>Footer legal text</footer></body></html>')
    assert "Body card 05" in page.fit_markdown and "Navcat" not in page.fit_markdown and "Footer legal" not in page.fit_markdown


def test_footers_inside_articles_and_open_dialogs_are_kept_in_the_page_markdown():
    html = ('<html><body><article><p>Body text of the post.</p><footer>Filed under Gardening, posted by Jane Roe</footer></article>'
            '<article class="comment"><footer><b>commenter42</b></footer></article><dialog open>Size guide table</dialog>'
            '<footer>Site legal footer</footer></body></html>')
    md = page_markdown(html, URL)
    assert "Filed under" in md and "commenter42" in md and "Size guide" in md and "Site legal footer" not in md


def test_every_page_gets_a_known_fit_method_and_degenerate_pages_do_not_raise():
    for html in ("", "<html></html>", "<script>var a=1</script>", "<nav><a href='/x'>x</a></nav><footer>f</footer>", "<div id='app'></div><script src='a.js'></script>"):
        page = scrape(html)
        assert page.metadata["fit_method"] in {"main", "listing", "page", "main+listing"}
    assert scrape("").markdown == "" and scrape("<script>var a=1</script>").markdown == ""
    big = scrape(grid(2000))
    assert big.metadata["fit_method"] == "listing" and len(big.fit_markdown) <= len(big.markdown)


def test_choose_fit_and_the_listing_render_leave_the_tree_untouched():
    from omniscrape.parsers.selector import Selector

    root = Selector(grid(30)).root
    before = lxml.html.tostring(root)
    _choose_fit(root, URL, "Shop", "# Shop\n\nx", "word " * 2000, "listing")
    assert lxml.html.tostring(root) == before


def test_mcp_get_markdown_returns_the_listing_not_a_few_characters(monkeypatch):
    import asyncio

    import omniscrape
    from omniscrape.mcp.server import build_server

    async def fake_fetch(url, **kw):
        return FetchResult(url=url, status_code=200, html=grid(30))

    monkeypatch.setattr(omniscrape, "fetch", fake_fetch)

    async def run():
        from fastmcp import Client

        async with Client(build_server()) as client:
            md = (await client.call_tool("get_markdown", {"url": URL})).content[0].text
            sd = (await client.call_tool("scrape_url", {"url": URL})).content[0].text
        return md, sd

    md, sd = asyncio.run(run())
    assert all(f"Grid product {i:02d} name" in md for i in range(30))
    import json
    data = json.loads(sd)
    assert "markdown" not in data and "Grid product 07 name" in data["fit_markdown"]


def test_cli_get_can_print_the_whole_page_or_the_main_content(capsys):
    from omniscrape.cli.main import _FORMATS, _output_result

    result = scrape(grid(12))
    assert "fit" in _FORMATS
    _output_result(result, "markdown", None, None)
    whole = capsys.readouterr().out
    _output_result(result, "fit", None, None)
    fit = capsys.readouterr().out
    assert "Grid product 05 name" in whole and "Grid product 05 name" in fit and fit.strip() == result.fit_markdown.strip()
    assert whole.strip() == result.markdown.strip()
