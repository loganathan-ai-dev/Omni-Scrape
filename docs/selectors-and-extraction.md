# Selectors, Schemas & Extraction

OmniScrape provides both explicit CSS/XPath parsing via [`Selector`](../src/omniscrape/parsers/selector.py) and zero-config structured extraction for commerce, news, and category pages.

---

## CSS & XPath Parsing

`Selector` wraps `lxml.html` by default with Scrapy/Scrapling-compatible pseudo-elements and chaining:

```python
from omniscrape import Selector

sel = Selector(html, url="https://shop.example/list")

titles = sel.css("div.card h3::text").getall()
first_href = sel.css("div.card a::attr(href)").get()
prices = sel.css("span.price").re(r"\$([\d.,]+)")
sku_title = sel.xpath("//div[@data-sku='B2']/h3/text()").get()
```

### Opt-In `selectolax` Backend

When you only need fast CSS selection (no XPath or `adaptive=True`), install `omni-scraper[fast]` (`pip install "omni-scraper[fast]"`) and pass `backend="selectolax"`:

```python
fast_sel = Selector(html, url="https://shop.example/list", backend="selectolax")
fast_titles = fast_sel.css("div.card h3::text").getall()
```

---

## Element Navigation & Similarity

Every `Element` returned by `sel.css(...)` supports:
- **Properties & attributes**: `.tag`, `.text`, `.own_text`, `.html`, `.attrib`, `.get("href")`, `.has_class("active")`, `.urljoin(href)`, `.json()`
- **Regex**: `.re(pattern)`, `.re_first(pattern, default=None)`
- **Tree traversal**: `.parent`, `.children`, `.next`, `.previous`, `.siblings`, `.ancestors`, `.find_ancestor(pred)`
- **Discovery**: `.find_all(...)`, `.find(...)`, `.find_similar(threshold=0.6)`, `sel.find_by_text(...)`, `sel.find_by_regex(...)`
- **Selector synthesis**: `.generate_css_selector()`, `.generate_xpath()`

---

## Declarative `Selector.extract(schema)`

Extract clean Python dicts using inline schema definitions and built-in normalizers:

```python
item = sel.extract({
    "title": "div.pdp h1::text",
    "price": {"selector": "div.pdp .price::text", "type": "price"},
    "rating": {"selector": ".rating::attr(data-score)", "type": "float", "default": 0.0},
    "released": {"selector": "time::attr(datetime)", "type": "date"},
    "tags": {"selector": "ul.tags li::text", "all": True},
})
```

Supported `"type"` normalizers: `"price"`, `"date"`, `"unit"`, `"int"`, `"float"`, `"bool"`, `"str"`, `"text"` (whitespace collapsed) and `"url"` (relative `href`/`src` resolved against the page URL, when read from an element).

---

## Self-Healing Adaptive Selectors

`AdaptiveEngine` stores 12+ structural, path, attribute, sibling, and content signals per element in SQLite and relocates elements when markup changes (while rejecting genuinely ambiguous ties):

```python
# Baseline run: capture fingerprint
s1 = Selector(html_v1, url="https://shop.example/item/1", adaptive=True, storage="fingerprints.db")
s1.css(".price-current", identifier="price", auto_save=True)

# Redesigned HTML: original CSS breaks -> relocated automatically
s2 = Selector(html_v2, url="https://shop.example/item/1", adaptive=True, storage="fingerprints.db")
el = s2.css(".price-current", identifier="price", adaptive=True)[0]
print(el.text)
```

---

## Zero-Config Structured Extraction

- **`extract_product(html, url, structured=None, dom_fallback=True)`**: Returns a [`Product`](../src/omniscrape/models.py) model combining JSON-LD (`@id` reference resolution), Microdata, RDFa, OpenGraph, Shopify JSON, and DOM fallbacks (`dom_fallback=False` reads structured data, meta tags and embedded JSON only; it is what `scrape()` uses on a page that is already known to be a listing).
- **`extract_listings(html_or_root, url="", min_repetition=3, all_groups=False)`**: Finds the page's main list on category, catalog, search, news and ranking pages and reads `title`, `url`, `price`, `currency`, `image` and, where a record has descriptive text of its own (a quote, a summary), `text` from each item.
  - A JSON-LD `ItemList` (or a run of `Product` nodes) is used when it covers the list the reader sees; a list of four "featured" items beside twenty-four cards does not. Whatever it lacks (price, image) is filled from the same item in the page.
  - Otherwise records are found in the DOM: siblings that look alike under one parent, after navigation, header, footer, aside, dialogs and hidden nodes have been set aside. A record may be two or three adjacent rows (Hacker News: story, subtext, spacer), rows of cards are joined into one list (table rows, Bootstrap columns, including a short last row), and sponsored cards are left out. Generated class names (`css-1a2b`, `Card_d4CDa`) are fine.
  - Records are scored by how much they look like items (a heading, a price, an image, a link, some text), so menus, tag clouds, pagination and footers lose to the real results. A page where nothing repeats returns `[]`; on article and product pages it can return repeated sections (comments, related cards, spec rows), so check `content_type` before treating the result as a listing.
  - Prices skip "was" and per-unit amounts and wrappers that hold two prices; truncated link text is replaced by the link's `title` attribute; a link around a whole card gives the card's first text as the title.
  - Known limit: a real list whose cards are poorer than a nearby "upsell" strip (for example a text-only restaurant menu next to image cards) can lose to the strip.
  - `all_groups=True` returns one item list per group found, best first. `groups=` takes the result of `DensityAnalyzer.detect_record_groups()` when the caller has already scanned the page (`min_repetition` is then ignored). `DensityAnalyzer.detect_record_groups()` returns the groups themselves (`omniscrape.parsers.density.RecordGroup`, not exported at the top level).
- **`extract_metadata(html, url="")`**: Extracts normalized page metadata (`title`, `author`, `published_date`, `modified_date`, `site_name`, `description`, `language`, `tags`).
- **`TableParser`** & normalizers (`parse_price`, `parse_date`, `parse_unit`).

## Any Page Type: Recipes, Events, Jobs, Reviews, FAQ, Contacts, Pagination

Every `scrape()` result now says what kind of page it is and carries everything zero-config extraction found:

```python
import omniscrape

page = await omniscrape.scrape(url)
page.content_type      # product | article | recipe | event | job | listing | faq | organization | other
ents = page.entities
ents.recipe            # Recipe: ingredients, instructions, prep/cook/total minutes, servings, calories, rating
ents.events            # [Event]: start/end date, status, attendance mode, location, organizer, price, ticket URL
ents.jobs              # [JobPosting]: company, location, remote, employment type, salary min/max/currency/period
ents.reviews           # [Review]: author, rating, title, body, date (+ ents.rating, ents.rating_count)
ents.faq               # [FAQItem]: question, answer (FAQPage markup or <details> accordions)
ents.organization      # Organization: name, logo, emails, phones, address, social profiles
ents.breadcrumbs       # [Breadcrumb]: name, url
ents.next_page         # next page of results (rel=next, "Next" buttons, numbered pagers)
ents.tables            # data tables as lists of row dicts
```

The same functions work on HTML you already have: `extract_entities(html, url)`, `detect_content_type(html, url)`,
`extract_recipe`, `extract_events`, `extract_jobs`, `extract_reviews`, `extract_faq`, `extract_organization`,
`extract_breadcrumbs`, `find_next_page` and `extract_tables` (source: `extract/entities.py`).

- Structured data (JSON-LD, Microdata, RDFa) is read first; DOM fallbacks cover breadcrumb `<nav>`s, `<details>`
  FAQs, `mailto:`/`tel:` links and visible emails, pagers and data tables.
- "Next post" / "Next article" links are not treated as pagination.
- Page-type detection uses structured data when present, otherwise page signals (repeated item links and prices
  for listings, a priced product for product pages, article text). On the 143 labelled benchmark pages it matches
  the labels on 141.
- `scrape()` only reports `product` on product pages (or pages with Product markup) and no `article` on product or
  listing pages, so heuristic false positives no longer leak into results.
