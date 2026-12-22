"""Markup heuristics shared by main-content extraction, selector generation and listing detection.

Kept free of other omniscrape imports so any of them can use it without an import cycle.
"""

import re

LANDMARK_TAGS = {"nav", "aside", "footer", "header"}
JUNK_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog", "alert", "menu", "menubar"}

_FRAGILE_PREFIX = re.compile(r"^(css|sc|jsx|emotion|svelte|astro)-")
_FRAGILE_MODULE = re.compile(r"__[A-Za-z0-9_-]{5,}$")


def is_fragile_class(tok: str) -> bool:
    """True for build-generated class names (hashes, CSS-in-JS, CSS modules) that change between deploys."""
    if _FRAGILE_PREFIX.match(tok) or _FRAGILE_MODULE.search(tok):
        return True
    for chunk in re.split(r"[-_]", tok):
        if len(chunk) >= 5 and sum(c.isdigit() for c in chunk) >= 2 and sum(c.isalpha() for c in chunk) >= 2:
            return True
    return False
