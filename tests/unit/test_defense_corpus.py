"""The block-detection corpus: reproducible, well-formed, split cleanly, and the ``defense_detect`` suite scores it."""

import json
from pathlib import Path

import pytest

from benchmarks.adapters import SUITE_TOOLS, load_adapter
from benchmarks.common import CORPUS_DIR
from benchmarks.corpus import defense_cases
from benchmarks.runner import ALL_SUITES, RunContext
from benchmarks.suites import defense_detect

DEFENSE = defense_cases.load_defense()
pytestmark = pytest.mark.skipif(not DEFENSE, reason="run: python -m benchmarks.corpus.defense_cases")

SYSTEMS = {"cloudflare", "datadome", "akamai", "perimeterx", "kasada", "aws_waf", "imperva", "unknown", "none"}
KINDS = {"challenge", "captcha", "block", "rate_limit", "none"}


def test_committed_defense_pages_equal_what_the_generator_produces(tmp_path, monkeypatch):
    monkeypatch.setattr(defense_cases, "DEFENSE_DIR", tmp_path)
    defense_cases.generate(1337)
    committed = CORPUS_DIR / "defense"
    fresh = {f.relative_to(tmp_path) for f in tmp_path.rglob("gen_*")}
    assert {f.relative_to(committed) for f in committed.rglob("gen_*")} == fresh      # nothing stale lingers
    for rel in fresh:
        a = (tmp_path / rel).read_bytes().replace(b"\r\n", b"\n")     # Windows checkouts with autocrlf
        b = (committed / rel).read_bytes().replace(b"\r\n", b"\n")
        assert a == b, f"{rel} differs from a fresh generation"
    assert len(fresh) >= 2 * 125


def test_every_case_is_well_formed():
    for d in DEFENSE:
        t = d["truth"]
        assert Path(d["html_path"]).exists(), d["id"]
        assert t["type"] == "defense" and t["split"] == d["split"] and t["id"] == d["id"]
        assert isinstance(t["status"], int) and 100 <= t["status"] < 1000      # 999 is LinkedIn's non-standard bot response
        assert isinstance(t["headers"], dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in t["headers"].items())
        assert isinstance(t["blocked"], bool) and t["system"] in SYSTEMS and t["kind"] in KINDS
        assert t["group"] in ("positive", "hard_negative")
        assert t["blocked"] == (t["group"] == "positive") == (t["system"] != "none") == (t["kind"] != "none"), d["id"]
        json.dumps(t)


def test_dev_and_holdout_are_disjoint_and_both_have_both_classes():
    ids = {sp: {d["id"] for d in DEFENSE if d["split"] == sp} for sp in ("dev", "holdout")}
    assert ids["dev"] and ids["holdout"] and ids["dev"].isdisjoint(ids["holdout"])
    for sp in ("dev", "holdout"):
        rows = [d["truth"] for d in DEFENSE if d["split"] == sp]
        assert {r["blocked"] for r in rows} == {True, False}
        assert {"cloudflare", "datadome", "perimeterx", "kasada", "aws_waf", "akamai", "imperva", "unknown"} <= {r["system"] for r in rows}
        assert any(r["status"] == 202 and r["blocked"] for r in rows) and any(r["status"] == 200 and r["blocked"] for r in rows)
    assert len(ids["dev"]) >= 75 and len(ids["holdout"]) >= 50
    # no non-empty HTML body may appear in both splits (a copy would let tuning on dev leak into the report)
    bodies = {sp: {Path(d["html_path"]).read_text(encoding="utf-8") for d in DEFENSE if d["split"] == sp} - {""} for sp in ("dev", "holdout")}
    assert bodies["dev"].isdisjoint(bodies["holdout"])


def test_the_realish_pages_are_dev_data_and_the_ambiguous_ones_are_not_in_the_corpus():
    from benchmarks.corpus import defense_realish

    realish = [d for d in DEFENSE if d["truth"].get("source") == "realish"]
    assert len(realish) == 57 and {d["split"] for d in realish} == {"dev"} and all(d["id"].startswith("gen_realish_") for d in realish)
    assert sum(d["truth"]["blocked"] for d in realish) == 29
    ambiguous = {c["name"] for c in defense_realish.CASES if c["block"] is None}
    assert len(ambiguous) == 4 and not ambiguous & {d["id"][len("gen_realish_"):] for d in realish}


def test_the_realish2_pages_are_dev_data_and_the_ambiguous_ones_are_not_in_the_corpus():
    from benchmarks.corpus import defense_realish2

    realish2 = [d for d in DEFENSE if d["truth"].get("source") == "realish2"]
    assert len(realish2) == 54 and {d["split"] for d in realish2} == {"dev"} and all(d["id"].startswith("gen_realish2_") for d in realish2)
    assert sum(d["truth"]["blocked"] for d in realish2) == 27
    ambiguous = {c["name"] for c in defense_realish2.CASES if c["block"] is None}
    assert len(ambiguous) == 2 and not ambiguous & {d["id"][len("gen_realish2_"):] for d in realish2}
    assert len({d["id"] for d in DEFENSE}) == len(DEFENSE)                     # the two sets do not collide


def test_the_corpus_stays_small():
    total = sum(f.stat().st_size for f in (CORPUS_DIR / "defense").rglob("*") if f.is_file())
    assert total < 400_000


def test_defense_detect_is_registered_and_the_adapter_diagnoses_a_page():
    assert "defense_detect" in ALL_SUITES and SUITE_TOOLS["defense_detect"] == ["omniscrape"]
    r = load_adapter("omniscrape").diagnose(403, {"server": "cloudflare", "cf-mitigated": "challenge"}, "<title>Just a moment...</title>")
    assert r["system"] == "cloudflare" and r["is_blocked"] is True
    r = load_adapter("omniscrape").diagnose(200, {}, "<html><body><p>hello</p></body></html>")
    assert r["system"] == "none"


def test_quick_keeps_every_split_group_and_vendor():
    full, quick = defense_detect.build_docs(), defense_detect.build_docs(True)
    own = lambda docs: {(d["split"], d["group"], d["vendor"]) for d in docs if d["group"] in ("positive", "hard_negative")}  # noqa: E731
    assert own(full) == own(quick) and len(quick) < len(full)
    quick_ids = {d["id"] for d in quick}
    assert {d["id"] for d in full if d["group"] in ("positive", "hard_negative")} <= quick_ids      # every defense case survives --quick
    assert {d["group"] for d in full} >= {"positive", "hard_negative", "static_corpus", "static_grid", "render"}


def test_score_metrics():
    rows = [
        {"blocked": True, "system": "cloudflare", "kind": "challenge", "group": "positive", "blocked_pred": True,
         "system_pred": "cloudflare", "kind_pred": "challenge"},
        {"blocked": True, "system": "unknown", "kind": "captcha", "group": "positive", "blocked_pred": False,
         "system_pred": "none", "kind_pred": None},
        {"blocked": False, "system": "none", "kind": "none", "group": "hard_negative", "blocked_pred": True,
         "system_pred": "datadome", "kind_pred": None},
        {"blocked": False, "system": "none", "kind": "none", "group": "render", "blocked_pred": False,
         "system_pred": "none", "kind_pred": None},
    ]
    s = defense_detect.score(rows)
    assert (s["tp"], s["fn"], s["fp"], s["tn"]) == (1, 1, 1, 1)
    assert s["recall"] == 0.5 and s["precision"] == 0.5 and s["vendor_accuracy"] == 0.5
    assert s["vendor_accuracy_named"] == 1.0 and s["vendor_accuracy_unnamed"] == 0.0
    assert s["fp_hard_negative"] == 1 and s["fp_render"] == 0


def test_the_suite_runs_quick_in_process_and_returns_the_metric_keys(tmp_path):
    class Ctx(RunContext):
        def __init__(self):
            super().__init__(out_dir=tmp_path, isolation="none", tools=None, repeats=1, quick=True)

        def tools_for(self, suite):
            return ["omniscrape"]

        def run_worker(self, tool, suite, params, timeout=1200, tag=""):
            return {"ok": True, "data": defense_detect.worker(load_adapter(tool), params)}

        def say(self, msg):
            pass

    out = defense_detect.run(Ctx())
    entry = out["tools"]["omniscrape"]
    assert out["suite"] == "defense_detect" and out["params"]["docs"] > 0 and entry["ok"] and not entry["errors"]
    assert {"all", "dev", "holdout", "realish", "realish2"} <= set(entry["groups"])
    assert entry["groups"]["realish"]["n_pos"] == 29 and entry["groups"]["realish"]["n_neg"] == 28
    assert entry["groups"]["realish2"]["n_pos"] == 27 and entry["groups"]["realish2"]["n_neg"] == 27
    assert entry["groups"]["dev"]["n_pos"] > entry["groups"]["realish"]["n_pos"]          # realish is part of dev, not a separate split
    for split in ("dev", "holdout"):
        g = entry["groups"][split]
        assert {"recall", "precision", "vendor_accuracy", "fp_hard_negative", "fp_static_corpus", "fp_render", "n_pos", "n_neg"} <= set(g)
        assert 0.0 <= g["recall"] <= 1.0 and 0.0 <= g["vendor_accuracy"] <= 1.0
    assert entry["detector"] in ("detect_defense", "diagnose_block") and isinstance(entry["wrong"], list)
