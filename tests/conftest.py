"""Make sure the tests exercise THIS checkout, never a copy installed in site-packages.

pytest's ``pythonpath`` setting only affects the pytest process. Several tests start Python subprocesses (the CLI,
the MCP server, import-hygiene checks), and those would silently import whatever ``omniscrape`` is installed. So
``src/`` is also put on ``PYTHONPATH`` for child processes, and the session aborts if the package that was imported
is not the one in this repository.
"""

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

_existing = os.environ.get("PYTHONPATH", "")
if str(SRC) not in _existing.split(os.pathsep):
    os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), _existing) if p)


# CLI messages wrap at the terminal width. With temporary paths in them the break would depend on the length of the path (it
# split "does not exist" on Linux only), so the tests and their child processes get one wide terminal.
os.environ["COLUMNS"] = "1000"


def pytest_sessionstart(session: pytest.Session) -> None:
    import omniscrape

    imported = Path(omniscrape.__file__).resolve()
    if SRC.resolve() not in imported.parents:
        raise pytest.UsageError(
            f"tests would run against {imported}, not this repository's {SRC}. "
            "Install the checkout with `pip install -e .` or fix PYTHONPATH."
        )
