"""Analytics, advertising and tracking hosts that ``block_trackers=True`` aborts in the browser tiers.

The list is deliberately small and conservative: well-known measurement and ad-network hosts, matched by domain suffix
(``ssl.google-analytics.com`` is a tracker, ``notgoogle-analytics.com`` is not).

It never contains a **bot-defence or CAPTCHA** host (PerimeterX, DataDome, Cloudflare challenges, reCAPTCHA/hCaptcha,
Kasada, AWS WAF, Akamai Bot Manager, Imperva, GeeTest, Arkose ...). Blocking a vendor's sensor script would make the browser
look *more* like a bot, and whether to do that is not this library's call; a unit test enforces it.

Tag managers (Google Tag Manager, Adobe Launch) are on the list because they load most analytics, but some sites inject
page content through them, which is why blocking is opt-in.
"""

from functools import lru_cache
from typing import Optional
from urllib.parse import urlsplit

TRACKER_HOSTS: frozenset[str] = frozenset({
    # Google
    "google-analytics.com", "analytics.google.com", "googletagmanager.com", "googletagservices.com",
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "adservice.google.com",
    # Meta, X, LinkedIn, TikTok, Pinterest, Snap, Microsoft
    "connect.facebook.net", "ads-twitter.com", "analytics.twitter.com", "px.ads.linkedin.com", "snap.licdn.com",
    "analytics.tiktok.com", "ct.pinterest.com", "sc-static.net", "bat.bing.com", "clarity.ms",
    # Product analytics and session replay
    "hotjar.com", "hotjar.io", "segment.com", "segment.io", "mixpanel.com", "mxpnl.com", "amplitude.com",
    "fullstory.com", "heapanalytics.com", "heap.io", "mouseflow.com", "crazyegg.com", "luckyorange.com",
    "chartbeat.com", "chartbeat.net",
    # Measurement and tag management (Adobe, comScore, Quantcast, Optimizely, HubSpot)
    "omtrdc.net", "demdex.net", "2o7.net", "adobedtm.com", "quantserve.com", "scorecardresearch.com",
    "optimizely.com", "hs-analytics.net", "hsadspixel.net",
    # Ad networks and exchanges
    "criteo.com", "criteo.net", "taboola.com", "outbrain.com", "adnxs.com", "rubiconproject.com", "pubmatic.com",
    "openx.net", "casalemedia.com",
})


@lru_cache(maxsize=2048)
def is_tracker_host(host: Optional[str]) -> bool:
    """Whether ``host`` is one of ``TRACKER_HOSTS`` or a subdomain of one (a match on a dot boundary, never a substring)."""
    if not host:
        return False
    labels = host.strip().rstrip(".").lower().split(".")
    return any(".".join(labels[i:]) in TRACKER_HOSTS for i in range(len(labels)))


def url_is_tracker(url: str) -> bool:
    """Whether the host of ``url`` is a tracker host (``data:``, ``blob:`` and other host-less URLs never are)."""
    try:
        return is_tracker_host(urlsplit(url).hostname)
    except ValueError:
        return False
