"""RecoveryCatalog validation and matching, and the RecoveryAdvisor ordering table."""

import json
import logging
import socket

import pytest

from omniscrape.classifier.detector import assess_response
from omniscrape.classifier.models import RecommendedAction
from omniscrape.exceptions import ConfigError
from omniscrape.observability.events import DefenseOutcome
from omniscrape.recovery import SESSION_COMMAND, RecoveryAdvisor, RecoveryCatalog

FULL = {
    "official_api": {"docs_url": "https://api.shop.example/docs", "env_vars": ["SHOP_API_KEY"]},
    "site_owner": {"contact_url": "https://shop.example/contact", "allowlist_url": "https://shop.example/partners"},
    "licensed_provider": {"name": "Approved Data Provider", "docs_url": "https://provider.example/docs"},
    "recorded_session": {"login_url": "https://shop.example/login"},
    "terms_url": "https://shop.example/terms",
    "notes": "Authorised use only",
}


def catalog(**domains):
    return RecoveryCatalog.from_dict({"version": 1, "domains": {k.replace("__", "."): v for k, v in domains.items()}})


def test_full_entry_and_load(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("﻿" + json.dumps({"version": 1, "domains": {"Shop.Example.": FULL}}), encoding="utf-8")
    loaded = RecoveryCatalog.load(path)
    assert loaded.loaded and loaded.error is None and list(loaded.domains) == ["shop.example"]
    assert loaded.entry_for("https://shop.example/x")[0] == "shop.example"
    assert not RecoveryCatalog().loaded and RecoveryCatalog().entry_for("shop.example") is None


def test_wildcard_matching():
    c = RecoveryCatalog.from_dict({"version": 1, "domains": {
        "shop.example": {"notes": "exact"}, "*.shop.example": {"notes": "wild"}, "*.eu.shop.example": {"notes": "eu"},
        "*.example": {"notes": "tld"}}})
    found = {h: (c.entry_for(h) or (None, None))[0] for h in
             ("shop.example", "a.shop.example", "a.b.shop.example", "a.eu.shop.example", "eu.shop.example",
              "other.example", "example", "shop.example.evil.test", "notshop.example", "")}
    assert found == {"shop.example": "shop.example", "a.shop.example": "*.shop.example", "a.b.shop.example": "*.shop.example",
                     "a.eu.shop.example": "*.eu.shop.example", "eu.shop.example": "*.shop.example",
                     "other.example": "*.example", "example": None, "shop.example.evil.test": None,
                     "notshop.example": "*.example", "": None}


@pytest.mark.parametrize("url", [
    "http://shop.example/x", "ftp://shop.example", "javascript:alert(1)", "data:text/html,hi", "//shop.example/x",
    "/relative", "https://", "https://user:SECRETPW@shop.example/", "https://SECRETPW@shop.example/",
    "https://shop.example/a b", "https://shop.example\\@evil.test/", "https://shop.example:99999/", "https://@shop.example/",
    # look-alikes and hosts that are not host names
    "https://\u0430pple.com/", "https://host\u2044evil.com/", "https://hos\u200bt/", "https://host/\u202eabc",
    "https://host%40evil/", "https://.", "https://a..b/", "https://b\u00fccher.example/",
])
def test_only_https_urls_without_credentials(url):
    with pytest.raises(ConfigError) as error:
        catalog(shop__example={"terms_url": url})
    assert "SECRETPW" not in str(error.value) and "terms_url" in str(error.value)


@pytest.mark.parametrize("data", [
    {"version": 2, "domains": {}},
    {"domains": {}},
    {"version": 1, "domains": {}, "extra": 1},
    {"version": 1, "domains": []},
    {"version": 1, "domains": {"a.example": {"surprise": "x"}}},
    {"version": 1, "domains": {"a.example": {"official_api": {"docs_url": "https://a.example", "key": "v"}}}},
    {"version": 1, "domains": {"a.example": {"official_api": {"env_vars": ["A"]}}}},
    {"version": 1, "domains": {"a.example": {"official_api": {"docs_url": "https://a.example", "env_vars": ["lower"]}}}},
    {"version": 1, "domains": {"a.example": {"official_api": {"docs_url": "https://a.example", "env_vars": ["KEY=abc"]}}}},
    {"version": 1, "domains": {"a.example": {"notes": "n" * 501}}},
    {"version": 1, "domains": {"a.example": {"licensed_provider": {"name": "", "docs_url": "https://p.example"}}}},
    {"version": 1, "domains": {"a.example": {"recorded_session": {}}}},
    {"version": 1, "domains": {"https://a.example": {}}},
    {"version": 1, "domains": {"a.example/path": {}}},
    {"version": 1, "domains": {"a.example:443": {}}},
    {"version": 1, "domains": {"a .example": {}}},
    {"version": 1, "domains": {"*": {}}},
    {"version": 1, "domains": {"a.*.example": {}}},
    {"version": 1, "domains": {"user@a.example": {}}},
    {"version": 1, "domains": {"A.example": {}, "a.example": {}}},
    None, [], "text",
])
def test_invalid_catalogs(data):
    with pytest.raises(ConfigError):
        RecoveryCatalog.from_dict(data)


def test_errors_never_repeat_values_or_keys():
    with pytest.raises(ConfigError) as error:
        RecoveryCatalog.from_dict({"version": 1, "domains": {"https://u:SECRETPW@a.example": {"notes": 3}}})
    assert "SECRETPW" not in str(error.value)
    with pytest.raises(ConfigError) as error:
        RecoveryCatalog.from_dict({"version": 1, "domains": {"a.example": {"SECRETPW": "SECRETPW"}}})
    assert "SECRETPW" not in str(error.value) and error.value.__cause__ is None and error.value.__suppress_context__
    with pytest.raises(Exception) as direct:                        # building the model directly hides the input too
        RecoveryCatalog(domains={"a.example": {"terms_url": "http://u:SECRETPW@a.example"}})
    assert "SECRETPW" not in str(direct.value)


@pytest.mark.parametrize("content", [None, b"{not json SECRETPW", b"\xff\xfe\x00", b"[]", b"{}" + b" " * 1_000_001,
                                     b"[" * 100_000],
                         ids=["missing", "not-json", "not-utf8", "not-object", "too-large", "too-deep"])
def test_unusable_file_from_env_is_empty_with_one_warning(tmp_path, caplog, content):
    path = tmp_path / "c.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ConfigError):
        RecoveryCatalog.load(path)
    with caplog.at_level(logging.WARNING):
        got = RecoveryCatalog.from_env({"OMNISCRAPE_RECOVERY_CATALOG": str(path)})
    assert not got.loaded and got.domains == {} and got.error
    warnings = [r.getMessage() for r in caplog.records if r.name == "omniscrape.recovery"]
    assert len(warnings) == 1 and "SECRETPW" not in warnings[0] + got.error


@pytest.mark.parametrize("url", ["https://xn--bcher-kva.example/", "https://[2001:db8::1]:8443/a?b=c%40d",
                                 "https://shop.example./x", "https://intranet/contact"])
def test_ordinary_urls_are_accepted(url):
    assert catalog(shop__example={"terms_url": url}).domains["shop.example"].terms_url == url


def test_from_env_unset():
    got = RecoveryCatalog.from_env({})
    assert not got.loaded and got.error is None


# ------------------------------------------------------------------------------------------------------------- advisor
def a(status, html="", headers=None):
    return assess_response(status, headers or {}, html)


CHALLENGE = a(403, "", {"cf-mitigated": "challenge"})
CAPTCHA = a(403, "", {"x-amzn-waf-action": "captcha"})
VENDOR_BLOCK = a(403, "Forbidden", {"server": "cloudflare", "content-type": "text/html"})
BARE_403 = a(403, "no")
VENDOR_RATE = a(429, "error code: 1015", {"server": "cloudflare"})
PLAIN_RATE = a(429, "slow")

SESSION_ROW = ("use_recorded_session", ["use_official_api", "contact_site_owner", "use_licensed_provider"])
WITH_STATE_ROW = ("use_official_api", ["use_recorded_session", "contact_site_owner", "use_licensed_provider"])
DENIED_ROW = ("contact_site_owner", ["use_official_api", "use_licensed_provider", "manual_review"])
RATE_ROW = ("backoff", ["use_official_api", "use_licensed_provider"])


@pytest.mark.parametrize("subject, has_state, expected", [
    (a(200, "hello"), False, ("proceed", [])),
    (a(200, "hello"), True, ("proceed", [])),
    ("success", False, ("proceed", [])),
    (CHALLENGE, False, SESSION_ROW),
    (CAPTCHA, False, SESSION_ROW),
    ("blocked", False, SESSION_ROW),
    (CHALLENGE, True, WITH_STATE_ROW),
    (CAPTCHA, True, WITH_STATE_ROW),
    (DefenseOutcome.BLOCKED, True, WITH_STATE_ROW),
    (BARE_403, False, DENIED_ROW),
    (BARE_403, True, DENIED_ROW),
    (VENDOR_BLOCK, False, DENIED_ROW),
    (VENDOR_RATE, False, RATE_ROW),
    (PLAIN_RATE, True, RATE_ROW),
    ("rate_limited", False, RATE_ROW),
    ("auth_expired", False, ("reauthenticate", [])),
    (a(401), True, ("reauthenticate", [])),
    (a(401), False, ("manual_review", ["reauthenticate", "use_recorded_session"])),
    ("auth_required", False, ("manual_review", ["reauthenticate", "use_recorded_session"])),
    (a(503, "down"), False, ("backoff", [])),
    ("server_error", False, ("backoff", [])),
    ("network_error", False, ("backoff", [])),
    (a(404), False, ("manual_review", [])),
    ("other_error", False, ("manual_review", ["use_official_api"])),
])
def test_ordering_table(subject, has_state, expected):
    advice = RecoveryAdvisor().recommend(subject, "shop.example", has_state=has_state)
    assert (advice.primary.value, [x.value for x in advice.alternatives]) == expected


@pytest.mark.parametrize("status", [0, 200, 204, 301, 400, 401, 403, 404, 405, 408, 410, 429, 500, 501, 503, 524, 999])
def test_without_state_the_advice_is_the_assessments_own(status):
    for headers, html in (({}, ""), ({"cf-mitigated": "challenge"}, ""), ({"server": "cloudflare"}, "error code: 1015")):
        assessment = a(status, html, headers)
        primary, alternatives = RecoveryAdvisor().actions(assessment)
        assert (primary, alternatives) == (assessment.recommended_action, assessment.alternative_actions)


def test_catalog_adds_details_and_never_reorders():
    plain = RecoveryAdvisor()
    rich = RecoveryAdvisor(catalog(shop__example=FULL))
    for subject in (CHALLENGE, BARE_403, PLAIN_RATE, "auth_expired"):
        one, two = plain.recommend(subject, "shop.example"), rich.recommend(subject, "https://shop.example/deep?q=1")
        assert (one.primary, one.alternatives) == (two.primary, two.alternatives)
        assert two.details["catalog_entry"] == "shop.example"
        assert two.details["official_api"] == FULL["official_api"] and two.details["notes"] == FULL["notes"]
    assert rich.recommend("success", "shop.example").details == {}
    assert rich.recommend("auth_expired", "other.example").details == {"session_command": SESSION_COMMAND}
    assert plain.recommend(CHALLENGE, "shop.example").details == {"session_command": SESSION_COMMAND}
    assert plain.recommend(PLAIN_RATE, "shop.example").details == {}


def test_advice_makes_no_request(monkeypatch):
    def refuse(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    advisor = RecoveryAdvisor(catalog(shop__example=FULL))
    for outcome in DefenseOutcome:
        advice = advisor.recommend(outcome, "shop.example")
        assert isinstance(advice.primary, RecommendedAction)
        assert "cookie" not in json.dumps(advice.model_dump(mode="json"))
    with pytest.raises(ValueError):
        advisor.recommend("solve_it", "shop.example")
