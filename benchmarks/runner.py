"""Orchestrator: runs suites, launches one worker subprocess per (tool, suite), saves results."""

import functools
import json
import os
import platform
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, Optional

from benchmarks.adapters import OPT_IN_SUITE_TOOLS, SUITE_TOOLS, TOOLS
from benchmarks.common import REPO_ROOT, RESULTS_DIR
from benchmarks.envs import python_for_group

ALL_SUITES = ["parse", "extract", "markdown", "adaptive", "render", "crawl", "live", "listing", "render_detect",
              "defense_detect", "crawl_multi", "crawl_js", "crawl_resume", "crawl_focus", "crawl_proxy"]


SRC = REPO_ROOT / "src"
OUR_ENV = "omniscrape"      # the environment of OmniScrape's own tools, in ENV_GROUPS


class WrongCheckout(RuntimeError):
    """OmniScrape was imported from somewhere else than the repository being measured: the run means nothing."""


def check_checkout(source: Optional[str], who: str) -> None:
    if not source or not Path(source).resolve().is_relative_to(SRC.resolve()):
        raise WrongCheckout(f"{who} imported omniscrape from {source or 'an unknown place'}, not from {SRC}. "
                            "Nothing measured this way can be used.")


def use_this_checkout() -> None:
    """For the orchestrating process (never a rival's worker): a few steps use omniscrape there too, and an editable
    install of another copy would otherwise win."""
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    loaded = sys.modules.get("omniscrape")
    if loaded is not None:
        check_checkout(loaded.__file__, "this process")


@functools.lru_cache(maxsize=1)
def git_commit() -> str:
    """Short commit of the repository being measured, ``-dirty`` with uncommitted changes, "" outside git."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()

    try:
        head = git("rev-parse", "--short", "HEAD")
        return head + ("-dirty" if head and git("status", "--porcelain") else "")
    except OSError:
        return ""


@dataclass
class RunContext:
    out_dir: Path
    isolation: str = "auto"  # "env" (require per-tool env), "none" (current interpreter), "auto"
    tools: Optional[list[str]] = None
    repeats: int = 5
    quick: bool = False
    log: list[str] = field(default_factory=list)
    single: bool = False   # one sample per call: the scoreboard does the repeating

    def say(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.log.append(line)
        print(line, flush=True)

    def tools_for(self, suite: str) -> list[str]:
        eligible = list(SUITE_TOOLS[suite])
        if self.tools is not None:        # paid tools run only when asked for by name
            eligible += [t for t in OPT_IN_SUITE_TOOLS.get(suite, []) if t in self.tools]
        return [t for t in eligible if self.tools is None or t in self.tools]

    def python_for(self, tool: str) -> tuple[Optional[str], str]:
        if self.isolation == "none":
            return sys.executable, "current"
        py = python_for_group(TOOLS[tool]["env"])
        if py:
            return py, f"env:{TOOLS[tool]['env']}"
        if self.isolation == "env":
            return None, "missing-env"
        return sys.executable, "current"

    def run_worker(self, tool: str, suite: str, params: dict[str, Any], timeout: int = 1200,
                   tag: str = "", kill_when: Optional[Callable[[], bool]] = None) -> dict[str, Any]:
        """One job in a subprocess. ``kill_when`` is polled while it runs; once true, the whole process tree is killed and
        the result says ``killed`` (the ``crawl_resume`` suite)."""
        py, where = self.python_for(tool)
        if py is None:
            return {"tool": tool, "suite": suite, "ok": False, "skipped": True,
                    "error": f"environment for '{tool}' not found; run: python -m benchmarks envs"}
        jobs = self.out_dir / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        stem = f"{suite}__{tool}" + (f"__{tag}" if tag else "")
        job_path, out_path = jobs / f"{stem}.json", jobs / f"{stem}.result.json"
        out_path.unlink(missing_ok=True)  # never mistake an earlier job's output for this one's
        job_path.write_text(json.dumps({"tool": tool, "suite": suite, "params": params}), encoding="utf-8")
        env = worker_env(TOOLS[tool]["env"])
        start = time.perf_counter()
        outcome, stderr, code = run_process([py, "-m", "benchmarks.worker", str(job_path), str(out_path)], env,
                                            timeout, jobs / f"{stem}.stderr.txt", kill_when)
        if outcome == "timeout":
            return {"tool": tool, "suite": suite, "ok": False, "error": f"timeout after {timeout}s", "where": where}
        if outcome == "killed":
            return {"tool": tool, "suite": suite, "ok": False, "killed": True, "where": where,
                    "error": "killed on purpose"}
        wall = time.perf_counter() - start
        if not out_path.exists():
            return {"tool": tool, "suite": suite, "ok": False, "where": where,
                    "error": f"worker crashed (exit {code}): {stderr[-1500:]}"}
        result = json.loads(out_path.read_text(encoding="utf-8"))
        result["where"], result["wall_seconds"], result["commit"] = where, round(wall, 3), git_commit()
        if TOOLS[tool]["env"] == OUR_ENV and (result.get("source") or result.get("ok")):
            check_checkout(result.get("source"), f"the {tool} worker")
        if not result.get("ok"):
            self.say(f"  {tool}: FAILED {result.get('error', '')[:300]}")
        return result

    def save(self, suite: str, payload: dict[str, Any]) -> Path:
        path = self.out_dir / f"{suite}.json"
        path.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
        return path


def worker_env(group: str) -> dict[str, str]:
    """The environment of a worker. OmniScrape is imported from THIS checkout (``src`` goes first on ``PYTHONPATH``): its
    benchmark environment may hold an editable install of another copy. Proxy variables are removed, so that no tool's
    traffic to the local test sites can leave through a system proxy."""
    path = [str(SRC), str(REPO_ROOT)] if group == OUR_ENV else [str(REPO_ROOT)]
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    env.update(PYTHONPATH=os.pathsep.join(path), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return env


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a worker with everything it started (browsers, drivers)."""
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except Exception:
        pass
    proc.kill()


def run_process(cmd: list[str], env: dict[str, str], timeout: float, stderr_path: Path,
                kill_when: Optional[Callable[[], bool]] = None) -> tuple[str, str, int]:
    """Run ``cmd``; ``(outcome, stderr, exit code)`` with outcome "exited", "timeout" or "killed". Output goes to a file,
    so a chatty tool can never fill a pipe and hang."""
    deadline = time.monotonic() + timeout
    with open(stderr_path, "w+", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(cmd, cwd=str(REPO_ROOT), env=env, stdout=subprocess.DEVNULL, stderr=err)
        outcome = "exited"
        try:
            while True:
                try:
                    proc.wait(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > deadline:
                        outcome = "timeout"
                    elif kill_when is not None and kill_when():
                        outcome = "killed"
                    else:
                        continue
                    kill_tree(proc)
                    proc.wait(timeout=10)
                    break
        finally:
            if proc.poll() is None:            # interrupted: never leave a browser behind
                kill_tree(proc)
        err.seek(0)
        return outcome, err.read(), proc.returncode


def machine_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python_orchestrator": platform.python_version(),
        "cpu_count": os.cpu_count(),
    }
    try:
        import psutil

        info["ram_gb"] = round(psutil.virtual_memory().total / 1024**3, 1)
        freq = psutil.cpu_freq()
        info["cpu_mhz"] = round(freq.max or freq.current) if freq else None
    except Exception:
        pass
    try:
        info["git_commit"] = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT,
                                            capture_output=True, text=True).stdout.strip()
        info["git_dirty"] = bool(subprocess.run(["git", "status", "--porcelain"], cwd=REPO_ROOT,
                                                capture_output=True, text=True).stdout.strip())
    except Exception:
        pass
    return info


def run(suites: list[str], tools: Optional[list[str]] = None, isolation: str = "auto", repeats: int = 5,
        quick: bool = False, label: str = "", out_dir: Optional[Path] = None) -> Path:
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{label}" if label else "")
    out_dir = out_dir or RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(out_dir=out_dir, isolation=isolation, tools=tools, repeats=repeats, quick=quick)
    meta = {"run_id": run_id, "label": label, "suites": suites, "isolation": isolation, "repeats": repeats,
            "quick": quick, "machine": machine_info()}
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    for suite in suites:
        ctx.say(f"suite {suite}: tools {ctx.tools_for(suite)}")
        module = import_module(f"benchmarks.suites.{suite}")
        payload = module.run(ctx)
        payload.setdefault("suite", suite)
        ctx.save(suite, payload)
        ctx.say(f"suite {suite}: done")
    (out_dir / "run.log").write_text("\n".join(ctx.log), encoding="utf-8")
    latest = RESULTS_DIR / "LATEST"
    latest.write_text(str(out_dir), encoding="utf-8")
    return out_dir


def tool_summary(result: dict[str, Any]) -> dict[str, Any]:
    keys = ("ok", "skipped", "error", "version", "python", "where", "peak_rss_mb", "rss_after_import_mb",
            "import_seconds", "wall_seconds", "memory_sampled", "source", "commit", "unsupported")
    return {k: result.get(k) for k in keys if k in result}
