"""Asynchronous generation: 202 + polling.

A public tunnel cuts an HTTP request at ~100 s while one live generation takes
100–170 s, so ``POST /api/labs`` must return before the provider call finishes.
These tests pin the whole async contract with a fake provider — no network and
no key:

* the POST answers ``202`` with id/status/status_url while the job is *still
  running* (proved with a gate the worker blocks on);
* the row moves ``pending → ready`` and ``pending → failed`` in SQLite;
* a failure carries the structured envelope and never leaks internals;
* the single-flight slot is released on both paths;
* an abandoned ``pending`` row is failed with ``upstream_timeout`` at startup;
* the gallery keeps working while pending/failed rows exist.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient
from app import config, generation, storage, subq
from app.errors import ApiError
from app.main import app as fastapi_app

from helpers import wait_for_lab
from test_telemetry import stub_payload, stub_result

KEY = "sk-test-not-a-real-key"


def stub_provider(monkeypatch, result: dict | None = None) -> None:
    payload = result or stub_result(stub_payload())
    monkeypatch.setattr(subq, "call_subq", lambda *args, **kwargs: payload)


def start(client, corpus, **overrides):
    body = {"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": KEY}
    body.update(overrides)
    return client.post("/api/labs", json=body)


# ---------------------------------------------------------------------------
# 202 shape and pending state
# ---------------------------------------------------------------------------


def test_post_returns_202_before_the_provider_finishes(client, corpus, monkeypatch):
    """The acceptance property: 202 in under 2 s with the job still running."""
    gate = threading.Event()

    def blocking_call(*_args, **_kwargs):
        assert gate.wait(15), "provider gate was never released"
        return stub_result(stub_payload())

    monkeypatch.setattr(subq, "call_subq", blocking_call)

    started = time.monotonic()
    try:
        response = start(client, corpus)
        elapsed = time.monotonic() - started

        assert response.status_code == 202, response.text
        assert elapsed < 2.0, f"POST held the request open for {elapsed:.2f}s"

        body = response.json()
        lab = body["lab"]
        assert set(lab) == {"id", "corpus_id", "status", "status_url", "created_at", "expires_at"}
        assert lab["status"] == "pending"
        assert lab["status_url"] == f"/api/labs/{lab['id']}"
        assert body["request_id"]
        # The pending answer carries no generated content to leak or render.
        assert "html" not in json.dumps(body)
        assert "lesson_markdown" not in json.dumps(body)

        pending = client.get(f"/api/labs/{lab['id']}")
        assert pending.status_code == 200
        polled = pending.json()["lab"]
        assert polled["status"] == "pending"
        assert polled["status_url"] == lab["status_url"]
        assert "error" not in pending.json()
    finally:
        gate.set()

    ready = wait_for_lab(client, lab["id"])
    assert ready["lab"]["status"] == "ready"


def test_pending_to_ready_transition_serves_the_full_lab(client, corpus, monkeypatch):
    stub_provider(monkeypatch)

    created = start(client, corpus)
    assert created.status_code == 202, created.text
    lab_id = created.json()["lab"]["id"]

    body = wait_for_lab(client, lab_id)
    lab = body["lab"]
    assert lab["status"] == "ready"
    assert lab["title"] == "Compressible nozzle lab"
    assert lab["generation"]["provider"] == "subq"
    assert lab["html_bytes"] > 800

    # The stored artifact is reachable through every ready-path route.
    assert client.get(f"/api/labs/{lab_id}").json()["lab"]["status"] == "ready"
    wrapper = client.get(f"/lab/{lab_id}")
    assert wrapper.status_code == 200
    assert "text/html" in wrapper.headers["content-type"]
    assert client.get(f"/lab/{lab_id}/frame").status_code == 200
    download = client.get(f"/api/labs/{lab_id}/download")
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment;")


# ---------------------------------------------------------------------------
# Failure transition
# ---------------------------------------------------------------------------


def test_pending_to_failed_transition_carries_the_structured_envelope(client, corpus, monkeypatch):
    def failing_call(*_args, **_kwargs):
        raise ApiError(
            "upstream_timeout",
            "The SubQ request timed out.",
            retryable=True,
            details={"upstream_status": 504, "upstream_message": "internal stack trace"},
        )

    monkeypatch.setattr(subq, "call_subq", failing_call)

    created = start(client, corpus)
    assert created.status_code == 202, created.text
    lab_id = created.json()["lab"]["id"]

    body = wait_for_lab(client, lab_id)
    assert body["lab"]["status"] == "failed"
    error = body["error"]
    assert error["code"] == "upstream_timeout"
    assert error["message"] == "The SubQ request timed out."
    assert error["retryable"] is True
    assert set(error) == {"code", "message", "field", "retryable", "details"}

    # No exception text, path, key or html body reaches the client.
    text = json.dumps(body)
    assert KEY not in text
    assert "Traceback" not in text
    assert "html" not in body["lab"]

    # A failed lab is still a real row: the wrapper explains it, download refuses.
    assert client.get(f"/lab/{lab_id}").status_code == 200
    refused = client.get(f"/api/labs/{lab_id}/download")
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "download_not_allowed"

    # And it must not appear in the finished gallery.
    assert client.get("/api/labs").json()["labs"] == []


def test_unexpected_worker_exception_is_stored_as_internal_error(client, corpus, monkeypatch):
    def exploding_call(*_args, **_kwargs):
        raise RuntimeError("connection pool exploded at /srv/private/app.db")

    monkeypatch.setattr(subq, "call_subq", exploding_call)

    created = start(client, corpus)
    assert created.status_code == 202, created.text
    body = wait_for_lab(client, created.json()["lab"]["id"])

    assert body["lab"]["status"] == "failed"
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["message"] == "An internal error occurred."
    assert "/srv/private" not in json.dumps(body)
    assert body["error"]["details"] == {}


# ---------------------------------------------------------------------------
# Single-flight slot
# ---------------------------------------------------------------------------


def test_slot_is_released_after_a_failed_job(client, corpus, monkeypatch):
    monkeypatch.setattr(
        subq,
        "call_subq",
        lambda *args, **kwargs: (_ for _ in ()).throw(ApiError("upstream_error", "boom")),
    )

    first = start(client, corpus)
    assert first.status_code == 202
    wait_for_lab(client, first.json()["lab"]["id"])
    assert not generation.SLOT.busy(), "a failed job must still free the slot"

    stub_provider(monkeypatch)
    second = start(client, corpus)
    assert second.status_code == 202, second.text
    assert wait_for_lab(client, second.json()["lab"]["id"])["lab"]["status"] == "ready"


def test_second_post_while_a_job_runs_is_409_and_does_not_spend_budget(client, corpus, monkeypatch):
    gate = threading.Event()

    def blocking_call(*_args, **_kwargs):
        assert gate.wait(15), "provider gate was never released"
        return stub_result(stub_payload())

    monkeypatch.setattr(subq, "call_subq", blocking_call)

    try:
        first = start(client, corpus)
        assert first.status_code == 202
        lab_id = first.json()["lab"]["id"]

        second = start(client, corpus)
        assert second.status_code == 409, second.text
        assert second.headers["retry-after"] == "5"
        assert second.json()["error"]["code"] == "generation_in_progress"
        assert second.json()["error"]["retryable"] is True
    finally:
        gate.set()

    wait_for_lab(client, lab_id)
    assert not generation.SLOT.busy()


# ---------------------------------------------------------------------------
# Stale pending recovery
# ---------------------------------------------------------------------------


def test_startup_fails_a_pending_row_left_by_a_dead_process(client, corpus, monkeypatch):
    # The row is older than the 15-minute stale-pending rule but inside a
    # widened 60-minute retention TTL, so the settled failure is still readable
    # (with the default 10-minute TTL an abandoned row is expired by definition).
    monkeypatch.setenv("LAB_TTL_MINUTES", "60")
    lab_id = "00000000-0000-4000-8000-000000000123"
    storage.insert_pending_lab(lab_id, corpus["id"], _minutes_ago(20))

    # Restarting the app is what runs the startup sweep.
    with TestClient(fastapi_app) as restarted:
        body = restarted.get(f"/api/labs/{lab_id}").json()

    assert body["lab"]["status"] == "failed"
    assert body["error"]["code"] == "upstream_timeout"
    assert body["error"]["retryable"] is True
    assert body["error"]["details"]["stale_after_seconds"] == 900
    assert not generation.SLOT.busy()


def test_startup_leaves_a_fresh_pending_row_alone(client, corpus):
    lab_id = "00000000-0000-4000-8000-000000000124"
    storage.insert_pending_lab(lab_id, corpus["id"], _now())

    with TestClient(fastapi_app) as restarted:
        body = restarted.get(f"/api/labs/{lab_id}").json()

    assert body["lab"]["status"] == "pending"


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _minutes_ago(minutes: int) -> str:
    from datetime import datetime, timedelta, timezone

    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def test_recover_stale_pending_reports_only_the_abandoned_rows(app_env):
    corpus_id = "11111111-2222-4333-8444-555555555555"
    old, fresh = "old-lab", "fresh-lab"
    storage.insert_pending_lab(old, corpus_id, "2020-01-01T00:00:00Z")
    storage.insert_pending_lab(fresh, corpus_id, _now())

    recovered = storage.recover_stale_pending()

    assert recovered == [old]
    assert storage.get_lab(old)["status"] == "failed"
    assert storage.get_lab(old)["error"]["code"] == "upstream_timeout"
    assert storage.get_lab(fresh)["status"] == "pending"


# ---------------------------------------------------------------------------
# Gallery with pending / failed rows
# ---------------------------------------------------------------------------


def test_gallery_lists_only_ready_labs_and_reports_status(client, corpus, monkeypatch):
    stub_provider(monkeypatch)
    ready = start(client, corpus)
    wait_for_lab(client, ready.json()["lab"]["id"])

    storage.insert_pending_lab("pending-lab", corpus["id"], _now())
    storage.insert_pending_lab("failing-lab", corpus["id"], _now())
    storage.mark_lab_failed("failing-lab", {"code": "upstream_error", "message": "no"})

    body = client.get("/api/labs").json()

    assert [entry["id"] for entry in body["labs"]] == [ready.json()["lab"]["id"]]
    assert body["labs"][0]["status"] == "ready"
    assert body["pagination"]["total"] == 1
    assert body["pagination"]["returned"] == 1


def test_storage_listing_does_not_crash_on_a_pending_row(app_env):
    storage.insert_pending_lab("only-pending", "corpus-x", _now())

    ready_labs, ready_total = storage.list_labs(limit=10, offset=0)
    all_labs, all_total = storage.list_labs(limit=10, offset=0, status="pending")

    assert (ready_labs, ready_total) == ([], 0)
    assert all_total == 1
    assert all_labs[0]["status"] == "pending"
    assert all_labs[0]["title"] == ""


# ---------------------------------------------------------------------------
# Schema migration
# ---------------------------------------------------------------------------


def test_startup_migrates_a_legacy_database_without_losing_rows(app_env):
    """A schema without error_json must gain that column at startup."""
    legacy_id = "00000000-0000-4000-8000-000000000777"
    conn = sqlite3.connect(str(config.DB_PATH))
    try:
        conn.execute("DROP TABLE IF EXISTS labs")
        conn.execute(
            "CREATE TABLE labs (id TEXT PRIMARY KEY, corpus_id TEXT NOT NULL,"
            " status TEXT NOT NULL, title TEXT NOT NULL, lesson_markdown TEXT NOT NULL,"
            " equations_json TEXT NOT NULL, citations_json TEXT NOT NULL,"
            " controls_json TEXT NOT NULL, html TEXT NOT NULL, html_sha256 TEXT NOT NULL,"
            " html_bytes INTEGER NOT NULL, generation_json TEXT NOT NULL,"
            " demo INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO labs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                legacy_id, "corpus-legacy", "ready", "Legacy lab", "", "[]", "[]", "[]",
                "<!DOCTYPE html><html><body><script>1</script></body></html>",
                "a" * 64, 60, '{"model":"demo-fixture","provider":"demo","elapsed_ms":0}', 1,
                "2026-12-13T10:00:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    storage.init_db()

    restored = storage.get_lab(legacy_id)
    assert restored is not None
    assert restored["status"] == "ready"
    assert restored["title"] == "Legacy lab"
    assert restored["error"] is None

    conn = sqlite3.connect(str(config.DB_PATH))
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(labs)")}
    finally:
        conn.close()
    assert "error_json" in columns
