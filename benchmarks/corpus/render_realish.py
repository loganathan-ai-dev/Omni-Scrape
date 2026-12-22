"""Render-detection pages written like real framework output, by an independent reviewer rather than by the detector's
author: create-react-app / Vite / Next (pages and app router) / Nuxt 2 and 3 / Angular / SvelteKit / Ember / Gatsby shells,
htmx / Alpine / Vue / jQuery / Backbone pages that render lists with scripts, a Blinkit-like empty root with a very long
footer, and the complete look-alikes that must NOT start a browser (server-rendered stores and news, a widget mount on a
long article, login and contact forms, galleries, 404s, tiny pages with a tracker, a script that only sets the year).

``P[name] = (needs_js, html)``. They tuned the detector, so they live in the ``dev`` split of the render corpus; the
``holdout`` split still needs pages written by someone else.
"""
import json

BUNDLE_SRC = '<script defer="defer" src="/static/js/main.8f2a91c3.js"></script>'
HEAD_META = ('<meta charset="utf-8"/><link rel="icon" href="/favicon.ico"/><meta name="viewport" content="width=device-width,initial-scale=1"/>'
             '<meta name="theme-color" content="#000000"/><meta name="description" content="Web site created using create-react-app"/>'
             '<link rel="apple-touch-icon" href="/logo192.png"/><link rel="manifest" href="/manifest.json"/>')
CITIES = ["Mumbai", "Delhi", "Bengaluru", "Hyderabad", "Ahmedabad", "Chennai", "Kolkata", "Pune", "Jaipur", "Lucknow",
          "Kanpur", "Nagpur", "Indore", "Thane", "Bhopal", "Visakhapatnam", "Patna", "Vadodara", "Ghaziabad", "Ludhiana",
          "Agra", "Nashik", "Faridabad", "Meerut", "Rajkot", "Varanasi", "Srinagar", "Aurangabad", "Dhanbad", "Amritsar"]
CATS = ["Vegetables & Fruits", "Dairy & Breakfast", "Munchies", "Cold Drinks & Juices", "Instant & Frozen Food",
        "Tea, Coffee & Health Drinks", "Bakery & Biscuits", "Sweet Tooth", "Atta, Rice & Dal", "Dry Fruits, Masala & Oil",
        "Sauces & Spreads", "Chicken, Meat & Fish", "Paan Corner", "Organic & Premium", "Baby Care", "Pharma & Wellness",
        "Cleaning Essentials", "Home & Office", "Personal Care", "Pet Care", "Magazines", "Electronics & Electricals",
        "Toys & Games", "Stationery Needs", "Print Store", "E-Gift Cards", "Rakhi Gifts", "Kitchen & Dining"]
PROSE = ("The committee met on Tuesday to review the proposal for the new riverside park, which would replace a disused "
         "car park with gardens, a playground and a small amphitheatre. Residents who spoke at the meeting were broadly "
         "supportive, although several raised concerns about parking for the weekend market and the cost of maintaining "
         "the planting through the summer. The council's planning officer said a revised drawing would be published next "
         "month, and that a second consultation would run until the end of the year before any contract is awarded. ")


def html(head, body, lang="en"):
    return f'<!DOCTYPE html><html lang="{lang}"><head>{head}</head><body>{body}</body></html>'


def text_of(chars):
    out = ""
    while len(out) < chars:
        out += PROSE
    return out[:chars]


def blinkit_footer(chars):
    links = "".join(f'<li><a href="/cn/{c.lower().replace(" ", "-")}/cid/{i}">{c}</a></li>' for i, c in enumerate(CATS))
    useful = "".join(f'<li><a href="/{w.lower()}">{w}</a></li>' for w in ["About", "Careers", "Blog", "Privacy", "Terms", "FAQs",
                                                                          "Security", "Contact", "Partner", "Franchise", "Seller",
                                                                          "Warehouse", "Deliver", "Resources", "Recipes", "Bistro"])
    para = ("Blinkit is India's last minute app. Order groceries, fruits, vegetables, dairy, snacks and household essentials "
            "online and get them delivered to your doorstep in minutes. We deliver to " + ", ".join(CITIES) + ". ")
    seo = para
    while len(seo) < chars:
        seo += "Download the app for the fastest delivery of daily needs in " + ", ".join(CITIES[:12]) + ". "
    return (f'<div class="footer__container"><div class="footer-col"><h4>Useful Links</h4><ul>{useful}</ul></div>'
            f'<div class="footer-col"><h4>Categories</h4><ul>{links}</ul></div>'
            f'<div class="seo-copy"><p>{seo[:chars]}</p></div><div class="copyright">© Blink Commerce Private Limited, 2016-2026</div></div>')


P = {}
# ================================================================ positives (need JS)
P["cra_index"] = (True, html(HEAD_META + '<title>React App</title>' + BUNDLE_SRC + '<link href="/static/css/main.073c9b0a.css" rel="stylesheet">',
    '<noscript>You need to enable JavaScript to run this app.</noscript><div id="root"></div>'))
P["vite_react"] = (True, html('<meta charset="UTF-8" /><link rel="icon" type="image/svg+xml" href="/vite.svg" /><meta name="viewport" content="width=device-width, initial-scale=1.0" /><title>Acme Dashboard</title><script type="module" crossorigin src="/assets/index-DiwrgTda.js"></script><link rel="modulepreload" crossorigin href="/assets/vendor-BkQ1x2.js"><link rel="stylesheet" crossorigin href="/assets/index-D8b4DHJx.css">',
    '<div id="root"></div>'))
P["vite_vue"] = (True, html('<meta charset="UTF-8"><link rel="icon" href="/favicon.ico"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Kitchen Planner</title><script type="module" crossorigin src="/assets/index-4f1c9a.js"></script><link rel="stylesheet" href="/assets/index-77ab.css">',
    '<div id="app"></div>'))
nd = json.dumps({"props": {"pageProps": {}}, "page": "/account/orders", "query": {}, "buildId": "x9Qe2k", "nextExport": True,
                 "autoExport": True, "isFallback": False, "scriptLoader": []})
P["next_pages_csr"] = (True, html('<meta charset="utf-8"/><meta name="viewport" content="width=device-width"/><title>Orders</title><link rel="preload" href="/_next/static/css/a1.css" as="style"/><noscript data-n-css=""></noscript><script defer="" nomodule="" src="/_next/static/chunks/polyfills-c67a75d1b6f99dc8.js"></script><script src="/_next/static/chunks/webpack-1f3e.js" defer=""></script><script src="/_next/static/chunks/framework-2c79e2a64abdb08b.js" defer=""></script><script src="/_next/static/chunks/main-8b1b.js" defer=""></script><script src="/_next/static/chunks/pages/account/orders-77.js" defer=""></script>',
    f'<div id="__next"></div><script id="__NEXT_DATA__" type="application/json">{nd}</script>'))
P["next_app_bailout"] = (True, html('<meta charset="utf-8"/><meta name="viewport" content="width=device-width, initial-scale=1"/><link rel="stylesheet" href="/_next/static/css/2f1d.css" data-precedence="next"/><link rel="preload" as="script" fetchPriority="low" href="/_next/static/chunks/webpack-9a.js"/><script src="/_next/static/chunks/fd9d1056-2e.js" async=""></script><script src="/_next/static/chunks/main-app-0e.js" async=""></script><title>Cart | Acme</title>',
    '<!--$!--><template data-dgst="BAILOUT_TO_CLIENT_SIDE_RENDERING"></template><!--/$--><script src="/_next/static/chunks/webpack-9a.js" async=""></script><script>(self.__next_f=self.__next_f||[]).push([0]);self.__next_f.push([2,null])</script><script>self.__next_f.push([1,"1:HL[\\"/_next/static/css/2f1d.css\\",\\"style\\"]\\n2:I[5751,[],\\"\\"]\\n0:[[\\"$\\",\\"$L2\\",null,{\\"buildId\\":\\"k2\\"}]]\\n"])</script>'))
P["nuxt3_spa"] = (True, html('<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Booking</title><link rel="stylesheet" href="/_nuxt/entry.3f.css"><link rel="modulepreload" as="script" crossorigin href="/_nuxt/BCxq1.js"><script type="module" src="/_nuxt/BCxq1.js" crossorigin></script>',
    '<div id="__nuxt"></div><div id="teleports"></div><script type="application/json" data-nuxt-data="nuxt-app" data-ssr="false" id="__NUXT_DATA__">[{"serverRendered":1},false]</script><script>window.__NUXT__={};window.__NUXT__.config={public:{},app:{baseURL:"/",buildId:"a1",buildAssetsDir:"/_nuxt/",cdnURL:""}}</script>'))
NUXT2_STYLE = ("<style>#nuxt-loading{background:#fff;visibility:hidden;opacity:0;position:absolute;left:0;right:0;top:0;bottom:0;display:flex;"
               "justify-content:center;align-items:center;flex-direction:column;animation:nuxtLoadingIn 10s ease;animation-fill-mode:forwards;"
               "overflow:hidden}@keyframes nuxtLoadingIn{0%{visibility:hidden;opacity:0}20%{visibility:visible;opacity:0}100%{visibility:visible;"
               "opacity:1}}#nuxt-loading>div,#nuxt-loading>div:after{border-radius:50%;width:5rem;height:5rem}#nuxt-loading>div{font-size:10px;"
               "position:relative;text-indent:-9999em;border:.5rem solid #f5f5f5;border-left:.5rem solid #000;transform:translateZ(0);"
               "animation:nuxtLoading 1.1s infinite linear}#nuxt-loading.error>div{border-left:.5rem solid #ff4500;animation-duration:5s}"
               "@keyframes nuxtLoading{0%{transform:rotate(0)}100%{transform:rotate(1turn)}}</style>")
P["nuxt2_spa_loading"] = (True, html('<title>Fleet tracker</title><meta data-n-head="1" charset="utf-8"><meta data-n-head="1" name="viewport" content="width=device-width,initial-scale=1"><link rel="preload" href="/_nuxt/2c1.js" as="script"><link rel="preload" href="/_nuxt/app.js" as="script">',
    f'<div id="__nuxt">{NUXT2_STYLE}<script>window.addEventListener("error",function(){{var e=document.getElementById("nuxt-loading");e&&(e.className+=" error")}})</script><div id="nuxt-loading" aria-live="polite" role="status"><div>Loading...</div></div></div><script>window.__NUXT__={{config:{{_app:{{basePath:"/",assetsPath:"/_nuxt/",cdnURL:null}}}}}}</script><script src="/_nuxt/2c1.js"></script><script src="/_nuxt/app.js"></script>'))
P["angular_cli"] = (True, html('<meta charset="utf-8"><title>Inventory</title><base href="/"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" type="image/x-icon" href="favicon.ico"><link rel="stylesheet" href="styles.ef46db3751d8e999.css" media="print" onload="this.media=\'all\'"><noscript><link rel="stylesheet" href="styles.ef46db3751d8e999.css"></noscript>',
    '<app-root></app-root><script src="runtime.a1e3.js" type="module"></script><script src="polyfills.4b2.js" type="module"></script><script src="main.88c.js" type="module"></script>'))
P["angular_custom_prefix"] = (True, html('<meta charset="utf-8"><title>Claims portal</title><base href="/"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="styles.css"><link rel="icon" type="image/x-icon" href="favicon.ico"><meta name="description" content="Submit and track insurance claims online">',
    '<acme-root></acme-root><script src="runtime.js" type="module"></script><script src="main.js" type="module"></script>'))
P["angular_svg_spinner"] = (True, html('<meta charset="utf-8"><title>Portal</title><base href="/"><link rel="stylesheet" href="styles.css"><style>.app-loading{display:flex;justify-content:center;align-items:center;height:100vh}</style>',
    '<app-root><div class="app-loading"><svg class="spinner" viewBox="25 25 50 50"><circle class="path" cx="50" cy="50" r="20" fill="none" stroke-width="2" stroke-miterlimit="10"/></svg></div></app-root><script src="runtime.js" type="module"></script><script src="main.js" type="module"></script>'))
P["sveltekit_csr"] = (True, html('<meta charset="utf-8" /><link rel="icon" href="/favicon.png" /><meta name="viewport" content="width=device-width, initial-scale=1" /><link rel="modulepreload" href="/_app/immutable/entry/start.B1x.js"><link rel="modulepreload" href="/_app/immutable/chunks/entry.Cq.js"><link rel="modulepreload" href="/_app/immutable/entry/app.D3.js"><title>Notes</title>',
    '<div style="display: contents"><script>{__sveltekit_1dx0ab = {base: new URL(".", location).pathname.slice(0, -1)};const element = document.currentScript.parentElement;Promise.all([import("/_app/immutable/entry/start.B1x.js"),import("/_app/immutable/entry/app.D3.js")]).then(([kit, app]) => {kit.start(app, element);});}</script></div>'))
EMBER_CFG = ("%7B%22modulePrefix%22%3A%22tracker%22%2C%22environment%22%3A%22production%22%2C%22rootURL%22%3A%22%2F%22%2C%22locationType%22%3A"
             "%22history%22%2C%22EmberENV%22%3A%7B%22FEATURES%22%3A%7B%7D%7D%2C%22APP%22%3A%7B%22name%22%3A%22tracker%22%7D%7D")
P["ember_app"] = (True, html(f'<meta charset="utf-8"><meta http-equiv="X-UA-Compatible" content="IE=edge"><title>Tracker</title><meta name="description" content=""><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="tracker/config/environment" content="{EMBER_CFG}" /><link integrity="" rel="stylesheet" href="/assets/vendor-d41d8.css"><link integrity="" rel="stylesheet" href="/assets/tracker-1a2b.css">',
    '<script src="/assets/vendor-9f8e.js"></script><script src="/assets/tracker-7c6d.js"></script>'))
P["jquery_getjson_list"] = (True, html('<meta charset="utf-8"><title>Our stores</title><link rel="stylesheet" href="/css/site.css"><script src="https://code.jquery.com/jquery-3.7.1.min.js"></script>',
    '<div class="container"><h1>Store locator</h1><div class="filters"><select id="region"><option>All regions</option><option>North</option><option>South</option></select></div><ul class="store-list"></ul></div>'
    '<script>$(function(){$.getJSON("/api/stores.json",function(d){$.each(d.stores,function(i,s){$(".store-list").append("<li><strong>"+s.name+"</strong> "+s.address+"</li>")})})});</script>'))
P["backbone_todo"] = (True, html('<meta charset="utf-8"><title>Todos</title><link rel="stylesheet" href="css/app.css">',
    '<section class="todoapp"><header class="header"><h1>todos</h1><input class="new-todo" placeholder="What needs to be done?" autofocus></header><section class="main"><ul class="todo-list"></ul></section><footer class="footer"></footer></section>'
    '<script type="text/template" id="item-template"><div class="view"><label><%- title %></label></div></script><script src="js/underscore.js"></script><script src="js/backbone.js"></script><script src="js/app.js"></script>'))
P["blinkit_4500"] = (True, html('<meta charset="utf-8"><title>Blinkit: Groceries delivered in minutes</title><meta name="viewport" content="width=device-width,initial-scale=1"><script src="https://blinkit.com/static/js/vendor.2a.js" defer></script><script src="https://blinkit.com/static/js/app.9f.js" defer></script>',
    '<div id="app"></div><footer class="footer">' + blinkit_footer(3600) + '</footer>'))
P["blinkit_1200"] = (True, html('<meta charset="utf-8"><title>Blinkit</title><script src="/static/js/app.9f.js" defer></script><link rel="stylesheet" href="/s.css">',
    '<div id="app"></div><footer class="footer">' + blinkit_footer(300) + '</footer>'))
P["cookie_banner_ssr_root"] = (True, html('<meta charset="utf-8"><title>Flights</title><script src="/static/app.js" defer></script>',
    '<div id="onetrust-banner-sdk" class="otFlat" role="region" aria-label="Cookie banner"><div id="onetrust-policy"><h2 id="onetrust-policy-title">We value your privacy</h2><p id="onetrust-policy-text">We and our partners use cookies and similar technologies to store and access information on your device, to personalise ads and content, measure ads and content, gain audience insights and develop products. With your permission we and our partners may use precise geolocation data and identification through device scanning. You may click to consent to our and our partners processing as described above. Alternatively you may access more detailed information and change your preferences before consenting or to refuse consenting.</p></div><button id="onetrust-accept-btn-handler">Accept All Cookies</button><button id="onetrust-reject-all-handler">Reject All</button></div><div id="root"></div>'))
P["rocket_loader"] = (True, html('<meta charset="utf-8"><title>Deals</title><script type="0f3a8c1b2d-text/javascript" src="/js/vendor.js"></script><link rel="stylesheet" href="/a.css"><meta name="description" content="Daily deals on electronics and home goods">',
    '<div id="root"></div><script type="0f3a8c1b2d-text/javascript" src="/js/app.js"></script><script src="/cdn-cgi/scripts/7d0fa10a/cloudflare-static/rocket-loader.min.js" data-cf-settings="0f3a8c1b2d-|49" defer></script>'))
P["web_component_shop"] = (True, html('<meta charset="utf-8"><title>Shop</title><script type="module" src="/components/my-shop.js"></script><link rel="stylesheet" href="/s.css">',
    '<header class="masthead"><a href="/">Paper &amp; Ink</a></header><my-shop category="notebooks"></my-shop><footer>Paper &amp; Ink Stationers, 14 Mill Lane. Open Tuesday to Saturday, ten until four.</footer>'))
P["helmet_title_root"] = (True, html('<meta charset="utf-8"><title data-react-helmet="true">Running shoes | Stride</title><meta data-react-helmet="true" name="description" content="Shop running shoes"><script src="/static/js/bundle.js" defer></script><link rel="stylesheet" href="/static/css/main.css">',
    '<div id="root"></div>'))
P["upper_unquoted_mount"] = (True, html('<META CHARSET="utf-8"><TITLE>Legacy</TITLE><SCRIPT SRC="/app.js"></SCRIPT><link rel="stylesheet" href="/a.css"><link rel="stylesheet" href="/b.css"><meta name="description" content="Legacy app shell for an intranet tool used by the support team">',
    '<DIV CLASS=shell ID=app></DIV>'))
P["nested_mount"] = (True, html('<meta charset="utf-8"><title>Nested</title><script src="/app.js" defer></script><link rel="stylesheet" href="/a.css"><meta name="description" content="Single page app with nested mount elements for the main view and portal">',
    '<div id="root"><div id="app"></div></div>'))
P["p_loading_mount"] = (True, html('<meta charset="utf-8"><title>Account</title><script src="/static/js/main.js" defer></script><link rel="stylesheet" href="/static/css/main.css"><meta name="description" content="Manage your account, orders and saved addresses">',
    '<div id="root"><p class="boot-message">Loading your account…</p></div><footer><a href="/help">Help</a> · <a href="/privacy">Privacy</a></footer>'))
P["img_loader_mount"] = (True, html('<meta charset="utf-8"><title>Venia</title><script src="/client.js" defer></script><link rel="stylesheet" href="/styles.css"><meta name="description" content="Magento PWA Studio storefront for apparel and accessories">',
    '<div id="root"><div class="loader"><img src="/venia-static/logo.svg" alt="Loading" width="120"></div></div>'))
P["main_mount_no_id"] = (True, html('<meta charset="utf-8"><title>Recipes</title><link rel="stylesheet" href="/app.css"><meta name="description" content="Find recipes by ingredient, cuisine or cooking time">',
    '<header class="topbar"><a href="/">Recipes</a></header><main></main><script type="module">import {createRoot} from "/vendor/react-dom.js";import App from "/app.js";createRoot(document.querySelector("main")).render(App());</script>'))
P["mount_point_id"] = (True, html('<meta charset="utf-8"><title>Rates</title><link rel="stylesheet" href="/app.css"><meta name="description" content="Compare mortgage rates from twenty lenders in one place, updated every morning">',
    '<div id="mount-point"></div><script src="/dist/rates.bundle.js"></script>'))
P["vue_el_shop"] = (True, html('<meta charset="utf-8"><title>Shop</title><script src="https://unpkg.com/vue@2.7.16/dist/vue.min.js"></script><link rel="stylesheet" href="/shop.css">',
    '<div id="shop"><h2>{{ heading }}</h2><ul><li v-for="p in products" :key="p.id">{{ p.name }} - {{ p.price }}</li></ul></div>'
    '<script>new Vue({el:"#shop",data:{heading:"",products:[]},mounted(){fetch("/api/products").then(r=>r.json()).then(d=>{this.heading=d.title;this.products=d.items})}})</script>'))
P["alpine_xdata"] = (True, html('<meta charset="utf-8"><title>Events</title><script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.14.1/dist/cdn.min.js"></script><link rel="stylesheet" href="/events.css">',
    '<h1>Upcoming events</h1><div x-data="{events: []}" x-init="events = await (await fetch(\'/api/events\')).json()"><template x-for="e in events" :key="e.id"><article class="event"><h3 x-text="e.title"></h3><time x-text="e.date"></time></article></template></div>'))
P["htmx_load"] = (True, html('<meta charset="utf-8"><title>Catalogue</title><script src="https://unpkg.com/htmx.org@2.0.3"></script><link rel="stylesheet" href="/c.css">',
    '<nav><a href="/">Home</a> <a href="/catalogue">Catalogue</a></nav><div id="results" hx-get="/partials/products?page=1" hx-trigger="load" hx-swap="innerHTML"><span class="htmx-indicator">Loading products</span></div>'))
P["mui_skeletons"] = (True, html('<meta charset="utf-8"><title>Listings</title><script src="/static/js/main.js" defer></script>',
    '<div class="page">' + "".join('<div class="MuiCard-root"><span class="MuiSkeleton-root MuiSkeleton-rectangular MuiSkeleton-pulse css-1x"></span><span class="MuiSkeleton-root MuiSkeleton-text MuiSkeleton-pulse css-2y"></span></div>' for _ in range(8)) + '</div>'))
P["bootstrap_placeholders"] = (True, html('<meta charset="utf-8"><title>News</title><link rel="stylesheet" href="/bootstrap.min.css"><script src="/news.js" defer></script>',
    '<div class="container"><div class="row">' + "".join('<div class="col-4"><div class="card" aria-hidden="true"><div class="card-body"><h5 class="card-title placeholder-glow"><span class="placeholder col-6"></span></h5><p class="card-text placeholder-glow"><span class="placeholder col-7"></span><span class="placeholder col-4"></span></p></div></div></div>' for _ in range(6)) + '</div></div>'))
P["tailwind_pulse"] = (True, html('<meta charset="utf-8"><title>Feed</title><script type="module" src="/assets/index.js"></script>',
    '<div class="max-w-3xl mx-auto">' + "".join('<div class="animate-pulse flex space-x-4 p-4"><div class="rounded-full bg-slate-200 h-10 w-10"></div><div class="flex-1 space-y-2"><div class="h-2 bg-slate-200 rounded"></div><div class="h-2 bg-slate-200 rounded w-5/6"></div></div></div>' for _ in range(8)) + '</div>'))
P["data_skeleton_attr"] = (True, html('<meta charset="utf-8"><title>Offers</title><script src="/app.js" defer></script>',
    '<ul class="offers">' + "".join('<li class="offer-card" data-skeleton="true"><div class="ph-img"></div><div class="ph-text"></div></li>' for _ in range(10)) + '</ul>'))
P["gatsby_client_only"] = (True, html('<meta charset="utf-8"/><meta http-equiv="x-ua-compatible" content="ie=edge"/><meta name="viewport" content="width=device-width, initial-scale=1, shrink-to-fit=no"/><title>Dashboard</title><link as="script" rel="preload" href="/webpack-runtime-1a.js"/><link as="script" rel="preload" href="/framework-2b.js"/><link as="script" rel="preload" href="/app-3c.js"/>',
    '<div id="___gatsby"><div style="outline:none" tabindex="-1" id="gatsby-focus-wrapper"></div><div id="gatsby-announcer" style="position:absolute;top:0;width:1px;height:1px;padding:0;overflow:hidden;clip:rect(0, 0, 0, 0);white-space:nowrap;border:0" aria-live="assertive" aria-atomic="true"></div></div><script src="/app-3c.js" async></script>'))
P["shopify_js_grid"] = (True, html('<meta charset="utf-8"><title>Candles – Wick &amp; Co</title><script src="//cdn.shopify.com/s/files/1/theme.js" defer></script><script src="https://cdn.searchanise.com/widgets/v1.0/init.js" async></script>',
    '<header class="site-header"><a href="/">Wick &amp; Co</a><nav><a href="/collections/candles">Candles</a> <a href="/collections/diffusers">Diffusers</a> <a href="/pages/about">About</a></nav></header>'
    '<main id="MainContent"><h1 class="collection-title">Candles</h1><div id="snize-search-results-grid-mode" class="snize-search-results"></div><div class="snize-ac-results"></div></main>'
    '<footer class="site-footer"><p>Hand poured in small batches in Bristol. Free UK delivery over £40.</p><a href="/policies/refund-policy">Refunds</a> <a href="/policies/shipping-policy">Shipping</a></footer>'))
P["vue_cli_hash_router"] = (True, html('<meta charset="utf-8"><title>Admin</title><link rel="stylesheet" href="/css/app.css"><script src="/js/chunk-vendors.js" defer></script><script src="/js/app.js" defer></script>',
    '<noscript><strong>We\'re sorry but admin doesn\'t work properly without JavaScript enabled. Please enable it to continue.</strong></noscript><div id="app"></div><!-- built files will be auto injected -->'))
P["react_root_container"] = (True, html('<meta charset="utf-8"><title>Bank</title><script src="/static/main.js" defer></script><link rel="stylesheet" href="/static/css/main.css"><meta name="description" content="Online banking for personal and business customers">',
    '<div id="root-container"></div><div id="modal-root"></div>'))

# ================================================================ negatives (complete without JS)
AMAZON_ITEMS = "".join(
    f'<div data-asin="B0{i:08d}" data-component-type="s-search-result" class="s-result-item s-asin"><h2 class="a-size-mini"><a class="a-link-normal" href="/dp/B0{i:08d}"><span class="a-size-medium a-text-normal">Stainless Steel Insulated Water Bottle {i}, 750ml, Leak Proof Lid, Keeps Drinks Cold 24 Hours</span></a></h2><span class="a-icon-alt">4.{i % 10} out of 5 stars</span> <span class="a-size-base">{1000 + i * 37}</span><span class="a-price"><span class="a-offscreen">₹{499 + i * 10}</span></span><div class="a-row">FREE delivery Wed, 24 Dec</div></div>'
    for i in range(24))
P["amazon_search"] = (False, html('<meta charset="utf-8"><title>Amazon.in : water bottle</title><script>var ue_t0=ue_t0||+new Date();</script><script>(function(d){var e=d.createElement("link");e.rel="preconnect";d.head.appendChild(e)})(document)</script>',
    f'<div id="a-page"><header id="navbar"><a href="/" id="nav-logo-sprites">Amazon.in</a><form id="nav-search-bar-form"><input id="twotabsearchtextbox" value="water bottle"></form></header><div class="s-main-slot s-result-list">{AMAZON_ITEMS}</div></div><script src="https://m.media-amazon.com/images/I/61xJcNKKLXL.js"></script><script>P.when("A").execute(function(A){{A.trigger("search:loaded")}});</script>'))
FK_STATE = json.dumps({"pageDataV4": {"page": {"data": {"10003": [{"widget": {"type": "PRODUCT_SUMMARY"}}] * 30}}}})
FK_ITEMS = "".join(f'<div class="_1AtVbE col-12-12"><a class="_1fQZEK" href="/p/itm{i}"><div class="_4rR01T">POCO M6 Pro 5G (Power Black, 128 GB) variant {i}</div><div class="_3LWZlK">4.{i % 10}</div><ul class="_1xgFaf"><li>6 GB RAM | 128 GB ROM | Expandable Upto 1 TB</li><li>17.25 cm (6.79 inch) Full HD+ Display</li></ul><div class="_30jeq3">₹{9999 + i * 100}</div></a></div>' for i in range(20))
P["flipkart_search"] = (False, html('<meta charset="utf-8"><title>Mobiles - Buy Online at Best Price | Flipkart</title><link rel="stylesheet" href="//static-assets-web.flixcart.com/app.css">',
    f'<div id="container"><div class="_1kfTjk"><a href="/">Flipkart</a></div><div class="_1YokD2">{FK_ITEMS}</div></div><script nonce="x">window.__INITIAL_STATE__ = {FK_STATE};</script><script src="//static-assets-web.flixcart.com/runtime.js"></script><script src="//static-assets-web.flixcart.com/app.js"></script>'))
IMDB = "".join(f'<li class="ipc-metadata-list-summary-item"><a href="/title/tt{i:07d}/"><h3 class="ipc-title__text">{i + 1}. The Long Road Home Part {i}</h3></a><span>199{i % 10}</span><span>2h {i % 60}m</span><span class="ipc-rating-star">8.{i % 10}</span></li>' for i in range(50))
P["imdb_top"] = (False, html('<meta charset="utf-8"/><title>IMDb Top 250 Movies</title><script src="/_next/static/chunks/main.js" defer=""></script>',
    f'<div id="__next"><nav id="imdbHeader"><a href="/">IMDb</a><a href="/chart/top/">Top 250</a></nav><main><h1>IMDb Top 250 Movies</h1><ul class="ipc-metadata-list">{IMDB}</ul></main></div><script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": {"x": 1}}})}</script>'))
NEWS = "".join(f'<article class="story"><h2><a href="/news/{i}">Council approves riverside park plan, story {i}</a></h2><p>{PROSE[:220]}</p></article>' for i in range(14))
P["news_home_widget"] = (False, html('<meta charset="utf-8"><title>The Daily Courier - Local news</title><script src="https://cdn.courier.test/widgets/login.js" defer></script><script src="https://securepubads.g.doubleclick.net/tag/js/gpt.js" async></script>',
    f'<header><div id="root"></div><a href="/">The Daily Courier</a></header><main>{NEWS}</main><footer>© The Daily Courier</footer>'))
P["blog_1100_comment_widget"] = (False, html('<meta charset="utf-8"><title>Why we moved our build to Bazel</title><script src="/comments/embed.js" defer></script>',
    f'<article><h1>Why we moved our build to Bazel</h1><p>{text_of(1100)}</p></article><section class="comments"><h2>Comments</h2><div id="app"></div></section>'))
P["article_600_chat_widget"] = (False, html('<meta charset="utf-8"><title>Opening hours over the holidays</title><script src="/assets/chat-widget.js" defer></script>',
    f'<main><h1>Opening hours over the holidays</h1><p>{text_of(600)}</p></main><div id="root"></div>'))
P["landing_year_script"] = (False, html('<meta charset="utf-8"><title>Fern &amp; Moss Florist</title><link rel="stylesheet" href="/style.css">',
    '<header><h1>Fern &amp; Moss</h1><p>Seasonal flowers and plants, delivered across Leeds.</p></header><main><section><h2>Wedding flowers</h2><p>Bouquets, buttonholes and table arrangements made to order. Book a consultation in our studio.</p></section><section><h2>Visit us</h2><p>12 Kirkgate, Leeds LS1. Open Monday to Saturday, 9am to 5pm.</p></section></main>'
    '<footer><p>© <span id="year"></span> Fern &amp; Moss Ltd.</p></footer><script>document.getElementById("year").innerHTML = new Date().getFullYear();</script>'))
P["contact_map"] = (False, html('<meta charset="utf-8"><title>Contact – Harbour Dental</title><link rel="stylesheet" href="/css/main.css">',
    '<main><h1>Contact us</h1><p>Harbour Dental Practice, 3 Quay Street, Falmouth TR11 3HH.</p><p>Telephone 01326 555 010. Reception is open 8am to 6pm on weekdays.</p><div id="map"></div></main>'
    '<script>function initMap(){var m=new google.maps.Map(document.getElementById("map"),{center:{lat:50.15,lng:-5.07},zoom:15});var s=document.createElement("div");}</script><script src="https://maps.googleapis.com/maps/api/js?key=AIza&callback=initMap" async defer></script>'))
P["coming_soon_gtag"] = (False, html('<meta charset="utf-8"><title>Northwind – coming soon</title><script async src="https://www.googletagmanager.com/gtag/js?id=G-ABC123"></script><script>window.dataLayer = window.dataLayer || [];function gtag(){dataLayer.push(arguments);}gtag("js", new Date());gtag("config", "G-ABC123");</script><link rel="stylesheet" href="/s.css">',
    '<div class="hero"><h1>Coming soon</h1><p>We open in March.</p></div>'))
P["gtm_404"] = (False, html('<meta charset="utf-8"><title>Page not found</title><script>(function(w,d,s,l,i){w[l]=w[l]||[];w[l].push({"gtm.start":new Date().getTime(),event:"gtm.js"});var f=d.getElementsByTagName(s)[0],j=d.createElement(s);j.async=true;j.src="https://www.googletagmanager.com/gtm.js?id="+i;f.parentNode.insertBefore(j,f);})(window,document,"script","dataLayer","GTM-K9X2");</script>',
    '<noscript><iframe src="https://www.googletagmanager.com/ns.html?id=GTM-K9X2" height="0" width="0" style="display:none;visibility:hidden"></iframe></noscript><h1>Sorry, we can’t find that page</h1><p>Try searching or go to the <a href="/">home page</a>.</p>'))
P["iframe_only"] = (False, html('<meta charset="utf-8"><title>Book a table</title><script src="/resize.js"></script><link rel="stylesheet" href="/s.css"><meta name="description" content="Book a table at our restaurant using our booking partner">',
    '<iframe src="https://booking.partner.test/widget/4471" width="100%" height="900" frameborder="0" title="Booking"></iframe>'))
P["image_gallery_lightbox"] = (False, html('<meta charset="utf-8"><title>Portfolio</title><script src="/js/lightbox.js" defer></script>',
    '<div class="grid">' + "".join(f'<a href="/img/{i}.jpg" data-lightbox="set"><img src="/img/t{i}.jpg" alt=""></a>' for i in range(30)) + '</div>'))
P["angular_ssr"] = (False, html('<meta charset="utf-8"><title>Product – Tea Co</title><base href="/">',
    '<app-root ng-version="17.3.0" ng-server-context="ssr"><app-header><nav><a href="/">Tea Co</a></nav></app-header><main><h1>Darjeeling First Flush</h1><p>Light, floral black tea from the spring harvest in the Himalayan foothills.</p><span class="price">£8.50</span><button>Add to basket</button></main></app-root><script src="main.js" type="module"></script>'))
P["wix_ssr"] = (False, html('<meta charset="utf-8"><title>Studio Lumen | Photography</title><script>window.viewerModel = ' + json.dumps({"site": {"x": "y" * 3000}}) + ';</script><script src="https://static.parastorage.com/services/wix-thunderbolt/dist/main.js" async></script>',
    '<div id="SITE_CONTAINER"><div id="main_MF"><header><a href="/">Studio Lumen</a></header><main><section><h1>Wedding and portrait photography in Cardiff</h1><p>' + text_of(1800) + '</p></section></main></div></div>'))
P["docusaurus_ssr"] = (False, html('<meta charset="utf-8"><title>Installation | Widget docs</title><script src="/assets/js/runtime~main.js" defer></script><script src="/assets/js/main.js" defer></script>',
    '<div id="__docusaurus"><nav class="navbar"><a href="/">Widget</a></nav><div class="main-wrapper"><article><h1>Installation</h1><p>Install the package with pip, then import it in your application. The library supports Python 3.10 and later.</p><pre><code>pip install widget</code></pre><h2>Configuration</h2><p>Settings are read from environment variables or a config file in the project root.</p></article></div></div>'))
P["gatsby_ssr"] = (False, html('<meta charset="utf-8"/><title>About us</title><script src="/app-3c.js" async></script>',
    '<div id="___gatsby"><div style="outline:none" tabindex="-1" id="gatsby-focus-wrapper"><header><a href="/">Lakeside Rowing Club</a></header><main><h1>About the club</h1><p>We have rowed on the lake since 1921 and welcome new members of every age and ability. Learn-to-row courses run every spring and autumn.</p></main></div></div>'))
P["login_ssr"] = (False, html('<meta charset="utf-8"><title>Sign in</title><script src="/static/js/main.js" defer></script><link rel="stylesheet" href="/static/css/main.css">',
    '<div id="root"><form method="post" action="/login"><h1>Sign in to Ledger</h1><label for="u">Email address</label><input id="u" name="u" type="email"><label for="p">Password</label><input id="p" name="p" type="password"><button>Sign in</button></form></div>'))
P["changelog_hljs"] = (False, html('<meta charset="utf-8"><title>Changelog</title><script src="/highlight.min.js"></script><script>hljs.highlightAll();</script>',
    '<main><h1>Changelog</h1><h2>2.4.0</h2><ul><li>Added CSV export.</li><li>Fixed a crash when the input file is empty.</li></ul><h2>2.3.1</h2><ul><li>Faster startup on Windows.</li></ul></main>'))
P["ssr_product_portal_root"] = (False, html('<meta charset="utf-8"><title>Garden chair</title><script src="/static/js/main.js" defer></script>',
    '<div id="root"><main><h1>Teak garden chair</h1><p>Solid teak, oiled finish, folds flat for winter storage.</p><span class="price">£149</span><button>Add to basket</button></main></div><div id="app"></div>'))
P["status_page"] = (False, html('<meta charset="utf-8"><title>Status</title><script src="/status.js" defer></script><link rel="stylesheet" href="/status.css"><meta name="description" content="Current status of all systems">',
    '<main><h1>All systems operational</h1><p>Last checked 2 minutes ago.</p><table><tr><td>API</td><td>Operational</td></tr><tr><td>Dashboard</td><td>Operational</td></tr></table></main>'))
P["recaptcha_contact_form"] = (False, html('<meta charset="utf-8"><title>Contact</title><script src="https://www.google.com/recaptcha/api.js?onload=cb&render=explicit" async defer></script>',
    '<main><h1>Get in touch</h1><p>We reply within two working days.</p><form action="/send" method="post"><label>Name <input name="n"></label><label>Message <textarea name="m"></textarea></label><div id="captcha"></div><button>Send</button></form></main>'
    '<script>var cb=function(){grecaptcha.render(document.getElementById("captcha"),{sitekey:"6Lc"});var x=document.createElement("span");};</script>'))
P["js_redirect_tiny"] = (True, '<html><head><script>window.location.replace("/en/");</script></head><body></body></html>')
P["tiny_ok_with_ga"] = (False, '<html><head><title>OK</title><script async src="https://www.googletagmanager.com/gtag/js?id=G-1"></script></head><body><h1>Thanks!</h1><p>Your message was sent.</p></body></html>')

# Real documents carry a head of preconnects, icons and social tags (no visible text): pad short ones so the "tiny
# document" shortcut does not decide pages that are 1-3 KB in the wild. The two deliberately tiny pages are kept.
PAD = ('<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png">'
       '<link rel="icon" type="image/png" sizes="16x16" href="/favicon-16x16.png"><meta property="og:type" content="website">'
       '<meta property="og:image" content="https://cdn.example.org/social/card-1200x630.png"><meta name="twitter:card" content="summary_large_image">'
       '<meta name="robots" content="index,follow"><link rel="canonical" href="https://www.example.org/page">')
for _k, (_e, _h) in list(P.items()):
    if _k not in ("js_redirect_tiny", "tiny_ok_with_ga") and len(_h) < 900:
        P[_k] = (_e, _h.replace("</head>", PAD + "</head>", 1))
