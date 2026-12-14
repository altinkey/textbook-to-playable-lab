"""Gallery retention: TTL, FIFO cap, artifacts.

The policy under test: a settled lab lives for ``LAB_TTL_MINUTES`` (default 10)
and at most ``MAX_LABS_RETAINED`` (default 50) are kept, oldest deleted first.
A pending row is never swept while it is pending. An expired lab is gone from
the gallery and answers ``lab_not_found`` on every read route, and its stored
row plus any materialised ``<id>.html`` artifact are physically removed.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app import config, storage

from helpers import error_of

TTL_MINUTES = 10


def _stamp(minutes_ago: int = 0, *, seconds_ago: int = 0) -> str:
    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago, seconds=seconds_ago)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _plus(created_at: str, seconds: int) -> str:
    moment = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    return (moment + timedelta(seconds=seconds)).isoformat(timespec="seconds").replace("+00:00", "Z")


def _lab_record(index: int, corpus_id: str, created_at: str) -> dict:
    lab_id = f"00000000-0000-4000-8000-{index:012d}"
    html = f"<!DOCTYPE html><html><body><h1>Lab {index}</h1><script>1</script></body></html>"
    return {
        "id": lab_id,
        "corpus_id": corpus_id,
        "status": "ready",
        "title": f"Lab {index}",
        "lesson_markdown": "",
        "equations": [],
        "citations": [],
        "controls": [],
        "html_sha256": "1" * 64,
        "html_bytes": len(html.encode("utf-8")),
        "generation": {"model": "demo-fixture", "provider": "demo", "elapsed_ms": 0},
        "demo": True,
        "created_at": created_at,
    }


def _insert_ready(index: int, corpus_id: str, created_at: str) -> str:
    record = _lab_record(index, corpus_id, created_at)
    storage.insert_lab(record, "<!DOCTYPE html><html><body>lab</body></html>", demo=True)
    return record["id"]


def _age_lab(lab_id: str, *, minutes: int = 0, seconds: int = 0) -> None:
    """Move a stored row's created_at into the past (the clock is not mocked)."""
    conn = sqlite3.connect(str(config.DB_PATH))
    try:
        conn.execute(
            "UPDATE labs SET created_at = ? WHERE id = ?",
            (_stamp(minutes, seconds_ago=seconds), lab_id),
        )
        conn.commit()
    finally:
        conn.close()


def _row_count() -> int:
    conn = sqlite3.connect(str(config.DB_PATH))
    try:
        return int(conn.execute("SELECT COUNT(*) FROM labs").fetchone()[0])
    finally:
        conn.close()


def _artifact(lab_id: str):
    return config.ARTIFACTS_DIR / f"{lab_id}.html"


# ---------------------------------------------------------------------------
# TTL
# ---------------------------------------------------------------------------


def test_ttl_hides_and_physically_deletes_the_lab(client, corpus):
    lab_id = _insert_ready(1, corpus["id"], _stamp(seconds_ago=2))
    config.ensure_dirs()
    artifact = _artifact(lab_id)
    artifact.write_text("<!DOCTYPE html><html><body>stale</body></html>", encoding="utf-8")
    assert client.get(f"/api/labs/{lab_id}").status_code == 200

    # Past the TTL: gone from the shelf, gone from every read route, gone from
    # the database and from disk.
    _age_lab(lab_id, minutes=TTL_MINUTES + 1)

    gallery = client.get("/api/labs").json()
    assert gallery["labs"] == []
    assert gallery["retention"]["total"] == 0

    for path in (
        f"/api/labs/{lab_id}",
        f"/lab/{lab_id}",
        f"/lab/{lab_id}/frame",
        f"/api/labs/{lab_id}/download",
    ):
        response = client.get(path)
        assert response.status_code == 404, (path, response.text)
        assert error_of(response)["code"] == "lab_not_found"

    assert _row_count() == 0
    assert not artifact.exists()
    assert storage.get_lab(lab_id) is None


def test_zero_ttl_expires_a_lab_that_is_already_a_couple_of_seconds_old(client, corpus, monkeypatch):
    monkeypatch.setenv("LAB_TTL_MINUTES", "0")
    lab_id = _insert_ready(1, corpus["id"], _stamp(seconds_ago=3))

    body = client.get("/api/labs").json()

    assert body["labs"] == []
    assert body["retention"]["ttl_seconds"] == 0
    assert client.get(f"/api/labs/{lab_id}").status_code == 404
    assert _row_count() == 0


def test_gallery_response_carries_the_retention_policy(client, corpus):
    _insert_ready(1, corpus["id"], _stamp(seconds_ago=5))

    body = client.get("/api/labs").json()

    assert body["retention"] == {
        "ttl_seconds": TTL_MINUTES * 60,
        "max_labs": 50,
        "total": 1,
    }


def test_expires_at_is_created_at_plus_the_ttl_on_the_row_and_the_detail(client, corpus):
    created_at = _stamp(seconds_ago=30)
    lab_id = _insert_ready(1, corpus["id"], created_at)
    expected = _plus(created_at, TTL_MINUTES * 60)

    row = client.get("/api/labs").json()["labs"][0]
    detail = client.get(f"/api/labs/{lab_id}").json()["lab"]

    assert row["expires_at"] == expected
    assert detail["expires_at"] == expected


# ---------------------------------------------------------------------------
# Cap
# ---------------------------------------------------------------------------


def test_cap_keeps_the_newest_rows_and_frees_the_oldest_artifact(client, corpus, monkeypatch):
    monkeypatch.setenv("MAX_LABS_RETAINED", "2")
    config.ensure_dirs()

    oldest = _insert_ready(1, corpus["id"], _stamp(seconds_ago=30))
    oldest_artifact = _artifact(oldest)
    oldest_artifact.write_text("<!DOCTYPE html><html><body>old</body></html>", encoding="utf-8")

    middle = _insert_ready(2, corpus["id"], _stamp(seconds_ago=20))
    newest = _insert_ready(3, corpus["id"], _stamp(seconds_ago=10))

    body = client.get("/api/labs").json()

    assert [entry["id"] for entry in body["labs"]] == [newest, middle]
    assert body["pagination"]["total"] == 2
    assert body["retention"] == {"ttl_seconds": TTL_MINUTES * 60, "max_labs": 2, "total": 2}
    assert storage.get_lab(oldest) is None
    assert not oldest_artifact.exists()
    assert _row_count() == 2


def test_cap_is_enforced_on_insert_not_only_on_gallery_read(app_env, monkeypatch):
    """No HTTP request at all: the insert path itself trims the shelf."""
    monkeypatch.setenv("MAX_LABS_RETAINED", "2")

    oldest = _insert_ready(1, "corpus-x", _stamp(seconds_ago=30))
    middle = _insert_ready(2, "corpus-x", _stamp(seconds_ago=20))
    newest = _insert_ready(3, "corpus-x", _stamp(seconds_ago=10))

    assert storage.get_lab(oldest) is None
    assert storage.get_lab(middle) is not None
    assert storage.get_lab(newest) is not None
    assert storage.retained_total() == 2


# ---------------------------------------------------------------------------
# Pending rows
# ---------------------------------------------------------------------------


def test_pending_rows_survive_the_sweep_even_when_older_than_the_ttl(client, corpus, monkeypatch):
    monkeypatch.setenv("MAX_LABS_RETAINED", "1")
    pending_id = "00000000-0000-4000-8000-0000000009aa"
    storage.insert_pending_lab(pending_id, corpus["id"], _stamp(minutes_ago=30))

    first = _insert_ready(1, corpus["id"], _stamp(seconds_ago=20))
    # Two settled rows against cap 1: the oldest settled rows are trimmed, the
    # pending row is never a candidate and never counted as settled.
    second = _insert_ready(2, corpus["id"], _stamp(seconds_ago=10))

    assert storage.get_lab(first) is None
    assert storage.get_lab(second) is not None
    pending = client.get(f"/api/labs/{pending_id}")
    assert pending.status_code == 200
    assert pending.json()["lab"]["status"] == "pending"

    sweep = storage.retention_sweep()
    assert storage.get_lab(pending_id)["status"] == "pending"
    assert client.get(f"/api/labs/{pending_id}").status_code == 200
    assert storage.retained_total() == 2  # the pending row is not a cap candidate
    assert sweep["expired"] >= 0


def test_startup_recovery_settles_an_abandoned_pending_row_before_retention(app_env):
    """A stale pending row is failed first, then removed as an expired row.

    With a widened TTL the 20-minute-old row is inside retention, so the settled
    failure stays readable; with the default TTL an abandoned row is already past
    the TTL and is swept as soon as it is settled. Either way a pending row is
    never swept while it is still pending.
    """
    storage.insert_pending_lab("abandoned", "corpus-x", _stamp(minutes_ago=20))
    recovered = storage.recover_stale_pending()
    assert recovered == ["abandoned"]

    first = storage.retention_sweep(ttl_seconds=60 * 60)
    assert first["expired"] == 0
    assert storage.get_lab("abandoned")["status"] == "failed"

    second = storage.retention_sweep(ttl_seconds=60)
    assert second["expired"] == 1
    assert storage.get_lab("abandoned") is None


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


def test_sweep_leaves_no_orphan_html_files(client, corpus):
    config.ensure_dirs()
    live = _insert_ready(1, corpus["id"], _stamp(seconds_ago=5))
    live_artifact = _artifact(live)
    live_artifact.write_text("<html>live</html>", encoding="utf-8")
    orphan = config.ARTIFACTS_DIR / "deadbeef.html"
    orphan.write_text("<html>orphan</html>", encoding="utf-8")

    client.get("/api/labs")

    assert live_artifact.exists()
    assert not orphan.exists()

    _age_lab(live, minutes=TTL_MINUTES + 1)
    client.get("/api/labs")

    assert list(config.ARTIFACTS_DIR.glob("*.html")) == []


def test_retention_sweep_reports_what_it_removed(app_env):
    session_of = "00000000-0000-4000-8000-000000000202"
    storage.insert_pending_lab(session_of, "c", _stamp(seconds_ago=5))
    storage.mark_lab_ready(
        session_of,
        {
            "title": "x",
            "lesson_markdown": "",
            "equations": [],
            "citations": [],
            "controls": [],
            "html_sha256": "1" * 64,
            "html_bytes": 10,
            "generation": {},
            "verification": {},
        },
        "<html></html>",
        demo=True,
    )
    _age_lab(session_of, minutes=TTL_MINUTES + 1)

    result = storage.retention_sweep()

    assert result == {"expired": 1, "trimmed": 0, "artifacts_removed": 0}
    assert storage.retained_total() == 0


@pytest.mark.parametrize("value", ["", "  ", "abc", "-1"])
def test_invalid_retention_env_falls_back_to_the_default(monkeypatch, value):
    monkeypatch.setenv(config.LAB_TTL_MINUTES_ENV, value)
    assert config.lab_ttl_seconds() == TTL_MINUTES * 60
