"""Rate limiter unit tests.

Covers capacity, ``retry_after`` arithmetic, bounded LRU eviction and the
``X-Forwarded-For`` trust rule, plus the two route-level consequences: a spent
budget is a 429 with ``Retry-After``, and rejected uploads still spend budget.
"""

from __future__ import annotations

import math
import types

import pytest
from starlette.requests import Request

from app import config, ratelimit

from helpers import error_of, markdown_bytes, upload


@pytest.fixture()
def clock(monkeypatch):
    """Controllable monotonic clock for the limiter module."""
    now = [1000.0]

    def monotonic() -> float:
        return now[0]

    monkeypatch.setattr(ratelimit, "time", types.SimpleNamespace(monotonic=monotonic))
    return now


def make_request(peer: str, forwarded: str | None = None) -> Request:
    headers = []
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode("utf-8")))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": (peer, 40000),
        "server": ("testserver", 80),
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# Capacity and retry_after
# ---------------------------------------------------------------------------


def test_capacity_allows_a_full_burst_then_denies(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 2, 600)

    assert limiter.consume("1.2.3.4") == (True, 0.0)
    assert limiter.consume("1.2.3.4") == (True, 0.0)

    allowed, retry_after = limiter.consume("1.2.3.4")
    assert allowed is False
    assert retry_after == pytest.approx(300.0, abs=0.5)  # window / capacity


def test_retry_after_shrinks_as_the_bucket_refills(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 2, 600)
    limiter.consume("1.2.3.4")
    limiter.consume("1.2.3.4")

    clock[0] += 120.0
    allowed, retry_after = limiter.consume("1.2.3.4")
    assert allowed is False
    assert retry_after == pytest.approx(180.0, abs=0.5)

    clock[0] += 180.0
    allowed, _ = limiter.consume("1.2.3.4")
    assert allowed is True, "a full refill must restore exactly one token"

    allowed, _ = limiter.consume("1.2.3.4")
    assert allowed is False


def test_buckets_are_isolated_per_key(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 1, 600)

    assert limiter.consume("a")[0] is True
    assert limiter.consume("b")[0] is True
    assert limiter.consume("a")[0] is False


def test_limiter_rejects_impossible_configuration():
    with pytest.raises(ValueError):
        ratelimit.TokenBucketLimiter("t", 0, 600)
    with pytest.raises(ValueError):
        ratelimit.TokenBucketLimiter("t", 5, 0)


def test_effective_capacity_never_exceeds_the_allowance(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 3, 60)
    results = [limiter.consume("k")[0] for _ in range(4)]

    assert results == [True, True, True, False]


# ---------------------------------------------------------------------------
# Bounded state / LRU eviction
# ---------------------------------------------------------------------------


def test_least_recently_seen_key_is_evicted_at_the_cap(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 1, 600, max_keys=2)

    assert limiter.consume("a")[0] is True
    assert limiter.consume("b")[0] is True
    assert limiter.consume("a")[0] is False  # a is now spent *and* most recent
    assert limiter.tracked_keys() == 2

    assert limiter.consume("c")[0] is True  # evicts the idle "b"
    assert limiter.tracked_keys() == 2

    # "b" was evicted, so it comes back with a full bucket.
    assert limiter.consume("b")[0] is True
    assert limiter.tracked_keys() == 2


def test_tracked_state_stays_bounded_under_address_rotation(clock):
    limiter = ratelimit.TokenBucketLimiter("t", 1, 600, max_keys=8)

    for index in range(50):
        limiter.consume(f"198.51.100.{index}")

    assert limiter.tracked_keys() == 8


# ---------------------------------------------------------------------------
# Client identity / X-Forwarded-For trust rule
# ---------------------------------------------------------------------------


def test_loopback_peer_uses_right_most_forwarded_entry():
    request = make_request("127.0.0.1", "198.51.100.7, 203.0.113.55")

    assert ratelimit.client_ip(request) == "203.0.113.55"


def test_loopback_peer_with_single_forwarded_entry():
    assert ratelimit.client_ip(make_request("127.0.0.1", "203.0.113.55")) == "203.0.113.55"


def test_loopback_peer_skips_invalid_entries_from_the_right():
    request = make_request("127.0.0.1", "203.0.113.55, not-an-ip, ")

    assert ratelimit.client_ip(request) == "203.0.113.55"


def test_loopback_peer_without_forwarded_header_is_itself():
    assert ratelimit.client_ip(make_request("127.0.0.1")) == "127.0.0.1"
    assert ratelimit.client_ip(make_request("::1")) == "::1"


def test_ipv6_forwarded_entry_is_normalised():
    assert ratelimit.client_ip(make_request("::1", "2001:db8::5")) == "2001:db8::5"
    assert ratelimit.client_ip(make_request("127.0.0.1", "[2001:db8::5]")) == "2001:db8::5"


def test_public_peer_cannot_choose_its_identity():
    request = make_request("198.51.100.99", "1.2.3.4, 5.6.7.8")

    assert ratelimit.client_ip(request) == "198.51.100.99"
    assert ratelimit.client_ip(make_request("198.51.100.99")) == "198.51.100.99"


def test_explicitly_trusted_proxy_may_assert_forwarded_for(monkeypatch):
    monkeypatch.setattr(config, "TRUSTED_PROXIES", frozenset({"10.0.0.5"}))

    request = make_request("10.0.0.5", "192.0.2.44")

    assert ratelimit.client_ip(request) == "192.0.2.44"


def test_non_ip_peer_falls_back_to_the_raw_peer_string():
    """TestClient and unix-socket peers are neither trusted nor parseable."""
    assert ratelimit.client_ip(make_request("testclient", "203.0.113.9")) == "testclient"


# ---------------------------------------------------------------------------
# Route-level consequences
# ---------------------------------------------------------------------------


def test_generation_budget_returns_429_with_retry_after(client, corpus):
    body = {"corpus_id": corpus["id"], "request": "Rate limit probe.", "demo": True}
    statuses = [client.post("/api/labs", json=body).status_code for _ in range(config.RATE_LIMIT_GENERATIONS)]

    assert statuses == [201] * config.RATE_LIMIT_GENERATIONS

    response = client.post("/api/labs", json=body)

    assert response.status_code == 429, response.text
    retry_after = int(response.headers["retry-after"])
    assert retry_after >= 1
    error = error_of(response)
    assert error["code"] == "rate_limited"
    assert error["retryable"] is True
    assert error["details"]["limit"] == 5
    assert error["details"]["window_seconds"] == 600
    assert error["details"]["route_class"] == "generation"
    assert error["details"]["retry_after_seconds"] == retry_after
    assert retry_after == math.ceil(retry_after)


def test_upload_budget_is_charged_even_for_rejected_uploads(client):
    statuses = [
        upload(client, "bad.txt", b"nope", "text/plain").status_code
        for _ in range(config.RATE_LIMIT_UPLOADS)
    ]

    assert statuses == [415] * config.RATE_LIMIT_UPLOADS

    response = upload(client, "bad.txt", b"nope", "text/plain")

    assert response.status_code == 429, response.text
    assert error_of(response)["details"]["route_class"] == "upload"


def test_untrusted_test_client_cannot_rotate_identity_with_forwarded_for(client, corpus):
    body = {"corpus_id": corpus["id"], "request": "Spoof probe.", "demo": True}
    statuses = [
        client.post(
            "/api/labs",
            json=body,
            headers={"X-Forwarded-For": f"203.0.113.{index}"},
        ).status_code
        for index in range(config.RATE_LIMIT_GENERATIONS + 1)
    ]

    assert statuses[:-1] == [201] * config.RATE_LIMIT_GENERATIONS
    assert statuses[-1] == 429, statuses


def test_generation_and_upload_budgets_are_independent(client, corpus):
    body = {"corpus_id": corpus["id"], "request": "Independent budgets.", "demo": True}
    for _ in range(config.RATE_LIMIT_GENERATIONS):
        assert client.post("/api/labs", json=body).status_code == 201
    assert client.post("/api/labs", json=body).status_code == 429

    assert upload(client, "notes.md", markdown_bytes()).status_code == 201
