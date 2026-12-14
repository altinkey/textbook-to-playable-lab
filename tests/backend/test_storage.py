"""Storage round-trip and gallery ordering (``GET /api/labs``).

The database is a file: everything must survive a reopen, and the gallery must
be newest-first with non-overlapping pages and safe metadata only.
"""

from __future__ import annotations

import os
import pathlib

import pytest
from fastapi.testclient import TestClient

from app import config, storage
from app.main import app as fastapi_app

from helpers import error_of, upload, markdown_bytes

SAFE_GALLERY_KEYS = {
    "id",
    "title",
    "corpus_id",
    "corpus_display_name",
    "created_at",
    "status",
    "citation_count",
    "equation_count",
    "demo",
    "html_bytes",
    "model",
    "elapsed_ms",
    "expires_at",
}


def recent_stamp(minutes_ago: int = 0, *, seconds_ago: int = 0) -> str:
    """A created_at inside the 10-minute retention window."""
    from datetime import datetime, timedelta, timezone

    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago, seconds=seconds_ago)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def lab_record(index: int, corpus_id: str, created_at: str, *, citations: int = 0) -> dict:
    lab_id = f"00000000-0000-4000-8000-{index:012d}"
    html = (
        f"<!DOCTYPE html><html><body><h1>Lab {index}</h1>"
        "<script>var x = 1;</script></body></html>"
    )
    return {
        "id": lab_id,
        "corpus_id": corpus_id,
        "status": "ready",
        "title": f"Lab {index}",
        "lesson_markdown": "",
        "equations": [{"latex": "M=1", "label": "Choked"}] * 2,
        "citations": [{"id": f"c-{n + 1}", "section_id": "s-0001", "page": 1, "quote": "q"} for n in range(citations)],
        "controls": [],
        "html_sha256": "1" * 64,
        "html_bytes": len(html.encode("utf-8")),
        "generation": {"model": "demo-fixture", "provider": "demo", "elapsed_ms": 0,
                       "input_tokens": None, "output_tokens": None},
        "demo": True,
        "created_at": created_at,
    }


def test_database_file_is_owner_only_and_lives_in_the_redirected_data_dir(app_env):
    assert config.DB_PATH == app_env / "app.db"
    assert config.DB_PATH.exists()
    assert os.stat(config.DB_PATH).st_mode & 0o777 == 0o600
    assert os.stat(app_env).st_mode & 0o777 == 0o700


def test_corpus_and_lab_survive_reopening_the_database(app_env):
    with TestClient(fastapi_app) as first:
        corpus = upload(first, "notes.md", markdown_bytes()).json()["corpus"]
        created = first.post(
            "/api/labs",
            json={"corpus_id": corpus["id"], "request": "Lab one.", "demo": True},
        )
        assert created.status_code == 201, created.text
        lab = created.json()["lab"]
        first.close()

    # Everything below opens the same SQLite file from scratch.
    with TestClient(fastapi_app) as second:
        reread = second.get(f"/api/labs/{lab['id']}")
        assert reread.status_code == 200
        assert reread.json()["lab"]["title"] == lab["title"]
        assert reread.json()["lab"]["html_sha256"] == lab["html_sha256"]

        # The corpus row keeps its extracted text, so citations can still be
        # verified against it after the reopen.
        stored = storage.get_corpus(corpus["id"])
        assert stored is not None
        assert stored["pages_text"] and stored["sections"]
        again = second.post(
            "/api/labs",
            json={"corpus_id": corpus["id"], "request": "Lab two.", "demo": True},
        )
        assert again.status_code == 201, again.text


def test_gallery_pages_are_newest_first_and_do_not_overlap(client, corpus):
    timestamps = [
        recent_stamp(4),
        recent_stamp(3),
        recent_stamp(2),
        recent_stamp(2),  # identical timestamp: newest insertion first
        recent_stamp(5),
    ]
    for index, stamp in enumerate(timestamps, start=1):
        storage.insert_lab(lab_record(index, corpus["id"], stamp), "<p>x</p>", demo=True)

    first_page = client.get("/api/labs?limit=2&offset=0").json()
    second_page = client.get("/api/labs?limit=2&offset=2").json()

    assert first_page["pagination"] == {
        "limit": 2,
        "offset": 0,
        "total": 5,
        "returned": 2,
        "has_more": True,
    }
    titles = [entry["title"] for entry in first_page["labs"] + second_page["labs"]]
    assert titles == ["Lab 4", "Lab 3", "Lab 2", "Lab 1"]
    assert len({entry["id"] for entry in first_page["labs"] + second_page["labs"]}) == 4


def test_gallery_offset_beyond_total_returns_an_empty_page(client, corpus):
    storage.insert_lab(lab_record(1, corpus["id"], recent_stamp(1)), "<p>x</p>", demo=True)

    body = client.get("/api/labs?limit=10&offset=50").json()

    assert body["labs"] == []
    assert body["pagination"] == {
        "limit": 10,
        "offset": 50,
        "total": 1,
        "returned": 0,
        "has_more": False,
    }


def test_gallery_returns_only_safe_metadata(client, corpus):
    storage.insert_lab(
        lab_record(1, corpus["id"], recent_stamp(1), citations=3), "<p>secret html</p>", demo=True
    )

    entry = client.get("/api/labs").json()["labs"][0]

    assert set(entry) == SAFE_GALLERY_KEYS
    assert entry["citation_count"] == 3
    assert entry["equation_count"] == 2
    assert entry["corpus_display_name"] == corpus["display_name"]
    assert "secret html" not in client.get("/api/labs").text


@pytest.mark.parametrize(
    "query,field,value",
    [
        ("limit=0", "limit", 0),
        ("limit=51", "limit", 51),
        ("limit=abc", "limit", "abc"),
        ("offset=-1", "offset", -1),
        ("offset=1000001", "offset", 1000001),
        ("offset=abc", "offset", "abc"),
    ],
)
def test_invalid_pagination_parameters_are_400_invalid_json(client, query, field, value):
    response = client.get(f"/api/labs?{query}")

    assert response.status_code == 400, (query, response.text)
    error = error_of(response)
    assert error["code"] == "invalid_json"
    assert error["field"] == field
    assert set(error["details"]) == {"default", "min", "max"}


def test_gallery_defaults_to_twenty_entries(client, corpus):
    for index in range(1, 26):
        storage.insert_lab(
            lab_record(index, corpus["id"], recent_stamp(0, seconds_ago=26 - index)), "<p>x</p>", demo=True
        )

    body = client.get("/api/labs").json()

    assert body["pagination"]["limit"] == 20
    assert body["pagination"]["returned"] == 20
    assert body["pagination"]["total"] == 25
    assert body["pagination"]["has_more"] is True
    assert body["labs"][0]["title"] == "Lab 25"


def test_corpus_digest_is_stable_for_identical_bytes(client):
    first = upload(client, "a.md", markdown_bytes()).json()["corpus"]
    second = upload(client, "b.md", markdown_bytes()).json()["corpus"]

    assert first["sha256"] == second["sha256"]
    assert first["id"] != second["id"]
    assert pathlib.Path(config.DB_PATH).exists()
