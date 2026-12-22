"""Page-type and anti-bot defense classification.

Classification works on any fetched response (``classify_result``), so the main fetch path no
longer needs a separate probe request. ``PageClassifier.probe`` is kept for callers who want to
inspect a URL without fetching it through a fetcher.

Detection is used to *report* access restrictions. A detected defense is never a reason to escalate to a heavier
tier or to retry: a block is the site's access decision, and the stealth tier stays an explicit caller choice
(``tier=3``; see ``EscalationStrategy``).
"""

import hashlib
import html as _html
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, NamedTuple, Optional

import lxml.html

from omniscrape.classifier.classifiers import (
    assess_response_core,
    norm_status,
    status_assessment,
)
from omniscrape.classifier.classifiers import detect_auth_expiry as _detect_auth_expiry
from omniscrape.classifier.models import AuthExpiryInfo, DefenseAssessment, LegacyVerdict
from omniscrape.models import DefenseSystem, FetchResult, PageClassification, PageType
from omniscrape.observability.logging import get_logger

logger = get_logger("omniscrape.classifier")

BLOCK_STATUSES = {401, 403, 405, 429, 503}

SPA_INDICATORS = [
    re.compile(r'<div[^>]+id=["\'](?:root|__next|app|__nuxt)["\'][^>]*>\s*</div>', re.IGNORECASE),
    re.compile(r'<script[^>]*>\s*window\.__INITIAL_STATE__\s*=', re.IGNORECASE),
    re.compile(r'<script[^>]*>\s*window\.__NEXT_DATA__\s*=', re.IGNORECASE),
    re.compile(r'<noscript>[^<]*(?:enable|requires?)\s+javascript', re.IGNORECASE),
]

# Interstitial challenge pages (the whole page is the challenge).
_CF_INTERSTITIAL = re.compile(
    r"/cdn-cgi/challenge-platform|cf_chl_opt|<title>\s*(?:Just a moment|Attention Required! \| Cloudflare)",
    re.IGNORECASE,
)
# The JavaScript-detections snippet Cloudflare injects into ordinary pages (not an interstitial), and the plain-text error body
# ("error code: 1015") Cloudflare sends to API clients.
_CF_JSD = re.compile(r"/cdn-cgi/challenge-platform/(?:h/\w/)?scripts/jsd/")
_CF_TEXT_ERROR = re.compile(r"\s*error code: 10\d\d\b")
_CF_ERROR_PAGE = re.compile(r"cf-error-details|cloudflare ray id", re.IGNORECASE)
_AKAMAI = re.compile(r"Reference\s*#\d+\.[0-9a-f]+|akamai", re.IGNORECASE)
# Kasada: its bootstrap script (anchored: /static/tooltips.js and relationships.js are not Kasada), the KPSDK object, and
# the GUID-pair /p.js path its newer integration serves the challenge script from. The SDK (p.js, KPSDK) is on every page of
# a protected site; the challenge itself is ips.js, or any of them on a 403 / 429.
_KASADA = re.compile(r"(?<![\w-])ips\.js|kpsdk|/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/p\.js", re.IGNORECASE)
_KASADA_IPS = re.compile(r"(?<![\w-])ips\.js")
_SCAN_LIMIT = 512_000      # the detectors read at most this much of a document: shells are small, and bounded work is the point
_HEAD_LIMIT = 20_000       # detect_defense / diagnose_block read at most this much of the body


def _any_case(name: str) -> str:
    """A pattern for a tag name in any ASCII case (``re.IGNORECASE`` would also match look-alikes such as a dotless i)."""
    return "".join(f"[{c}{c.upper()}]" for c in name)


# Where text stops being readable: a comment, or a <script> / <style> element (a self-closing opener, <script/>, hides nothing).
# Each is skipped up to the end of its end marker, or the end of the input.
_HIDDEN_START = re.compile(rf"<(?:!(?=--)|(?:(?P<script>{_any_case('script')})|{_any_case('style')})(?:\s[^<>]*)?(?<!/)>)")
_SCRIPT_END = re.compile(rf"</{_any_case('script')}[^<>]*>?")
_STYLE_END = re.compile(rf"</{_any_case('style')}[^<>]*>?")
# Any other tag. A "<" that no ">" closes before the next "<" hides what follows it up to there.
_ANY_TAG = re.compile(r"<[^<>]*>?")


def visible_text(html: str) -> str:
    """The text a reader would see (scripts, styles, comments and tags stripped, whitespace collapsed); linear in the input.

    The visible text of a prefix of a document is never longer than that of the whole document."""
    s = (html or "")[:_SCAN_LIMIT]
    kept, pos = [], 0
    while (start := _HIDDEN_START.search(s, pos)) is not None:
        kept.append(_ANY_TAG.sub(" ", s[pos:start.start()]))
        if s[start.start() + 1] == "!":                    # "<!-->" is a whole comment: the dashes may be shared
            found = s.find("-->", start.end())
            pos = found + 3 if found >= 0 else len(s)
        else:
            end = (_SCRIPT_END if start["script"] else _STYLE_END).search(s, start.end())
            pos = end.end() if end else len(s)
    kept.append(_ANY_TAG.sub(" ", s[pos:]))
    return " ".join(" ".join(kept).split())


def visible_text_length(html: str) -> int:
    """Approximate length of visible text (see ``visible_text``)."""
    return len(visible_text(html))


@dataclass(frozen=True)
class RenderDecision:
    """Whether a fetched page needs a browser to show its content, and why (for logs and debugging)."""

    needs_js: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.needs_js


_EXEC_SCRIPT = re.compile(r"<script\b(?![^<>]*\btype\s*=\s*[\"']?(?:application/(?:ld\+)?json|text/(?:template|x-)|importmap))", re.IGNORECASE)
_WRITES_MARKUP = re.compile(r"document\.write\(\s*[\"'][^\"']*<(?!/?script)\w", re.IGNORECASE)
_NOSCRIPT_ENABLE = re.compile(r"<noscript>[^<]*(?:enable|requires?)\s+javascript", re.IGNORECASE)
_STATE_ASSIGN = re.compile(r"<script[^<>]*>\s*window\.__(?:INITIAL_STATE|NEXT_DATA)__\s*=", re.IGNORECASE)
_HTML_TYPES = ("text/html", "application/xhtml")

_CHROME_TAGS = frozenset({"footer", "header", "nav", "aside"})
_CHROME_ROLES = frozenset({"dialog", "contentinfo", "banner", "navigation"})
_CHROME_ATTR = re.compile(r"footer|cookie|consent|onetrust|gdpr|banner|newsletter|copyright|seo", re.IGNORECASE)
_MOUNT_ID = re.compile(r"^(?:root|app|main|mount|__next|__nuxt|___gatsby|__svelte|svelte|gatsby-focus-wrapper|appRoot|react-root"
                       r"|[\w-]*-(?:root|app|mount|container)|(?:root|app|mount)-[\w-]*)$", re.IGNORECASE)
_SKELETON = re.compile(r"skeleton|shimmer|placeholder-glow|placeholder-wave|animate-pulse|\bplaceholder\b|ph-item|loading-card", re.IGNORECASE)
_BOUND = re.compile(r"\bx-for=|\bv-for=|hx-trigger=[\"']?load|\{\{\s*[\w.]+\s*\}\}|\bng-repeat=|data-bind=", re.IGNORECASE)
_BOUND_HINT = re.compile(r"-(?:for|trigger|repeat|bind)=|\{\{", re.IGNORECASE)   # part of every _BOUND match, and far faster
_FETCHES = re.compile(r"fetch\(|XMLHttpRequest|\$\.(?:get|getJSON|ajax|post)\(|axios\.", re.IGNORECASE)
_DOM_WRITES = re.compile(r"innerHTML|insertAdjacentHTML|appendChild|\.append\(|\.html\(|\.render\(|createElement|document\.write", re.IGNORECASE)
_DATA_DRIVEN = re.compile(r"for\s*\(|forEach|\.map\(|fetch\(|JSON\.parse|\[\s*\{")
_TARGET_ID = re.compile(r"getElementById\(\s*[\"']([\w-]+)[\"']|querySelector\(\s*[\"']#([\w-]+)[\"']")
_MEDIA = ("iframe", "video", "canvas", "object", "embed", "form", "table", "picture")
_STRUCT = ("a", "ul", "ol", "li", "table", "form", "article", "section", "h1", "h2", "h3", "input", "button", "img")
_DROP = frozenset({"script", "style", "noscript", "template"})
_BLOCK_CONTAINERS = ("div", "ul", "ol", "tbody", "section", "main")
_EMPTY_MOUNT_TEXT = 60      # an empty mount may show a loader: "Loading..." is a few characters
_MOUNT_CONTENT_TEXT = 200   # reader-visible text (outside footers, banners, dialogs) below which an empty mount is a shell
_SCRIPT_TEXT = 800          # a script that writes the page, on a page with little text a reader can read
_TINY_TEXT = 20             # a document under 500 characters is a shell only if it has a script and next to no text
_MAX_TEXT = 12_000          # beyond this much text a page is server-rendered, whatever else it carries
_MAX_TARGETS = 50           # inline-script element ids examined per page
_TEXT_PROBE = 100_000       # HTML of a long page read first: plenty of text there is plenty of text
_PARSE_LIMIT = 2_000_000    # bytes of HTML parsed for the structural signals


def _chrome_elements(body: Any) -> list[Any]:
    """Page furniture inside ``body``, in document order: footers, headers, navigation, dialogs, cookie and SEO blocks."""
    named: dict[str, bool] = {}              # class and id strings repeat across a page: each is searched once
    out = []
    for el in body.iter(lxml.etree.Element):
        tag = el.tag
        if el is body or tag in _DROP:
            continue
        if tag in _CHROME_TAGS or el.get("role") in _CHROME_ROLES:
            out.append(el)
            continue
        cls, ident = el.get("class"), el.get("id")
        if not cls and not ident:
            continue
        key = f"{cls or ''} {ident or ''}"
        hit = named.get(key)
        if hit is None:
            hit = named[key] = _CHROME_ATTR.search(key) is not None
        if hit:
            out.append(el)
    return out


def _holders(body: Any) -> list[Any]:
    """Empty block elements with an id or a class: where a script would put its content."""
    return [e for e in body.iter(*_BLOCK_CONTAINERS) if len(e) == 0 and not (e.text or "").strip() and (e.get("id") or e.get("class"))]


def _mount_is_empty(el: Any) -> bool:
    """Empty or loader-only: at most 60 characters of text (``<p>Loading...</p>`` is fine), no links, lists, forms or
    headings, at most one loader image."""
    loader = 1 if next(el.iter("img"), None) is not None else 0
    if sum(1 for d in el.iter(*_STRUCT) if d is not el) > loader:
        return False
    parts = [el.text or ""]
    for d in el.iter():
        if d is el or not isinstance(d.tag, str):
            continue
        if d.tag not in _DROP and d.text:
            parts.append(d.text)
        if d.tail:
            parts.append(d.tail)
    return len(" ".join(" ".join(parts).split())) <= _EMPTY_MOUNT_TEXT


def needs_rendering(html: str, content_type: "str | None" = None) -> RenderDecision:
    """Decide from the HTML alone whether a browser is needed to see the page's content.

    Cheap exits first (not HTML, no executable script, a tiny static document, a page with a lot of text). Otherwise the
    page is parsed once and the text a reader would see outside footers, headers, navigation, dialogs and cookie / SEO
    blocks is measured; a shell is a page with (almost) nothing to read plus one of: an empty mount point (an id such as
    ``root`` / ``app`` / ``__next`` / ``mount-point``, ``<main>`` or a custom element) with no content in any other mount;
    skeleton placeholders; data-bound templates (``v-for``, ``x-for``, ``{{ x }}``); a script that writes the page's markup
    with ``document.write``; a script that fetches data and writes it into an empty container; an inline script that
    fills an empty block it names; a state-blob assignment or "enable JavaScript" notice.

    Complete pages are left alone however large their bundle: login forms, galleries, short product pages, 404s, a
    widget mount on an article, tiny static pages. Not detected: shells that reveal themselves only by what their
    scripts do (a bare ``<body>`` plus an inline bootstrap is caught only through the first signal) and pages whose
    server-rendered text hides a client-rendered list.
    """
    if content_type and not any(t in content_type.lower() for t in _HTML_TYPES):
        return RenderDecision(False, "not an HTML response")
    if not html or not html.strip():
        return RenderDecision(True, "empty response")
    html = html[:_PARSE_LIMIT]
    executable = _EXEC_SCRIPT.search(html) is not None
    if executable and len(html) > _TEXT_PROBE and visible_text_length(html[:_TEXT_PROBE]) > _MAX_TEXT:
        return RenderDecision(False, "plenty of server-rendered text")      # settled without reading the rest
    text = visible_text_length(html)
    if len(html.strip()) < 500:
        if executable and text < _TINY_TEXT:
            return RenderDecision(True, "tiny document with a script and no text")
        if not executable:
            return RenderDecision(False, "tiny complete page")
    elif not executable:
        return RenderDecision(False, "no executable script")
    if text > _MAX_TEXT:
        return RenderDecision(False, "plenty of server-rendered text")
    try:
        doc = lxml.html.fromstring(html)
    except Exception:
        return RenderDecision(False, "unparseable")
    body = doc.find(".//body") if doc.tag != "body" else doc
    if body is None:
        body = doc
    # state-blob / enable-JavaScript notices are judged on the whole text, before footers are set aside
    if text < 300 and (_STATE_ASSIGN.search(html) or _NOSCRIPT_ENABLE.search(html)):
        return RenderDecision(True, "state blob or enable-JavaScript notice with no content")
    scripts = [s for s in doc.iter("script") if not s.get("src")]          # read before the body loses its scripts
    # set the page furniture aside to measure what a reader would actually read
    for el in _chrome_elements(body):
        if el.getparent() is not None:
            el.drop_tree()
    for el in list(body.iter(*_DROP)):
        if el.getparent() is not None:
            el.drop_tree()
    content = " ".join(" ".join(body.itertext()).split())
    n = len(content)
    if n >= _SCRIPT_TEXT:                    # every signal below needs less text than this
        return RenderDecision(False, "content present")
    if n < 40 and next(body.iter(*_MEDIA), None) is None and sum(1 for _ in body.iter("img", "svg")) < 3:
        prose = [e for e in body.iter("p", "li", "td", "dd")
                 if len(e.text_content().strip()) >= 3 and not _BOUND.search(e.text_content())]
        headings = [e for e in body.iter("h1", "h2", "h3", "h4") if len(e.text_content().strip()) >= 3]
        if not prose and not headings:
            return RenderDecision(True, "nothing to read in the body")
        if not prose and _holders(body):
            return RenderDecision(True, "only a heading to read, next to an empty container")
    if n < _MOUNT_CONTENT_TEXT:
        mounts = [e for e in body.iter(lxml.etree.Element) if e is not body
                  and (_MOUNT_ID.match(e.get("id") or e.tag) or e.tag == "main" or "-" in e.tag)]
        empty = [m for m in mounts if _mount_is_empty(m)]
        hollow = set(empty)
        full = [m for m in mounts if m not in hollow and _MOUNT_ID.match(m.get("id") or m.tag)]
        if empty and not full:
            return RenderDecision(True, f"empty mount <{empty[0].tag} id={empty[0].get('id') or ''}>")
    if n < 400:
        n_skel = sum(1 for e in body.iter(lxml.etree.Element)
                     if _SKELETON.search(e.get("class") or "") or e.get("data-skeleton") is not None)
        if n_skel >= 6:
            return RenderDecision(True, "skeleton placeholders")
        if _BOUND_HINT.search(html) and _BOUND.search(html):
            return RenderDecision(True, "data-bound template")
    inline = " ".join((s.text or "")[:256_000] for s in scripts)
    if _WRITES_MARKUP.search(inline):
        return RenderDecision(True, "script writes the page's markup with document.write")
    holders = _holders(body) if _DOM_WRITES.search(inline) else []
    if holders:
        if _DATA_DRIVEN.search(inline):
            empties = {e.get("id") for e in holders if e.get("id")}
            targets = dict.fromkeys(m.group(1) or m.group(2) for m in _TARGET_ID.finditer(inline))  # ordered: a set made the reason vary by run
            for name in list(targets)[:_MAX_TARGETS]:
                if name in empties:
                    return RenderDecision(True, f"script fills the empty #{name}")
        if n < 300 and _FETCHES.search(inline):
            return RenderDecision(True, "script fetches data into an empty container")
    return RenderDecision(False, "content present")


def looks_like_spa(html: str, max_text: int = 300) -> bool:
    """True if the document is a client-rendered shell that needs JavaScript (see ``needs_rendering``; ``max_text`` is
    kept for compatibility and ignored)."""
    return needs_rendering(html).needs_js


@dataclass(frozen=True)
class BlockInfo:
    """What ``diagnose_block`` found. ``system`` is ``DefenseSystem.NONE`` (and ``kind`` ``"none"``) when the response is not a block.

    ``kind``: ``"challenge"`` (a browser check or interstitial), ``"captcha"``, ``"block"`` (an access-denied page),
    ``"rate_limit"`` (a vendor's rate-limit page) or ``"none"``. ``evidence`` is a short human-readable note such as
    ``"captcha-delivery.com marker on HTTP 403"``: the rule that fired and at most a short matched phrase (40 characters).
    Beyond that phrase it never holds raw page text and never a cookie value, so it is safe to log.
    """

    system: DefenseSystem = DefenseSystem.NONE
    kind: str = "none"
    evidence: str = ""

    @property
    def blocked(self) -> bool:
        return self.system != DefenseSystem.NONE

    @property
    def reason(self) -> Optional[str]:
        """One line for ``FetchResult.block_reason``: ``"cloudflare challenge: cf-mitigated: challenge header"`` (None when not blocked)."""
        if not self.blocked:
            return None
        return f"{self.system.value} {self.kind}: {self.evidence}" if self.evidence else f"{self.system.value} {self.kind}"


_CLEAR = BlockInfo()


@dataclass(frozen=True)
class ChallengeEvent:
    """What ``OmniClient(on_challenge=...)`` receives when a ``fetch()`` ends on a blocked response.

    ``url`` is the URL of the final response, ``status_code`` its status, ``block`` the diagnosis (for a bare 403
    without any recognised marker ``block.system`` is ``DefenseSystem.NONE`` and ``block.kind`` is ``"block"``; a bare 503 is
    not reported), and
    ``tier`` the fetcher tier that produced the final response (1, 2 or 3).
    """

    url: str
    status_code: int
    block: BlockInfo
    tier: int

# A CDN header (server: cloudflare, cf-ray, AkamaiGHost, x-iinfo) is on most pages of a protected site: it counts only on a 403
# (a 429 behind a CDN is usually the origin API's own rate limit).
_CDN_STATUSES = frozenset({403})
# Statuses where a block page is plausible. 401 is left out of the generic rules: it asks for credentials, it is not a bot wall.
_DENY_STATUSES = frozenset({403, 405, 429, 503})
_UNKNOWN_STATUSES = frozenset({403, 405, 406, 429, 503})
_TINY_BYTES = 4000      # ... and a few KB of HTML at most
_PREFIX_PROBE = 1200     # visible text of the first part of a page, tried before reading all of it (``vt_below``)
_TINY_PAGE = 150        # a page this small is its message: the denial may be in the body text rather than a heading
_SHORT_PAGE = 600       # visible characters under which a page has almost nothing else to read
_SHELL_PAGE = 1500      # a vendor interstitial is smaller than this; ordinary pages (with the vendor's tag) are not
_BARE_PAGE = 100        # a page that is only a CAPTCHA widget and a button label (and no field to fill in)

_TAG = re.compile(r"<[^>]+>")
_LOGIN = re.compile(r"type=[\"']?password|href=[\"'][^\"']*(?:log-?in|sign-?in)|>\s*(?:sign|log)[ -]?in\s*<")
_FIELD = re.compile(r"<(?:textarea|select)\b|<input\b(?![^>]*type=[\"']?(?:hidden|submit|button|image))")
_HUMAN_CHALLENGE = re.compile(r"human\s*challenge")
_CHALLENGE_TEXT = re.compile(r"verif(?:y|ying)|checking (?:your|if)|are you (?:a )?(?:human|robot)|not a robot|press (?:&amp;|&)? ?hold|\bhuman\b")
_AWS_STRONG = re.compile(r"gokuprops|awswafintegration|aws-waf-token|validatecaptcha|enter the characters you see below"
                         r"|sorry,\s+we just need to make sure you'?re not a robot|awswaf\.com/[^\"'\s]{0,300}challenge\.js")
# What an AWS WAF challenge or CAPTCHA page says; the SDK itself (challenge.js, awswafintegration) is on ordinary pages too.
_AWS_PAGE = re.compile(r"gokuprops|validatecaptcha|enter the characters you see below|sorry,\s+we just need to make sure you'?re not a robot")
_INCAP_BLOCK_RESOURCE = re.compile(r"_incapsula_resource\?(?!swjiylwa)")
_CAPTCHA_TOKENS = ("recaptcha", "hcaptcha", "h-captcha", "geetest", "arkoselabs", "funcaptcha", "friendlycaptcha",
                   "friendly-challenge", "frc-captcha", "smartcaptcha")
_BLOCK_PHRASE = re.compile(
    r"access (?:to this (?:page|site|website|resource|service) )?(?:is |has been |was )?(?:temporarily )?(?:denied|forbidden|blocked|restricted|limited)"
    r"|\bblocked\b|request (?:rejected|blocked|denied|unsuccessful)|not acceptable"
    r"|unusual (?:traffic|activity)|suspicious activity|automated (?:access|requests|traffic|queries)"
    r"|acc[eè]s (?:refus[eé]|interdit)|acceso (?:denegado|bloqueado|restringido)|zugriff (?:verweigert|abgelehnt|gesperrt)"
    r"|zugang verweigert|accesso (?:negato|bloccato)|acesso (?:negado|bloqueado)|toegang (?:geweigerd|ontzegd)"
    r"|odmowa dost[eę]pu|dost[eę]p zabroniony|eri[sş]im engellendi|доступ (?:запрещ|ограничен|заблокирован)"
    r"|访问被拒绝|拒绝访问|访问被阻断|访问被拦截|アクセス(?:が)?拒否|접근이 거부")
_VERIFY_PHRASE = re.compile(
    r"verif(?:y|ying) (?:that )?you(?:'re| are) (?:a )?(?:human|not a (?:robot|bot))|are you (?:a )?(?:robot|human|bot)|(?:i'm|i am|you(?:'re| are)) not a (?:robot|bot)"
    r"|prove you(?:'re| are)|checking your browser|checking if the site connection is secure|human verification"
    r"|bot (?:check|detection|verification)|security (?:check|verification)|captcha|robot check|complete the (?:security )?check"
    r"|v[eé]rifiez que vous [eê]tes|ein mensch sind|eres (?:un )?humano|bist du ein mensch|sind sie ein roboter|проверка браузера|не робот")
# A help article about a block ("Why am I asked to verify that I'm not a robot?") is not one.
_HELP_QUESTION = re.compile(r"(?:why|how|what|when|where|can|should|does|do) ")
# Phrases that on a page that is not an error page prove nothing ("Comment blocked as spam", "Security check passed").
_WEAK_TEXT = frozenset({"blocked", "captcha", "security check", "bot detection", "bot check"})
_DESCRIPTIVE = ("unusual", "suspicious", "automated")



def _headings(low: str) -> tuple[list[str], bool]:
    """The text of the ``<title>`` and the first three ``<h1>``s (``low`` is already lower-cased) with help-article questions
    ("Why am I asked to verify...?") dropped, and whether any was dropped. Linear: bounded ``str.find`` calls."""
    found: list[str] = []
    for tag, limit in (("title", 1), ("h1", 3)):
        pos = 0
        for _ in range(limit):
            start = low.find("<" + tag, pos)
            if start < 0:
                break
            gt = low.find(">", start, start + 200)
            if gt < 0:
                break
            pos = gt + 1
            end = low.find("</" + tag, pos, pos + 1000)
            if end >= 0:
                found.append(low[pos:end])
                pos = end
    out = []
    asks = False
    for text in found:
        if "<" in text:
            text = _TAG.sub(" ", text)
        if "&" in text:
            text = _html.unescape(text)
        text = " ".join(text.split())
        if _HELP_QUESTION.match(text):
            asks = True
        elif text:
            out.append(text)
    return out, asks


_HEADING_SUFFIX = re.compile(r"\s(?:[|\u2013\u2014\u00b7-])\s")


def _core_hit(heading: str) -> bool:
    """Whether a heading is (nearly) only a denial: the part before a `` | site`` / `` - site`` suffix holds a block or verify
    phrase (not a weak one) and at most 30 other characters."""
    core = _HEADING_SUFFIX.split(heading, maxsplit=1)[0]
    for pattern in (_BLOCK_PHRASE, _VERIFY_PHRASE):
        m = pattern.search(core)
        if m and m.group(0) not in _WEAK_TEXT and len(core) - len(m.group(0)) <= 30:
            return True
    return False


def _unidentified(h: Mapping[str, str], status: int, kind: str, evidence: str) -> BlockInfo:
    """A block page nothing in its body names. If it is a deny status and the response came through a CDN we can name (its
    server header), that CDN is the system: a "request rejected" page served by Cloudflare or Akamai is theirs, not an
    unknown vendor's. A page on any other status (a 200 gate) is not attributed to the CDN in front of the site."""
    server = h.get("server", "")
    if status not in _DENY_STATUSES:
        return BlockInfo(DefenseSystem.UNKNOWN, kind, evidence)
    if "cloudflare" in server or "cf-ray" in h:
        return BlockInfo(DefenseSystem.CLOUDFLARE, kind, evidence)
    if "akamaighost" in server:
        return BlockInfo(DefenseSystem.AKAMAI, kind, evidence)
    return BlockInfo(DefenseSystem.UNKNOWN, kind, evidence)


def _looks_html(content_type: str, low: str) -> bool:
    """HTML by its content type, or (no content type) by starting with a tag."""
    if content_type:
        return "html" in content_type
    return low.lstrip().startswith("<")


def _denial_phrase(text: str, strict: bool) -> "re.Match[str] | None":
    """The first block or verify phrase in ``text``. Unless ``strict`` (a deny status), the phrases that prove nothing on
    their own on an ordinary page are ignored, and so are the ones that merely *describe* traffic ("unusual traffic",
    "suspicious activity", "automated requests": a status-page embed says "Investigating unusual traffic on the API")."""
    for pattern in (_BLOCK_PHRASE, _VERIFY_PHRASE):
        for m in pattern.finditer(text):
            word = m.group(0)
            if strict or (word not in _WEAK_TEXT and not word.startswith(_DESCRIPTIVE)):
                return m
    return None


def diagnose_block(status_code: int, headers: Mapping[str, str], body: str) -> BlockInfo:
    """Say whether this response is an anti-bot block, challenge or CAPTCHA, which system serves it, and why.

    Pure function of the status, headers and the first 20 KB of the body (no I/O, no solving, linear time). What counts:

    * **Definitive challenge headers, on any status:** ``cf-mitigated: challenge`` (Cloudflare) and
      ``x-amzn-waf-action: challenge|captcha`` (AWS WAF), even on a 200 or 202.
    * **Vendor markers in the body** (Cloudflare, DataDome, PerimeterX / HUMAN, Kasada, AWS WAF, Akamai, Imperva). On a
      block status they are enough; on other statuses only a small page that is the challenge counts. A vendor's SDK or tag
      on an ordinary page (Cloudflare's JS-detections snippet, the DataDome or HUMAN tag, Kasada's ``p.js`` / ``KPSDK``, the
      script Imperva injects into every page, AWS WAF's integration script or CAPTCHA API) is not a block.
    * **CDN headers** (``server: cloudflare``, ``cf-ray``, ``AkamaiGHost``, ``x-iinfo``, Imperva cookies) only on a 403 whose
      body is not declared non-HTML. A plain 429 behind a CDN is a rate limit; a Cloudflare ``1015`` / ``error code: 10xx``
      page on a 429 is reported as ``cloudflare`` / ``rate_limit``.
    * **Unidentified systems** (``DefenseSystem.UNKNOWN``): a CAPTCHA wall or an "access denied" / "verify you are human"
      title or heading, on a 2xx or block status (and a non-HTML body or an off-status page is never read). A form with a
      CAPTCHA widget on a normal page, a help article about CAPTCHAs, and a members-only "access denied, sign in" page are
      not blocks.

    ``BlockInfo.evidence`` names the rule that fired and, at most, a short matched phrase (40 characters); never raw page text beyond that and never cookie values.
    """
    body = body or ""
    head = body[:_HEAD_LIMIT]
    low = head.lower()
    status = status_code
    blocked = status in BLOCK_STATUSES
    hard = status in _DENY_STATUSES
    cdn = status in _CDN_STATUSES
    h = {str(k).lower(): str(v).lower() for k, v in headers.items()} if headers else {}
    ctype = h.get("content-type", "")
    on = f"on HTTP {status}"
    kept, asks_question = _headings(low) if ("<title" in low or "<h1" in low) else ([], False)
    heads = " ".join(kept)                  # the title and first headings, lower-cased
    has_captcha = "captcha" in low
    text_box: list[str] = []

    def text() -> str:
        if not text_box:
            text_box.append(visible_text(low))
        return text_box[0]

    def vt() -> int:
        return len(text())

    def vt_below(limit: int) -> bool:
        """``vt() < limit``, settled without reading the whole page when its first KB already holds ``limit`` characters (the
        visible text of a prefix is a prefix of the visible text of the whole, so this never changes the answer)."""
        if text_box or len(low) <= _PREFIX_PROBE:
            return vt() < limit
        if len(visible_text(low[:_PREFIX_PROBE])) >= limit:
            return False
        return vt() < limit

    # ---- definitive challenge headers: any status
    mit = h.get("cf-mitigated")
    if mit and ("challenge" in mit or blocked):
        return BlockInfo(DefenseSystem.CLOUDFLARE, "challenge" if "challenge" in mit else "block", f"cf-mitigated: {mit[:24]} header {on}")
    waf = h.get("x-amzn-waf-action")
    if waf and (waf in ("challenge", "captcha") or blocked):
        return BlockInfo(DefenseSystem.AWS_WAF, waf if waf in ("challenge", "captcha") else "block", f"x-amzn-waf-action: {waf[:24]} header {on}")

    # ---- Cloudflare (the JS-detections snippet /cdn-cgi/challenge-platform/scripts/jsd/main.js is on ordinary pages)
    low_cf = _CF_JSD.sub("", low) if "scripts/jsd" in low else low
    if "challenge-platform" in low_cf or "cf_chl_opt" in low or "just a moment" in heads or "attention required" in heads:
        # off a block status the markers must be in the page's markup: a message that quotes them (a mailing-list post) is not one
        if _CF_INTERSTITIAL.search(low_cf) and (blocked or (vt() < 2000 and not _CF_INTERSTITIAL.search(text()))):
            if _CF_ERROR_PAGE.search(head) or "you have been blocked" in low:
                return BlockInfo(DefenseSystem.CLOUDFLARE, "block", f"Cloudflare error page {on}")
            kind = "rate_limit" if status == 429 else "challenge"
            return BlockInfo(DefenseSystem.CLOUDFLARE, kind, f"Cloudflare challenge page {on}")
    if status in (403, 429) and ("cf-error-details" in low or "cloudflare ray id" in low or _CF_TEXT_ERROR.match(low)):
        kind = "rate_limit" if status == 429 or "error 1015" in low or "error code: 1015" in low or "rate limited" in low else "block"
        return BlockInfo(DefenseSystem.CLOUDFLARE, kind, f"Cloudflare error page {on}")
    if hard and ("challenges.cloudflare.com" in low or "cf-turnstile" in low):
        return BlockInfo(DefenseSystem.CLOUDFLARE, "captcha", f"Turnstile widget {on}")

    # ---- DataDome: the tag alone is on every page of a protected site; the challenge host or a header on a block is not
    dd_header = ("x-datadome" in h or any(k.startswith("x-dd-") for k in h)) and status in (403, 405, 429)
    dd_host = "captcha-delivery.com" in low
    if blocked and (dd_header or dd_host or (hard and "datadome" in low)):
        if dd_host:
            kind = "challenge" if ("'rt':'i'" in low or '"rt":"i"' in low or "/interstitial" in low) else "captcha"
            return BlockInfo(DefenseSystem.DATADOME, kind, f"captcha-delivery.com marker {on}")
        if dd_header:
            return BlockInfo(DefenseSystem.DATADOME, "rate_limit" if status == 429 else "block", f"x-datadome header {on}")
        return BlockInfo(DefenseSystem.DATADOME, "block", f"DataDome marker {on}")
    if dd_host and vt() < _SHELL_PAGE:
        kind = "challenge" if ("'rt':'i'" in low or '"rt":"i"' in low or "/interstitial" in low) else "captcha"
        return BlockInfo(DefenseSystem.DATADOME, kind, f"captcha-delivery.com page with little else {on}")

    # ---- PerimeterX / HUMAN: px-captcha is the block page's own element; the app-id and sensor tags are on normal pages too
    px_any = "px-c" in low or "_px" in low or "perimeterx" in low
    px_strong = px_any and ("px-captcha" in low or "_pxhd" in low)
    px_tag = px_any and ("_pxappid" in low or "px-cdn.net" in low or "px-cloud.net" in low or "perimeterx" in low)
    if blocked and (px_strong or (hard and (px_tag or _HUMAN_CHALLENGE.search(low)))):
        return BlockInfo(DefenseSystem.PERIMETERX, "captcha" if "px-captcha" in low else "challenge", f"HUMAN/PerimeterX marker {on}")
    if px_strong and vt() < _SHELL_PAGE:
        return BlockInfo(DefenseSystem.PERIMETERX, "captcha" if "px-captcha" in low else "challenge", f"px-captcha page with little else {on}")
    if 200 <= status < 300 and px_tag and vt() < 300 and _CHALLENGE_TEXT.search(f"{heads} {text()}"):
        # the sensor tag plus a page whose visible text only says it is checking you (not its scripts or markup)
        return BlockInfo(DefenseSystem.PERIMETERX, "challenge", f"HUMAN/PerimeterX tag on a challenge-like page {on}")

    # ---- Kasada: p.js and KPSDK are the SDK on every page of a protected site; ips.js (or any marker on a 403 / 429) is the challenge
    if blocked and any(k.startswith("x-kpsdk") for k in h):
        return BlockInfo(DefenseSystem.KASADA, "challenge", f"x-kpsdk header {on}")
    if ("kpsdk" in low or "ips.js" in low or "/p.js" in low) and _KASADA.search(low) and vt() < _SHELL_PAGE \
            and (status in (403, 429) or _KASADA_IPS.search(low)):
        return BlockInfo(DefenseSystem.KASADA, "challenge", f"Kasada bootstrap script {on}")

    # ---- AWS WAF: the challenge script is a block; its integration SDK and the CAPTCHA API (jsapi.js) are on ordinary pages
    if "awswaf" in low or "aws-waf" in low or "goku" in low or "validatecaptcha" in low or "characters you see" in low or "make sure you" in low:
        strong = _AWS_STRONG.search(low) is not None
        if (blocked and (strong or (hard and "awswaf" in low))) or (vt() < _SHELL_PAGE and _AWS_PAGE.search(low)):
            captcha = "jsapi" in low or "validatecaptcha" in low or "characters you see" in low or "awswafcaptcha" in low
            return BlockInfo(DefenseSystem.AWS_WAF, "captcha" if captcha else "challenge", f"AWS WAF marker {on}")
    if hard and "generated by cloudfront" in low and "request blocked" in low:
        return BlockInfo(DefenseSystem.AWS_WAF, "block", f"CloudFront 'Request blocked' page {on}")

    # ---- Akamai
    if status == 403:
        dec = _html.unescape(head) if "&#" in head else head
        dec_low = dec.lower() if dec is not head else low
        # the pattern ignores case and is slow over 20 KB: only run it where a part of one of its two alternatives is
        if (("akama" in dec_low or "reference" in dec_low) and _AKAMAI.search(dec)) or "errors.edgesuite.net" in dec_low:
            return BlockInfo(DefenseSystem.AKAMAI, "block", f"Akamai reference page {on}")
    if ("cpt" in low or "cp_challenge" in low) and ("sec-cpt" in low or "_sec/cp_challenge" in low or "sec_cpt" in low or "sec-if-cpt" in low):
        if blocked or vt() < _SHELL_PAGE:
            return BlockInfo(DefenseSystem.AKAMAI, "challenge", f"Akamai sec-cpt challenge {on}")

    # ---- Imperva / Incapsula: the injected SWJIYLWA script is on every page; the block iframe and incident text are not
    if "incapsula" in low or "pardon our interruption" in heads or "blocked by our security service" in low or "additional security check" in low:
        small = blocked or vt() < _SHELL_PAGE
        if small and (_INCAP_BLOCK_RESOURCE.search(low) or "incapsula incident" in low):
            return BlockInfo(DefenseSystem.IMPERVA, "block", f"Incapsula incident page {on}")
        if small and "pardon our interruption" in heads:
            return BlockInfo(DefenseSystem.IMPERVA, "challenge", f"Pardon Our Interruption page {on}")
        if small and ("additional security check is required" in low or "request was blocked by our security service" in low):
            return BlockInfo(DefenseSystem.IMPERVA, "block", f"Imperva block text {on}")
        if cdn and "_incapsula_resource" in low:
            return BlockInfo(DefenseSystem.IMPERVA, "block", f"Incapsula script {on}")

    # ---- CDN headers: only on a 403, and not for a body the response itself declares as data (JSON, XML, plain text)
    if cdn and not (ctype and "html" not in ctype):
        server = h.get("server", "")
        cookie = h.get("set-cookie", "")
        if "cloudflare" in server or "cf-ray" in h:
            return BlockInfo(DefenseSystem.CLOUDFLARE, "block", f"Cloudflare headers {on}")
        if "akamaighost" in server:
            return BlockInfo(DefenseSystem.AKAMAI, "block", f"AkamaiGHost header {on}")
        if ("x-iinfo" in h or h.get("x-cdn", "") in ("imperva", "incapsula") or "incap_ses_" in cookie or "visid_incap_" in cookie
                or "nlbi_" in cookie):
            return BlockInfo(DefenseSystem.IMPERVA, "block", f"Imperva headers or cookies {on}")

    # ---- vendors with no DefenseSystem of their own, recognised by what only their challenge page carries
    if status == 999:           # LinkedIn's non-standard "request denied" answer to automated clients; nothing else sends it
        return _unidentified(h, status, "block", f"non-standard {on}")
    if _looks_html(ctype, low) and not (status == 401):
        if "sucuri_cloudproxy_js" in low and vt_below(_SHELL_PAGE) and "sucuri_cloudproxy_js" not in text():
            return _unidentified(h, status, "challenge", f"Sucuri CloudProxy JavaScript challenge {on}")
        if "radware bot manager" in heads or (("perfdrive" in low or "shieldsquare" in low) and has_captcha and vt_below(_SHELL_PAGE)):
            return _unidentified(h, status, "captcha", f"Radware Bot Manager CAPTCHA page {on}")

    # ---- an unidentified system: a CAPTCHA wall or a denial heading on an HTML page, on a 2xx or a block status. A JSON reply
    # or robots.txt that mentions "blocked", a 404 or a 401 page is data or an ordinary error, whatever words it contains.
    if status == 401 or not (200 <= status < 300 or status in _UNKNOWN_STATUSES) or not _looks_html(ctype, low):
        return _CLEAR
    unknown_status = status in _UNKNOWN_STATUSES
    captcha = (has_captcha or "geetest" in low or "arkose" in low or "friendly-challenge" in low) and any(t in low for t in _CAPTCHA_TOKENS)
    if captcha and not _LOGIN.search(low):
        fillable = _FIELD.search(low) is not None
        n = vt()
        wall = n < _BARE_PAGE and not fillable
        if unknown_status:         # a CAPTCHA and a button on a block status: Google's /sorry page is a few hundred characters
            wall = wall or n < _SHORT_PAGE or (n < _SHELL_PAGE and not fillable)
        if wall:
            return _unidentified(h, status, "captcha", f"CAPTCHA widget is the whole page {on}")
    if heads:
        block_hit = _BLOCK_PHRASE.search(heads)
        verify_hit = _VERIFY_PHRASE.search(heads)
        if block_hit and not hard and block_hit.group(0) == "blocked":
            block_hit = None             # "Popup blocked", "Blocked users": a bare word counts only on a deny status
        if not hard:
            # off a deny status a heading must be (nearly) only the denial: weak words ("CAPTCHA settings", "Security check
            # passed"), a paywall's "access restricted / limited" and a phrase inside a long headline ("Are you a robot?
            # Inside the arms race...") prove nothing
            if verify_hit and verify_hit.group(0) in _WEAK_TEXT:
                verify_hit = None
            if block_hit and block_hit.group(0).endswith(("restricted", "limited")):
                block_hit = None
            if (block_hit or verify_hit) and not any(_core_hit(t) for t in kept):
                block_hit = verify_hit = None
        # a login link beside "access denied" is a members-only page; beside "blocked" (a network policy) it is only a hint
        members_page = block_hit and "block" not in block_hit.group(0) and not verify_hit and _LOGIN.search(low)
        if (block_hit or verify_hit) and (unknown_status or vt() < _SHORT_PAGE) and not members_page:
            kind = "captcha" if captcha else ("challenge" if verify_hit else "block")
            hit = (verify_hit or block_hit).group(0)       # type: ignore[union-attr]
            return _unidentified(h, status, kind, f"'{hit[:40]}' in the title or heading {on}")
    # a small, nearly empty page whose only content is the denial (on a 403, which is already a refusal, a short page of text)
    if len(head) < _TINY_BYTES and not (asks_question and not heads) and vt_below(_SHELL_PAGE if status == 403 else _TINY_PAGE):
        page_text = text()
        page_text = _html.unescape(page_text) if "&" in page_text else page_text
        hit_m = _denial_phrase(page_text, hard)
        if hit_m and not _LOGIN.search(low):
            return _unidentified(h, status, "captcha" if captcha else "block", f"'{hit_m.group(0)[:40]}' is the page's text {on}")
    return _CLEAR


def detect_defense(status_code: int, headers: Mapping[str, str], body: str) -> DefenseSystem:
    """Identify an anti-bot system that is actively blocking or challenging this response (``diagnose_block(...).system``).

    A CDN header alone (e.g. ``cf-ray`` on a normal 200 page) is NOT a detection: most of the
    web sits behind Cloudflare/Akamai and serves content normally.
    """
    return diagnose_block(status_code, headers, body).system


# ------------------------------------------------------------------------------------------ structured assessment
_MAX_HEADERS = 256
_MAX_HEADER_VALUE = 8192
_SET_COOKIE_NAME = re.compile(r"(?:^|\n|,)\s*([^=;,\s]{1,100})=")
_COOKIE_ATTRIBUTES = frozenset({"path", "domain", "expires", "max-age", "samesite", "secure", "httponly", "priority", "partitioned"})
_MAX_NAMES = 100
_SIGNATURE_BODY = 20_000


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("latin-1")
    return str(value)


def _clean_headers(headers: Any) -> Mapping[str, str]:
    """``headers`` as a ``str -> str`` mapping. A dict that already is one (every built-in fetcher's) is returned as it is;
    anything else (bytes keys or values, numbers, ``None``, a non-mapping) is converted, bounded and never raises."""
    if headers is None:
        return {}
    if type(headers) is dict and len(headers) <= _MAX_HEADERS:
        for k, v in headers.items():
            if type(k) is not str or type(v) is not str:
                break
        else:
            return headers
    try:
        items = list(headers.items())[:_MAX_HEADERS]
    except Exception:
        return {}
    out: dict[str, str] = {}
    for k, v in items:
        try:
            out[_text(k)] = _text(v)[:_MAX_HEADER_VALUE]
        except Exception:
            continue
    return out


def _clean_body(body: Any) -> str:
    if type(body) is str:
        return body
    if isinstance(body, str):
        return str.__str__(body)       # not ``str(body)``: a str subclass whose ``__str__`` raises must not break the assessment
    if isinstance(body, (bytes, bytearray)):
        return bytes(body[:_HEAD_LIMIT * 4]).decode("utf-8", "replace")
    return ""


def _status_info(status_code: Any, headers: Any, body: Any) -> "tuple[int, Mapping[str, str], str, BlockInfo]":
    status = norm_status(status_code)
    h = _clean_headers(headers)
    b = _clean_body(body)
    try:
        info = diagnose_block(status, h, b)
    except Exception:
        info = _CLEAR
    return status, h, b, info


def _assessment_of(status: int, h: Mapping[str, str], b: str, info: BlockInfo, names: Iterable[str]) -> DefenseAssessment:
    if info.system == DefenseSystem.NONE:
        return status_assessment(status)       # the ordinary path: one small object, no rule evaluation
    return assess_response_core(status, h, b, LegacyVerdict(system=info.system, kind=info.kind, evidence=info.evidence), names)


def assess_response(status_code: int, headers: Mapping[str, str], body: str, *, cookie_names: Iterable[str] = ()) -> DefenseAssessment:
    """The structured bot-defense assessment of one response: blocked or not, provider, challenge type, ``kind``, a heuristic
    ``confidence``, the rules that fired (``evidence``), a recommended legitimate action and whether a retry makes sense.

    Pure and offline: a function of the status, the headers, the first 20 KB of the body and the cookie *names* (never values),
    with no I/O and linear work. It never raises: a malformed status, header mapping or body (``None``, bytes, numbers) is treated
    as empty. ``assessment.legacy`` is exactly what ``diagnose_block`` returns for the same response, and ``blocked`` follows the
    decision table (see ``docs/fetching-and-stealth.md``): it is ``True`` for a legacy block of any kind (a vendor rate-limit page
    included) and for a bare 403 / 999; it is ``False`` for a plain 429, a 503 maintenance page, a 401 and ordinary pages, so it
    intentionally differs from ``strategies.is_blocked``. A vendor's tag, SDK or cookie on an ordinary page is not a block.
    Nothing here solves or bypasses a challenge."""
    status, h, b, info = _status_info(status_code, headers, body)
    return _assessment_of(status, h, b, info, cookie_names)


def cookie_names(cookies: Any, jar: Any, headers: Mapping[str, str]) -> list[str]:
    """Cookie names (never values) from a result's ``cookies``, its structured jar and its ``Set-Cookie`` header, sorted."""
    names: set[str] = set()
    try:
        if cookies:
            names.update(k for k in cookies if isinstance(k, str))
        if jar:
            names.update(n for c in jar if isinstance(c, dict) and isinstance((n := c.get("name")), str))
        for k, v in headers.items():
            if len(k) == 10 and k.lower() == "set-cookie" and isinstance(v, str):
                for m in _SET_COOKIE_NAME.finditer(v[:8192]):
                    if m.group(1).lower() not in _COOKIE_ATTRIBUTES:
                        names.add(m.group(1))
    except Exception:
        pass
    return sorted(n for n in names if 0 < len(n) <= 100)[:_MAX_NAMES]


def result_cookie_names(result: FetchResult) -> list[str]:
    """The cookie names of ``result`` (see ``assess_result``): its ``cookies``, ``_cookie_jar`` and ``Set-Cookie`` header names."""
    return cookie_names(result.cookies, result._cookie_jar, result.headers)


def result_signature(result: FetchResult, names: Optional[list[str]] = None) -> str:
    """SHA-256 over what an assessment depends on: the status, the sorted ``name:value`` headers, the first 20,000 characters of the
    body, the sorted cookie names and the reported defense. ``assess_result`` reuses a cached assessment only while this matches."""
    if names is None:
        names = result_cookie_names(result)
    digest = hashlib.sha256()
    digest.update(f"{result.status_code}\x00{result.defense_detected.value}\x00{','.join(names)}\x00".encode("utf-8", "surrogatepass"))
    digest.update("\n".join(sorted([f"{k}:{v}" for k, v in result.headers.items()])).encode("utf-8", "surrogatepass"))
    digest.update(b"\x00")
    digest.update(result.html[:_SIGNATURE_BODY].encode("utf-8", "surrogatepass"))
    return digest.hexdigest()


def seal_assessment(result: FetchResult, assessment: DefenseAssessment, names: Optional[list[str]] = None) -> None:
    """For the built-in fetchers: remember the assessment they made of ``result`` (private, not serialised) together with the
    signature of its inputs, so ``assess_result`` does not repeat the work. (The fetchers also set ``result._diagnosed = True``
    themselves, which tells ``is_blocked`` the legacy fields are already filled in.) ``names`` are the cookie names the assessment
    was made with (default: derived from the result)."""
    result._assessment = assessment
    result._assessment_sig = result_signature(result, names)


class FetchedVerdict(NamedTuple):
    """What ``diagnose_fetched`` returns: the legacy ``system`` / ``reason`` for ``FetchResult.defense_detected`` /
    ``block_reason``, and the full ``assessment`` (with the cookie ``names`` it used) unless the page is an ordinary 2xx / 3xx
    one, for which both are ``None``."""

    system: DefenseSystem
    reason: Optional[str]
    assessment: Optional[DefenseAssessment]
    names: Optional[list[str]]


def diagnose_fetched(status_code: Any, headers: Any, body: Any, cookies: Any = None, jar: Any = None) -> FetchedVerdict:
    """For the built-in fetchers: diagnose a response once. A block, or any status outside 2xx / 3xx, gets the full assessment
    (cookie names included); an ordinary 2xx / 3xx page gets only the legacy fields (``system`` NONE), because the ordinary
    assessment is a function of the status alone (``assess_result`` rebuilds it on demand). Never raises."""
    status, h, b, info = _status_info(status_code, headers, body)
    if info.system == DefenseSystem.NONE and 200 <= status < 400:
        return FetchedVerdict(DefenseSystem.NONE, None, None, None)
    names = cookie_names(cookies, jar, h)
    return FetchedVerdict(info.system, info.reason, _assessment_of(status, h, b, info, names), names)


def _fetch_token(result: FetchResult) -> tuple[Any, ...]:
    return (result.status_code, id(result.html), id(result.headers), len(result.headers), result.defense_detected)


def seal_fetched(result: FetchResult, verdict: FetchedVerdict) -> None:
    """Mark ``result`` as diagnosed by a built-in fetcher (``_diagnosed``) and remember how: the full assessment sealed against
    its signature for a block or a non-2xx / 3xx page, or only the O(1) token of a clean page (see ``FetchResult``)."""
    result._diagnosed = True
    if verdict.assessment is not None:
        seal_assessment(result, verdict.assessment, verdict.names)
    else:
        result._assessment_token = _fetch_token(result)


def has_clean_token(result: FetchResult) -> bool:
    """True while ``result`` is still the ordinary 2xx / 3xx page its fetcher diagnosed: the token set by ``seal_fetched`` matches
    its status, ``html`` and ``headers`` objects, header count and reported defense."""
    token = result._assessment_token
    return token is not None and token == _fetch_token(result)


def assess_result(result: FetchResult) -> DefenseAssessment:
    """``assess_response`` for a fetched result (status, headers, ``html``, and the cookie names of ``cookies``, the cookie jar and the
    ``Set-Cookie`` header; no values). The assessment is cached on the result against a signature of those inputs, so a copy
    that changes any of them (``model_copy(update=...)``, a 304 replacement) is assessed again. A result built by hand that
    names a ``defense_detected`` the rules cannot see is reported as a block of that system, kind ``"block"``, as ``OmniClient`` does.
    Never raises."""
    try:
        if has_clean_token(result):
            return status_assessment(norm_status(result.status_code))     # the clean page the fetcher saw: from its status alone
        names = result_cookie_names(result)
        sig = result_signature(result, names)
        cached = result._assessment
        if cached is not None and result._assessment_sig == sig:
            return cached
        status, h, b, info = _status_info(result.status_code, result.headers, result.html)
        reported = result.defense_detected
        if reported != DefenseSystem.NONE and info.system != reported:
            info = BlockInfo(reported, "block", result.block_reason or f"reported by the fetcher on HTTP {status}")
        assessment = _assessment_of(status, h, b, info, names)
        result._assessment = assessment
        result._assessment_sig = sig
        return assessment
    except Exception:
        return status_assessment(norm_status(getattr(result, "status_code", 0)))


def detect_auth_expiry(result: FetchResult, original_url: str, has_state: bool) -> Optional[AuthExpiryInfo]:
    """Whether a supplied session looks expired: HTTP 401 while ``has_state`` is true, or a redirect from ``original_url`` to a
    login page of the same host (see ``classifiers.detect_auth_expiry``). ``None`` when there is no sign of it. Pure advice: no
    request, no re-login, no session or account rotation."""
    return _detect_auth_expiry(result, original_url, has_state)


def classify_result(result: FetchResult) -> PageClassification:
    """Classify an already-fetched response."""
    notes: list[str] = []
    defense = result.defense_detected
    if defense == DefenseSystem.NONE:
        defense = detect_defense(result.status_code, result.headers, result.html)

    if defense != DefenseSystem.NONE or result.status_code in (403, 503, 999):
        notes.append(f"Access restricted (HTTP {result.status_code}, defense={defense.value})")
        return PageClassification(
            url=result.url,
            page_type=PageType.ANTI_BOT,
            defense_system=defense,
            confidence=0.9,
            probe_latency_ms=result.latency_ms,
            recommended_fetcher="FastFetcher",     # no heavier tier helps a block, and none is chosen for it (tier 3 is an explicit choice)
            notes=notes,
        )

    content_type = next((v for k, v in result.headers.items() if k.lower() == "content-type"), None)
    decision = needs_rendering(result.html, content_type) if 200 <= result.status_code < 300 else RenderDecision(False)
    if decision.needs_js:
        notes.append(f"Client-rendered shell detected ({decision.reason})")
        return PageClassification(
            url=result.url,
            page_type=PageType.DYNAMIC_SPA,
            defense_system=defense,
            confidence=0.85,
            probe_latency_ms=result.latency_ms,
            recommended_fetcher="DynamicFetcher",
            notes=notes,
        )

    return PageClassification(
        url=result.url,
        page_type=PageType.STATIC,
        defense_system=defense,
        confidence=0.9,
        probe_latency_ms=result.latency_ms,
        recommended_fetcher="FastFetcher",
        notes=notes,
    )


class PageClassifier:
    """Probes a URL to discover the required fetcher tier and any blocking defense."""

    async def probe(self, url: str, timeout: float = 10.0) -> PageClassification:
        from curl_cffi.requests import AsyncSession

        start_time = time.perf_counter()
        try:
            async with AsyncSession(impersonate="chrome") as session:
                resp = await session.get(url, timeout=timeout, allow_redirects=True)
            latency_ms = (time.perf_counter() - start_time) * 1000
            result = FetchResult(
                url=str(resp.url),
                status_code=resp.status_code,
                headers=dict(resp.headers),
                html=resp.text or "",
                latency_ms=round(latency_ms, 2),
            )
            return classify_result(result)
        except Exception as exc:
            latency_ms = (time.perf_counter() - start_time) * 1000
            return PageClassification(
                url=url,
                page_type=PageType.UNKNOWN,
                defense_system=DefenseSystem.NONE,
                confidence=0.2,
                probe_latency_ms=round(latency_ms, 2),
                recommended_fetcher="FastFetcher",
                notes=[f"Probe exception: {exc}"],
            )

    # Backward-compatible attribute aliases
    SPA_INDICATORS = SPA_INDICATORS
    TURNSTILE_INDICATOR = re.compile(r'class=["\'][^"\']*cf-turnstile[^"\']*["\']', re.IGNORECASE)
    DATADOME_INDICATOR = re.compile(r"datadome\.js|dd\.js", re.IGNORECASE)

