"""Zero-config listing / category / ranking page extraction.

Order of attack: a JSON-LD ``ItemList`` (or a run of ``Product`` nodes) that covers the page's list is the cleanest
source; otherwise the page's records are found in the DOM (``omniscrape.parsers.density``), with navigation, footers
and sponsored cards left out, and one item is read from each record: title, url, price, image and, when the record
carries a descriptive text of its own (a quote, a summary), ``text``.
"""

import re
from typing import Any, Callable, Literal, Optional, Union, overload
from urllib.parse import urljoin, urlsplit

from omniscrape.normalizers.currency import parse_money
from omniscrape.parsers.density import DensityAnalyzer, RecordGroup
from omniscrape.parsers.selector import Selector
from omniscrape.parsers.structured import as_root, extract_json_ld, first_text, type_names

_PRICE_RE = re.compile(r"(?:[$€£¥₹]|US\$|A\$|C\$|Rs\.?|USD|EUR|GBP|INR)\s*[\d,.]+|[\d,.]+\s*(?:€|£|₹|USD|EUR|GBP|INR)", re.I)
_PRICE_ONLY = re.compile(r"\s*(?:(?:[$€£¥₹]|US\$|A\$|C\$|Rs\.?|USD|EUR|GBP|INR)\s*[\d,.]+|[\d,.]+\s*(?:€|£|₹|USD|EUR|GBP|INR))\s*$", re.I)
_OLD_PRICE = re.compile(r"old|was|strike|original|regular|compare|list-?price|msrp|before|crossed|through", re.I)
_AD_CLASS = re.compile(r"sponsor|advert|(?:^|[\s_-])ads?(?:$|[\s_-])|promoted|outbrain|taboola", re.I)
_AD_LABELS = frozenset({"sponsored", "ad", "ads", "advertisement", "promoted", "paid partnership", "partner content"})
_SKIP_TEXT = frozenset({"script", "style", "noscript", "template", "svg"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_NOT_A_URL = ("#", "javascript:", "mailto:", "tel:", "data:")
_IMG_ATTRS = ("data-src", "data-lazy-src", "data-original", "src")      # lazy attributes first: src is a placeholder
_NUMERIC = re.compile(r"[\d\s.#:,/-]*$")
_TITLE_NAME = re.compile(r"^(?:name|(?:item|product|prod|card|listing|offer|title)[-_]?name)$")
_NOT_TITLE = ("sub", "no-", "hidden", "visually", "author", "seller", "store", "shop", "brand", "user", "vendor", "merchant")
_BLOCKS = frozenset({"div", "p", "ul", "ol", "li", "section", "article", "table", "h1", "h2", "h3", "h4", "h5", "h6"})
_QUOTE_MARKS = "\u201c\"\u00ab\u201e\u2018"
_UNIT_PRICE = re.compile(r"/\s*(?:kg|g|lb|oz|ml|l|ea|ct|each|100\s?\w+)\b|\bper\s+\w+", re.I)
_BAD_IMAGE = re.compile(r"placeholder|spacer|blank|pixel|transparent|loading|\.svg(?:[?#]|$)", re.I)
MAX_TITLE = 2000
MAX_TEXT = 2000


def _is_title_class(cls: str) -> bool:
    """A class that names the item's title: title, headline, name, product-name, CardTitle_x1y2 (not seller-name)."""
    for tok in cls.lower().split():
        if tok.startswith(_NOT_TITLE):
            continue
        if _TITLE_NAME.match(tok):
            return True
        for part in re.split(r"[-_]", tok):
            if part in ("title", "headline", "titleline") or (len(part) > 5 and part.endswith(("title", "headline"))):
                return True
    return False


def _joiner(base: str) -> Callable[[str], str]:
    """``urljoin(base, href)`` with a fast path for the two forms nearly every card link has."""
    parts = urlsplit(base)
    origin = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""

    def join(href: str) -> str:
        if href.startswith(("http://", "https://")):
            return href
        if origin and href.startswith("/") and not href.startswith("//") and "/." not in href:
            return origin + href
        return urljoin(base, href)

    return join


def _clean(text: Optional[str]) -> str:
    return " ".join(text.split()) if text else ""


def _usable_href(href: Optional[str]) -> bool:
    return bool(href) and not href.strip().lower().startswith(_NOT_A_URL)  # type: ignore[union-attr]


def _image_of(img: Any) -> Optional[str]:
    for attr in _IMG_ATTRS:
        raw = (img.get(attr) or "").strip()
        if raw and not raw.startswith("data:") and not _BAD_IMAGE.search(raw):
            return raw
    srcset = (img.get("srcset") or img.get("data-srcset") or "").strip()
    if srcset:
        first = srcset.split(",")[0].split()
        if first and not first[0].startswith("data:") and not _BAD_IMAGE.search(first[0]):
            return first[0]
    return None


class _Labels:
    """Link texts that repeat across the group's records (tags, "(about)", "Read more"): labels, not titles."""

    def __init__(self, records: list[list[Any]]):
        self._records = records
        self._value: Optional[set[str]] = None

    def get(self) -> set[str]:
        if self._value is None:
            counts: dict[str, int] = {}
            for rec in self._records[:30]:
                for text in {_clean(a.text_content()) for top in rec for a in top.iter("a")}:
                    if text:
                        counts[text] = counts.get(text, 0) + 1
            self._value = {t for t, k in counts.items() if k >= 2}
        return self._value


def _first_leaf_text(el: Any) -> str:
    for d in el.iter():
        if isinstance(d.tag, str) and not len(d):
            text = _clean(d.text)
            if len(text) >= 3 and not _NUMERIC.match(text):
                return text
    return ""


def _read_record(record: list[Any], join: Callable[[str], str], labels: _Labels) -> Optional[dict[str, Any]]:
    """One item from one record (one to three sibling elements). None for sponsored or empty records."""
    top0 = record[0]
    if _AD_CLASS.search(f"{top0.get('class') or ''} {top0.get('id') or ''}"):
        return None
    headings: list[Any] = []
    links: list[Any] = []
    hinted: list[Any] = []
    prices: list[Any] = []
    leaves: list[tuple[str, Any]] = []
    image: Optional[str] = None
    for top in record:
        for el in top.iter():
            tag = el.tag
            if not isinstance(tag, str) or tag in _SKIP_TEXT:
                continue
            cls = el.get("class")
            if tag in _HEADINGS:
                headings.append(el)
            elif tag == "a":
                if _usable_href(el.get("href")):
                    links.append(el)
            elif tag == "img" and image is None:
                raw = _image_of(el)
                if raw:
                    image = join(raw)
            if cls:
                low = cls.lower()
                if "itle" in cls or "eadline" in cls or "ame" in cls:
                    if tag not in _HEADINGS and _is_title_class(low):
                        hinted.append(el)
                if "rice" in cls or "RICE" in cls:
                    if "price" in low:
                        prices.append(el)
            if el.get("itemprop") == "name" and tag not in _HEADINGS:
                hinted.append(el)
            if el.get("itemprop") == "price" or el.get("data-price"):
                prices.append(el)
            if not len(el):
                own = el.text
                if own and own.strip():
                    leaves.append((own.strip(), el))
                    if len(own) <= 22 and own.strip().lower() in _AD_LABELS:
                        return None                      # a "Sponsored" label inside the card
    title_el: Any = None
    title = ""
    for h in headings:                                    # the heading that is also title-classed wins, else the first
        if _is_title_class(h.get("class") or ""):
            title_el = h
            break
    if title_el is None:
        title_el = next((h for h in headings if _clean(h.text_content())), None)
    if title_el is not None:
        title = _clean(title_el.text_content())
    if not title:
        for el in hinted:
            link = el if el.tag == "a" else next(el.iter("a"), None)
            text = _clean(link.text_content()) if link is not None else _clean(el.text_content())
            if len(text) >= 3 and not _NUMERIC.match(text):
                title_el, title = (link if link is not None else el), text
                break
    if not title:
        for a in links:       # an image link, or a link whose text is a truncation of its own title attribute
            attr, shown = _clean(a.get("title")), _clean(a.text_content()).rstrip(".\u2026 ")
            if attr and (not shown or attr.startswith(shown)):
                title_el, title = a, attr
                break
    from_longest_link = False
    if not title and links:
        best_i = max(range(len(links)), key=lambda i: len(_clean(links[i].text_content())))
        best = links[best_i]
        title = _clean(best.text_content())
        if any(d.tag in _BLOCKS for d in best.iterdescendants() if isinstance(d.tag, str)):
            title = _first_leaf_text(best) or title          # a card-wide link: its text is title + specs + prices
        title_el, from_longest_link = (best if title else None), True
    if title.endswith(("...", "\u2026")):                 # truncated link text: the full title is often in a[title]
        stem = title.rstrip(".\u2026 ")
        if len(stem) >= 8:
            full = next((_clean(a.get("title")) for a in links if _clean(a.get("title")).startswith(stem)), "")
            if full:
                title = full

    # text: the longest block of the record's own (non-link, non-title) text
    text = ""
    for own, el in leaves:
        if el.tag != "a" and len(own) > len(text) and own != title and not any(True for _ in el.iterancestors("a")):
            text = own
    text = _clean(text)
    if len(text) < 25 or text in title:
        text = ""
    if not title and not text:
        text_leaf = max((own for own, _ in leaves), key=len, default="")
        title = _clean(text_leaf)
    elif text and (not title or (len(text) >= 30 and not headings and from_longest_link and (
            text[0] in _QUOTE_MARKS or title in labels.get()))):
        # a quote, or a card whose only links are labels repeated on every card (tags, "(about)"): the text is the item
        title, text, title_el = text, "", None
    if not title:
        return None
    title = title[:MAX_TITLE]
    if text:
        text = text[:MAX_TEXT]

    url: Optional[str] = None
    if title_el is not None:
        link = next(title_el.iterancestors("a"), None)
        if link is None and title_el.tag == "a":
            link = title_el
        if link is None:
            link = next((a for a in title_el.iter("a") if _usable_href(a.get("href"))), None)
        if link is not None and _usable_href(link.get("href")):
            url = join(link.get("href").strip())
    if url is None and links:
        url = join(links[0].get("href").strip())

    price: Optional[float] = None
    currency: Optional[str] = None
    for el in prices:
        if _OLD_PRICE.search(el.get("class") or "") or any(a.tag in ("del", "s", "strike") for a in el.iterancestors()):
            continue
        raw = el.get("content") or el.get("data-price") or _clean(el.text_content())
        if _UNIT_PRICE.search(raw) or "unit" in (el.get("class") or "").lower():
            continue                                         # $0.50/oz is not the price of the item
        amounts = _PRICE_RE.findall(raw)
        if len(amounts) >= 2 and len({parse_money(a)[0] for a in amounts} - {None}) >= 2:
            continue                                         # a wrapper around "was $20 now $15": its children say which
        price, currency = parse_money(raw)
        if price is not None:
            break
    if price is None:
        for own, el in leaves:
            if len(own) <= 24 and _PRICE_ONLY.match(own) and el.tag not in ("del", "s", "strike"):
                price, currency = parse_money(own)
                if price is not None:
                    break
    if price is None:
        flat = " ".join(" ".join(t for t in top.itertext() if t.strip()) for top in record)
        m = _PRICE_RE.search(flat.replace(title, " ", 1))
        if m:
            price, currency = parse_money(m.group(0))

    entry: dict[str, Any] = {"title": title}
    if url:
        entry["url"] = url
    if price is not None:
        entry["price"] = price
        if currency:
            entry["currency"] = currency
    if image:
        entry["image"] = image
    if text:
        entry["text"] = text
    return entry


def _items_of(group: RecordGroup, base: str) -> list[dict[str, Any]]:
    items = []
    join = _joiner(base)
    labels = _Labels(group.records)
    for record in group.records:
        item = _read_record(record, join, labels)
        if item is not None:
            items.append(item)
    return items


# --------------------------------------------------------------------------------------------- structured data
def _ld_item(entry: Any, base: str) -> Optional[dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    node = entry
    inner = entry.get("item")
    if isinstance(inner, dict):
        node = {**entry, **inner}
    elif isinstance(inner, str):
        node = {**entry, "url": inner}
    title = first_text(node.get("name") or node.get("headline"))
    if not title:
        return None
    out: dict[str, Any] = {"title": title}
    url = first_text(node.get("url") or node.get("@id"))
    if url and _usable_href(url):
        out["url"] = urljoin(base, url)
    offers = node.get("offers")
    for offer in offers if isinstance(offers, list) else [offers]:
        if isinstance(offer, dict):
            raw = offer.get("price", offer.get("lowPrice"))
            price, currency = parse_money(str(raw)) if raw is not None else (None, None)
            if price is not None:
                out["price"] = price
                cur = first_text(offer.get("priceCurrency")) or currency
                if cur:
                    out["currency"] = cur
                break
    image = first_text(node.get("image"))
    if image and not image.startswith("data:"):
        out["image"] = urljoin(base, image)
    return out


def _structured_items(root: Any, base: str) -> list[dict[str, Any]]:
    """The page's own list from JSON-LD: the largest ``ItemList`` (3+ named entries) or run of ``Product`` nodes."""
    if not root.xpath("boolean(descendant-or-self::script[@type='application/ld+json'])"):
        return []
    candidates: list[list[Any]] = []
    products = []
    for node in extract_json_ld(root):
        types = type_names(node)
        if "ItemList" in types and isinstance(node.get("itemListElement"), list):
            candidates.append(node["itemListElement"])
        elif "Product" in types:
            products.append(node)
        main = node.get("mainEntity")
        if isinstance(main, dict) and "ItemList" in type_names(main) and isinstance(main.get("itemListElement"), list):
            candidates.append(main["itemListElement"])
    candidates.append(products)
    best: list[dict[str, Any]] = []
    for entries in candidates:
        items = [i for i in (_ld_item(e, base) for e in entries) if i is not None]
        if len(items) >= 3 and len(items) >= 0.8 * len(entries) and len(items) > len(best):
            best = items
    return best


def _fill_from_dom(items: list[dict[str, Any]], dom: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Structured items first; whatever they lack (price, image, link, text) comes from the same item in the DOM."""
    by_title: dict[str, list[dict[str, Any]]] = {}
    for d in dom:
        by_title.setdefault(_clean(d["title"]).casefold(), []).append(d)
    by_url = {d["url"]: d for d in dom if d.get("url")}
    out = []
    for item in items:
        twin = by_url.get(item.get("url", ""))
        if twin is None:
            same = by_title.get(_clean(item["title"]).casefold())
            twin = same.pop(0) if same else None            # equal titles on different cards: take them in order
        if twin:
            item = {**item, **{k: v for k, v in twin.items() if k not in item}}
        out.append(item)
    return out


def _agrees_with_page(items: list[dict[str, Any]], dom: list[dict[str, Any]]) -> bool:
    """JSON-LD can describe another page (keyword stuffing, a template): half of it must be visible in the cards."""
    urls = {d["url"] for d in dom if d.get("url")}
    titles = {_clean(d["title"]).casefold() for d in dom}
    seen = sum(1 for i in items if i.get("url") in urls or _clean(i["title"]).casefold() in titles)
    return seen >= 0.5 * len(items)


@overload
def extract_listings(html_or_root: Union[str, bytes, Any], url: str = ..., *, min_repetition: int = ...,
                     all_groups: Literal[False] = ..., groups: Optional[list[RecordGroup]] = ...) -> list[dict[str, Any]]: ...
@overload
def extract_listings(html_or_root: Union[str, bytes, Any], url: str = ..., *, min_repetition: int = ...,
                     all_groups: Literal[True], groups: Optional[list[RecordGroup]] = ...) -> list[list[dict[str, Any]]]: ...
def extract_listings(
    html_or_root: Union[str, bytes, Any],
    url: str = "",
    *,
    min_repetition: int = 3,
    all_groups: bool = False,
    groups: Optional[list[RecordGroup]] = None,
) -> Any:
    """Extract structured items from category, catalog, search and ranking pages.

    Returns the items of the page's main list: ``title``, ``url``, ``price``, ``currency``, ``image`` and, when a
    record has descriptive text of its own, ``text``. Navigation, footers, sidebars and sponsored cards are not
    items. ``all_groups=True`` returns one list of items per repeated group found (best first) instead.
    """
    root = Selector(html_or_root, url=url).root if isinstance(html_or_root, (str, bytes)) else as_root(html_or_root)
    if groups is None:      # callers that already scanned the page (build_scrape_result) pass the groups in
        groups = DensityAnalyzer(root=root).detect_record_groups(min_repetition)
    if all_groups:
        return [items for items in (_items_of(g, url) for g in groups) if items]
    structured = _structured_items(root, url)
    if structured:
        # trust the page's own list only when it covers the list the reader sees ("4 featured items" does not)
        if not groups:
            return structured
        dom = _items_of(groups[0], url)
        if len(dom) <= len(structured) / 0.8 and _agrees_with_page(structured, dom):
            return _fill_from_dom(structured, dom)
        return dom
    return _items_of(groups[0], url) if groups else []
