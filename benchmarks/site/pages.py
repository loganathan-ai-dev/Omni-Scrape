"""HTML of the local test site's JavaScript pages, kept free of aiohttp so the corpus generators can import it.

``server.py`` serves these; ``corpus/render_cases.py`` stores copies as render-detection fixtures, so the pages the
crawl and render benchmarks actually load are the ones the detector is measured on.
"""


def js_page_html(i: str) -> str:
    """``/js/{i}``: an empty root that a script fills in."""
    return (f"<!DOCTYPE html><html><head><title>JS {i}</title></head><body><div id=\"root\"></div>"
            f"<script>document.getElementById('root').innerHTML='<h1>Rendered {i}</h1><p class=\"msg\">"
            f"Hydrated content for page {i}</p><ul>' + [1,2,3].map(n => '<li class=\"item\">Item '+n+'</li>').join('') + '</ul>';"
            f"</script></body></html>")


SPA_HTML = ("<!DOCTYPE html><html><head><title>Catalog</title></head><body><div id='app'>Loading</div><script>"
            "fetch('/api/items').then(r=>r.json()).then(d=>{document.getElementById('app').innerHTML="
            "d.items.map(i=>'<div class=\"product\"><h2>'+i.name+'</h2><span class=\"price\">$'+i.price+'</span></div>').join('');});"
            "</script></body></html>")


def globals_html() -> str:
    """``/globals``: the page defines a global (like ``window.__NEXT_DATA__``) that evaluate actions are meant to read."""
    return ("<!DOCTYPE html><html><head><title>Globals</title><script>window.APP = {x: 1};</script></head>"
            "<body><h1>Globals</h1><p>The page defines window.APP in its own script.</p></body></html>")


def quotes_js_html() -> str:
    """``/quotes-js``: like quotes.toscrape.com/js/, the quotes are a data blob that a script writes with document.write."""
    data = ", ".join('{"text": "Quote number %d about rendering", "author": {"name": "Author %d"}, "tags": ["js", "demo"]}'.replace("%d", str(i))
                     for i in range(5))
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>Quotes JS</title></head><body>'
            '<div class="container"><h1><a href="/">Quotes JS</a></h1><p><a href="/login">Login</a></p>'
            f'<script>var data = [{data}];'
            "for (var i in data) { var d = data[i]; document.write(\"<div class='quote'><span class='text'>\" + d['text'] + "
            "\"</span><small class='author'>\" + d['author']['name'] + \"</small></div>\"); }</script>"
            '<nav><ul class="pager"><li class="next"><a href="/js/page/2/">Next</a></li></ul></nav></div>'
            '<footer class="footer"><p class="text-muted">Quotes by: <a href="/">Demo</a></p></footer></body></html>')


def shell_footer_html() -> str:
    """``/shell-footer``: an empty app root, a long server-rendered footer (so a visible-text check passes) and a script
    that renders the products."""
    footer = " ".join(f'<a href="/f/{i}">Footer link number {i} about delivery and returns</a>' for i in range(14))
    return ('<!DOCTYPE html><html><head><title>Grocer</title></head><body><div id="root"></div>'
            f'<footer><p>Delivery in minutes, every day of the week.</p>{footer}</footer>'
            "<script>document.getElementById('root').innerHTML = '<h1>Fresh today</h1><ul>' + [1,2,3,4].map(function (n) "
            "{ return '<li class=\"product\">Rendered product ' + n + '</li>'; }).join('') + '</ul>';</script></body></html>")


def whoami_html(headers: dict[str, str]) -> str:
    """``/whoami``: the request headers the server received (``#headers``) and what the page's own JavaScript reports
    about the browser (``#js``). The fingerprint probe reads both to check that the user agent, the client hints and
    ``navigator`` agree with each other."""
    import html as _html
    import json as _json

    shown = _json.dumps(headers, indent=1, sort_keys=True)
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Who am I</title></head><body><h1>Who am I</h1>"
            f"<pre id=\"headers\">{_html.escape(shown)}</pre><pre id=\"js\">pending</pre>"
            "<script>(function () {"
            "var d = navigator.userAgentData;"
            "var info = {userAgent: navigator.userAgent,"
            " userAgentData: d ? {brands: d.brands.map(function (b) { return {brand: b.brand, version: b.version}; }),"
            " platform: d.platform, mobile: d.mobile} : null,"
            " platform: navigator.platform, webdriver: navigator.webdriver,"
            " languages: navigator.languages ? Array.prototype.slice.call(navigator.languages) : null,"
            " workerBrands: null, platformVersion: null};"
            "var pending = 2;"
            "function done() { if (--pending === 0) { var el = document.getElementById('js');"
            " el.textContent = JSON.stringify(info); el.setAttribute('data-ready', '1'); } }"
            # a dedicated worker has its own navigator: Chrome puts the brands there too (empty under a user-agent override)
            "try {"
            " var url = URL.createObjectURL(new Blob([\"postMessage(navigator.userAgentData ?"
            " navigator.userAgentData.brands.map(function (b) { return b.brand; }) : null);\"], {type: 'text/javascript'}));"
            " var w = new Worker(url), wdone = false;"
            " var finish = function () { if (!wdone) { wdone = true; w.terminate(); done(); } };"
            " w.onmessage = function (e) { info.workerBrands = e.data; finish(); };"
            " w.onerror = finish;"
            " setTimeout(finish, 3000);"
            "} catch (e) { done(); }"
            "if (d && d.getHighEntropyValues) {"
            " d.getHighEntropyValues(['platformVersion']).then(function (v) { info.platformVersion = v.platformVersion; done(); },"
            " function () { done(); });"
            "} else { done(); }"
            "})();</script></body></html>")


def tracker_ref_html() -> str:
    """``/tracker-ref``: references well-known analytics hosts. CI has internet access, so a normal fetcher really does load
    them; a tracker-blocking fetcher must abort these requests, and the Phase D test asserts that through request
    interception, not through the page content."""
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Tracker reference</title>"
            "<script async src=\"https://www.googletagmanager.com/gtm.js?id=GTM-TEST\"></script>"
            "<script async src=\"https://www.google-analytics.com/analytics.js\"></script></head>"
            "<body><h1>Tracker reference</h1><p>This page loads an analytics script and a tag manager script.</p></body></html>")
