import subprocess
import sys

from pydantic import BaseModel

import omniscrape.llm.input as input_mod
from omniscrape.llm import LLMCache, LLMUsage, build_prompt
from omniscrape.llm import cache as cache_mod
from omniscrape.models import ScrapeResult


class A(BaseModel):
    name: str


class B(BaseModel):
    name: str
    price: float


class Prov:
    name = "fake"
    model = "m1"


def prompt(text="hello world", **kw):
    return build_prompt(ScrapeResult(url="https://s.com/", fit_markdown=text, content_type="other"), **kw)


def test_round_trip_and_persistence(tmp_path):
    path = tmp_path / "c.db"
    with LLMCache(path) as c:
        key = c.make_key(prompt(), A, Prov())
        assert c.get(key) is None
        c.put(key, '{"name":"x"}', "m1", LLMUsage(input_tokens=5, requests=1))
        assert len(c) == 1
    with LLMCache(path) as c:
        e = c.get(key)
        assert e.raw == '{"name":"x"}' and e.model == "m1" and e.usage.input_tokens == 5


def test_ttl_expiry(monkeypatch):
    c = LLMCache(":memory:", ttl=100)
    monkeypatch.setattr(cache_mod, "_now", lambda: 1_000.0)
    c.put("k", "{}", "m", LLMUsage())
    monkeypatch.setattr(cache_mod, "_now", lambda: 1_050.0)
    assert c.get("k") is not None
    monkeypatch.setattr(cache_mod, "_now", lambda: 1_200.0)
    assert c.get("k") is None and len(c) == 0


def test_key_changes_with_every_input_that_changes_the_answer(monkeypatch):
    base = LLMCache.make_key(prompt(), A, Prov())
    assert LLMCache.make_key(prompt(), A, Prov()) == base
    assert LLMCache.make_key(prompt("other text"), A, Prov()) != base
    assert LLMCache.make_key(prompt(instructions="be brief"), A, Prov()) != base
    assert LLMCache.make_key(prompt(), B, Prov()) != base

    class Other(Prov):
        model = "m2"

    class Tuned(Prov):
        cache_identity = "fake:m1:effort=high"

    assert LLMCache.make_key(prompt(), A, Other()) != base
    assert LLMCache.make_key(prompt(), A, Tuned()) != base
    old = prompt()
    monkeypatch.setattr(input_mod, "PROMPT_VERSION", "999")
    assert LLMCache.make_key(old, A, Prov()) != base          # a prompt-version bump invalidates every entry


def test_key_is_stable_across_hash_seeds():
    code = (
        "from pydantic import BaseModel\n"
        "from omniscrape.llm import LLMCache, build_prompt\n"
        "from omniscrape.models import ScrapeResult\n"
        "class A(BaseModel):\n    name: str\n"
        "class P:\n    name='fake'; model='m1'\n"
        "p = build_prompt(ScrapeResult(url='https://s.com/', fit_markdown='hi', content_type='other'),"
        " known={'tags': {'b', 'a'}})\n"
        "print(LLMCache.make_key(p, A, P()))\n"
    )
    out = {
        subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                       env={**__import__("os").environ, "PYTHONHASHSEED": seed}).stdout.strip()
        for seed in ("1", "2")
    }
    assert len(out) == 1
