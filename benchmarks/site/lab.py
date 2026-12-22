"""The crawl lab: small deterministic sites for the ``crawl_*`` suites, all of them logging what they serve (aiohttp).

    python -m benchmarks.site.lab --kind multi --ports 8001,8002,8003,8004 --config config.json

Kinds: ``multi`` (one site per port, each with its own latency), ``resume`` (one site that can hold requests after N
pages, so that a crawl can be killed at an exact point), ``js`` (content and links that exist only after a script ran),
``focus`` (one topic hidden among nine others) and ``proxy`` (a site plus forwarding proxies, some dead, some slow).

Control endpoints on the first port: ``/__log`` (the request log), ``/__state`` (served and held counts), ``/__truth``
(what only the orchestrator may know), ``/__release`` (answer held requests and stop holding), ``/__reset``.
Latency is fixed, never random: two runs of a tool meet the same server.
"""

import argparse
import asyncio
import json
import secrets
import time
from typing import Any, Optional

from aiohttp import web

from benchmarks.site.proxy_server import VIA_HEADER, ForwardingProxy
from benchmarks.site.truth import FOCUS_KEYWORDS, IGNORED, chain_graph, focus_graph, listing_graph, tree_graph


def page_html(title: str, links: list[str], extra: str = "") -> str:
    anchors = "".join(f'<li><a href="{href}">{href}</a></li>' for href in links)
    filler = f"<p>{title} is a test page of the crawl lab. It has a paragraph of ordinary text and a list of links.</p>" * 3
    return (f"<!DOCTYPE html><html><head><title>{title}</title></head><body><h1>{title}</h1>"
            f"{filler}{extra}<ul>{anchors}</ul></body></html>")


class Lab:
    def __init__(self, kind: str, ports: list[int], config: dict[str, Any]):
        self.kind, self.ports, self.config = kind, ports, config
        self.log: list[dict[str, Any]] = []
        self.served = 0
        self.held = 0
        self.gated_at: Optional[float] = None
        self.released: Optional[asyncio.Event] = None
        self.hold_after = config.get("hold_after")
        self.relevant: set[str] = set()
        self.tokens: dict[str, str] = {}
        self.leaf_of: dict[str, str] = {}
        if kind == "focus":
            graph, self.relevant = focus_graph()
            self.graphs = [graph]
        elif kind == "multi":
            # every site but the last is discovered a few pages at a time; the last (the slow one) all at once
            self.graphs = [chain_graph(n) for n in config["pages"][:-1]] + [listing_graph(config["pages"][-1])]
        elif kind == "js":
            static, scripted = config["static"], config["scripted"]
            graph = {"/": [f"/s/{i}" for i in range(static)] + [f"/j/{i}" for i in range(scripted)]}
            graph.update({f"/s/{i}": ["/", f"/s/{(i + 1) % static}"] for i in range(static)})
            self.graphs = [graph]
            for i in range(scripted):
                self.tokens[f"/j/{i}"] = "token-" + secrets.token_hex(8)
                self.leaf_of[f"/j/{i}"] = f"/leaf/{secrets.token_hex(8)}"
        elif kind == "proxy":
            self.graphs = [{f"/item/{i}": [] for i in range(config["pages"])}]
        else:
            self.graphs = [tree_graph(config["pages"])]

    def latency(self, site: int) -> float:
        value = self.config.get("latency_ms", 5)
        return (value[site] if isinstance(value, list) else value) / 1000

    def app(self, site: int) -> web.Application:
        graph = self.graphs[site]

        async def serve(request: web.Request) -> web.Response:
            path = request.path
            entry = {"t0": time.monotonic(), "site": site, "path": path, "via": request.headers.get(VIA_HEADER)}
            if path not in IGNORED and self.hold_after is not None and self.served + 1 > self.hold_after:
                self.held += 1
                self.gated_at = self.gated_at or time.monotonic()
                assert self.released is not None
                await self.released.wait()
                return web.Response(status=503, text="held")   # the crawl that asked is gone by now; not logged
            if path not in IGNORED:
                self.served += 1
            await asyncio.sleep(self.latency(site))
            response = self._answer(path, graph)
            entry.update(t1=time.monotonic(), status=response.status)
            self.log.append(entry)
            return response

        app = web.Application()
        if site == 0:
            app.router.add_get("/__log", self._log)
            app.router.add_get("/__state", self._state)
            app.router.add_get("/__truth", self._truth)
            app.router.add_get("/__release", self._release)
            app.router.add_get("/__reset", self._reset)
        app.router.add_get("/{tail:.*}", serve)
        return app

    def _answer(self, path: str, graph: dict[str, list[str]]) -> web.Response:
        if path == "/robots.txt":
            return web.Response(text="User-agent: *\nDisallow:\n")
        if self.kind == "js":
            if path.startswith("/j/") and path in self.tokens:
                return web.Response(text=self._scripted_page(path), content_type="text/html")
            if path.startswith("/api/c/") and (key := "/j/" + path.rsplit("/", 1)[1]) in self.tokens:
                # a normal amount of text: an almost empty page is taken for a block page by some tools' own checks
                items = [f"Catalog entry {i}: a lamp with a brass stem, a linen shade and a two year warranty."
                         for i in range(8)]
                return web.json_response({"token": self.tokens[key], "next": self.leaf_of[key], "items": items})
            if path in self.leaf_of.values():
                return web.Response(text=page_html("Leaf", ["/"]), content_type="text/html")
        if path not in graph:
            return web.Response(status=404, text="not found")
        title = "Home" if path == "/" else path.strip("/").replace("/", " ")
        return web.Response(text=page_html(title, graph[path]), content_type="text/html")

    def _scripted_page(self, path: str) -> str:
        """An empty root; a synchronous request fills it, so the content is there as soon as the page has loaded and no
        tool is judged on how long it waits. The address of the next page only comes from the answer."""
        number = path.rsplit("/", 1)[1]
        return (f"<!DOCTYPE html><html><head><title>Catalog {number}</title></head><body><div id='root'></div><script>"
                f"var x = new XMLHttpRequest(); x.open('GET', '/api/c/{number}', false); x.send();"
                "var d = JSON.parse(x.responseText), root = document.getElementById('root');"
                "var h = document.createElement('h1'); h.textContent = 'Catalog'; root.appendChild(h);"
                "var p = document.createElement('p'); p.textContent = d.token; root.appendChild(p);"
                "d.items.forEach(function (t) { var i = document.createElement('p'); i.textContent = t; root.appendChild(i); });"
                "var a = document.createElement('a'); a.setAttribute('href', d.next); a.textContent = 'More';"
                "root.appendChild(a);</script></body></html>")

    async def _log(self, _: web.Request) -> web.Response:
        return web.json_response(self.log)

    async def _state(self, _: web.Request) -> web.Response:
        age = time.monotonic() - self.gated_at if self.gated_at else 0.0
        return web.json_response({"served": self.served, "held": self.held, "gate_age": age})

    async def _truth(self, _: web.Request) -> web.Response:
        expected = [sorted(g) for g in self.graphs]
        return web.json_response({"expected": expected, "relevant": sorted(self.relevant), "keywords": list(FOCUS_KEYWORDS),
                                  "tokens": self.tokens, "leaves": sorted(self.leaf_of.values())})

    async def _release(self, _: web.Request) -> web.Response:
        self.hold_after = None
        assert self.released is not None
        self.released.set()
        return web.json_response({"ok": True})

    async def _reset(self, _: web.Request) -> web.Response:
        self.log.clear()
        self.served = self.held = 0
        self.gated_at = None
        self.hold_after = self.config.get("hold_after")
        self.released = asyncio.Event()
        return web.json_response({"ok": True})


async def serve_forever(lab: Lab) -> None:
    lab.released = asyncio.Event()
    for site, port in enumerate(lab.ports[:len(lab.graphs)]):
        runner = web.AppRunner(lab.app(site), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
    for i, spec in enumerate(lab.config.get("proxies", [])):
        if spec["state"] == "refused":
            continue                                    # nobody listens on its port
        proxy = ForwardingProxy(i, lab.config["user"], lab.config["password"],
                                delay=spec.get("delay", 0.0), drop=spec["state"] == "drop")
        await proxy.start(spec["port"])
    await asyncio.Event().wait()


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", required=True, choices=["multi", "resume", "js", "focus", "proxy"])
    ap.add_argument("--ports", required=True)
    ap.add_argument("--config", default="{}", help="JSON object")
    args = ap.parse_args(argv)
    lab = Lab(args.kind, [int(p) for p in args.ports.split(",")], json.loads(args.config))
    asyncio.run(serve_forever(lab))


if __name__ == "__main__":
    main()
