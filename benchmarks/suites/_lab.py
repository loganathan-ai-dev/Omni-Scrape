"""Shared plumbing of the ``crawl_*`` suites: the lab server process and one job per (tool, suite)."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any, Callable, Optional

from benchmarks.common import REPO_ROOT


def free_ports(n: int) -> list[int]:
    """``n`` ports nobody listens on (held open together, so they are distinct)."""
    sockets = [socket.socket() for _ in range(n)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


class LabServer:
    def __init__(self, kind: str, config: dict[str, Any], sites: int = 1):
        self.ports = free_ports(sites)
        self.bases = [f"http://127.0.0.1:{p}" for p in self.ports]
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "benchmarks.site.lab", "--kind", kind, "--ports", ",".join(map(str, self.ports)),
             "--config", json.dumps(config)],
            cwd=str(REPO_ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                self.get("/__state")
                return
            except OSError:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"crawl lab '{kind}' did not start")

    def get(self, path: str) -> Any:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # never through a system proxy
        with opener.open(self.bases[0] + path, timeout=10) as r:
            return json.loads(r.read())

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def __enter__(self) -> "LabServer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def unsupported_entry(tool: str, suite: str) -> Optional[dict[str, Any]]:
    """The entry of a tool that lacks the feature (the reason is the adapter's), or ``None`` when it has it."""
    from benchmarks.adapters import load_adapter

    reason = load_adapter(tool).unsupported.get(suite)
    return {"ok": False, "skipped": True, "unsupported": reason, "error": f"not supported: {reason}"} if reason else None


def each_tool(ctx, suite: str, one: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    tools: dict[str, Any] = {}
    for tool in ctx.tools_for(suite):
        entry = unsupported_entry(tool, suite)
        if entry is None:
            ctx.say(f"  {suite}: {tool}")
            entry = one(tool)
        tools[tool] = entry
    return tools


def run_job(ctx, tool: str, suite: str, params: dict[str, Any], **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(entry, raw result)`` of one worker job with a fresh working directory (unless ``params`` names one)."""
    from benchmarks.runner import tool_summary

    with tempfile.TemporaryDirectory(prefix=f"{suite}-", ignore_cleanup_errors=True) as workdir:
        res = ctx.run_worker(tool, suite, {"workdir": workdir, **params}, timeout=kwargs.pop("timeout", 300), **kwargs)
    return tool_summary(res), res


def require_requests(entry: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    """A tool that reached the site not once did not do badly, it did not run: a failure, never a score."""
    if not metrics.get("requests"):
        entry.update({"ok": False, "error": entry.get("error") or "no request reached the site"})
        return entry
    entry.update(metrics)
    return entry
