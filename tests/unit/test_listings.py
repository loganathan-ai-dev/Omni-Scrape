"""Listing extraction: records are found in the DOM without navigation, sponsored cards or chrome; structured data is
trusted only when it covers the page's list; multi-row records, rows of cards and quote pages are handled."""

import json
import time

import lxml.html
import pytest

from omniscrape import extract_listings
from omniscrape.parsers.density import DensityAnalyzer

BASE = "https://shop.test/"


def page(body: str, head: str = "") -> str:
    return f"<!DOCTYPE html><html><head><title>t</title>{head}</head><body>{body}</body></html>"


def card(i: int, price: str = "$%d.00", cls: str = "card") -> str:
    return (f'<div class="{cls}"><a href="/p/{i}"><img src="/img/{i}.jpg"></a><h3><a href="/p/{i}">Product number {i}</a></h3>'
            f'<span class="price">{price % (i + 10) if "%d" in price else price}</span></div>')


def nav_links(n: int, prefix: str = "Menu") -> str:
    return "".join(f'<li><a href="/c/{i}">{prefix} {i}</a><span class="badge">new</span></li>' for i in range(n))


def link_lists(n_lists: int, n_links: int) -> str:
    return "".join(f"<ul>{nav_links(n_links)}</ul>" for _ in range(n_lists))


def sponsored_strip() -> str:
    pick = '<div class="sp"><a href="/sp/{i}"><img src="/s{i}.jpg">Sponsored pick {i}</a></div>'
    return "".join(pick.format(i=i) for i in range(4))


def test_navigation_footer_sidebar_and_sponsored_strip_are_not_items():
    body = (f'<header><ul class="nav">{nav_links(14)}</ul><div class="mega">{link_lists(3, 9)}</div></header>'
            f'<div class="sp-strip">{sponsored_strip()}</div>'
            f'<aside class="filters"><ul>{nav_links(12, "Filter")}</ul></aside>'
            f'<main><div class="results">{"".join(card(i) for i in range(24))}</div></main>'
            f'<footer>{link_lists(4, 7)}</footer>')
    items = extract_listings(page(body), BASE)
    assert [i["title"] for i in items] == [f"Product number {i}" for i in range(24)]
    assert items[0] == {"title": "Product number 0", "url": "https://shop.test/p/0", "price": 10.0, "currency": "USD",
                        "image": "https://shop.test/img/0.jpg"}


def test_hacker_news_style_three_row_records_give_one_item_each():
    rows = "".join(
        f'<tr class="athing" id="{i}"><td class="title"><span class="rank">{i + 1}.</span></td>'
        f'<td class="votelinks"><a href="vote?id={i}"><div class="votearrow"></div></a></td>'
        f'<td class="title"><span class="titleline"><a href="https://site{i}.example/story">Story headline number {i}</a>'
        f'<span class="sitebit"> (<a href="from?site=site{i}.example">site{i}.example</a>)</span></span></td></tr>'
        f'<tr><td colspan="2"></td><td class="subtext"><span class="score">{i + 5} points</span> by <a href="user?id=u{i}">u{i}</a> '
        f'<a href="item?id={i}">{i} comments</a></td></tr><tr class="spacer" style="height:5px"></tr>' for i in range(30))
    html = page(f'<table id="hnmain"><tr><td><b>News</b> <a href="/new">new</a> | <a href="/past">past</a> | <a href="/ask">ask</a></td></tr>'
                f'<tr><td><table class="itemlist">{rows}<tr class="morespace"></tr><tr><td><a class="morelink" href="?p=2">More</a></td></tr></table></td></tr></table>')
    items = extract_listings(html, "https://news.test/")
    assert len(items) == 30
    assert items[3] == {"title": "Story headline number 3", "url": "https://site3.example/story"}


def test_a_json_ld_list_of_four_featured_items_does_not_replace_the_real_cards():
    featured = {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": k, "item": {"@type": "Product", "name": f"Featured {k}", "url": f"/f/{k}"}}
        for k in range(4)]}
    html = page(f'<main>{"".join(card(i) for i in range(24))}</main>',
                f'<script type="application/ld+json">{json.dumps(featured)}</script>')
    items = extract_listings(html, BASE)
    assert len(items) == 24 and items[0]["title"] == "Product number 0"


def test_a_json_ld_item_list_that_covers_the_page_is_used_and_completed_from_the_cards():
    ld = {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": i, "item": {"@type": "Product", "name": f"Product number {i}", "url": f"/p/{i}",
                                                      "offers": {"@type": "Offer", "price": f"{i + 10}.50", "priceCurrency": "EUR"}}}
        for i in range(6)]}
    html = page(f'<main>{"".join(card(i) for i in range(6))}</main>', f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    items = extract_listings(html, BASE)
    assert [i["title"] for i in items] == [f"Product number {i}" for i in range(6)]
    assert items[2]["price"] == 12.5 and items[2]["currency"] == "EUR"          # the page's own data wins
    assert items[2]["image"] == "https://shop.test/img/2.jpg"                   # what it lacks comes from the card


def test_a_price_is_not_glued_to_a_model_number():
    cards = "".join(f'<div class="rounded border"><a class="block" href="/p/{i}"><img src="/i{i}.jpg"></a>'
                    f'<h3>Kestrel Compact Blender K{500 + i}</h3><span class="font-semibold">{p}</span><button>Add</button></div>'
                    for i, p in enumerate(["425,29 €", "$882.89", "₹1,40,753", "£2,497.16"]))
    items = extract_listings(page(cards), BASE)
    assert [i["price"] for i in items] == [425.29, 882.89, 140753.0, 2497.16]


def test_quote_pages_use_the_quote_as_the_item():
    quotes = "".join(
        f'<div class="quote"><span class="text">“A quotation number {i} that is long enough to read as a sentence.”</span>'
        f'<span>by <small class="author">Author {i}</small><a href="/author/a{i}">(about)</a></span>'
        f'<div class="tags">Tags: <a class="tag" href="/tag/love/">love</a><a class="tag" href="/tag/inspirational-{i}/">inspirational-{i}</a></div></div>'
        for i in range(10))
    items = extract_listings(page(quotes), BASE)
    assert len(items) == 10
    assert items[4]["title"].startswith("“A quotation number 4")
    assert items[4]["url"] == "https://shop.test/author/a4"                    # the first link of the record, not a tag


def test_sponsored_cards_mixed_into_the_list_are_dropped():
    cards = "".join(card(i, cls="card card--sponsored") if i % 6 == 5 else card(i) for i in range(18))
    cards2 = "".join(card(i) if i % 6 != 5 else
                     f'<div class="card"><span class="label">Sponsored</span><h3><a href="https://ads.example/{i}">Ad {i}</a></h3></div>'
                     for i in range(18))
    assert len(extract_listings(page(cards), BASE)) == 15
    assert [i["title"] for i in extract_listings(page(cards2), BASE)] == [f"Product number {i}" for i in range(18) if i % 6 != 5]


def test_cards_in_table_rows_and_columns_are_one_list_including_the_short_last_row():
    def cell(i):
        return (f'<td class="item"><a href="/p/{i}"><img src="/i{i}.jpg"></a><br><font class="itemname">Legacy product {i}</font>'
                f'<br><b class="itemprice">${i + 5}.00</b></td>')
    rows = "".join(f"<tr>{''.join(cell(r * 4 + c) for c in range(4))}</tr>" for r in range(5))
    rows += f"<tr>{cell(20)}{cell(21)}</tr>"
    items = extract_listings(page(f'<table class="items">{rows}</table>'), BASE)
    assert [i["title"] for i in items] == [f"Legacy product {i}" for i in range(22)]
    bootstrap = "".join(f'<div class="row">{"".join(f"<div class=col>{card(r * 3 + c)}</div>" for c in range(3))}</div>' for r in range(4))
    assert len(extract_listings(page(bootstrap + f'<div class="row"><div class=col>{card(99)}</div></div>'), BASE)) == 13


def test_data_table_rows_are_items_and_cells_are_not():
    rows = "".join(f'<tr><td>{i}</td><td><a href="/c/{i}">Country number {i}</a></td><td>{i * 1000}</td></tr>' for i in range(1, 15))
    items = extract_listings(page(f"<table><tr><th>#</th><th>Country</th><th>GDP</th></tr>{rows}</table>"), BASE)
    assert [i["title"] for i in items][:2] == ["Country number 1", "Country number 2"] and len(items) == 14


def test_generated_class_names_do_not_matter():
    cards = "".join(f'<div class="sc-hiimfn {"css-9x8y" if i % 5 == 0 else "css-1a2b"}"><a href="/p/{i}"><img src="/i{i}.jpg"></a>'
                    f'<h3>Hashed product {i}</h3><span class="sc-lmdngc">${i + 3}.00</span></div>' for i in range(20))
    assert len(extract_listings(page(cards), BASE)) == 20


def test_truncated_link_text_is_replaced_by_the_title_attribute():
    cards = "".join(f'<article class="product"><h3><a href="/b/{i}" title="A very long book title number {i} with a subtitle">A very long book t...</a></h3>'
                    f'<p class="price_color">£{i + 10}.99</p><img src="/b{i}.jpg"></article>' for i in range(5))
    items = extract_listings(page(cards), BASE)
    assert items[3]["title"] == "A very long book title number 3 with a subtitle"


def test_all_groups_returns_every_list_best_first_and_a_page_without_lists_returns_nothing():
    other = "".join(f'<li><a href="/n/{i}"><img src="/n{i}.png"><h4>Related product {i} for you</h4></a></li>' for i in range(4))
    groups = extract_listings(page(f'<div class="results">{"".join(card(i) for i in range(12))}</div><ul>{other}</ul>'), BASE, all_groups=True)
    assert len(groups) >= 2 and len(groups[0]) == 12 and len(groups[1]) == 4
    assert extract_listings(page("<p>Just one paragraph.</p><p>Another paragraph here.</p>"), BASE) == []
    assert extract_listings("", BASE) == []


def test_extract_listings_on_an_element_stays_inside_it_and_the_analyzer_returns_the_main_list():
    html = page(f'<ul class="menu">{nav_links(12)}</ul><div id="results">{"".join(card(i) for i in range(5))}</div>')
    root = lxml.html.fromstring(html)
    assert len(extract_listings(root.get_element_by_id("results"), BASE)) == 5
    cards = DensityAnalyzer(root=root).detect_repeated_cards()
    assert len(cards) == 5 and cards[0].tag == "div"
    assert DensityAnalyzer(html).detect_record_groups()[0].size == 5


def test_a_page_of_hundreds_of_cards_is_read_quickly():
    html = page(f'<header><ul>{nav_links(20)}</ul></header><main><div class="grid">{"".join(card(i) for i in range(800))}</div></main>')
    extract_listings(html, BASE)
    start = time.perf_counter()
    items = extract_listings(html, BASE)
    assert len(items) == 800
    assert time.perf_counter() - start < 0.5      # ~35 ms on a developer machine: 15x headroom, still catches quadratic work


@pytest.mark.parametrize("html", ["<html></html>", "<div><div></div><div></div><div></div></div>", "<ul><li></li><li></li><li></li></ul>"])
def test_empty_or_degenerate_pages_do_not_raise(html):
    assert extract_listings(html, BASE) == []


# ----------------------------------------------------------------------------------------- review fixes (Phase 1)
def titles_of(html: str, **kw) -> list[str]:
    return [i["title"] for i in extract_listings(page(html), BASE, **kw)]


def test_rows_of_cards_with_generated_classes_that_differ_in_one_cell_do_not_crash():
    """Two rows of three cells, one cell with another css-in-js class: the loose-signature merge produced no records and
    the median of nothing raised, so extract_listings and scrape() failed on an ordinary page."""
    from omniscrape.client import build_scrape_result
    from omniscrape.models import FetchResult

    def cell(i, cls):
        return f'<div class="{cls}"><h3>Cell product {i:02d} title</h3><span>$3.00</span></div>'
    rows = "".join(f'<div class="row">{cell(r * 3, "css-9x8y")}{cell(r * 3 + 1, "css-1a2b")}{cell(r * 3 + 2, "css-1a2b")}</div>' for r in range(5))
    html = page(rows)
    assert len(titles_of(rows)) == 15
    build_scrape_result(FetchResult(url=BASE, status_code=200, html=html))      # used to raise StatisticsError


def zebra(n: int, a: str, b: str) -> str:
    return "".join(f'<div class="{a if i % 2 == 0 else b}"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Zebra product {i}</h3>'
                   f'<span class="price">${i + 5}.00</span></div>' for i in range(n))


@pytest.mark.parametrize("a,b", [("row-a", "row-b"), ("x0", "x1"), ("GridRow", "GridAltRow")])
def test_zebra_striped_lists_are_one_list_not_two_halves(a, b):
    assert len(titles_of(zebra(15, a, b))) == 15            # odd count: the trailing row is kept


def test_cards_with_an_ad_slot_every_third_child_or_alternating_images_are_not_multi_row_records():
    with_ads = "".join(f'<div class="card"><h3>Card {2 * i}</h3><a href="/c/{2 * i}">x</a></div><div class="card"><h3>Card {2 * i + 1}</h3><a href="/c/{2 * i + 1}">y</a></div>'
                       f'<div class="ad-slot"></div>' for i in range(8))
    assert len(titles_of(with_ads)) == 16
    alternating = "".join(f'<div class="post">{"<img src=/p.jpg>" if i % 2 else ""}<h3><a href="/b/{i}">Alternating post {i}</a></h3><p>Some summary text for the post.</p></div>' for i in range(12))
    assert len(titles_of(alternating)) == 12


@pytest.mark.parametrize("wrapper", ['<div id="side-2">', '<div class="col-left">', '<div class="x">'])
def test_an_unlabelled_thirty_link_menu_does_not_beat_five_cards(wrapper):
    menu = "".join(f'<li><a href="/c/{i}">Category {i}</a><span>new</span></li>' for i in range(30))
    cards = "".join(card(i) for i in range(5))
    assert titles_of(f"{wrapper}<ul>{menu}</ul></div>{cards}") == [f"Product number {i}" for i in range(5)]


@pytest.mark.parametrize("container", ["product-list__filters-and-results", "search-results-popular", "page-ad-free", "menu-items"])
def test_real_lists_in_containers_named_like_page_furniture_are_still_found(container):
    side = "".join(f'<li><a href="/c/{j}"><img src="/c{j}.png">Shop category {j} now</a><span>${j}.00 and up</span></li>' for j in range(6))
    body = f'<div class="{container}">{"".join(card(i) for i in range(20))}</div><div class="promo-row"><ul>{side}</ul></div>'
    assert len(titles_of(body)) == 20


def test_short_blog_titles_are_not_replaced_by_their_excerpt():
    after = "".join(f'<div class="post"><a href="/r/{i}">Release {i}</a><p>This release brings a long list of improvements to performance and the CLI, number {i}.</p></div>' for i in range(10))
    before = "".join(f'<div class="post"><span class="date">2026-01-{i + 1:02d}</span><p class="lede">A summary paragraph of the weekly notes, with plenty of words to be long enough {i}.</p><a href="/n/{i}">Weekly notes {i}</a></div>' for i in range(10))
    assert titles_of(after) == [f"Release {i}" for i in range(10)]
    assert titles_of(before) == [f"Weekly notes {i}" for i in range(10)]
    assert extract_listings(page(after), BASE)[0]["text"].startswith("This release")


def test_a_link_around_the_whole_card_gives_the_title_not_title_plus_specs_and_prices():
    cards = "".join(f'<div class="row"><a href="/p/{i}"><div class="n">SAMSUNG Galaxy F{i} (Blue, 128 GB)</div><div>4.3</div>'
                    f'<ul><li>8 GB RAM | 128 GB ROM</li><li>6000 mAh</li></ul><div class="pr">\u20b9{11999 + i:,}</div><div>\u20b915,999</div></a></div>' for i in range(8))
    assert titles_of(cards) == [f"SAMSUNG Galaxy F{i} (Blue, 128 GB)" for i in range(8)]


def test_min_repetition_below_three_is_honoured():
    two = page(card(0) + card(1))
    assert len(extract_listings(two, BASE, min_repetition=2)) == 2 and extract_listings(two, BASE) == []


@pytest.mark.parametrize("price_html,expected", [
    ('<span class="price"><span class="price--was">$20.00</span> <span class="price--now">$15.00</span></span>', 15.0),
    ('<div class="price"><span class="price__regular">$30.00</span><span class="price__sale"><s>$30.00</s><span class="price-item--sale">$25.00</span></span></div>', 25.0),
    ('<span class="price-per-unit">$0.50/oz</span><span class="price">$8.00</span>', 8.0),
])
def test_price_is_the_current_price_not_a_wrapper_a_was_price_or_a_unit_price(price_html, expected):
    cards = "".join(f'<div class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Priced product {i}</h3>{price_html}</div>' for i in range(8))
    assert {i["price"] for i in extract_listings(page(cards), BASE)} == {expected}


def test_seller_names_are_not_titles_and_an_unrelated_title_attribute_is_not_the_title():
    cards = "".join(f'<div class="card"><span class="seller-name">Seller Co {i}</span><a href="/u/{i}" title="View profile">@u{i}</a>'
                    f'<a href="/p/{i}">The actual item title number {i}</a><span class="price">${i + 3}.00</span></div>' for i in range(8))
    assert titles_of(cards) == [f"The actual item title number {i}" for i in range(8)]


def ld_page(names: list[str], cards: str) -> str:
    ld = {"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": k, "item": {"@type": "Product", "name": n, "url": f"/seo/{k}"}} for k, n in enumerate(names)]}
    return page(f"<main>{cards}</main>", f'<script type="application/ld+json">{json.dumps(ld)}</script>')


def test_json_ld_that_does_not_describe_the_cards_is_ignored_and_equal_titles_keep_their_own_prices():
    cards = "".join(card(i) for i in range(24))
    stuffed = ld_page([f"SEO keyword stuffing {i}" for i in range(24)], cards)
    assert extract_listings(stuffed, BASE)[0]["title"] == "Product number 0"
    twins = "".join(f'<div class="card"><a href="/p/{i}"><img src="/i{i}.jpg"></a><h3>Blue Shirt</h3><span class="price">${(i + 1) * 10}.00</span></div>' for i in range(4))
    items = extract_listings(ld_page(["Blue Shirt"] * 4, twins), BASE)
    assert [i["price"] for i in items] == [10.0, 20.0, 30.0, 40.0] and list(items[0])[0] == "title"


def test_lazy_images_and_icons_are_not_the_product_image():
    cards = "".join(f'<div class="card"><img src="/icons/heart.svg"><a href="/p/{i}"><img src="/static/placeholder.gif" data-src="/real/{i}.jpg"></a>'
                    f'<h3>Lazy product {i}</h3><span class="price">${i + 2}.00</span></div>' for i in range(5))
    assert [i["image"] for i in extract_listings(page(cards), BASE)] == [f"https://shop.test/real/{i}.jpg" for i in range(5)]


def test_asking_about_an_aside_or_a_search_region_looks_inside_it():
    cards = "".join(card(i) for i in range(6))
    root = lxml.html.fromstring(page(f'<aside id="a">{cards}</aside><div role="search">{"".join(card(i + 10) for i in range(7))}</div>'))
    assert len(extract_listings(root.get_element_by_id("a"), BASE)) == 6
    assert len(extract_listings(root, BASE)) == 7                    # the grid inside role="search" is the list


def test_a_see_also_list_after_the_real_lists_is_not_part_of_them():
    def block(k):
        return "<ul>" + "".join(f'<li><a href="/w/{k}{i}">Famous Person {k}{i}</a> (1900), physicist known for work on topic {i}</li>' for i in range(10)) + "</ul>"
    body = f"<h2>A</h2>{block('a')}<h2>B</h2>{block('b')}<h2>See also</h2><ul>" + "".join(f'<li><a href="/x/{i}">List of things {i}</a></li>' for i in range(3)) + "</ul>"
    assert len(titles_of(body)) == 20


def test_pages_written_like_real_sites_are_read_exactly():
    from benchmarks.corpus.realish_cases import ALL
    from benchmarks.suites.listing import score_doc

    bad = []
    for build in ALL:
        name, html, expected = build()
        m = score_doc([{"title": t} for t in expected], extract_listings(html, "https://x.test/"), "https://x.test/", set())
        if m["exact_items"] != 1.0:
            bad.append((name, m["tp"], m["n_truth"], m["n_pred"]))
    assert not bad
