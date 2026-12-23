"""``omniscrape.fetchers`` loads its classes on first use, so the crawler and the fetcher base cost no curl_cffi or browser."""

import os
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import omniscrape

HEAVY = ("curl_cffi", "playwright", "patchright", "httpx", "camoufox")


def fresh(code: str) -> str:
    env = {**os.environ, "PYTHONPATH": str(Path(omniscrape.__file__).resolve().parents[1])}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize("module", ["omniscrape.fetchers", "omniscrape.fetchers.base", "omniscrape.fetchers.registry",
                                    "omniscrape.crawler", "omniscrape.client"])
def test_importing_loads_no_http_or_browser_library(module):
    code = f"import sys, {module}; print([m for m in {HEAVY!r} if m in sys.modules])"
    assert fresh(code) == "[]"


def test_the_names_still_import_from_the_package():
    code = """
import sys
import omniscrape.fetchers as fetchers
assert "curl_cffi" not in sys.modules
from omniscrape.fetchers import BaseFetcher, DynamicFetcher, FastFetcher, ProxyPoolManager, StealthFetcher
assert "curl_cffi" in sys.modules and "playwright" not in sys.modules
assert fetchers.FastFetcher is FastFetcher is fetchers.http.FastFetcher and issubclass(FastFetcher, BaseFetcher)
assert set(fetchers.__all__) <= set(dir(fetchers))
names = {}
exec("from omniscrape.fetchers import *", names)
assert set(fetchers.__all__) <= set(names)
print("ok")
"""
    assert fresh(code) == "ok"


def test_unknown_names_are_an_attribute_error():
    import omniscrape.fetchers

    with pytest.raises(AttributeError):
        _ = omniscrape.fetchers.NoSuchFetcher


def test_classes_pickle_by_their_module():
    from omniscrape.fetchers import BaseFetcher, DynamicFetcher, FastFetcher, ProxyPoolManager, StealthFetcher

    for cls in (BaseFetcher, DynamicFetcher, FastFetcher, ProxyPoolManager, StealthFetcher):
        assert pickle.loads(pickle.dumps(cls)) is cls
