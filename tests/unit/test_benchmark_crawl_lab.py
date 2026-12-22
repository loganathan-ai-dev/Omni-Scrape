"""The crawl lab: truth is what the server served. Link graphs, the functions that score a request log, the lab server
and forwarding proxy themselves, and OmniScrape's adapter against them."""

import tempfile
import threading
import urllib.error
import urllib.request

import pytest

from benchmarks.site import truth
from benchmarks.suites.crawl_proxy import proxy_specs


def request(path, t, site=0, status=200, via=None, took=0.1):
    return {"t0": t, "t1": t + took, "site": site, "path": path, "status": status, "via": via}


def reachable(graph):
    seen, queue = {"/"}, ["/"]
    while queue:
        for link in graph[queue.pop()]:
            if link not in seen:
                seen.add(link)
                queue.append(link)
    return seen


@pytest.mark.parametrize("graph", [truth.tree_graph(50), truth.chain_graph(50), truth.listing_graph(20),
                                   truth.focus_graph()[0]])
def test_every_page_of_a_lab_site_is_reachable(graph):
    assert reachable(graph) == set(graph)


def test_focus_site_is_deterministic_and_the_topic_is_a_small_part_of_it():
    links, relevant = truth.focus_graph()
    assert (links, relevant) == truth.focus_graph()
    assert relevant <= set(links) and len(relevant) == 45 and len(relevant) / len(links) < 0.11
    addressed = [p for p in relevant if "solar" in p]
    assert 0.7 < len(addressed) / len(relevant) < 1                       # a scorer is helped, not handed the answer
    assert any("solar" in p for p in set(links) - relevant - {"/"})       # and there is keyword bait


def test_multi_metrics_time_order_and_coverage():
    expected = [{"/", "/p/0"}, {"/", "/p/0"}]
    log = [request("/", 0.0), request("/", 0.0, site=1, took=1.0), request("/p/0", 0.2), request("/p/0", 1.0, site=1, took=1.0),
           request("/robots.txt", 0.0)]
    m = truth.multi_metrics(log, expected, slow=1)
    assert m["coverage"] == 1.0 and m["total_s"] == 2.0 and m["fast_done_s"] == pytest.approx(0.3)
    assert m["slow_share_when_fast_done"] == 0.0 and m["duplicate_requests"] == 0 and m["requests"] == 4
    blocked = log[:2] + [request("/p/0", 1.0, site=1, took=1.0), request("/p/0", 2.0)]
    assert truth.multi_metrics(blocked, expected, slow=1)["slow_share_when_fast_done"] == 1.0
    partial = truth.multi_metrics(log[:2], expected, slow=1)
    assert partial["coverage"] == 0.5 and partial["fast_done_s"] is None


def test_js_metrics_need_the_text_back_and_the_link_followed():
    tokens, leaves = {"/j/0": "tok-a", "/j/1": "tok-b"}, {"/leaf/x", "/leaf/y"}
    pages = [{"url": "http://h:1/j/0", "html": "<p>tok-a</p>"}, {"url": "http://h:1/j/1", "html": "<p>tok-a</p>"}]
    m = truth.js_metrics([request("/j/0", 0), request("/leaf/x", 1)], tokens, leaves, pages)
    assert (m["js_text_found"], m["js_links_found"], m["js_content_found"]) == (0.5, 0.5, 0.5)
    assert truth.js_metrics([], tokens, leaves, [])["js_content_found"] == 0.0


def test_resume_metrics_count_lost_and_repeated_pages():
    log = [request("/", 0), request("/p/0", 1), request("/p/0", 2), request("/p/1", 3, status=503), request("/x", 4)]
    m = truth.resume_metrics(log, {"/", "/p/0", "/p/1"})
    assert (m["lost_pages"], m["repeated_pages"]) == (1, 1)


def test_focus_metrics_count_distinct_pages_in_server_order():
    log = [request(p, t) for t, p in enumerate(["/", "/a", "/a", "/r1", "/b", "/r2", "/r3"])]
    m = truth.focus_metrics(log, {"/r1", "/r2", "/r3"}, goal=2, budget=3)
    assert m["pages_to_goal"] == 5 and m["found_in_budget"] == 0.5 and m["relevant_fetched"] == 3
    assert truth.focus_metrics(log, {"/zz"}, goal=1, budget=3)["pages_to_goal"] is None


def test_proxy_metrics_count_only_pages_a_proxy_delivered_and_the_tool_handed_back():
    log = [request("/item/0", 0, via="1"), request("/item/1", 1), request("/item/2", 2, via="1"),
           request("/item/3", 3, via="2")]
    expected = {f"/item/{i}" for i in range(4)}
    m = truth.proxy_metrics(log, expected, returned={"/item/0", "/item/1", "/item/3"})
    assert m["delivered"] == 2 and m["delivered_share"] == 0.5          # 1 skipped the proxy, 2 was not handed back
    assert m["direct_requests"] == 1 and m["proxies_used"] == 2


def test_steady_rate_ignores_start_and_tail():
    arrivals = [0.0] + [5.0 + i * 0.01 for i in range(100)] + [60.0]     # slow start, slow last retry
    assert truth.steady_rate(arrivals) == pytest.approx(100, rel=0.05)
    assert truth.steady_rate(arrivals[:10]) is None


def test_thirty_percent_of_the_proxies_are_dead_and_two_are_slow():
    specs = proxy_specs(list(range(9000, 9010)))
    assert specs == proxy_specs(list(range(9000, 9010)))
    assert sum(s["state"] != "ok" for s in specs) == 3 and sum(s["delay"] > 0 for s in specs) == 2


# ----------------------------------------------------------------- the server itself
def get(url, proxy=None, timeout=5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy} if proxy else {}))
    with opener.open(url, timeout=timeout) as response:
        return response.status, response.read().decode()


@pytest.fixture
def lab_of():
    pytest.importorskip("aiohttp")
    from benchmarks.suites._lab import LabServer

    servers = []

    def start(*args, **kwargs):
        servers.append(LabServer(*args, **kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


def test_the_server_counts_what_it_served_per_site(lab_of):
    lab = lab_of("multi", {"pages": [3, 3], "latency_ms": [0, 0]}, sites=2)
    for base in lab.bases:
        assert get(base + "/")[0] == 200
    get(lab.bases[1] + "/p/2")
    log = lab.get("/__log")
    assert sorted((r["site"], r["path"]) for r in log) == [(0, "/"), (1, "/"), (1, "/p/2")]
    lab.get("/__reset")
    assert lab.get("/__log") == []


def test_the_server_holds_requests_after_n_pages_until_released(lab_of):
    lab = lab_of("resume", {"pages": 5, "hold_after": 2, "latency_ms": 0})
    for path in ("/", "/p/0"):
        get(lab.bases[0] + path)
    outcome = []

    def held():
        try:
            outcome.append(get(lab.bases[0] + "/p/1", timeout=20)[0])
        except urllib.error.HTTPError as exc:
            outcome.append(exc.code)

    thread = threading.Thread(target=held)
    thread.start()
    for _ in range(200):
        if lab.get("/__state")["held"]:
            break
        thread.join(0.02)
    assert lab.get("/__state")["served"] == 2 and not outcome
    lab.get("/__release")
    thread.join(10)
    assert outcome == [503] and [r["path"] for r in lab.get("/__log")] == ["/", "/p/0"]
    assert get(lab.bases[0] + "/p/1")[0] == 200


def test_the_js_site_has_no_trace_of_its_script_only_content_in_the_page(lab_of):
    lab = lab_of("js", {"static": 2, "scripted": 2})
    facts = lab.get("/__truth")
    html = get(lab.bases[0] + "/j/0")[1]
    assert facts["tokens"]["/j/0"] not in html and "/leaf/" not in html
    assert facts["tokens"]["/j/0"] in get(lab.bases[0] + "/api/c/0")[1]


def test_the_forwarding_proxy_checks_credentials_and_marks_what_it_delivers(lab_of):
    from benchmarks.suites._lab import free_ports

    ok, dead = free_ports(2)
    config = {"pages": 2, "user": "u", "password": "made-up",
              "proxies": [{"port": ok, "state": "ok"}, {"port": dead, "state": "refused"}]}
    lab = lab_of("proxy", config)
    target = lab.bases[0] + "/item/0"
    assert get(target, proxy=f"http://u:made-up@127.0.0.1:{ok}")[0] == 200
    with pytest.raises(urllib.error.HTTPError) as refused:
        get(target, proxy=f"http://u:wrong@127.0.0.1:{ok}")
    assert refused.value.code == 407
    with pytest.raises(urllib.error.URLError):
        get(target, proxy=f"http://u:made-up@127.0.0.1:{dead}")
    assert [r["via"] for r in lab.get("/__log")] == ["0"]


# ----------------------------------------------------------------- our adapter against the lab
def test_omniscrape_adapter_crawls_several_sites_and_resumes(lab_of, tmp_path):
    from benchmarks.adapters import load_adapter

    adapter = load_adapter("omniscrape")
    lab = lab_of("multi", {"pages": [6, 6], "latency_ms": [0, 0]}, sites=2)
    expected = [set(p) for p in lab.get("/__truth")["expected"]]
    adapter.crawl_sites([b + "/" for b in lab.bases], 100, 4, 2, str(tmp_path))
    assert truth.multi_metrics(lab.get("/__log"), expected, slow=1)["coverage"] == 1.0
    lab.get("/__reset")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workdir:
        first = adapter.crawl_resumable(lab.bases[0] + "/", 100, 4, workdir)
        assert len(first) == len(expected[0])
    assert truth.resume_metrics([r for r in lab.get("/__log") if r["site"] == 0], expected[0])["lost_pages"] == 0


def test_omniscrape_adapter_crawls_through_local_proxies(lab_of, tmp_path):
    from benchmarks.adapters import load_adapter
    from benchmarks.suites._lab import free_ports

    ports = free_ports(3)
    config = {"pages": 6, "user": "u", "password": "made-up", "latency_ms": 0,
              "proxies": [{"port": ports[0], "state": "refused"}, {"port": ports[1], "state": "ok"},
                          {"port": ports[2], "state": "ok"}]}
    lab = lab_of("proxy", config)
    urls = [f"{lab.bases[0]}/item/{i}" for i in range(6)]
    proxies = [f"http://u:made-up@127.0.0.1:{p}" for p in ports]
    pages = load_adapter("omniscrape").crawl_proxy(urls, proxies, 2, 3, str(tmp_path))
    metrics = truth.proxy_metrics(lab.get("/__log"), {f"/item/{i}" for i in range(6)},
                                  {"/item/" + p["url"].rsplit("/", 1)[1] for p in pages})
    assert metrics["delivered_share"] == 1.0 and metrics["direct_requests"] == 0
