"""Shared fixtures for the backend test suite.

Every test runs against a *redirected* application environment:

* ``config.DATA_DIR`` / ``TMP_DIR`` / ``DB_PATH`` point into pytest's
  ``tmp_path``, so no run can touch the project's real ``app/data/app.db`` or
  leave temporary uploads behind.
* ``config.ENV_PATH`` points at a file that does not exist, so the suite never
  picks up the real ``.env`` SubQ key. A test that forgets ``demo``/``api_key``
  therefore gets the "no key configured" error instead of a billed call.
* Both rate limiters are replaced with fresh instances: the buckets are process
  state, and each test needs a clean budget.

No fixture opens a network socket; the provider tests install an
``httpx.MockTransport`` factory explicitly.
"""

from __future__ import annotations

import pathlib
import sys
import time

import pytest

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
TEST_DIR = pathlib.Path(__file__).resolve().parent
for entry in (str(PROJECT_ROOT), str(TEST_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from fastapi.testclient import TestClient  # noqa: E402

from app import config, ratelimit, storage  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from helpers import markdown_bytes, upload  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def no_network():
    """Fail loudly if any test opens a real outbound socket.

    ``httpx`` reaches the provider through ``MockTransport`` and FastAPI is
    driven in-process by ``TestClient`` (ASGI, no socket), so nothing in this
    suite may connect anywhere. The guard makes that a property of the run
    rather than a claim in a comment.
    """
    import socket

    real_connect = socket.socket.connect
    real_create_connection = socket.create_connection

    def blocked_connect(self, address):
        raise AssertionError(f"network access attempted: {address!r}")

    def blocked_create_connection(address, *args, **kwargs):
        raise AssertionError(f"network access attempted: {address!r}")

    socket.socket.connect = blocked_connect
    socket.create_connection = blocked_create_connection
    try:
        yield
    finally:
        socket.socket.connect = real_connect
        socket.create_connection = real_create_connection


def fresh_limiter(name: str, capacity: int) -> ratelimit.TokenBucketLimiter:
    """A limiter with the production parameters for this route class."""
    return ratelimit.TokenBucketLimiter(name, capacity, config.RATE_LIMIT_WINDOW_S)


@pytest.fixture(autouse=True)
def generation_settled():
    """No generation job may outlive its test.

    ``POST /api/labs`` now hands the job to a background worker, and the
    single-flight slot is process state. A test that returns while its job is
    still running would leak that slot into the next test and turn a real pass
    into a spurious ``409`` — so every test has to end with the slot free.
    """
    from app import generation

    yield
    deadline = time.monotonic() + 15.0
    while generation.SLOT.busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not generation.SLOT.busy(), "a generation job outlived its test"


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    """Redirect the app's writable state into an isolated temp directory."""
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "TMP_DIR", data_dir / "tmp")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "app.db")
    monkeypatch.setattr(config, "ARTIFACTS_DIR", data_dir / "artifacts")
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "absent.env")
    # Retention env vars are operator configuration; a test must exercise the
    # documented defaults unless it sets them itself.
    monkeypatch.delenv(config.LAB_TTL_MINUTES_ENV, raising=False)
    monkeypatch.delenv(config.MAX_LABS_RETAINED_ENV, raising=False)
    monkeypatch.setattr(
        ratelimit,
        "GENERATION_LIMITER",
        fresh_limiter("generation", config.RATE_LIMIT_GENERATIONS),
    )
    monkeypatch.setattr(
        ratelimit,
        "UPLOAD_LIMITER",
        fresh_limiter("upload", config.RATE_LIMIT_UPLOADS),
    )
    config.ensure_dirs()
    storage.init_db()
    return data_dir


@pytest.fixture()
def client(app_env):
    """TestClient with the app lifespan (dirs + schema) already run."""
    with TestClient(fastapi_app) as test_client:
        yield test_client


@pytest.fixture()
def corpus(client):
    """A stored Markdown corpus created through the real upload route."""
    response = upload(client, "notes.md", markdown_bytes())
    assert response.status_code == 201, response.text
    return response.json()["corpus"]
