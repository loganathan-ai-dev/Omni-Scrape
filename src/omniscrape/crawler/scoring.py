"""Relevance scoring for focused (best-first) crawls: ``CrawlEngine(focus=...)``.

A *scorer* is any callable ``scorer(url, link_text) -> number``; a higher number is visited sooner. ``link_text`` is the text
of the link when it came from ``LinkExtractor`` and ``""`` otherwise. ``KeywordScorer`` is the built-in one.

How a score combines with ``Request.priority``: the priority the spider gave always wins, and the score only orders requests of
equal priority (equal score: first found, first fetched). So with the default priority 0 the focus decides everything, and a
spider that yields ``Request(next_page, priority=1)`` still gets that page before any other link.

A page *matches* the focus when the scorer has a ``matches(url, title)`` method and it says so, else when ``scorer(url, title)``
is above 0. ``KeywordScorer.matches``: all the words of at least one keyword are in the page's address or ``<title>``.
"""

import re
import unicodedata
from typing import Any, Callable, Iterable, Union
from urllib.parse import unquote, urlsplit

from omniscrape.exceptions import ConfigError

Scorer = Callable[[str, str], float]
Focus = Union[str, Iterable[str], Scorer]

_ASCII_WORD = re.compile(r"[a-z0-9]+")
_LATIN_ACCENTS = re.compile(r"(?<=[a-z])[\u0300-\u036f]+")
# scripts written without spaces between words (and Korean, whose particles stick to the word): matched as a substring
_UNSPACED = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
                       r"\uf900-\ufaff\U00020000-\U0003ffff]")


def _normalize(text: str) -> str:
    """Case-folded, compatibility forms unified, accents dropped from Latin letters (slugs usually drop them)."""
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text).casefold())
    return unicodedata.normalize("NFC", _LATIN_ACCENTS.sub("", text))


def _words(text: str) -> list[str]:
    """The words of normalised text, in any script: runs of letters, marks and digits."""
    if text.isascii():
        return _ASCII_WORD.findall(text)
    return "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text).split()


def _address(url: str) -> str:
    """The part of a URL that says what the page is about: decoded path, query and fragment (not the host, which every
    page of a site shares)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return _normalize(unquote(f"{parts.path} {parts.query} {parts.fragment}"))


class KeywordScorer:
    """Scores a link by the keyword words in its address and in its link text.

    ``keywords``: one string or several (``"wireless headphones"``, ``["solar panel", "inverter"]``). The score is the number
    of different keyword words found in the address plus the number found in the link text. Matching ignores case (and Latin
    accents) and accepts a simple English plural (``panel`` / ``panels``); in Chinese, Japanese, Korean, Thai and other
    scripts without word spaces a keyword may be part of a longer run. ``link_text=False`` judges by addresses only.
    """

    def __init__(self, keywords: Union[str, Iterable[str]], *, link_text: bool = True):
        given = [keywords] if isinstance(keywords, str) else list(keywords)
        if not all(isinstance(k, str) for k in given):
            raise ConfigError(f"focus keywords must be strings, got {given!r}")
        self.keywords = given
        self.link_text = link_text
        self._phrases = [words for words in (_words(_normalize(k)) for k in given) if words]
        if not self._phrases:
            raise ConfigError(f"focus needs at least one keyword with a letter or digit, got {given!r}")
        # word -> (the spellings that count as it, whether it may also be found inside a longer run)
        self._terms = {word: (self._spellings(word), bool(_UNSPACED.search(word))) for phrase in self._phrases for word in phrase}

    @staticmethod
    def _spellings(word: str) -> frozenset:
        found = {word}
        if len(word) >= 3 and word.isascii() and word.isalpha():
            found |= {word + "s", word + "es"}
            if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
                found.add(word[:-1])
        return frozenset(found)

    def _hits(self, text: str) -> set[str]:
        """The keyword words found in normalised ``text``."""
        words = set(_words(text))
        return {term for term, (spellings, inside) in self._terms.items()
                if not spellings.isdisjoint(words) or (inside and term in text)}

    def __call__(self, url: str, text: str = "") -> float:
        score = len(self._hits(_address(url)))
        if text and self.link_text:
            score += len(self._hits(_normalize(text)))
        return float(score)

    def matches(self, url: str, title: str = "") -> bool:
        found = self._hits(_address(url)) | self._hits(_normalize(title))
        return any(all(word in found for word in phrase) for phrase in self._phrases)

    def __repr__(self) -> str:
        return f"KeywordScorer({self.keywords!r}, link_text={self.link_text})"


def make_scorer(focus: Any) -> Scorer:
    """The scorer for a ``focus=`` value: a keyword, a list of keywords, or a callable used as it is."""
    if callable(focus):
        return focus
    if isinstance(focus, str) or (isinstance(focus, Iterable) and not isinstance(focus, (bytes, dict))):
        return KeywordScorer(focus)
    raise ConfigError(f"focus must be a keyword, a list of keywords or a scorer callable, got {focus!r}")


def score_link(scorer: Scorer, url: str, text: str = "") -> float:
    """``scorer``'s answer as an orderable float (``nan``, which would corrupt the queue order, counts as 0)."""
    value = float(scorer(url, text))
    return value if value == value else 0.0


def page_matches(scorer: Scorer, url: str, title: str) -> bool:
    matches = getattr(scorer, "matches", None)
    return bool(matches(url, title)) if matches is not None else score_link(scorer, url, title) > 0
