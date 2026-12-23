"""``python -m benchmarks scoreboard``: win / tie / lose against Scrapling and Crawl4AI, score by score.

Each suite is run at least five times per tool, the tools taking turns (and swapping their order every round), so that a
busy machine or a warm cache does not favour one of them. A score is a **win** only when OmniScrape's median leads by more
than twice the run-to-run spread (the larger of the two standard deviations); it is a loss by the same measure, else a
tie. A tool that fails, times out or did not do the work is **not measured**, which is never a win.
"""

import json
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import Any, Optional

from benchmarks.adapters import SUITE_TOOLS, load_adapter
from benchmarks.common import RESULTS_DIR
from benchmarks.runner import RunContext, WrongCheckout, machine_info

OURS = "omniscrape"
RIVALS = ("scrapling", "crawl4ai")
MIN_RUNS = 5
NOISE_FACTOR = 4      # a lead within this many spreads may come out differently next time (a win needs more than 2)

Entry = dict[str, Any]


@dataclass(frozen=True)
class Score:
    suite: str
    name: str
    category: str                      # "speed" | "memory" | "accuracy"
    higher_is_better: bool
    value: Callable[[Entry], Optional[float]]
    unit: str = ""
    needs: Optional[tuple[str, float]] = None       # (entry key, minimum): the work must be done for the number to count
    variant: dict[str, str] = field(default_factory=dict)      # rival -> the configuration of it that is best here

    def rival_tool(self, rival: str) -> str:
        return self.variant.get(rival, rival)


def key(*path: str) -> Callable[[Entry], Optional[float]]:
    def get(entry: Entry) -> Optional[float]:
        value: Any = entry
        for part in path:
            value = value.get(part) if isinstance(value, dict) else None
        return None if value is None else float(value)

    return get


def _share(part: str, whole: str, *path: str) -> Callable[[Entry], Optional[float]]:
    def get(entry: Entry) -> Optional[float]:
        source: Any = entry
        for step in path:
            source = source.get(step) if isinstance(source, dict) else None
        if not isinstance(source, dict) or not source.get(whole):
            return None
        return source[part] / source[whole]

    return get


def _memory(suite: str, needs: Optional[tuple[str, float]] = None, name: str = "", field_: str = "peak_rss_mb") -> Score:
    return Score(suite, name or f"{suite}: peak memory", "memory", False, key(field_), "MB", needs=needs)


_PARSED = ("count_accuracy", 0.95)
_RENDERED = ("success_rate", 0.95)
_COVERED = ("coverage", 0.95)
_STEADY = ("steady_coverage", 0.95)
_FOUND = ("js_content_found", 0.95)
_DELIVERED = ("delivered_share", 0.95)
_FIT = {"crawl4ai": "crawl4ai-fit"}

SCORES: list[Score] = [
    Score("parse", "parse: documents per second", "speed", True, key("docs_per_sec"), "docs/s", _PARSED),
    Score("parse", "parse: selector count accuracy", "accuracy", True, key("count_accuracy")),
    _memory("parse", _PARSED),
    Score("adaptive", "self-healing: broken selectors recovered", "accuracy", True, key("groups", "all", "recovery_rate")),
    Score("adaptive", "self-healing: wrong element returned", "accuracy", False, _share("wrong", "n", "groups", "all")),
    Score("adaptive", "self-healing: ms per changed page", "speed", False, key("ms_per_page_variant"), "ms"),
    _memory("adaptive", name="self-healing: peak memory"),
    Score("markdown", "markdown: main-content F1", "accuracy", True, key("groups", "all", "f1"), variant=_FIT),
    Score("markdown", "markdown: boilerplate leakage", "accuracy", False, key("groups", "all", "leakage"), variant=_FIT),
    Score("markdown", "markdown: ms per page", "speed", False, key("groups", "all", "ms"), "ms"),
    _memory("markdown"),
    Score("render", "JavaScript render: pages per second", "speed", True, key("pages_per_sec"), "pages/s", _RENDERED),
    Score("render", "JavaScript render: pages rendered", "accuracy", True, key("success_rate")),
    _memory("render", _RENDERED),
    Score("crawl", "crawl, cold start: pages per second", "speed", True, key("cold_pages_per_sec"), "pages/s", _COVERED),
    Score("crawl", "crawl, steady: pages per second", "speed", True, key("steady_pages_per_sec"), "pages/s", _STEADY),
    Score("crawl", "crawl, large: processor time per page", "speed", False, key("steady_cpu_ms_per_page"), "ms", _STEADY),
    Score("crawl", "crawl: coverage", "accuracy", True, key("coverage")),
    Score("crawl", "crawl: robots.txt violations", "accuracy", False, key("robots_violations")),
    Score("crawl", "crawl: duplicate requests", "accuracy", False, key("duplicate_requests")),
    Score("crawl", "crawl: flaky pages recovered", "accuracy", True, _share("flaky_recovered", "flaky_seen")),
    _memory("crawl", _COVERED, "crawl, small: peak memory"),
    _memory("crawl", _STEADY, "crawl, large: peak memory", "steady_peak_rss_mb"),
    Score("crawl_multi", "multi-site: total time", "speed", False, key("total_s"), "s", _COVERED),
    Score("crawl_multi", "multi-site: fast sites finished after", "speed", False, key("fast_done_s"), "s", _COVERED),
    Score("crawl_multi", "multi-site: coverage", "accuracy", True, key("coverage")),
    Score("crawl_multi", "multi-site: duplicate requests", "accuracy", False, key("duplicate_requests")),
    _memory("crawl_multi", _COVERED, "multi-site: peak memory"),
    Score("crawl_js", "JavaScript crawl: script-only content found", "accuracy", True, key("js_content_found")),
    Score("crawl_js", "JavaScript crawl: time", "speed", False, key("seconds"), "s", _FOUND),
    _memory("crawl_js", _FOUND, "JavaScript crawl: peak memory"),
    Score("crawl_resume", "resume after a kill: pages lost", "accuracy", False, key("lost_pages")),
    Score("crawl_resume", "resume after a kill: pages fetched twice", "accuracy", False, key("repeated_pages")),
    Score("crawl_focus", "focused crawl: pages to find 20 relevant", "accuracy", False, key("pages_to_goal")),
    Score("crawl_focus", "focused crawl: found in the first quarter", "accuracy", True, key("found_in_budget")),
    Score("crawl_proxy", "proxies: pages delivered", "accuracy", True, key("delivered_share")),
    Score("crawl_proxy", "proxies: requests that skipped the proxies", "accuracy", False, key("direct_requests")),
    Score("crawl_proxy", "proxies: time", "speed", False, key("seconds"), "s", _DELIVERED),
    _memory("crawl_proxy", _DELIVERED, "proxies: peak memory"),
]

SCOREBOARD_SUITES: list[str] = list(dict.fromkeys(s.suite for s in SCORES))


# ----------------------------------------------------------------- verdict maths
def verdict(ours: list[float], theirs: list[float], higher_is_better: bool) -> dict[str, Any]:
    """Win / tie / lose of OmniScrape's samples against a rival's. ``lead`` is positive when OmniScrape is better."""
    a, b = statistics.median(ours), statistics.median(theirs)
    spread = max(statistics.stdev(v) if len(v) > 1 else 0.0 for v in (ours, theirs))
    lead = (a - b) if higher_is_better else (b - a)
    if abs(lead) <= 1e-9 * max(1.0, abs(a), abs(b)):
        lead = 0.0
    result = "win" if lead > 2 * spread else "lose" if -lead > 2 * spread else "tie"
    return {"verdict": result, "lead": lead, "spread": spread, "ours": a, "theirs": b,
            "within_noise": spread > 0 and abs(lead) <= NOISE_FACTOR * spread}


def measure(score: Score, samples: list[Entry], runs: int) -> tuple[Optional[list[float]], str]:
    """The values of one tool for one score, or ``(None, why it was not measured)``."""
    if not samples:
        return None, "was not run"
    values: list[float] = []
    for entry in samples:
        if not entry.get("ok"):
            return None, f"failed: {str(entry.get('error') or 'no result')[:200]}"
        if score.needs:
            done = entry.get(score.needs[0])
            if done is None and entry.get("steady_error"):
                return None, f"failed: {str(entry['steady_error'])[:200]}"
            if done is None or done < score.needs[1]:
                return None, f"did not do the work ({score.needs[0]} {done}, needs {score.needs[1]})"
        value = score.value(entry)
        if value is None:
            return None, "no value (the crawl never got there)"
        values.append(value)
    if len(values) < runs:
        return None, f"only {len(values)} of {runs} runs"
    return values, ""


def unsupported_reason(suite: str, tool: str) -> Optional[str]:
    reason = load_adapter(tool).unsupported.get(suite)
    if reason is None and tool not in SUITE_TOOLS[suite]:
        reason = "not part of this suite"
    return reason


def build_rows(samples: dict[str, dict[str, list[Entry]]], runs: int, rivals: tuple[str, ...] = RIVALS,
               suites: Optional[list[str]] = None) -> list[dict[str, Any]]:
    """One row per (score, rival) from ``samples[suite][tool]``."""
    rows = []
    for score in SCORES:
        if suites is not None and score.suite not in suites:
            continue
        for rival in rivals:
            tool = score.rival_tool(rival)
            row: dict[str, Any] = {"suite": score.suite, "score": score.name, "category": score.category,
                                   "unit": score.unit, "higher_is_better": score.higher_is_better, "rival": rival,
                                   "rival_tool": tool, "within_noise": False}
            rows.append(row)
            reason = unsupported_reason(score.suite, tool)
            if reason:
                row.update({"verdict": "not supported", "reason": f"{rival}: {reason}"})
                ours, _ = measure(score, samples.get(score.suite, {}).get(OURS, []), runs)
                if ours:
                    row.update({"ours": statistics.median(ours), "ours_values": ours})
                continue
            ours, why_ours = measure(score, samples.get(score.suite, {}).get(OURS, []), runs)
            theirs, why_theirs = measure(score, samples.get(score.suite, {}).get(tool, []), runs)
            if ours is None or theirs is None:
                why = "; ".join(f"{name} {text}" for name, text in ((OURS, why_ours), (rival, why_theirs)) if text)
                row.update({"verdict": "not measured", "reason": why})
                for name, values in (("ours", ours), ("theirs", theirs)):
                    if values:
                        row.update({name: statistics.median(values), f"{name}_values": values})
                continue
            row.update(verdict(ours, theirs, score.higher_is_better))
            row.update({"ours_values": ours, "theirs_values": theirs})
    return rows


# ----------------------------------------------------------------- running
def run_suite(suite: str, tools: list[str], runs: int, quick: bool, isolation: str, out_dir: Path,
              say: Callable[[str], None] = print) -> dict[str, list[Entry]]:
    """``runs`` samples of every tool, taking turns. A tool that failed once is not run again (it is already not measured)."""
    module = import_module(f"benchmarks.suites.{suite}")
    samples: dict[str, list[Entry]] = {tool: [] for tool in tools}
    for i in range(runs):
        turn = i % len(tools)
        for tool in tools[turn:] + tools[:turn]:
            if samples[tool] and not samples[tool][-1].get("ok"):
                continue
            say(f"[scoreboard] {suite} run {i + 1}/{runs}: {tool}")
            work = out_dir / suite / f"run{i + 1}-{tool}"
            work.mkdir(parents=True, exist_ok=True)
            ctx = RunContext(out_dir=work, isolation=isolation, tools=[tool], repeats=5, quick=quick, single=True)
            try:
                entry = module.run(ctx)["tools"].get(tool) or {"ok": False, "error": "the suite returned nothing"}
            except WrongCheckout:          # the wrong code was measured: stop, loudly
                raise
            except Exception as exc:       # one broken run must not lose the others
                entry = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            entry = {k: v for k, v in entry.items() if k not in ("samples", "traceback", "mismatches")}
            samples[tool].append(entry)
            if not entry.get("ok"):
                say(f"[scoreboard]   {tool} FAILED: {str(entry.get('error'))[:300]}")
    return samples


def tools_of(suite: str, rivals: tuple[str, ...]) -> list[str]:
    wanted = [OURS] + [s.rival_tool(r) for s in SCORES if s.suite == suite for r in rivals]
    return [t for t in dict.fromkeys(wanted) if not unsupported_reason(suite, t)]


def _number(value: Any) -> str:
    if value is None:
        return "-"
    if value == int(value) and abs(value) >= 1:
        return str(int(value))
    return f"{value:.4g}"


def format_table(rows: list[dict[str, Any]]) -> str:
    header = ["score", "omniscrape", "rival", "their", "verdict"]
    body = []
    for row in rows:
        shown = row["verdict"] + (" (within noise)" if row.get("within_noise") else "")
        body.append([row["score"] + (f" [{row['unit']}]" if row["unit"] else ""), _number(row.get("ours")),
                     row["rival_tool"], _number(row.get("theirs")), shown])
    widths = [max(len(r[i]) for r in [header, *body]) for i in range(len(header))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in [header, *body]]
    lines.insert(1, "  ".join("-" * w for w in widths))
    counts = summary(rows)
    lines.append("")
    lines.append("  ".join(f"{k}: {v}" for k, v in counts.items()))
    reasons = dict.fromkeys(f"{r['suite']}: {r['reason']}" for r in rows if r.get("reason"))
    if reasons:
        lines.append("")
        lines.extend(f"- {r}" for r in reasons)
    return "\n".join(lines)


def summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(("win", "tie", "lose", "not measured", "not supported"), 0)
    for row in rows:
        counts[row["verdict"]] += 1
    return counts


def scoreboard(suites: Optional[list[str]] = None, runs: int = MIN_RUNS, quick: bool = False,
               isolation: str = "auto", rivals: tuple[str, ...] = RIVALS, label: str = "",
               out_dir: Optional[Path] = None) -> tuple[Path, list[dict[str, Any]]]:
    """Run the suites and write ``scoreboard.json`` and ``scoreboard.txt``; returns ``(directory, rows)``."""
    if runs < MIN_RUNS:
        raise ValueError(f"a verdict needs at least {MIN_RUNS} runs, got {runs}")
    suites = suites or SCOREBOARD_SUITES
    unknown = sorted(set(suites) - set(SCOREBOARD_SUITES))
    if unknown:
        raise ValueError(f"no scores for suites {unknown} (scoreboard suites: {', '.join(SCOREBOARD_SUITES)})")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-scoreboard" + (f"-{label}" if label else "")
    out_dir = out_dir or RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    samples = {suite: run_suite(suite, tools_of(suite, rivals), runs, quick, isolation, out_dir) for suite in suites}
    rows = build_rows(samples, runs, rivals, suites)
    payload = {"run_id": run_id, "runs": runs, "quick": quick, "suites": suites, "machine": machine_info(),
               "summary": summary(rows), "rows": rows, "samples": samples}
    (out_dir / "scoreboard.json").write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    (out_dir / "scoreboard.txt").write_text(format_table(rows) + "\n", encoding="utf-8")
    return out_dir, rows


# ----------------------------------------------------------------- two runs
def load_rows(path: Path) -> list[dict[str, Any]]:
    path = path / "scoreboard.json" if path.is_dir() else path
    return json.loads(path.read_text(encoding="utf-8"))["rows"]


def disagreements(first: list[dict[str, Any]], second: list[dict[str, Any]]) -> list[str]:
    """Rows of two scoreboards with different verdicts, leaving out those either run flagged as within noise."""
    other = {(r["score"], r["rival"]): r for r in second}
    out = []
    for row in first:
        match = other.get((row["score"], row["rival"]))
        if match is None:
            out.append(f"{row['score']} vs {row['rival']}: missing from the second run")
        elif row["verdict"] != match["verdict"] and not (row.get("within_noise") or match.get("within_noise")):
            out.append(f"{row['score']} vs {row['rival']}: {row['verdict']} then {match['verdict']}")
    return out
