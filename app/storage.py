"""SQLite persistence for corpora and labs.

One small database file under app/data, owner-only permissions, no ORM and no
shared state across processes.

A lab row is created as ``pending`` when a generation is accepted (``POST /api/labs``), then moves to ``ready`` or ``failed``. ``failed`` rows keep
only safe failure state: a structured error code/message/retryable, never
provider payloads, stack traces or credentials.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config, verification

_SCHEMA = """
CREATE TABLE IF NOT EXISTS corpora (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    pages INTEGER NOT NULL,
    characters INTEGER NOT NULL,
    sections_json TEXT NOT NULL,
    pages_json TEXT NOT NULL,
    text TEXT NOT NULL,
    context_mode TEXT NOT NULL DEFAULT 'inline',
    file_id TEXT NOT NULL DEFAULT '',
    file_status TEXT NOT NULL DEFAULT '',
    file_uploaded_at TEXT NOT NULL DEFAULT '',
    file_owner TEXT NOT NULL DEFAULT '',
    file_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS labs (
    id TEXT PRIMARY KEY,
    corpus_id TEXT NOT NULL,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    lesson_markdown TEXT NOT NULL,
    equations_json TEXT NOT NULL,
    citations_json TEXT NOT NULL,
    controls_json TEXT NOT NULL,
    html TEXT NOT NULL,
    html_sha256 TEXT NOT NULL,
    html_bytes INTEGER NOT NULL,
    generation_json TEXT NOT NULL,
    verification_json TEXT NOT NULL DEFAULT '',
    demo INTEGER NOT NULL DEFAULT 0,
    error_json TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS labs_corpus_idx ON labs(corpus_id);
CREATE INDEX IF NOT EXISTS labs_status_created_idx ON labs(status, created_at DESC);
-- Retention sweep: the TTL DELETE is a single statement whose
-- WHERE compares created_at, so that column must be indexed to stay cheap on
-- every gallery request and every insert.
CREATE INDEX IF NOT EXISTS labs_created_idx ON labs(created_at);
"""

# Columns added after the first release. Applied on startup with ALTER TABLE so
# an existing database keeps every stored lab.
_ADDED_COLUMNS = {
    "labs": {
        "error_json": "TEXT NOT NULL DEFAULT ''",
        "verification_json": "TEXT NOT NULL DEFAULT ''",
    },
    "corpora": {
        "context_mode": "TEXT NOT NULL DEFAULT 'inline'",
        "file_id": "TEXT NOT NULL DEFAULT ''",
        "file_status": "TEXT NOT NULL DEFAULT ''",
        "file_uploaded_at": "TEXT NOT NULL DEFAULT ''",
        "file_owner": "TEXT NOT NULL DEFAULT ''",
        "file_error": "TEXT NOT NULL DEFAULT ''",
    },
}

# A pending generation older than this at startup is considered abandoned by a
# dead worker and is failed with `upstream_timeout`.
STALE_PENDING_AGE_S = 15 * 60


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_timestamp(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _format_timestamp(moment: datetime) -> str:
    """Canonical storage format: UTC ISO-8601, second precision, ``Z``."""
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _cutoff(now: datetime, ttl_seconds: int) -> str:
    """The oldest instant a row may keep and still be within the TTL.

    Stored timestamps are canonical UTC strings of fixed width, so comparing
    them in SQL is a lexicographic comparison that the ``created_at`` index can
    serve. ``ttl_seconds=0`` therefore expires a row at the next whole second.
    """
    return _format_timestamp(now - timedelta(seconds=int(ttl_seconds)))


def expires_at_for(created_at: str, ttl_seconds: int | None = None) -> str | None:
    """``created_at + TTL`` as an ISO-8601 string, or None for a bad timestamp."""
    moment = _parse_timestamp(created_at)
    if moment is None:
        return None
    ttl = config.lab_ttl_seconds() if ttl_seconds is None else int(ttl_seconds)
    return _format_timestamp(moment + timedelta(seconds=ttl))


def is_past_retention(created_at: str, *, now: datetime | None = None, ttl_seconds: int | None = None) -> bool:
    """True when a settled row is older than the retention TTL."""
    ttl = config.lab_ttl_seconds() if ttl_seconds is None else int(ttl_seconds)
    return str(created_at) < _cutoff(now or _now_utc(), ttl)


def _connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(str(config.DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(_SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()
    try:
        os.chmod(config.DB_PATH, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------
#
# Policy: a lab lives for LAB_TTL_MINUTES (default 10) and at most
# MAX_LABS_RETAINED settled rows (default 50) are kept, oldest deleted first.
# The sweep is opportunistic — it runs inside the insert paths and the gallery
# read path — so there is no thread, timer or cron to leave behind. A pending
# row is never swept while it is pending: a job that is still running must stay
# pollable, and an abandoned one is settled by the startup recovery first.


def _prune_artifacts(conn: sqlite3.Connection) -> int:
    """Delete ``<lab-id>.html`` files whose lab row no longer exists.

    The canonical artifact is the ``html`` column inside SQLite; this removes a
    materialised copy (if an operator or a future writer created one) so no HTML
    file can outlive the row that describes it. A normal run has no files here,
    which costs one directory scan.
    """
    try:
        entries = list(config.ARTIFACTS_DIR.glob("*.html"))
    except OSError:
        return 0
    if not entries:
        return 0
    live = {row["id"] for row in conn.execute("SELECT id FROM labs")}
    removed = 0
    for path in entries:
        if path.stem in live:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _sweep(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    ttl_seconds: int | None = None,
    max_labs: int | None = None,
) -> dict[str, int]:
    """Apply TTL then the FIFO cap, on an open connection."""
    current = now or _now_utc()
    ttl = config.lab_ttl_seconds() if ttl_seconds is None else int(ttl_seconds)
    cap = config.max_labs_retained() if max_labs is None else int(max_labs)

    # One indexed DELETE: settled rows past the TTL. `status <> 'pending'` is
    # the "never sweep a pending job" rule.
    expired = conn.execute(
        "DELETE FROM labs WHERE status <> 'pending' AND created_at < ?",
        (_cutoff(current, ttl),),
    ).rowcount

    # Cap: keep the newest `cap` settled rows, delete the rest oldest-first.
    settled = int(conn.execute(
        "SELECT COUNT(*) FROM labs WHERE status <> 'pending'"
    ).fetchone()[0])
    trimmed = 0
    if settled > cap:
        victims = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM labs WHERE status <> 'pending'"
                " ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (settled - cap,),
            ).fetchall()
        ]
        if victims:
            conn.executemany(
                "DELETE FROM labs WHERE id = ? AND status <> 'pending'",
                [(lab_id,) for lab_id in victims],
            )
            trimmed = len(victims)
    conn.commit()

    return {
        "expired": max(int(expired), 0),
        "trimmed": trimmed,
        "artifacts_removed": _prune_artifacts(conn),
    }


def retention_sweep(
    *,
    now: datetime | None = None,
    ttl_seconds: int | None = None,
    max_labs: int | None = None,
) -> dict[str, int]:
    """Run the retention sweep on its own connection and report what it removed."""
    config.ensure_dirs()
    conn = _connect()
    try:
        return _sweep(conn, now=now, ttl_seconds=ttl_seconds, max_labs=max_labs)
    finally:
        conn.close()


def retained_total() -> int:
    """Every lab row currently retained (any status), the number the cap governs."""
    conn = _connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM labs").fetchone()[0])
    finally:
        conn.close()


def _discard_lab(lab_id: str) -> None:
    """Delete one expired lab row plus any materialised artifact."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM labs WHERE id = ?", (lab_id,))
        conn.commit()
        _prune_artifacts(conn)
    finally:
        conn.close()


def insert_corpus(record: dict[str, Any], text: str, page_texts: list[str]) -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO corpora (id, display_name, media_type, sha256, bytes, pages,"
            " characters, sections_json, pages_json, text, context_mode, file_id,"
            " file_status, file_uploaded_at, file_owner, file_error, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record["id"],
                record["display_name"],
                record["media_type"],
                record["sha256"],
                record["bytes"],
                record["pages"],
                record["characters"],
                json.dumps(record["sections"], ensure_ascii=False),
                json.dumps(page_texts, ensure_ascii=False),
                text,
                # File context. An old-style record without
                # these keys is stored as inline with no provider file.
                record.get("context_mode") or "inline",
                record.get("file_id") or "",
                record.get("file_status") or "",
                record.get("file_uploaded_at") or "",
                record.get("file_owner") or "",
                record.get("file_error") or "",
                record["created_at"],
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_corpus(corpus_id: str) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM corpora WHERE id = ?", (corpus_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "id": row["id"],
        "display_name": row["display_name"],
        "media_type": row["media_type"],
        "sha256": row["sha256"],
        "bytes": row["bytes"],
        "pages": row["pages"],
        "characters": row["characters"],
        "sections": json.loads(row["sections_json"]),
        "pages_text": json.loads(row["pages_json"]),
        "text": row["text"],
        "context_mode": row["context_mode"] if "context_mode" in row.keys() else "inline",
        "file_id": row["file_id"] if "file_id" in row.keys() else "",
        "file_status": row["file_status"] if "file_status" in row.keys() else "",
        "file_uploaded_at": row["file_uploaded_at"] if "file_uploaded_at" in row.keys() else "",
        "file_owner": row["file_owner"] if "file_owner" in row.keys() else "",
        "file_error": row["file_error"] if "file_error" in row.keys() else "",
        "created_at": row["created_at"],
    }


def list_corpora(older_than: datetime | None = None) -> list[dict[str, Any]]:
    """Return corpus rows, optionally only those created before a cutoff.

    Used by the retention sweep so it can delete each corpus's provider file
    before dropping the row.
    """
    conn = _connect()
    try:
        rows = conn.execute("SELECT id, created_at FROM corpora ORDER BY created_at ASC").fetchall()
    finally:
        conn.close()
    ids: list[str] = []
    for row in rows:
        if older_than is not None:
            age = _age_seconds(row["created_at"], older_than)
            if age is None or age <= 0:
                continue
        ids.append(row["id"])
    return ids


def delete_corpus(corpus_id: str) -> dict[str, Any] | None:
    """Delete one corpus row and return the record that was removed.

    Labs that reference the corpus are left untouched: their stored artifacts
    and citations stay readable, and the gallery joins the corpus name so a
    missing row degrades to "unknown corpus" instead of breaking a page.
    """
    record = get_corpus(corpus_id)
    if record is None:
        return None
    conn = _connect()
    try:
        conn.execute("DELETE FROM corpora WHERE id = ?", (corpus_id,))
        conn.commit()
    finally:
        conn.close()
    return record


def insert_lab(record: dict[str, Any], html: str, demo: bool) -> None:
    """Insert a finished lab row (the synchronous demo path)."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO labs (id, corpus_id, status, title, lesson_markdown,"
            " equations_json, citations_json, controls_json, html, html_sha256,"
            " html_bytes, generation_json, verification_json, demo, error_json,"
            " created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record["id"],
                record["corpus_id"],
                record["status"],
                record["title"],
                record["lesson_markdown"],
                json.dumps(record["equations"], ensure_ascii=False),
                json.dumps(record["citations"], ensure_ascii=False),
                json.dumps(record["controls"], ensure_ascii=False),
                html,
                record["html_sha256"],
                record["html_bytes"],
                json.dumps(record["generation"], ensure_ascii=False),
                json.dumps(record.get("verification") or {}, ensure_ascii=False),
                1 if demo else 0,
                "",
                record["created_at"],
            ),
        )
        conn.commit()
        # Every successful insert is a sweep point: expiry and the
        # FIFO cap are enforced without waiting for a gallery request.
        _sweep(conn)
    finally:
        conn.close()


def insert_pending_lab(lab_id: str, corpus_id: str, created_at: str) -> None:
    """Reserve a lab row before the background generation starts.

    Content columns hold empty values until the worker promotes the row, so a
    client polling the id never sees a half-built lab and the NOT NULL schema
    stays intact.
    """
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO labs (id, corpus_id, status, title, lesson_markdown,"
            " equations_json, citations_json, controls_json, html, html_sha256,"
            " html_bytes, generation_json, demo, error_json, created_at)"
            " VALUES (?,?,'pending','','','[]','[]','[]','','',0,'{}',0,'',?)",
            (lab_id, corpus_id, created_at),
        )
        conn.commit()
        # A new reservation is an insert too; the sweep cannot touch this row
        # because it is pending, but it frees anything that expired meanwhile.
        _sweep(conn)
    finally:
        conn.close()


def mark_lab_ready(lab_id: str, record: dict[str, Any], html: str, demo: bool) -> bool:
    """Promote a pending row to ready. Returns False if another writer won."""
    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE labs SET status='ready', title=?, lesson_markdown=?,"
            " equations_json=?, citations_json=?, controls_json=?, html=?,"
            " html_sha256=?, html_bytes=?, generation_json=?, verification_json=?,"
            " demo=?, error_json=''"
            " WHERE id=? AND status='pending'",
            (
                record["title"],
                record["lesson_markdown"],
                json.dumps(record["equations"], ensure_ascii=False),
                json.dumps(record["citations"], ensure_ascii=False),
                json.dumps(record["controls"], ensure_ascii=False),
                html,
                record["html_sha256"],
                record["html_bytes"],
                json.dumps(record["generation"], ensure_ascii=False),
                json.dumps(record.get("verification") or {}, ensure_ascii=False),
                1 if demo else 0,
                lab_id,
            ),
        )
        conn.commit()
        settled = cursor.rowcount == 1
        if settled:
            # A finished row is a sweep point: enforce TTL and the FIFO cap as
            # soon as the artifact exists.
            _sweep(conn)
        return settled
    finally:
        conn.close()


def mark_lab_failed(lab_id: str, error: dict[str, Any]) -> bool:
    """Fail a pending row with a safe structured error. Never overwrites ready."""
    safe = {
        "code": str(error.get("code") or "internal_error"),
        "message": str(error.get("message") or "An internal error occurred."),
        "field": error.get("field") if isinstance(error.get("field"), str) else None,
        "retryable": bool(error.get("retryable")),
        "details": error.get("details") if isinstance(error.get("details"), dict) else {},
    }
    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE labs SET status='failed', error_json=? WHERE id=? AND status='pending'",
            (json.dumps(safe, ensure_ascii=False), lab_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def _age_seconds(created_at: str, now: datetime) -> float | None:
    try:
        moment = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (now - moment).total_seconds()


def recover_stale_pending(max_age_seconds: float = STALE_PENDING_AGE_S, *, now: datetime | None = None) -> list[str]:
    """Fail pending rows abandoned by a dead process.

    Called on startup: a pending row older than ``max_age_seconds`` can never be
    completed, because the thread that owned it died with the previous process.
    Returning the ids makes the recovery observable without logging content.
    """
    current = now or datetime.now(timezone.utc)
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, created_at FROM labs WHERE status='pending'"
        ).fetchall()
    finally:
        conn.close()

    recovered: list[str] = []
    for row in rows:
        age = _age_seconds(row["created_at"], current)
        if age is None or age <= max_age_seconds:
            continue
        marked = mark_lab_failed(
            row["id"],
            {
                "code": "upstream_timeout",
                "message": "The generation did not finish within the allowed time; start a new lab.",
                "retryable": True,
                "details": {"stale_after_seconds": int(max_age_seconds)},
            },
        )
        if marked:
            recovered.append(row["id"])
    return recovered


def get_lab(lab_id: str) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM labs WHERE id = ?", (lab_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    raw_error = row["error_json"] if "error_json" in row.keys() else ""
    try:
        error = json.loads(raw_error) if raw_error else None
    except (TypeError, ValueError):
        error = None
    if not isinstance(error, dict):
        error = None
    raw_verification = row["verification_json"] if "verification_json" in row.keys() else ""
    try:
        verification_block = json.loads(raw_verification) if raw_verification else None
    except (TypeError, ValueError):
        verification_block = None
    if not isinstance(verification_block, dict) or not verification_block.get("status"):
        # A lab stored before the numeric check existed has no record. It is
        # reported as "not_run" rather than guessed at.
        verification_block = verification.not_run_block(
            "No numeric check was recorded for this lab."
        )
    return {
        "id": row["id"],
        "corpus_id": row["corpus_id"],
        "status": row["status"],
        "title": row["title"],
        "lesson_markdown": row["lesson_markdown"],
        "equations": json.loads(row["equations_json"]),
        "citations": json.loads(row["citations_json"]),
        "controls": json.loads(row["controls_json"]),
        "html": row["html"],
        "html_sha256": row["html_sha256"],
        "html_bytes": row["html_bytes"],
        "generation": json.loads(row["generation_json"]),
        "verification": verification_block,
        "demo": bool(row["demo"]),
        "error": error,
        "created_at": row["created_at"],
        # Lifetime is derived, never stored: a config change takes effect on the
        # next read without rewriting rows.
        "expires_at": expires_at_for(row["created_at"]),
    }


def get_active_lab(lab_id: str, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Read a lab that is still within retention, deleting it if it is not.

    ``get_lab`` stays a raw read for internal callers (startup recovery, the
    migration test). Every public route uses this function, so an expired lab is
    ``lab_not_found`` even before the next gallery sweep runs, and the row plus
    its artifact are physically removed on the way out. A ``pending`` row is
    never treated as expired: a running job must stay pollable.
    """
    lab = get_lab(lab_id)
    if lab is None:
        return None
    if lab["status"] == "pending":
        return lab
    if not is_past_retention(lab["created_at"], now=now):
        return lab
    _discard_lab(lab_id)
    return None


def list_labs(limit: int, offset: int, status: str = "ready") -> tuple[list[dict[str, Any]], int]:
    """Return newest-first safe lab metadata plus the total row count.

    Only gallery-safe columns are selected: no HTML body, no lesson text, no
    file paths and no provider/key material ever leaves this function. The
    default listing is the finished gallery (``status='ready'``); pending and
    failed rows are excluded from both the page and the total so the count can
    never disagree with what a client sees.
    """
    conn = _connect()
    try:
        # A gallery read is a sweep point: a visitor never sees an expired card
        # and the shelf is trimmed before it is counted or served.
        _sweep(conn)
        total = int(
            conn.execute("SELECT COUNT(*) FROM labs WHERE status = ?", (status,)).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT l.id, l.title, l.corpus_id, l.status, l.created_at, l.demo, l.html_bytes,"
            " l.citations_json, l.equations_json, l.generation_json, l.verification_json,"
            " c.display_name AS corpus_display_name"
            " FROM labs l LEFT JOIN corpora c ON c.id = l.corpus_id"
            " WHERE l.status = ?"
            " ORDER BY l.created_at DESC, l.rowid DESC LIMIT ? OFFSET ?",
            (status, int(limit), int(offset)),
        ).fetchall()
    finally:
        conn.close()

    labs: list[dict[str, Any]] = []
    for row in rows:
        try:
            citations = json.loads(row["citations_json"] or "[]")
        except (TypeError, ValueError):
            citations = []
        try:
            equations = json.loads(row["equations_json"] or "[]")
        except (TypeError, ValueError):
            equations = []
        try:
            generation = json.loads(row["generation_json"] or "{}")
        except (TypeError, ValueError):
            generation = {}
        if not isinstance(generation, dict):
            generation = {}
        try:
            verification_block = json.loads(row["verification_json"] or "{}")
        except (TypeError, ValueError):
            verification_block = {}
        if not isinstance(verification_block, dict):
            verification_block = {}
        entry: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "corpus_id": row["corpus_id"],
            "corpus_display_name": row["corpus_display_name"] or "unknown corpus",
            "status": row["status"],
            "created_at": row["created_at"],
            "citation_count": len(citations) if isinstance(citations, list) else 0,
            "equation_count": len(equations) if isinstance(equations, list) else 0,
            "demo": bool(row["demo"]),
            "html_bytes": int(row["html_bytes"]),
            "expires_at": expires_at_for(row["created_at"]),
        }
        # Gallery telemetry is limited to the model id and measured latency, so a
        # gallery card can show a telemetry line without a second request. Token
        # counts and provider payloads stay on the lab record.
        if isinstance(generation.get("model"), str):
            entry["model"] = generation["model"]
        elapsed = generation.get("elapsed_ms")
        if isinstance(elapsed, int) and not isinstance(elapsed, bool):
            entry["elapsed_ms"] = elapsed
        # Numeric-check outcome, so a gallery card can warn without a second
        # request. The full block (per-value failures, relative errors) stays on
        # the lab record.
        status = verification_block.get("status")
        if isinstance(status, str):
            entry["verification_status"] = status
        labs.append(entry)
    return labs, total
