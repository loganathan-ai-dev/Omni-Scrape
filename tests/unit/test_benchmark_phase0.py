"""Phase 0 measurement infrastructure: the corpora are reproducible and well-formed, the suites score correctly,
and the existing suites cannot see the new pages (that would silently change published numbers)."""

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import lxml.html
import pytest

from benchmarks.adapters import SUITE_TOOLS, load_adapter
from benchmarks.common import CORPUS_DIR, load_corpus, norm_text, read_text
from benchmarks.corpus import grid_cases, render_cases
from benchmarks.report import build as report
from benchmarks.runner import ALL_SUITES
from benchmarks.site.pages import SPA_HTML, js_page_html
from benchmarks.suites import listing, markdown, render_detect

ROOT = Path(__file__).resolve().parents[2]
GRID = grid_cases.load_grid()
RENDER = render_cases.load_render()
pytestmark = pytest.mark.skipif(not GRID or not RENDER, reason="run: python -m benchmarks.corpus.grid_cases / render_cases")


def test_new_corpora_are_invisible_to_the_existing_suites():
    old = {d["id"] for d in load_corpus()}
    assert not any(i.startswith("gen_") for i in old)
    assert {d["id"] for d in GRID}.isdisjoint(old) and {d["id"] for d in RENDER}.isdisjoint(old)
    assert all(d["truth"]["type"] == "grid" for d in GRID) and all(d["truth"]["type"] == "render" for d in RENDER)


@pytest.mark.parametrize("module,load", [(grid_cases, "GRID_DIR"), (render_cases, "RENDER_DIR")])
def test_committed_generated_pages_equal_what_the_generator_produces(tmp_path, monkeypatch, module, load):
    """The generator is deterministic and the committed corpus was made by it (snap_* files are snapshots, skipped)."""
    monkeypatch.setattr(module, load, tmp_path)
    module.generate(1337)
    committed = CORPUS_DIR / ("grid" if module is grid_cases else "render")
    fresh = {f.relative_to(tmp_path) for f in tmp_path.rglob("gen_*")}
    # a generated file the generator no longer makes must not linger in the committed corpus
    assert {f.relative_to(committed) for f in committed.rglob("gen_*")} == fresh
    for rel in fresh:
        # compared as LF: Windows checkouts with autocrlf turn the committed files into CRLF
        a = (tmp_path / rel).read_bytes().replace(b"\r\n", b"\n")
        b = (committed / rel).read_bytes().replace(b"\r\n", b"\n")
        assert a == b, f"{rel} differs from a fresh generation"
    assert len(fresh) >= 24


def test_child_processes_import_this_checkout(tmp_path):
    """tests/conftest.py puts src/ on PYTHONPATH, so the six tests that spawn Python test this checkout, not site-packages."""
    out = subprocess.run([sys.executable, "-c", "import omniscrape; print(omniscrape.__file__)"], cwd=tmp_path,
                         capture_output=True, text=True, check=True).stdout.strip()
    assert (ROOT / "src") in Path(out).resolve().parents


def test_grid_truth_is_consistent_with_the_html():
    for d in GRID:
        t, html = d["truth"], read_text(d["html_path"])
        assert t["n_items"] == len(t["items"]) > 0
        titles = [i["title"] for i in t["items"]]
        assert len(set(map(norm_text, titles))) == len(titles), d["id"]            # unique, so matching is unambiguous
        root = lxml.html.fromstring(html)
        element_texts = {" ".join(e.text_content().split()) for e in root.iter() if isinstance(e.tag, str)}
        hrefs = set(root.xpath("//a/@href"))
        assert all(x in element_texts for x in titles), d["id"]                     # every title is some element's text
        assert all(i["url"] in hrefs for i in t["items"] if i.get("url")), d["id"]   # and every item url a real href
        assert not (set(t["noise_urls"]) & {i.get("url") for i in t["items"]}), d["id"]
        assert not ({norm_text(x) for x in titles} & {norm_text(x) for x in t["noise_titles"]}), d["id"]


def test_render_truth_has_both_classes_in_both_splits():
    for split in ("dev", "holdout"):
        flags = {d["truth"]["needs_js"] for d in RENDER if d["split"] == split}
        assert flags == {True, False}, split


def test_title_matching_and_item_scoring():
    assert listing.titles_match("Nordvik Desk Lamp X123", "nordvik  desk lamp x123")
    assert listing.titles_match("A Light in the Attic", "A Light in the ...") is False      # a truncated PREDICTION is lossy
    assert not listing.titles_match("Desk Lamp", "Amazon Pay")
    # a truncated TRUTH (books.toscrape link text) accepts the full title: doing better than the page text is not an error
    assert listing.titles_match("Foolproof Preserving: A Guide ...", "Foolproof Preserving: A Guide to Small Batch Jams")
    assert not listing.titles_match("Tiny ...", "Tiny Houses and How to Build Them")        # stem under 8 characters
    assert listing.titles_match("\u201cThe world as we have created it\u201d", '"The world as we have created it"')
    assert listing.titles_match("Rock \u2013 Paper \u2014 Scissors\u2026", "Rock - Paper - Scissors...")
    truth = [{"title": "Alpha one", "url": "/a", "price": 9.5}, {"title": "Beta two", "url": "/b", "price": 3.0},
             {"title": "Gamma three", "url": "/c"}]
    pred = [{"title": "Alpha one", "url": "https://s.test/a", "price": 9.5}, {"title": "Beta two", "url": "https://s.test/zzz", "price": 4.0},
            {"title": "Amazon Pay", "url": "https://s.test/x"}]
    m = listing.score_doc(truth, pred, "https://s.test/", {"amazon pay"})
    assert (m["precision"], round(m["recall"], 3), m["exact"]) == (round(2 / 3, 16), round(2 / 3, 3), 1.0)
    assert m["url_acc"] == pytest.approx(1 / 3) and m["price_acc"] == 0.5 and m["chrome"] == pytest.approx(1 / 3)
    assert listing.score_doc(truth, [], "https://s.test/", set())["f1"] == 0.0


def test_exact_count_alone_can_be_gamed_and_exact_items_cannot():
    truth = [{"title": f"Real item number {i}", "url": f"/p/{i}"} for i in range(10)]
    wrong = [{"title": f"(about) link {i}", "url": f"/about/{i}"} for i in range(10)]
    m = listing.score_doc(truth, wrong, "https://s.test/", set())
    assert m["exact"] == 1.0 and m["exact_items"] == 0.0 and m["tp"] == 0 and m["f1"] == 0.0
    ok = listing.score_doc(truth, [{"title": t["title"], "url": t["url"]} for t in truth], "https://s.test/", set())
    assert ok["exact_items"] == 1.0 and ok["tp"] == 10


def test_chrome_counts_links_to_non_item_pages_even_when_the_title_is_not_a_known_phrase():
    truth = [{"title": "Real item number one", "url": "/p/1"}]
    pred = [{"title": "Real item number one", "url": "/p/1"}, {"title": "Label Badge", "url": "/c/abc12"}]
    m = listing.score_doc(truth, pred, "https://s.test/", {"label"}, ["/c/abc12"])
    assert m["chrome"] == 0.5 and m["precision"] == 0.5
    assert listing.score_doc(truth, pred, "https://s.test/", {"label"})["chrome"] == 0.0     # title alone would not see it
    nourl = listing.score_doc(truth, [{"title": "Whatever"}], "https://s.test/", set(), ["#", "/c/abc12"])
    assert nourl["chrome"] == 0.0                                                            # no url, no url verdict


def test_title_or_text_matching_for_pages_whose_item_is_a_quote():
    truth = [{"title": "\u201cThe world as we have created it is a process of our thinking.\u201d"}]
    pred = [{"title": "(about)", "text": '"The world as we have created it is a process of our thinking."'}]
    assert listing.score_doc(truth, pred, "https://s.test/", set())["tp"] == 0
    assert listing.score_doc(truth, pred, "https://s.test/", set(), match="title_or_text")["tp"] == 1
    docs = {d["family"]: d["match"] for d in listing.build_docs()}
    assert docs["quotes:toscrape_quotes"] == "title_or_text" and docs["clean:toscrape_quotes"] == "title_or_text"
    assert docs["shop:navgrid"] == "title"


def test_price_scoring_survives_currency_prefixes_and_formats():
    assert listing._price("Rs. 1,195") == 1195.0
    assert listing._price("1.234,56 \u20ac") == 1234.56
    assert listing._price("\u20b91,62,393") == 162393.0
    assert listing._price("$12.50") == 12.5 and listing._price("n/a") is None and listing._price(None) is None


def test_listing_run_keeps_one_row_per_document(tmp_path):
    from benchmarks.runner import RunContext

    docs_in = listing.build_docs()

    class Ctx(RunContext):
        def __init__(self):
            super().__init__(out_dir=tmp_path, isolation="none", tools=None, repeats=1, quick=False)

        def tools_for(self, suite):
            return ["fake"]

        def run_worker(self, tool, suite, params, timeout=1200, tag=""):
            by_id = {d["id"]: d for d in docs_in}
            res = [{"id": d["id"], "items": [{"title": i["title"]} for i in by_id[d["id"]]["items"]], "ms": 2.0, "error": None}
                   for d in params["docs"]]
            return {"ok": True, "data": {"results": res}}

    out = listing.run(Ctx())["tools"]["fake"]
    assert len(out["docs"]) == len(docs_in) == out["groups"]["all"]["n"]
    row = out["docs"][0]
    assert {"id", "split", "family", "n_truth", "n_pred", "tp", "exact", "exact_items", "f1", "ms"} <= set(row)
    assert all(r["n_pred"] == r["n_truth"] for r in out["docs"]) and "exact_items" in out["groups"]["all"]


def test_render_detect_confusion_matrix():
    rows = [(True, True), (True, False), (False, False), (False, True), (False, False)]
    c = render_detect.confusion(rows)
    assert (c["tp"], c["fn"], c["fp"], c["tn"]) == (1, 1, 1, 2)
    assert c["recall"] == 0.5 and c["false_escalation_rate"] == pytest.approx(1 / 3, abs=1e-3) and c["precision"] == 0.5


def test_grid_coverage_counts_titles_present_in_the_markdown():
    docs = [{"id": "a", "split": "dev", "template": "t1", "titles": ["Alpha one", "Beta two"]},
            {"id": "b", "split": "dev", "template": "t2", "titles": ["Gamma three"]}]
    results = [{"id": "a", "output": "# Page\n\nalpha ONE and more"}, {"id": "b", "output": "nothing here"}]
    cov = markdown.grid_coverage(docs, results)
    assert cov["all"]["coverage"] == pytest.approx(1 / 3, abs=1e-3) and cov["template:t1"]["coverage"] == 0.5
    assert cov["template:t2"]["coverage"] == 0.0 and cov["dev"]["items"] == 3


def test_grid_coverage_reports_the_scrape_path_and_how_much_of_the_page_it_keeps():
    docs = [{"id": "a", "split": "dev", "template": "t1", "titles": ["Alpha one", "Beta two"], "page_words": 100},
            {"id": "b", "split": "dev", "template": "t2", "titles": ["Gamma three"], "page_words": 50}]
    results = [{"id": "a", "output": "", "outputs": {"markdown": "alpha one beta two " + "word " * 80, "fit_markdown": ""}},
               {"id": "b", "output": "", "outputs": {"markdown": "gamma three " + "word " * 40,
                                                     "fit_markdown": "gamma three " + "word " * 8}}]
    full, fit = (markdown.grid_coverage(docs, results, key=k) for k in ("markdown", "fit_markdown"))
    assert full["all"]["coverage"] == 1.0 and fit["all"]["coverage"] == pytest.approx(1 / 3, abs=1e-3)
    assert fit["template:t1"]["share_min"] == 0.0 and fit["template:t2"]["share_min"] == pytest.approx(0.2, abs=1e-3)
    assert fit["all"]["share_min"] == 0.0 and 0 < fit["all"]["share_mean"] < full["all"]["share_mean"]


def test_the_scrape_adapter_returns_both_markdowns_and_the_package_name_is_the_distribution():
    adapter = load_adapter("omniscrape")
    d = next(x for x in GRID if "navgrid" in x["id"])
    out = adapter.scrape_markdown(read_text(d["html_path"]), d["truth"]["url"])
    assert set(out) == {"markdown", "fit_markdown", "fit_method"} and all(isinstance(v, str) for v in out.values())
    assert out["fit_method"] in {"main", "listing", "main+listing", "page"}
    assert adapter.scrape_path is True and adapter.package == "omni-scraper"
    assert markdown.has_scrape_path("omniscrape") and not markdown.has_scrape_path("trafilatura")
    assert markdown.visible_word_count("<html><head><title>x y</title></head><body><p>one two</p><script>a b c</script></body></html>") == 2


def _naive_needs_js(html: str) -> bool:
    """The single rule the review found that solved the first corpus: strip landmarks, count the text that is left."""
    root = lxml.html.fromstring(html)
    has_script = bool(root.xpath("//script[not(@type='application/ld+json')]"))
    for bad in root.xpath("//script|//style|//noscript|//header|//footer|//nav|//aside"):
        bad.drop_tree()
    return len(html) >= 1500 and has_script and len(" ".join(root.text_content().split())) < 200


def test_no_single_visible_text_rule_solves_the_render_corpus():
    docs = [d for d in render_detect.build_docs() if d["kind"] not in render_detect.STATIC_KINDS]
    verdicts = [(d, _naive_needs_js(read_text(d["html_path"]))) for d in docs]
    missed = {d["kind"] for d, v in verdicts if d["needs_js"] and not v}
    false_alarms = {d["kind"] for d, v in verdicts if not d["needs_js"] and v}
    assert {"div_footer_shell", "seo_text_shell", "consent_shell"} <= missed
    assert {"login_page", "media_gallery", "ssr_product_short", "error_404"} <= false_alarms
    for split in ("dev", "holdout"):                        # both classes keep look-alikes in both splits
        assert {d["kind"] for d, v in verdicts if d["split"] == split and (v != d["needs_js"])}


def test_local_site_pages_are_fixtures_byte_for_byte():
    by_kind = {d["truth"]["kind"]: d for d in RENDER}
    assert read_text(next(d for d in RENDER if d["id"] == "gen_local_js_01")["html_path"]) == js_page_html("1")
    assert read_text(by_kind["local_spa"]["html_path"]) == SPA_HTML
    assert all(d["truth"]["needs_js"] for d in RENDER if d["truth"]["kind"].startswith("local_"))
    assert sum(1 for d in RENDER if d["truth"]["kind"] == "local_js") == 3


def test_ldtrap_pages_hold_a_four_item_json_ld_list_next_to_the_real_cards():
    pages = [d for d in GRID if d["truth"]["template"] == "ldtrap"]
    assert len(pages) >= 2 and all(d["split"] == "holdout" for d in pages)
    for d in pages:
        html = read_text(d["html_path"])
        ld = [json.loads(s) for s in lxml.html.fromstring(html).xpath("//script[@type='application/ld+json']/text()")]
        lists = [x for x in ld if x["@type"] == "ItemList"]
        assert len(lists) == 1 and len(lists[0]["itemListElement"]) == 4 and any(x["@type"] == "BreadcrumbList" for x in ld)
        assert d["truth"]["n_items"] >= 24                                       # truth = the DOM cards, not the JSON-LD
        assert {i["title"] for i in d["truth"]["items"]}.isdisjoint(
            {e["item"]["name"] for e in lists[0]["itemListElement"]})


def test_quick_runs_keep_every_family_template_and_kind():
    full, quick = listing.build_docs(), listing.build_docs(True)
    assert {(d["split"], d["family"]) for d in full} == {(d["split"], d["family"]) for d in quick} and len(quick) < len(full)
    gfull, gquick = markdown.grid_docs(False), markdown.grid_docs(True)
    assert {(d["split"], d["template"]) for d in gfull} == {(d["split"], d["template"]) for d in gquick}
    rfull, rquick = render_detect.build_docs(), render_detect.build_docs(True)
    gen = lambda docs: {(d["split"], d["kind"]) for d in docs if d["kind"] not in render_detect.STATIC_KINDS}  # noqa: E731
    assert gen(rfull) == gen(rquick) and any(d["kind"] == "static_corpus" for d in rquick)


def test_report_flattens_the_metrics_later_phases_gate_on(tmp_path):
    grid = {"all": {"coverage": 0.9, "share_min": 0.07}}
    run = {"suites": {
        "listing": {"tools": {"t": {"ok": True, "groups": {"all": {"f1": 0.5, "exact": 0.6, "exact_items": 0.4, "recall": 0.5,
                                                                    "chrome": 0.1, "url_acc": 0.8, "price_acc": 0.7}}}}},
        "render_detect": {"tools": {"t": {"ok": True, "groups": {
            "synthetic:dev": {"false_escalation_rate": 0.1, "recall": 0.5}, "synthetic:holdout": {"false_escalation_rate": 0.2},
            "kind:static_corpus": {"false_escalation_rate": 0.0}}}}},
        "markdown": {"tools": {"t": {"ok": True, "groups": {"all": {"f1": 0.99}},
                                     "grid_coverage_scrape": {"markdown": grid, "fit_markdown": grid},
                                     "scrape_fit_f1": {"all": 0.98}}}}}}
    keys = {k for _, _, k, _ in report.flatten(run)}
    assert {"exact_items[all]", "url_acc[all]", "price_acc[all]", "false_escalation_rate[synthetic:dev]",
            "false_escalation_rate[synthetic:holdout]", "false_escalation_rate[kind:static_corpus]",
            "grid_coverage_scrape[markdown]", "grid_coverage_scrape[fit_markdown]", "fit_share_min",
            "scrape_fit_f1[all]"} <= keys
    assert {k.split("[")[0] for k in keys} <= set(report.METRICS)          # every metric has a label and a direction


def test_compare_warns_when_the_document_sets_differ(tmp_path):
    for name, n in (("a", 12), ("b", 37)):
        d = tmp_path / name
        d.mkdir()
        (d / "listing.json").write_text(json.dumps({"suite": "listing", "params": {"docs": n}, "tools": {
            "t": {"ok": True, "groups": {"all": {"f1": 0.5 + n / 100}}}}}), encoding="utf-8")
    lines = report.compare(tmp_path / "a", tmp_path / "b")
    assert lines[0].startswith("warning: listing was run on 12 documents") and any("F1[all]" in x for x in lines)


def test_realworld_robots_check_reads_the_sites_own_file(monkeypatch):
    from benchmarks.realworld.run import robots_allowed

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"User-agent: *\nDisallow: /private\n"

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Reply())
    assert robots_allowed("https://x.test/ok") is True and robots_allowed("https://x.test/private/a") is False
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert robots_allowed("https://x.test/ok") is None


def test_suites_are_registered_and_the_adapter_implements_them(tmp_path):
    for suite in ("listing", "render_detect"):
        assert suite in ALL_SUITES and SUITE_TOOLS[suite] == ["omniscrape"]
    adapter = load_adapter("omniscrape")
    d = next(x for x in GRID if "navgrid" in x["id"])
    items = adapter.listings(read_text(d["html_path"]), d["truth"]["url"])
    assert isinstance(items, list)
    shell = next(x for x in RENDER if x["truth"]["kind"] == "app_shell_footer")
    assert isinstance(adapter.needs_js(read_text(shell["html_path"]), shell["truth"]["url"]), bool)


def test_workers_return_one_result_per_document_even_when_the_adapter_fails():
    class Broken:
        def listings(self, html, url):
            raise RuntimeError("boom")

        def needs_js(self, html, url):
            raise RuntimeError("boom")

    docs = [{"id": d["id"], "html_path": d["html_path"], "url": d["truth"]["url"]} for d in GRID[:2]]
    out = listing.worker(_Skip(Broken()), {"docs": docs})["results"]
    assert [r["id"] for r in out] == [d["id"] for d in docs] and all(r["error"] for r in out)
    out = render_detect.worker(_Skip(Broken()), {"docs": docs})["results"]
    assert all(r["error"] and r["pred"] is False for r in out)


class _Skip:
    """Warm-up calls adapters once before timing; this wrapper swallows only that first call."""

    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    def _once(self, name, html, url):
        self.calls += 1
        if self.calls == 1:
            return [] if name == "listings" else False
        return getattr(self.inner, name)(html, url)

    def listings(self, html, url):
        return self._once("listings", html, url)

    def needs_js(self, html, url):
        return self._once("needs_js", html, url)


def test_realworld_targets_cover_the_twelve_reported_sites():
    from benchmarks.realworld.run import TARGETS

    ids = {t["id"] for t in TARGETS}
    assert len(TARGETS) == 12 and {"hacker_news", "bbc_news", "amazon_in", "quotes_js", "blinkit", "imdb_top"} <= ids
    assert all(t["url"].startswith("https://") for t in TARGETS)


def test_listing_corpus_has_every_family_in_both_splits():
    docs = listing.build_docs()
    families = {(d["split"], d["family"].split(":")[0]) for d in docs}
    assert {("dev", "shop"), ("dev", "rank"), ("dev", "news"), ("holdout", "shop"), ("holdout", "rank"),
            ("holdout", "news"), ("holdout", "clean")} <= families
    assert sum(1 for d in docs if d["family"].startswith("clean:")) >= 15
    assert all(d["items"] for d in docs)
    json.dumps([d["noise"] for d in docs])


async def test_realworld_run_skips_targets_that_robots_txt_disallows(monkeypatch):
    import omniscrape
    from benchmarks.realworld import run as rw

    fetched = []

    async def fake_scrape(url, **kw):
        fetched.append(url)
        raise RuntimeError("stop")

    monkeypatch.setattr(rw, "robots_allowed", lambda url, *a, **k: False)
    monkeypatch.setattr(omniscrape, "scrape", fake_scrape)
    target = {"id": "x", "category": "c", "url": "https://x.test/"}
    row = await rw.run_target(target, False, 5.0)
    assert fetched == [] and row["ok"] is False and "robots.txt" in row["skipped"]
    row = await rw.run_target(target, False, 5.0, ignore_robots=True)
    assert fetched == ["https://x.test/"] and "skipped" not in row


def test_omniscrape_adapter_reports_the_version_of_the_code_it_runs(monkeypatch):
    """The 0.4.0 results were labelled 0.3.0: the label came from the installed package's record, not from the measured code."""
    import importlib.metadata

    import omniscrape

    monkeypatch.setattr(importlib.metadata, "version", lambda name: "0.0.1")
    assert load_adapter("omniscrape").version() == omniscrape.__version__
