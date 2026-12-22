"""``scripts/check_no_proxy_credentials.py``. The "real looking" credentials are invented and assembled here from pieces,
so that this file passes the check itself."""

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_no_proxy_credentials.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="needs a git checkout")

IP = "45." + "67.89.10"
NAME = "gate." + "someprovider.io"
PW = "q8Zr" + "2kLm"


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("check_no_proxy_credentials", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("line", [
    f"{IP}:8080:usr:{PW}",
    f"{NAME}:10000:customer-1:{PW}",
    f'  "{IP}:8080:usr:{PW}",',
    f"PROXY=http://usr:{PW}@{IP}:8080",
    f"proxy: socks5h://usr:{PW}@{NAME}:1080",
    f"usr:{PW}@{IP}:8080",
    f"http://usr:{PW}@internalproxy:3128",
    f"{IP}:8080:usr:%40{PW}",
    f"{IP}:8080:usr:${PW}!x",
])
def test_credentials_are_found(check, line):
    assert check.findings(f"first line\n{line}\nlast") == [2]


@pytest.mark.parametrize("line", [
    "http://user:pass@host:8080",
    "http://USER:PASSWORD@" + IP + ":8080",
    f"http://usr:{PW}@proxy.example.com:8080",
    f"203.0.113.5:8080:bob:{PW}",
    f"127.0.0.1:8080:bob:{PW}",
    f"{IP}:8080:<user>:<password>",
    f"http://{{user}}:{{password}}@{IP}:8080",
    f"http://usr:$PROXY_PASS@{IP}:8080",
    f"{IP}:8080:usr:%PROXY_PASS%",
    f"{IP}:8080:usr:${{PROXY_PASS}}",
    f"{IP}:8080:usr:{PW}  # proxy-example",
    "host:port:user:pass",
    f"http://{IP}:8080",
    f"{IP}:8080",
    "src/module.py:12:5: E501 line too long",
    "see https://docs.example.com/page?x=a:b@c",
    "git@github.com:org/repo.git",
])
def test_examples_and_ordinary_text_pass(check, line):
    assert check.findings(line) == []


def test_the_command_reports_the_line_but_never_the_content(check, tmp_path, capsys):
    clean, dirty, binary = tmp_path / "a.txt", tmp_path / "list.txt", tmp_path / "b.bin"
    clean.write_text("nothing here\n", encoding="utf-8")
    dirty.write_text(f"# list\n{IP}:8080:usr:{PW}\n", encoding="utf-16")
    binary.write_bytes(b"\0\1" + f"{IP}:8080:usr:{PW}".encode())
    assert check.main([str(clean), str(binary)]) == 0
    assert check.main([str(clean), str(dirty)]) == 1
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert f"{dirty}:2" in shown and PW not in shown and IP not in shown


def test_this_repository_is_clean(check):
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        pytest.skip("needs a git checkout")
    bad = [f"{p.relative_to(ROOT)}:{n}" for p in check.tracked_files() if p.is_file()
           for n in check.findings(check.read_text(p))]
    assert bad == []
