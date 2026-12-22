"""Whole-page Markdown: everything a reader sees, minus the page's navigation chrome.

``extract_main`` answers "what is this page about" and, on a card grid or a ranking page, throws the page away because
no block looks like an article. ``page_markdown`` answers "what does the page say": headings, lists, tables, cards and
text, with navigation, footers, dialogs and site banners removed. Asides and tab panels are kept (specs and descriptions
often live there).
"""

import copy
from typing import Any, Union

from lxml import etree

from omniscrape.content.markdown import html_to_markdown
from omniscrape.parsers.structured import as_root

CHROME_TAGS = {"nav", "footer", "dialog"}
CHROME_ROLES = {"navigation", "contentinfo", "search", "dialog", "alertdialog", "menu", "menubar"}
_SECTIONING = {"article", "aside", "main", "nav", "section"}
_CONTENT_ROLES = {"main", "article", "region"}

# libxml2 picks the few elements the tab-panel pass looks at, so that no Python object is built for all the others.
_CONTROLLERS = etree.XPath("descendant-or-self::*[@aria-controls]")
_HIDDEN = etree.XPath("descendant-or-self::*[@hidden or @aria-hidden]")


def is_banner(el: Any) -> bool:
    """A site-level header: no h1 of its own and not inside an article, section, main, etc."""
    if el.find(".//h1") is not None:
        return False
    for a in el.iterancestors():
        if isinstance(a.tag, str) and (
            a.tag.lower() in _SECTIONING or (a.get("role") or "").strip().lower() in _CONTENT_ROLES
        ):
            return False
    return True


def reveal_tab_panels(root: Any) -> None:
    """Tab panels are often ``hidden`` until clicked but hold real content (specs, descriptions)."""
    controlled = {i for el in _CONTROLLERS(root) for i in el.get("aria-controls").split()}
    for el in _HIDDEN(root):
        if (el.get("role") or "").lower() == "tabpanel" or el.get("id") in controlled:
            el.attrib.pop("hidden", None)
            el.attrib.pop("aria-hidden", None)


def _in_section(el: Any) -> bool:
    return any(isinstance(a.tag, str) and (a.tag.lower() in _SECTIONING or (a.get("role") or "").strip().lower() in _CONTENT_ROLES)
               for a in el.iterancestors())


def strip_chrome(root: Any, *, site_footers_only: bool = False) -> None:
    """Remove page chrome (navigation, footers, dialogs, site banners) in place, but never ``aside`` or tab panels.

    ``site_footers_only``: keep a ``footer`` that sits inside an article or section ("Filed under ...", a comment's
    author line) and an ``open`` dialog; only page-level footers go."""
    reveal_tab_panels(root)
    for el in list(root.iter(etree.Element)):
        tag = el.tag.lower()
        role = el.get("role")
        if role is None and tag != "header" and tag not in CHROME_TAGS:
            continue                             # nearly every element: nothing below can apply to it
        if el.getparent() is None:
            continue
        role = (role or "").strip().lower()
        if site_footers_only and ((tag == "footer" and _in_section(el)) or (tag == "dialog" and el.get("open") is not None)):
            continue
        if tag in CHROME_TAGS or role in CHROME_ROLES or ((tag == "header" or role == "banner") and is_banner(el)):
            el.drop_tree()


def page_markdown(html_or_root: Union[str, bytes, Any], url: str = "", *, links: bool = True, images: bool = True) -> str:
    """Markdown of the whole page without navigation chrome. A parsed tree is copied, never modified."""
    root = as_root(html_or_root) if isinstance(html_or_root, (str, bytes)) else copy.deepcopy(html_or_root)
    strip_chrome(root, site_footers_only=True)
    return html_to_markdown(root, url, links=links, images=images, inplace=True)
