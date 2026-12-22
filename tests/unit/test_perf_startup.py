"""Start-up, memory and page-processing cost: what an import may load, and small behaviour fixes found on the way."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

import omniscrape

_SRC = Path(omniscrape.__file__).resolve().parent
_HEAVY = ("pydantic", "asyncio", "sqlite3", "curl_cffi", "playwright")
_PACKAGES = ("omniscrape.parsers", "omniscrape.classifier", "omniscrape.content")


def _run(code: str, **env: str) -> str:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                          env={**os.environ, **env}).stdout.strip()


@pytest.mark.parametrize("seed", ["0", "1", "2", "3"])
def test_the_render_reason_does_not_depend_on_the_hash_seed(seed):
    """The ids an inline script names were walked as a set, so which one the reason named changed from run to run."""
    names = [f"box{i}" for i in range(8)]
    html = ("<html><body><h1>Catalogue of things</h1><p>Everything we sell.</p>" + "".join(f'<div id="{n}"></div>' for n in names)
            + "<script>[1].forEach(x => {" + "".join(f"document.getElementById('{n}').innerHTML = x;" for n in names)
            + "})</script>" + " " * 500 + "</body></html>")
    code = f"from omniscrape.classifier.detector import needs_rendering; print(needs_rendering({html!r}).reason)"
    assert _run(code, PYTHONHASHSEED=seed) == "script fills the empty #box0"


@pytest.mark.parametrize("statement", ["import omniscrape.parsers.selector", "from omniscrape.parsers import Selector",
                                       "from omniscrape import Selector"])
def test_importing_the_selector_stays_light(statement):
    code = (f"import sys; {statement}; Selector = sys.modules['omniscrape.parsers.selector'].Selector; "
            "assert Selector('<p class=a>x</p>').css('p.a::text').get() == 'x'; "
            "print([m for m in ('pydantic', 'sqlite3', 'curl_cffi', 'playwright') if m in sys.modules]); "
            "print(sorted(m for m in sys.modules if m.startswith('omniscrape')))")
    heavy, ours = _run(code).splitlines()
    assert heavy == "[]"
    assert ours == "['omniscrape', 'omniscrape._version', 'omniscrape.parsers', 'omniscrape.parsers.selector']"


def test_nothing_below_the_root_package_loads_asyncio_or_other_heavy_modules_for_the_selector():
    """The root package is replaced by a bare one, so that only the subpackages' own imports are counted."""
    code = ("import sys, types; root = types.ModuleType('omniscrape'); "
            f"root.__path__ = [{str(_SRC)!r}]; sys.modules['omniscrape'] = root; before = set(sys.modules); "
            "import omniscrape.parsers.selector; "
            f"print([m for m in {_HEAVY!r} if m in set(sys.modules) - before])")
    assert _run(code) == "[]"


def test_the_detector_does_not_load_the_fetchers():
    code = ("import sys; import omniscrape.classifier.detector; "
            "print([m for m in ('curl_cffi', 'playwright', 'omniscrape.fetchers') if m in sys.modules])")
    assert _run(code) == "[]"


@pytest.mark.parametrize("package", _PACKAGES)
def test_lazy_packages_still_export_everything(package):
    pkg = importlib.import_module(package)
    assert set(pkg.__all__) == set(pkg._LAZY_IMPORTS)
    for name, module in pkg._LAZY_IMPORTS.items():
        assert getattr(pkg, name) is getattr(importlib.import_module(f"{package}.{module}"), name)
        assert name in dir(pkg)
    on_disk = {p.stem for p in (_SRC / package.split(".")[1]).glob("*.py")} - {"__init__"}
    assert set(pkg._SUBMODULES) == on_disk
    with pytest.raises(AttributeError):
        pkg.no_such_name  # noqa: B018


def test_submodules_are_still_attributes_of_their_package_and_every_module_imports_first():
    """``omniscrape.parsers.semantic`` was reachable after ``import omniscrape.parsers``, and no module may depend on
    another having been imported before it (the eager packages hid the order)."""
    modules = [".".join(("omniscrape", *p.relative_to(_SRC).with_suffix("").parts)) for p in sorted(_SRC.rglob("*.py"))]
    code = f"""
import importlib, sys
for package in {_PACKAGES!r}:
    pkg = importlib.import_module(package)
    for sub in pkg._SUBMODULES:
        assert getattr(pkg, sub).__name__ == package + "." + sub
for name in {modules!r}:
    for loaded in [m for m in sys.modules if m.split(".")[0] == "omniscrape"]:
        del sys.modules[loaded]
    importlib.import_module(name.removesuffix(".__init__"))
print("ok")
"""
    assert _run(code) == "ok"


def _visible_text_reference(html: str) -> str:
    """The loop ``visible_text`` was before it became one compiled pattern, kept here as the definition of its result."""
    parts = html[:512_000].split("<")
    chunks = [parts[0]]
    skip = ""
    for part in parts[1:]:
        if skip:
            if skip == "!--":
                end = part.find("-->")
                if end >= 0:
                    skip = ""
                    chunks.append(part[end + 3:])
            elif part[:1] == "/" and part[1:len(skip) + 1].lower() == skip:
                skip = ""
                gt = part.find(">")
                chunks.append(part[gt + 1:] if gt >= 0 else "")
            continue
        if part.startswith("!--"):
            end = part.find("-->")
            if end >= 0:
                chunks.append(part[end + 3:])
            else:
                skip = "!--"
            continue
        gt = part.find(">")
        if gt < 0:
            continue
        if part[:1] in ("s", "S"):
            head = part[:gt].lower()
            name = head.split(None, 1)[0] if head.strip() else ""
            if name in ("script", "style") and not head.endswith("/"):
                skip = name
                continue
        chunks.append(" " + part[gt + 1:])
    return " ".join(" ".join(chunks).split())


_ATOMS = ["<", ">", "/", "!", "-", "--", "-->", "<!--", "script", "SCRIPT", "Script", "style", "sTyLe", "s", "div", " ", "\n",
          "\t", "\xa0", "\u2028", "\x1c", "\x0c", "=", '"', "'", "a", "word", "\u0130", "\u0131", "\u017f", "\u212a", "<script>",
          "</script>", "<style>", "</style>", "</scripts>", "<p>", "</p>", "<!", "<!-->", "<br/>", "/>", "&amp;", "?", "x y"]


def test_visible_text_is_what_it_was_on_random_markup():
    import random

    from omniscrape.classifier.detector import visible_text

    rng = random.Random("visible-text")
    for _ in range(60_000):
        html = "".join(rng.choice(_ATOMS) for _ in range(rng.randrange(1, 24)))
        assert visible_text(html) == _visible_text_reference(html), repr(html)


def test_visible_text_of_a_prefix_is_never_longer_than_the_whole():
    """``needs_rendering`` stops early on this: a page whose first part already has plenty of text has plenty of text."""
    import random

    from omniscrape.classifier.detector import visible_text

    rng = random.Random("prefix")
    for _ in range(1_500):
        html = "".join(rng.choice(_ATOMS) for _ in range(rng.randrange(1, 40)))
        whole = len(visible_text(html))
        for cut in range(len(html)):
            assert len(visible_text(html[:cut])) <= whole, (html, cut)


@pytest.mark.parametrize("name", ["AkamaiGHost", "AKAMAI", "a\u212aaMai", "akama\u0130", "Reference #18.1a2b"])
def test_the_akamai_shortcut_keeps_every_spelling_the_pattern_matched(name):
    """The case-insensitive pattern only runs where "akama" or "reference" occurs; lower-casing must cover its matches."""
    from omniscrape.classifier.detector import diagnose_block
    from omniscrape.models import DefenseSystem

    assert diagnose_block(403, {"content-type": "text/html"}, f"<p>{name}</p>").system == DefenseSystem.AKAMAI


@pytest.mark.parametrize("markup", ['<li V-FOR="x in xs">', "{{ name }}", '<div HX-TRIGGER="load">', '<b Data-Bind="t">', "<i ng-REPEAT=x>",
                                    "<template x-for=i>"])
def test_the_data_bound_shortcut_keeps_every_form_the_pattern_matched(markup):
    from omniscrape.classifier.detector import needs_rendering

    html = f"<html><body><h1>Our catalogue</h1><p>Browse it here.</p>{markup}<script src=a.js></script>{' ' * 500}</body></html>"
    assert needs_rendering(html).reason == "data-bound template"


def test_norm_collapses_exactly_the_characters_the_pattern_did():
    """``norm`` was ``re.sub(r"\\s+", " ", s).strip()``; ``str.split`` must treat every character the same way."""
    import re

    from omniscrape.content.extract import norm

    every = "".join(f"a{chr(i)}{chr(i)}b" for i in range(sys.maxunicode + 1))
    assert norm(every) == re.sub(r"\s+", " ", every).strip()
    assert norm("\x1c \u3000x\t\n") == "x" and norm("") == "" and norm(None) == ""


def test_the_raw_body_of_a_fetch_result_is_never_serialised_or_shown():
    from omniscrape.models import FetchResult

    result = FetchResult(url="https://x.test/", status_code=200, html="")
    assert result._body is None
    result._body = b"raw-bytes-marker"
    assert "raw-bytes-marker" not in f"{result!r}{result}{result.model_dump()}{result.model_dump_json()}"


def test_importing_the_selector_from_the_root_package_does_not_load_asyncio():
    assert _run("import sys; from omniscrape import Selector; print('asyncio' in sys.modules)") == "False"


def test_markdown_shortcuts_keep_their_results():
    from omniscrape.content.markdown import html_to_markdown
    from omniscrape.content.page import page_markdown

    assert html_to_markdown("<p>a\tb</p>") == "a b" == html_to_markdown("<p>a\xa0b</p>")
    assert html_to_markdown("<p>a\tb<br>c\xa0d</p>") == "a b\nc d"
    assert page_markdown("<body><header><a href='/'>Home</a></header><p>Text</p></body>") == "Text"
    assert page_markdown("<body><div role=tabpanel aria-hidden=true><p>Specs</p></div><p>Text</p></body>") == "Specs\n\nText"
