"""``parse_proxy``, the masked form, proxy list files. All credentials and hosts are made up."""

import copy
import pickle
import traceback

import pytest

from omniscrape.exceptions import ConfigError
from omniscrape.fetchers.base import playwright_proxy
from omniscrape.fetchers.pool import ProxyPoolManager, read_proxy_file
from omniscrape.fetchers.proxy import parse_proxy, scrub, scrub_exception

SECRET = "hunter2secret"


@pytest.mark.parametrize("text,url", [
    ("203.0.113.5:8080", "http://203.0.113.5:8080"),
    ("  proxy.example.com:3128  ", "http://proxy.example.com:3128"),
    ("localhost:8080", "http://localhost:8080"),
    ("203.0.113.5:8080:bob:pw123", "http://bob:pw123@203.0.113.5:8080"),
    ("bob:pw123@203.0.113.5:8080", "http://bob:pw123@203.0.113.5:8080"),
    ("http://bob:pw123@203.0.113.5:8080/", "http://bob:pw123@203.0.113.5:8080"),
    ("HTTPS://proxy.example.com:443", "https://proxy.example.com:443"),
    ("socks5://bob:pw123@203.0.113.5:1080", "socks5://bob:pw123@203.0.113.5:1080"),
    ("socks5h://203.0.113.5:1080", "socks5h://203.0.113.5:1080"),
    ("socks5://203.0.113.5:1080:bob:pw123", "socks5://bob:pw123@203.0.113.5:1080"),
    ("http://proxyhost", "http://proxyhost"),
    ("proxyhost:8080:bob:pw123", "http://bob:pw123@proxyhost:8080"),   # proxy-example
    ("[2001:db8::1]:8080", "http://[2001:db8::1]:8080"),
    ("[2001:db8::1]:8080:bob:pw123", "http://bob:pw123@[2001:db8::1]:8080"),
    ("bob:pw123@[::1]:8080", "http://bob:pw123@[::1]:8080"),
    ("socks5://[::1]:1080", "socks5://[::1]:1080"),
    ("203.0.113.5:8080::", "http://203.0.113.5:8080"),
])
def test_formats(text, url):
    parsed = parse_proxy(text)
    assert str(parsed) == url and parsed == url
    assert parse_proxy(str(parsed)) == url                     # the canonical form parses to itself


@pytest.mark.parametrize("text,user,password", [
    ("203.0.113.5:8080:bob:p@ss:w/rd#?%", "bob", "p@ss:w/rd#?%"),          # the list format is taken literally
    ("203.0.113.5:8080:bob:p%40ss", "bob", "p%40ss"),
    ("203.0.113.5:8080:bob:a@b.example:99", "bob", "a@b.example:99"),
    ("bob:p%40ss%2Fword@203.0.113.5:8080", "bob", "p@ss/word"),             # URL forms are percent-decoded, as curl does
    ("http://us%3Aer:p%40ss%2Fword@203.0.113.5:8080", "us:er", "p@ss/word"),
    ("bob:p@ss@word@203.0.113.5:8080", "bob", "p@ss@word"),
    ("http://bob:p#a?s s@203.0.113.5:8080", "bob", "p#a?s s"),
    ("203.0.113.5:8080:bob:pässword", "bob", "pässword"),
])
def test_special_characters_survive_for_curl_and_playwright(text, user, password):
    parsed = parse_proxy(text)
    assert (parsed.username, parsed.password) == (user, password)
    again = parse_proxy(str(parsed))                           # what curl and httpx receive, percent-encoded
    assert (again.username, again.password) == (user, password)
    assert playwright_proxy(text) == {"server": "http://203.0.113.5:8080", "username": user, "password": password}


@pytest.mark.parametrize("text", [
    "", "   ", "proxyhost", f"203.0.113.5:8080:{SECRET}", f"bob:{SECRET}@203.0.113.5", f"bob:{SECRET}@:8080",
    f"203.0.113.5:99999:bob:{SECRET}", f"203.0.113.5:0:bob:{SECRET}", f"203.0.113.5:port:bob:{SECRET}",
    f"ftp://bob:{SECRET}@203.0.113.5:21", f"bob:{SECRET}@2001:db8::1:8080", f"bob:{SECRET}@[2001:db8::1:8080",
    f"bad host:80:bob:{SECRET}", f"http://bob:{SECRET}@203.0.113.5:8080/path", f"203.0.113.5:80:bob:{SECRET}\n:x",
])
def test_bad_input_is_a_config_error_that_does_not_repeat_it(text):
    with pytest.raises(ConfigError) as caught:
        parse_proxy(text, line=7)
    shown = "".join(traceback.format_exception(caught.value))
    assert "on line 7" in str(caught.value)
    assert SECRET not in shown.split("in test_bad_input")[-1] and SECRET not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_a_non_string_is_refused():
    with pytest.raises(ConfigError, match="must be a string"):
        parse_proxy(8080)          # type: ignore[arg-type]


def test_masked_form_and_repr_never_show_the_password_or_the_whole_user():
    parsed = parse_proxy(f"203.0.113.5:8080:username:{SECRET}")
    assert parsed.masked == "http://203.0.113.5:8080 (user u***)"
    assert SECRET not in repr(parsed) and SECRET not in repr([parsed]) and SECRET not in repr({"p": parsed})
    assert parse_proxy("203.0.113.5:8080").masked == "http://203.0.113.5:8080"
    assert repr(parse_proxy("203.0.113.5:8080")) == "'http://203.0.113.5:8080'"
    assert parse_proxy(f"203.0.113.5:8080:ab:{SECRET}").masked.endswith("(user ***)")


def test_a_parsed_proxy_survives_copy_and_pickle():
    parsed = parse_proxy(f"socks5://bob:{SECRET}@[::1]:1080")
    for clone in (copy.deepcopy(parsed), pickle.loads(pickle.dumps(parsed))):
        assert clone == parsed and clone.password == SECRET and repr(clone) == repr(parsed)


def test_playwright_refuses_an_authenticated_socks_proxy_with_a_clear_message():
    with pytest.raises(ConfigError, match="cannot authenticate to a SOCKS proxy") as caught:
        playwright_proxy(f"socks5://bob:{SECRET}@203.0.113.5:1080")
    assert SECRET not in str(caught.value)
    assert playwright_proxy("socks5h://203.0.113.5:1080") == {"server": "socks5://203.0.113.5:1080"}


def test_scrub_removes_urls_userinfo_and_every_spelling_of_the_password():
    proxy = parse_proxy("203.0.113.5:8080:bob:p@ss word1")
    text = f"cannot use {proxy} ; {proxy.password} ; bob:p@ss word1 ; p%40ss%20word1 ; Basic Ym9iOnBAc3Mgd29yZDE="
    cleaned = scrub(text, proxy)
    assert "word1" not in cleaned and "Ym9iOnBAc3Mgd29yZDE" not in cleaned
    assert scrub("see socks5://someone:else1234@198.51.100.1:1 and https://example.com?mail=a@b.example") == \
        "see socks5://***@198.51.100.1:1 and https://example.com?mail=a@b.example"


def test_scrub_exception_cleans_the_whole_chain_in_place():
    proxy = parse_proxy(f"203.0.113.5:8080:bob:{SECRET}")
    try:
        try:
            raise OSError(5, f"bad {proxy.password}")
        except OSError as inner:
            raise RuntimeError(f"wrapping {proxy}") from inner
    except RuntimeError as outer:
        outer.detail = f"attr {SECRET}"
        scrub_exception(outer, proxy)
        assert SECRET not in "".join(traceback.format_exception(outer)).split("Traceback")[0]
        assert SECRET not in f"{outer} {outer.__cause__} {outer.detail} {outer.__cause__.strerror}"


def test_proxy_file_skips_comments_blank_lines_bom_and_duplicates(tmp_path):
    path = tmp_path / "list.txt"
    path.write_bytes(("\ufeff# my proxies\r\n203.0.113.5:8080:bob:pw123\r\n\r\n   # indented comment\r\n"
                      "bob:pw123@203.0.113.5:8080\r\n198.51.100.2:3128\r\n").encode("utf-8"))
    entries = read_proxy_file(path)
    assert [(n, str(p)) for n, _, p in entries] == [(2, "http://bob:pw123@203.0.113.5:8080"), (6, "http://198.51.100.2:3128")]
    assert ProxyPoolManager.from_file(path, strategy="latency").strategy == "latency"
    assert len(ProxyPoolManager.from_file(path).proxies) == 2


def test_proxy_file_errors_name_the_line_and_never_the_content(tmp_path):
    path = tmp_path / "list.txt"
    path.write_text(f"203.0.113.5:8080\n# ok\nbob:{SECRET}@nowhere\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="on line 3") as caught:
        ProxyPoolManager.from_file(path)
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("content", [b"", b"# nothing here\n\n"])
def test_a_proxy_file_without_proxies_is_an_error(tmp_path, content):
    path = tmp_path / "list.txt"
    path.write_bytes(content)
    with pytest.raises(ConfigError, match="no proxies"):
        ProxyPoolManager.from_file(path)


def test_an_unreadable_proxy_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        ProxyPoolManager.from_file(tmp_path / "missing.txt")
    path = tmp_path / "utf16.txt"
    path.write_text(f"203.0.113.5:80:bob:{SECRET}", encoding="utf-16")
    with pytest.raises(ConfigError, match="not a UTF-8") as caught:
        read_proxy_file(path)
    assert caught.value.__context__ is None          # a UnicodeDecodeError holds the whole file


def test_a_bad_proxy_in_a_list_is_named_by_its_position():
    with pytest.raises(ConfigError, match="number 2 in the list"):
        ProxyPoolManager(["203.0.113.5:8080", "nonsense"])
