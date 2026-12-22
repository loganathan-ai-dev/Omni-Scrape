"""Make sure the tests exercise THIS checkout, never a copy installed in site-packages.

pytest's ``pythonpath`` setting only affects the pytest process. Several tests start Python subprocesses (the CLI,
the MCP server, import-hygiene checks), and those would silently import whatever ``omniscrape`` is installed. So
``src/`` is also put on ``PYTHONPATH`` for child processes, and the session aborts if the package that was imported
is not the one in this repository.
"""

import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

_existing = os.environ.get("PYTHONPATH", "")
if str(SRC) not in _existing.split(os.pathsep):
    os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), _existing) if p)


# CLI messages wrap at the terminal width. With temporary paths in them the break would depend on the length of the path (it
# split "does not exist" on Linux only), so the tests and their child processes get one wide terminal. pytest keeps the real width.
_REPORT_WIDTH = shutil.get_terminal_size().columns
os.environ["COLUMNS"] = "1000"


def pytest_sessionstart(session: pytest.Session) -> None:
    session.config.get_terminal_writer().fullwidth = _REPORT_WIDTH
    import omniscrape

    imported = Path(omniscrape.__file__).resolve()
    if SRC.resolve() not in imported.parents:
        raise pytest.UsageError(
            f"tests would run against {imported}, not this repository's {SRC}. "
            "Install the checkout with `pip install -e .` or fix PYTHONPATH."
        )


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """On GitHub, name the failed tests as annotations, so they show on the run's page without opening the log."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for kind in ("failed", "error"):
        for report in terminalreporter.stats.get(kind, [])[:5]:
            crash = getattr(report.longrepr, "reprcrash", None)
            text = f"{report.nodeid}: {crash.message if crash else report.longrepr}"[:900]
            text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            terminalreporter.write_line(f"::error title=Test {kind}::{text}")
