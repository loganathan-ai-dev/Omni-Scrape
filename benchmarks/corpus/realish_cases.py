"""Listing pages written the way real sites write them, by an independent reviewer rather than by the detector's author.

Each function returns ``(name, html, expected_titles)``: Amazon- and eBay-style search results (sponsored cards, filter
rails), Etsy sections with lazy images, Flipkart cards wrapped in one link, old Reddit and Lobsters lists, Wikipedia
tables and "List of" pages, blog indexes with and without headings, search-engine results, GitHub, job and real-estate
cards, definition lists, two equally good lists, infinite-scroll skeletons, pages with no landmarks, an ASP.NET grid in a
form with zebra rows, and a real list inside containers named like page furniture. They were used to tune the detector, so
they live in the ``dev`` split of the grid corpus; ``holdout`` is still the report and needs its own independent pages.
"""



def doc(body, head=""):
    return f"<!DOCTYPE html><html><head><title>t</title>{head}</head><body>{body}</body></html>"

NAV = '<div id="nav-main"><a href="/">Home</a><a href="/deals">Deals</a><a href="/cart">Cart</a><a href="/acct">Account</a></div>'

def amazon():
    cards=[];exp=[]
    for i in range(16):
        sp = i in (0,1,8)
        t=f"Wireless Noise Cancelling Headphones Model {i} with 30h battery"
        lab='<span class="a-color-secondary">Sponsored</span>' if sp else ''
        cards.append(f'<div data-component-type="s-search-result" data-asin="B0{i:04d}" class="sg-col-4-of-24 s-result-item s-asin sg-col">'
          f'<div class="sg-col-inner"><div class="s-widget-container"><div class="puis-card-container">'
          f'<span class="rush-component"><a class="a-link-normal s-no-outline" href="/dp/B0{i:04d}"><img class="s-image" src="https://m.media/{i}.jpg" srcset="https://m.media/{i}.jpg 1x, https://m.media/{i}_2x.jpg 2x"></a></span>'
          f'<div class="a-section">{lab}<h2 class="a-size-mini a-spacing-none a-color-base s-line-clamp-2"><a class="a-link-normal s-link-style a-text-normal" href="/dp/B0{i:04d}"><span class="a-size-base-plus a-color-base a-text-normal">{t}</span></a></h2>'
          f'<div class="a-row a-size-small"><span aria-label="4.5 out of 5 stars"><i class="a-icon a-icon-star-small"><span class="a-icon-alt">4.5 out of 5 stars</span></i></span><span class="a-size-base s-underline-text">{1000+i}</span></div>'
          f'<div class="a-row"><a class="a-size-base a-link-normal" href="/dp/B0{i:04d}"><span class="a-price" data-a-size="xl"><span class="a-offscreen">${49+i}.99</span><span aria-hidden="true"><span class="a-price-symbol">$</span><span class="a-price-whole">{49+i}<span class="a-price-decimal">.</span></span><span class="a-price-fraction">99</span></span></span>'
          f'<span class="a-price a-text-price" data-a-strike="true"><span class="a-offscreen">${99+i}.99</span></span></a></div>'
          f'</div></div></div></div></div>')
        if not sp: exp.append(t)
    filt = "".join(f'<li><span class="a-list-item"><a class="a-link-normal" href="/s?rh=b{j}"><span class="a-size-base">Brand {j}</span></a></span></li>' for j in range(12))
    body=(f'<header id="navbar">{NAV}</header><div class="s-desktop-width-max"><div class="sg-col-4-of-12 s-matching-dir"><div id="s-refinements"><ul class="a-unordered-list">{filt}</ul></div></div>'
          f'<div class="s-main-slot s-result-list s-search-results sg-row">{"".join(cards)}</div></div>'
          f'<div id="navFooter"><ul>{"".join(f"<li><a href=/f{j}>Footer link {j}</a></li>" for j in range(10))}</ul></div>')
    return "amazon", doc(body), exp

def ebay():
    exp=[];lis=[]
    for i in range(20):
        t=f"Vintage Seiko Automatic Watch 7S26 lot {i} Pre-owned"
        exp.append(t)
        lis.append(f'<li class="s-item s-item__pl-on-bottom" id="item{i}"><div class="s-item__wrapper clearfix"><div class="s-item__image-section"><div class="s-item__image"><a href="https://www.ebay.com/itm/{i}" tabindex="-1"><div class="s-item__image-wrapper image-treatment"><img alt="{t}" src="https://i.ebayimg.com/{i}.webp" loading="eager"></div></a></div></div>'
          f'<div class="s-item__info clearfix"><a class="s-item__link" href="https://www.ebay.com/itm/{i}"><div class="s-item__title"><span role="heading" aria-level="3">{t}</span></div></a>'
          f'<div class="s-item__subtitle"><span class="SECONDARY_INFO">Pre-Owned</span></div><div class="s-item__details clearfix"><div class="s-item__detail s-item__detail--primary"><span class="s-item__price">${120+i}.00</span></div>'
          f'<div class="s-item__detail s-item__detail--primary"><span class="s-item__shipping s-item__logisticsCost">+$15.00 shipping</span></div></div></div></div></li>')
    body=f'<header>{NAV}</header><div class="srp-river-results"><ul class="srp-results srp-list clearfix">{"".join(lis)}</ul></div>'
    return "ebay", doc(body), exp

def etsy_section():
    exp=[];cs=[]
    for i in range(12):
        t=f"Handmade ceramic mug speckled glaze {i}"
        exp.append(t)
        cs.append(f'<section class="v2-listing-card"><a class="listing-link" href="/listing/{i}" title="{t}"><div class="placeholder"><img data-src="/img/{i}.jpg" src="data:image/gif;base64,R0lGOD"></div>'
                  f'<div class="v2-listing-card__info"><h3 class="v2-listing-card__title" id="t{i}">{t}</h3><p class="wt-text-title-01"><span class="currency-symbol">$</span><span class="currency-value">{24+i}.00</span></p></div></a></section>')
    rec="".join(f'<li class="rec"><a href="/listing/r{i}"><img src="/r{i}.jpg"><p>Recommended mug {i} you may like</p><span class="currency-value">$9.00</span></a></li>' for i in range(8))
    body=f'<div class="wt-grid">{"".join(cs)}</div><div class="carousel-row"><ul>{rec}</ul></div>'
    return "etsy", doc(body), exp

def flipkart():
    exp=[];rows=[]
    for i in range(24):
        t=f"SAMSUNG Galaxy F{i} (Blue, 128 GB)"
        exp.append(t)
        rows.append(f'<div class="_1AtVbE col-12-12"><div class="_13oc-S"><div data-id="MOB{i}"><div class="_2kHMtA"><a class="_1fQZEK" href="/p/itm{i}"><div class="_4rR01T">{t}</div><div class="_3LWZlK">4.3</div><ul class="_1xgFaf"><li class="rgWa7D">8 GB RAM | 128 GB ROM</li><li class="rgWa7D">6000 mAh</li></ul><div class="_30jeq3 _1_WHN1">₹{11999+i:,}</div><div class="_3I9_wc _27UcVY">₹15,999</div></a></div></div></div></div>')
    body=f'<div class="_1YokD2 _3Mn1Gg">{"".join(rows)}</div>'
    return "flipkart", doc(body), exp

def oldreddit():
    exp=[];things=[]
    for i in range(25):
        t=f"Discussion thread number {i}: what is your favourite tool?"
        exp.append(t)
        things.append(f'<div class="thing link" id="thing_t3_{i}" data-fullname="t3_{i}"><p class="parent"></p><span class="rank">{i+1}</span><div class="midcol unvoted"><div class="arrow up"></div><div class="score unvoted">{100+i}</div></div>'
          f'<div class="entry unvoted"><div class="top-matter"><p class="title"><a class="title may-blank" href="/r/x/comments/{i}/">{t}</a> <span class="domain">(<a href="/r/x/">self.x</a>)</span></p>'
          f'<p class="tagline">submitted 3 hours ago by <a href="/user/u{i}" class="author">u{i}</a></p><ul class="flat-list buttons"><li class="first"><a href="/r/x/comments/{i}/" class="comments">{i} comments</a></li><li><a href="#">share</a></li></ul></div></div><div class="clearleft"></div></div>'
          f'<div class="clearleft"></div>')
    side="".join(f'<li><a href="/r/s{j}">r/sub{j}</a></li>' for j in range(30))
    body=f'<div id="header">{NAV}</div><div class="side"><ul>{side}</ul></div><div class="content" role="main"><div id="siteTable" class="sitetable linklisting">{"".join(things)}</div></div>'
    return "oldreddit", doc(body), exp

def lobsters():
    exp=[];lis=[]
    for i in range(25):
        t=f"A story about compilers {i}"
        exp.append(t)
        lis.append(f'<li id="story_{i}" class="story"><div class="story_liner h-entry"><div class="voters"><a class="upvoter" href="/login"></a><div class="score">{i}</div></div>'
                   f'<div class="details"><span role="heading" aria-level="1" class="link h-cite u-repost-of"><a class="u-url" href="https://ex{i}.com/">{t}</a></span>'
                   f'<span class="tags"><a class="tag tag_compilers" href="/t/compilers">compilers</a></span><a class="domain" href="/domains/ex{i}.com">ex{i}.com</a>'
                   f'<div class="byline"><a href="/~u{i}">u{i}</a> 3 hours ago | <a href="/s/{i}">{i} comments</a></div></div></div></li>')
    body=f'<header id="nav">{NAV}</header><ol class="stories list">{"".join(lis)}</ol>'
    return "lobsters", doc(body), exp

def wiki_table():
    exp=[];rows=[]
    for i in range(40):
        t=f"Country {i}"
        exp.append(t)
        rows.append(f'<tr><td>{i+1}</td><td><span class="flagicon"><img src="/f{i}.png"></span> <a href="/wiki/Country_{i}" title="Country {i}">{t}</a></td><td>{1000000-i*1000:,}</td><td>{i/10:.1f}%</td><td><a href="#cite_note-{i}">[{i}]</a></td></tr>')
    toc="".join(f'<li class="toclevel-1"><a href="#s{j}"><span class="tocnumber">{j}</span> <span class="toctext">Section {j}</span></a></li>' for j in range(8))
    body=(f'<div id="mw-navigation"><div id="mw-panel"><ul>{"".join(f"<li><a href=/w{j}>Portal {j}</a></li>" for j in range(15))}</ul></div></div>'
          f'<div id="content" class="mw-body"><h1>List of countries by population</h1><div class="mw-parser-output"><p>This is a list of countries by population. It includes sovereign states.</p>'
          f'<div id="toc" class="toc"><ul>{toc}</ul></div>'
          f'<table class="wikitable sortable"><tbody><tr><th>Rank</th><th>Country</th><th>Population</th><th>%</th><th>Ref</th></tr>{"".join(rows)}</tbody></table>'
          f'<div class="navbox"><table><tr><td><ul>{"".join(f"<li><a href=/wiki/N{j}>Navbox link {j}</a></li>" for j in range(40))}</ul></td></tr></table></div></div></div>')
    return "wiki_table", doc(body), exp

def wiki_list():
    exp=[];lis=[]
    for i in range(30):
        t=f"Famous Person {i}"
        exp.append(t)
        lis.append(f'<li><a href="/wiki/P{i}" title="Famous Person {i}">{t}</a> (1900–1980), physicist known for work on topic {i}</li>')
    body=(f'<div id="content"><h1>List of physicists</h1><div class="mw-parser-output"><h2>A</h2><ul>{"".join(lis[:10])}</ul><h2>B</h2><ul>{"".join(lis[10:20])}</ul><h2>C</h2><ul>{"".join(lis[20:])}</ul>'
          f'<h2>See also</h2><ul><li><a href="/wiki/x">List of chemists</a></li><li><a href="/wiki/y">List of mathematicians</a></li><li><a href="/wiki/z">List of biologists</a></li></ul></div></div>')
    return "wiki_list", doc(body), exp

def blog_headings():
    exp=[];arts=[]
    for i in range(10):
        t=f"How we migrated service {i} to Postgres"
        exp.append(t)
        arts.append(f'<article class="post"><h2 class="post-title"><a href="/blog/{i}">{t}</a></h2><div class="meta">March {i+1}, 2026 · 5 min read</div><p>In this post we explain the long and winding road of migrating a large service to a relational database, step {i}.</p><a href="/blog/{i}">Read more →</a></article>')
    side="".join(f'<li><a href="/blog/r{j}">Recent post title {j} about things</a></li>' for j in range(5))
    body=f'<div class="container"><div class="main">{"".join(arts)}</div><div class="sidebar"><h3>Recent posts</h3><ul>{side}</ul></div></div>'
    return "blog_headings", doc(body), exp

def blog_noheadings():
    exp=[];arts=[]
    for i in range(10):
        t=f"Shipping v{i}.0"
        exp.append(t)
        arts.append(f'<div class="entry"><a class="entry-link" href="/posts/{i}">{t}</a><div class="date">2026-03-{i+1:02d}</div><p>Today we are releasing a new major version with a long list of improvements, fixes and some breaking changes for {i}.</p></div>')
    side="".join(f'<li><a href="/posts/r{j}">Recent: older post {j} about our infra</a></li>' for j in range(8))
    body=f'<div class="wrap"><div class="posts">{"".join(arts)}</div><div class="widget-area"><h3>Recent posts</h3><ul>{side}</ul></div></div>'
    return "blog_noheadings", doc(body), exp

def serp():
    exp=[];rs=[]
    for i in range(10):
        t=f"Result title {i} - Example documentation site"
        exp.append(t)
        rs.append(f'<div class="g"><div class="yuRUbf"><a href="https://ex{i}.com/doc" ><br><h3 class="LC20lb">{t}</h3><div class="TbwUpd"><cite class="qLRx3b">https://ex{i}.com › doc</cite></div></a></div><div class="VwiC3b"><span>Snippet text for result {i} explaining what the page is about in two lines of text.</span></div></div>')
    paa="".join(f'<div class="related-question-pair"><div role="button"><span>People also ask question {j}?</span></div></div>' for j in range(4))
    body=f'<div id="searchform"><form><input name="q"></form></div><div id="rso">{rs[0]}{rs[1]}<div class="ULSxyf">{paa}</div>{"".join(rs[2:])}</div><div id="botstuff"><a href="?start=10">Next</a></div>'
    return "serp", doc(body), exp

def github():
    exp=[];lis=[]
    for i in range(20):
        t=f"org{i}/project-{i}"
        exp.append(t)
        lis.append(f'<li class="col-12 d-flex flex-justify-between width-full py-4 border-bottom color-border-muted public source" itemprop="owns"><div class="col-10 col-lg-9 d-inline-block"><div class="d-inline-block mb-1"><h3 class="wb-break-all"><a href="/org{i}/project-{i}" itemprop="name codeRepository">{t}</a></h3></div>'
                   f'<div><p class="col-9 d-inline-block color-fg-muted mb-2 pr-4" itemprop="description">A fast library for doing thing number {i} in Rust.</p></div><div class="f6 color-fg-muted mt-2"><span class="ml-0 mr-3"><span itemprop="programmingLanguage">Rust</span></span><a class="Link--muted mr-3" href="/org{i}/project-{i}/stargazers">{i*10}</a> Updated <relative-time>Dec 1</relative-time></div></div></li>')
    body=f'<header role="banner">{NAV}</header><main><div id="user-repositories-list"><ul data-filterable-for="your-repos-filter">{"".join(lis)}</ul></div></main>'
    return "github", doc(body), exp

def jobs():
    exp=[];cs=[]
    for i in range(15):
        t=f"Senior Backend Engineer {i}"
        exp.append(t)
        cs.append(f'<li><div class="job-card-container" data-job-id="{i}"><div class="artdeco-entity-lockup__title"><a class="job-card-list__title" aria-label="{t} at Company {i} (Remote)" href="/jobs/view/{i}"><strong>{t}</strong></a></div>'
                  f'<div class="artdeco-entity-lockup__subtitle"><span class="job-card-container__primary-description">Company {i}</span></div><ul class="job-card-container__metadata-wrapper"><li class="job-card-container__metadata-item">Remote, USA</li></ul><div class="salary">$150K/yr - $200K/yr</div></div></li>')
    body=f'<div class="jobs-search-results-list"><ul class="scaffold-layout__list-container">{"".join(cs)}</ul></div>'
    return "jobs", doc(body), exp

def realestate():
    exp=[];cs=[]
    for i in range(18):
        addr=f"{100+i} Main St, Springfield, IL 6270{i%10}"
        exp.append(addr)
        cs.append(f'<li class="ListItem-c11n-8"><article class="property-card" data-test="property-card"><div class="property-card-data"><a class="property-card-link" href="/homedetails/{i}"><address data-test="property-card-addr">{addr}</address></a>'
                  f'<div class="property-card-price-row"><span data-test="property-card-price">${350000+i*1000:,}</span></div><ul class="details"><li><b>3</b> bds</li><li><b>2</b> ba</li><li><b>1,800</b> sqft</li></ul></div><img src="/h{i}.jpg"></article></li>')
    body=f'<div id="grid-search-results"><ul class="photo-cards">{"".join(cs)}</ul></div>'
    return "realestate", doc(body), exp

def dl_pairs():
    exp=[];parts=[]
    for i in range(12):
        t=f"Glossary term {i}"
        exp.append(t)
        parts.append(f'<dt><a href="/g/{i}">{t}</a></dt><dd>Definition of the term number {i}, which explains something about the topic at length.</dd>')
    return "dl_pairs", doc(f'<main><h1>Glossary</h1><dl>{"".join(parts)}</dl></main>'), exp

def two_lists():
    exp=[];cs=[]
    for i in range(12):
        t=f"Main grid product {i}"
        exp.append(t)
        cs.append(f'<div class="product-tile"><a href="/p/{i}"><img src="/p{i}.jpg"></a><h3><a href="/p/{i}">{t}</a></h3><span class="price">${i+10}.00</span></div>')
    rec="".join(f'<div class="product-tile"><a href="/r/{i}"><img src="/r{i}.jpg"></a><h3><a href="/r/{i}">Recommended product {i}</a></h3><span class="price">${i+5}.00</span></div>' for i in range(12))
    body=f'<main><div class="grid">{"".join(cs)}</div><h2>Recommended for you</h2><div class="grid-reco">{rec}</div></main>'
    return "two_lists_equal", doc(body), exp

def infinite():
    exp=[];cs=[]
    for i in range(8):
        t=f"Loaded item number {i}"
        exp.append(t)
        cs.append(f'<div class="item"><a href="/i/{i}"><img src="/i{i}.jpg"></a><h4>{t}</h4><span class="price">€{i+1},99</span></div>')
    ph="".join('<div class="item skeleton"><div class="sk-img"></div><div class="sk-line"></div><div class="sk-line"></div></div>' for _ in range(12))
    body=f'<main><div class="feed">{"".join(cs)}{ph}</div></main>'
    return "infinite_scroll", doc(body), exp

def bare_main():
    exp=[];cs=[]
    for i in range(14):
        t=f"Bare product {i}"
        exp.append(t)
        cs.append(f'<div class="x{i%2}"><a href="/b/{i}"><img src="/b{i}.jpg"></a><div class="t"><a href="/b/{i}">{t}</a></div><div>${i+1}.50</div></div>')
    menu="".join(f'<div class="m"><a href="/c/{j}">Category {j}</a></div>' for j in range(25))
    body=f'<div class="top">{menu}</div><div class="body">{"".join(cs)}</div><div class="bottom">{"".join(f"<div class=m><a href=/l/{j}>Legal {j}</a></div>" for j in range(12))}</div>'
    return "no_landmarks", doc(body), exp

def aspnet():
    exp=[];rows=[]
    for i in range(15):
        t=f"Order Widget Part {i}"
        exp.append(t)
        rows.append(f'<tr class="{"GridRow" if i%2==0 else "GridAltRow"}"><td><a id="ctl00_g_ctl{i}_lnk" href="javascript:__doPostBack(\'ctl00$g$ctl{i}\',\'\')">{t}</a></td><td>PN-{1000+i}</td><td>${i+3}.25</td><td><input type="checkbox"></td></tr>')
    body=(f'<form method="post" action="./List.aspx" id="aspnetForm"><input type="hidden" name="__VIEWSTATE" value="abc"><div id="ctl00_menu"><table><tr><td><a href="/a">A</a></td><td><a href="/b">B</a></td><td><a href="/c">C</a></td><td><a href="/d">D</a></td></tr></table></div>'
          f'<table id="ctl00_g" class="Grid"><tr class="GridHeader"><th>Name</th><th>Part</th><th>Price</th><th>Sel</th></tr>{"".join(rows)}</table></form>')
    return "aspnet_form", doc(body), exp

def classnames_trap():
    """real list in a container whose class contains a penalised word."""
    exp=[];cs=[]
    for i in range(20):
        t=f"Filtered result product {i}"
        exp.append(t)
        cs.append(f'<div class="result"><a href="/p/{i}"><img src="/p{i}.jpg"></a><h3>{t}</h3><span class="price">${i+10}.00</span></div>')
    side="".join(f'<li><a href="/c/{j}"><img src="/c{j}.png">Shop category {j} now</a><span>${j}.00 and up</span></li>' for j in range(6))
    body=(f'<div class="product-list__filters-and-results"><div id="search-results-popular">{"".join(cs)}</div></div>'
          f'<div class="promo-row"><ul>{side}</ul></div>')
    return "context_trap", doc(body), exp

def blog_short_titles():
    """title link <=24 chars, longer excerpt after; no headings. quote-promotion risk."""
    exp=[];arts=[]
    for i in range(10):
        t=f"Release {i}"
        exp.append(t)
        arts.append(f'<div class="post"><a href="/r/{i}">{t}</a><p>This release brings a long list of improvements to performance, memory and the CLI, number {i}.</p></div>')
    return "blog_short_titles", doc(f'<main>{"".join(arts)}</main>'), exp

def blog_short_titles_text_first():
    exp=[];arts=[]
    for i in range(10):
        t=f"Weekly notes {i}"
        exp.append(t)
        arts.append(f'<div class="post"><span class="date">2026-01-{i+1:02d}</span><p class="lede">A summary paragraph of the weekly notes, with plenty of words to be long enough {i}.</p><a href="/n/{i}">{t}</a></div>')
    return "blog_text_before_link", doc(f'<main>{"".join(arts)}</main>'), exp

ALL = [amazon, ebay, etsy_section, flipkart, oldreddit, lobsters, wiki_table, wiki_list, blog_headings, blog_noheadings, serp, github,
       jobs, realestate, dl_pairs, two_lists, infinite, bare_main, aspnet, classnames_trap, blog_short_titles,
       blog_short_titles_text_first]
