"""Provider file context.

Properties asserted here:

* a corpus upload chooses ``context_mode: "file"`` when the provider accepts and
  processes the file, and records the provider file id, status and timestamp;
* any provider failure degrades to ``context_mode: "inline"`` instead of
  rejecting the corpus;
* file mode sends the whole document as a ``file`` part by ``file_id`` — no
  excerpt, no truncation — plus the documented ``prompt_cache_key``;
* the visitor's BYOK key is used for the upload and is never stored or echoed,
  and neither is the provider file id;
* a file owned by the other key's organization degrades to inline, because the
  provider documents a 404 for a cross-org ``file_id``;
* retention deletes the provider file before the corpus row.

No test opens a socket: every provider call goes through ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
import types

import httpx

from app import config, file_context, generation, storage, subq

from helpers import FIXTURE_COMPUTE_JS, corpus_dict, fixture_checks, markdown_bytes, pdf_bytes, wait_for_lab
from test_model_output import lab_html

KEY = "sk-test-visitor-key-0001"
SERVER_KEY = "sk-test-server-key-0002"
FILE_ID = "file_abc123"
CHAT_URL = "https://api.subq.ai/v1/chat/completions"


def fake_transport(monkeypatch, handler) -> None:
    """Route every ``subq`` request through ``handler`` (no real socket)."""

    def factory(*_args, **_kwargs) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(
        subq,
        "httpx",
        types.SimpleNamespace(
            Client=factory,
            Timeout=httpx.Timeout,
            TimeoutException=httpx.TimeoutException,
            HTTPError=httpx.HTTPError,
        ),
    )


def upload_corpus(client, api_key: str | None = None):
    data = {"api_key": api_key} if api_key else {}
    return client.post(
        "/api/corpora",
        files={"file": ("notes.md", markdown_bytes(), "text/markdown")},
        data=data,
    )


def file_upload_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": FILE_ID, "status": "processed", "purpose": "assistants"})


def lab_payload(corpus: dict) -> str:
    """A valid model answer for the fixture corpus (passes every local check)."""
    first = corpus["sections"][0]
    return json.dumps(
        {
            "lab_title": "Compressible nozzle lab",
            "governing_equations": [{"latex": "M=1", "label": "Choked throat"}],
            "citations": [
                {
                    "section_id": first["id"],
                    "page": first["page_start"],
                    "quote": "For air with a specific heat ratio of 1.4 the critical pressure ratio is 0.528.",
                }
            ],
            "controls_schema": [
                {"id": "gamma", "type": "range", "label": "Specific heat ratio", "min": 1, "max": 2}
            ],
            "compute_js": FIXTURE_COMPUTE_JS,
            "checks": fixture_checks(),
            "standalone_html": lab_html(),
        }
    )


def chat_ok(request: httpx.Request, captured: dict, usage: dict | None = None) -> httpx.Response:
    captured["payload"] = json.loads(request.content)
    body = {
        "model": "subq-savant-1.4",
        "choices": [
            {
                "message": {"role": "assistant", "content": lab_payload(corpus_dict())},
                "finish_reason": "stop",
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


# ---------------------------------------------------------------------------
# Corpus route: mode selection, BYOK upload, fallback
# ---------------------------------------------------------------------------


def test_corpus_upload_uses_the_visitor_key_and_file_mode(client, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "POST"
        assert str(request.url) == config.SUBQ_FILES_URL
        return file_upload_ok(request)

    fake_transport(monkeypatch, handler)

    response = upload_corpus(client, KEY)

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    assert corpus["context_mode"] == "file"
    assert corpus["file_context"] is True
    assert corpus["file_owner"] == "visitor"
    assert corpus["file_status"] == "processed"
    assert corpus["file_uploaded_at"].endswith("Z")
    # The provider file id and the key never reach the client.
    assert FILE_ID not in response.text
    assert KEY not in response.text

    assert len(seen) == 1
    upload = seen[0]
    assert upload.headers["authorization"] == f"Bearer {KEY}"
    body = upload.content
    assert b'name="purpose"' in body and b"assistants" in body
    assert b'name="file"' in body

    stored = storage.get_corpus(corpus["id"])
    assert stored is not None
    assert stored["file_id"] == FILE_ID
    assert stored["file_owner"] == "visitor"
    assert stored["context_mode"] == "file"


def test_corpus_uploads_the_extracted_text_as_a_plain_txt_file(client, monkeypatch):
    """The provider receives page-marked extracted text, not the original bytes.

    Measured on 2026-12-13: a 12 MB / 220-page PDF stayed at ``uploaded`` for
    302 s and never reached ``processed`` (Chat Completions then answered 409
    ``file_not_ready``), while the same document's extracted text processed in
    ~1 s. The upload path is therefore part of the contract, and this test pins
    the payload rather than only the endpoint: part name, ``.txt`` filename,
    ``text/plain`` content type and the ``===== PAGE n =====`` markers the
    model quotes by.
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return file_upload_ok(request)

    fake_transport(monkeypatch, handler)

    response = upload_corpus(client, KEY)

    assert response.status_code == 201, response.text
    assert response.json()["corpus"]["context_mode"] == "file"

    assert len(seen) == 1
    body = seen[0].content
    # The part is the extracted text, named after the document but as .txt.
    assert b'Content-Disposition: form-data; name="file"; filename="notes.txt"' in body
    assert b"Content-Type: text/plain" in body
    # Page markers are present and precede their page's text, so a citation
    # naming page N is checkable on both sides of the boundary.
    assert b"===== PAGE 1 =====" in body
    assert b"===== PAGE 2 =====" in body
    assert body.index(b"===== PAGE 1 =====") < body.index(b"Compressible flow through")
    assert body.index(b"===== PAGE 2 =====") < body.index(b"The exit Mach number")
    # The original upload's own media type was text/markdown: it must not be
    # the content type of the part the provider parses.
    assert b"text/markdown" not in body
    assert b'name="purpose"' in body and b"assistants" in body
    stored = storage.get_corpus(response.json()["corpus"]["id"])
    assert stored["file_id"] == FILE_ID


def test_pdf_corpus_uploads_extracted_text_not_the_pdf_bytes(client, monkeypatch):
    """A PDF's provider part is still page-marked text, never ``application/pdf``."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return file_upload_ok(request)

    fake_transport(monkeypatch, handler)

    response = client.post(
        "/api/corpora",
        files={"file": ("book.pdf", pdf_bytes(3), "application/pdf")},
        data={"api_key": KEY},
    )

    assert response.status_code == 201, response.text
    assert response.json()["corpus"]["context_mode"] == "file"
    body = seen[0].content
    assert b'Content-Disposition: form-data; name="file"; filename="book.txt"' in body
    assert b"Content-Type: text/plain" in body
    assert b"application/pdf" not in body
    assert b"===== PAGE 1 =====" in body and b"===== PAGE 3 =====" in body


def test_corpus_falls_back_to_inline_when_the_upload_fails(client, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "unsupported file"}})

    fake_transport(monkeypatch, handler)

    response = upload_corpus(client, KEY)

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    assert corpus["context_mode"] == "inline"
    assert corpus["file_context"] is False
    assert corpus["file_owner"] == ""

    stored = storage.get_corpus(corpus["id"])
    assert stored["file_id"] == ""
    assert stored["file_error"] == "file_upload_failed"


def test_corpus_falls_back_to_inline_when_the_file_never_reaches_processed(client, monkeypatch):
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": FILE_ID, "status": "uploaded"})
        if request.method == "DELETE":
            deleted.append(str(request.url))
            return httpx.Response(200, json={"id": FILE_ID, "deleted": True})
        return httpx.Response(200, json={"id": FILE_ID, "status": "uploaded"})

    fake_transport(monkeypatch, handler)
    monkeypatch.setattr(config, "FILE_UPLOAD_MAX_WAIT_S", 0.05)
    monkeypatch.setattr(config, "FILE_UPLOAD_POLL_S", 0.01)

    response = upload_corpus(client, KEY)

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    assert corpus["context_mode"] == "inline"
    # The unusable upload is cleaned up rather than left in the org forever.
    assert deleted == [f"{config.SUBQ_FILES_URL}/{FILE_ID}"]


def test_corpus_upload_without_any_key_stays_inline(client):
    response = upload_corpus(client)

    assert response.status_code == 201, response.text
    assert response.json()["corpus"]["context_mode"] == "inline"
    stored = storage.get_corpus(response.json()["corpus"]["id"])
    assert stored["file_error"] == "no_api_key"


# ---------------------------------------------------------------------------
# Provider request: no truncation in file mode, cache hint, honest fallback
# ---------------------------------------------------------------------------


def test_file_mode_sends_the_file_part_and_never_truncates(monkeypatch):
    captured: dict = {}
    fake_transport(monkeypatch, lambda request: chat_ok(request, captured))

    long_tail = "TAIL_MARKER_SHOULD_NEVER_BE_IN_THE_TEXT_PART"
    corpus = corpus_dict(
        file_id=FILE_ID,
        context_mode="file",
        file_owner="server",
        text=("A" * (config.MAX_PROMPT_CHARS + 5000)) + long_tail,
    )

    result = subq.call_subq(KEY, corpus, "Build the choking lab.", "en", context_mode="file")

    payload = captured["payload"]
    assert payload["prompt_cache_key"] == f"corpus-{corpus['sha256']}"
    user = payload["messages"][1]["content"]
    assert isinstance(user, list)
    assert user[0] == {"type": "file", "file_id": FILE_ID}
    assert user[1]["type"] == "text"
    text = user[1]["text"]
    assert "TAIL_MARKER" not in text
    assert "truncated to fit the prompt budget" not in text
    assert "not excerpted or truncated" in text
    assert result["context_mode"] == "file"


def test_inline_fallback_still_truncates_and_sends_no_file_part(monkeypatch):
    captured: dict = {}
    fake_transport(monkeypatch, lambda request: chat_ok(request, captured))

    corpus = corpus_dict(text="A" * (config.MAX_PROMPT_CHARS + 10))

    result = subq.call_subq(KEY, corpus, "Build it.", "en", context_mode="inline")

    payload = captured["payload"]
    assert isinstance(payload["messages"][1]["content"], str)
    assert "truncated to fit the prompt budget" in payload["messages"][1]["content"]
    assert payload["prompt_cache_key"] == f"corpus-{corpus['sha256']}"
    assert result["context_mode"] == "inline"


def test_file_mode_without_a_file_id_degrades_to_inline(monkeypatch):
    captured: dict = {}
    fake_transport(monkeypatch, lambda request: chat_ok(request, captured))

    result = subq.call_subq(KEY, corpus_dict(), "Build it.", "en", context_mode="file")

    assert result["context_mode"] == "inline"
    assert isinstance(captured["payload"]["messages"][1]["content"], str)


# ---------------------------------------------------------------------------
# End to end: route -> worker -> file mode -> telemetry
# ---------------------------------------------------------------------------


def test_lab_generation_in_file_mode_reports_context_and_cached_tokens(client, monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == CHAT_URL:
            return chat_ok(
                request,
                captured,
                usage={
                    "prompt_tokens": 2100,
                    "completion_tokens": 1800,
                    "prompt_tokens_details": {"cached_tokens": 1920},
                },
            )
        return file_upload_ok(request)

    fake_transport(monkeypatch, handler)

    created = upload_corpus(client, KEY)
    assert created.status_code == 201, created.text
    corpus = created.json()["corpus"]
    assert corpus["context_mode"] == "file"

    accepted = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": KEY},
    )
    assert accepted.status_code == 202, accepted.text

    polled = wait_for_lab(client, accepted.json()["lab"]["id"])
    assert polled["lab"]["status"] == "ready", polled
    generation_block = polled["lab"]["generation"]
    assert generation_block["context_mode"] == "file"
    assert generation_block["cached_tokens"] == 1920
    assert generation_block["input_tokens"] == 2100
    assert generation_block["output_tokens"] == 1800

    # The provider saw a file part, the section list and the request as text.
    user = captured["payload"]["messages"][1]["content"]
    assert user[0] == {"type": "file", "file_id": FILE_ID}
    assert "Sections (use these exact ids):" in user[1]["text"]
    assert "Build a nozzle lab." in user[1]["text"]

    # Nothing secret in the public lab payload.
    assert FILE_ID not in str(polled)
    assert KEY not in str(polled)


def test_cross_org_file_degrades_to_inline_with_a_reason(client, monkeypatch):
    fake_transport(monkeypatch, file_upload_ok)

    created = upload_corpus(client, KEY)
    corpus = created.json()["corpus"]
    assert corpus["file_owner"] == "visitor"

    monkeypatch.setattr(config, "read_subq_key", lambda: SERVER_KEY)
    captured: dict = {}

    def stub_call(api_key, stored_corpus, user_request, output_language, **kwargs):
        captured["api_key"] = api_key
        captured["context_mode"] = kwargs.get("context_mode")
        return {
            "content": lab_payload(corpus),
            "elapsed_ms": 5,
            "input_tokens": 10,
            "output_tokens": 20,
            "model_reported": "subq-savant-1.4",
        }

    monkeypatch.setattr(subq, "call_subq", stub_call)

    accepted = client.post(
        "/api/labs", json={"corpus_id": corpus["id"], "request": "Build a lab."}
    )
    assert accepted.status_code == 202, accepted.text
    polled = wait_for_lab(client, accepted.json()["lab"]["id"])

    assert polled["lab"]["status"] == "ready", polled
    assert captured["api_key"] == SERVER_KEY
    assert captured["context_mode"] == "inline"
    block = polled["lab"]["generation"]
    assert block["context_mode"] == "inline"
    assert block["context_mode_reason"] == "file_owned_by_visitor_key"


# ---------------------------------------------------------------------------
# Retention: the provider file is deleted with its corpus
# ---------------------------------------------------------------------------


def test_retention_purge_deletes_the_provider_file(client, monkeypatch):
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deleted.append(str(request.url))
            assert request.headers["authorization"] == f"Bearer {KEY}"
            return httpx.Response(200, json={"id": FILE_ID, "deleted": True})
        return file_upload_ok(request)

    fake_transport(monkeypatch, handler)

    created = upload_corpus(client, KEY)
    corpus_id = created.json()["corpus"]["id"]
    assert storage.get_corpus(corpus_id)["file_id"] == FILE_ID

    result = file_context.purge_corpus(corpus_id, visitor_key=KEY)

    assert result is not None
    assert result["provider_file"]["deleted"] is True
    assert deleted == [f"{config.SUBQ_FILES_URL}/{FILE_ID}"]
    assert storage.get_corpus(corpus_id) is None


def test_purge_reports_honestly_when_a_visitor_owned_file_has_no_key(client, monkeypatch):
    fake_transport(monkeypatch, file_upload_ok)

    created = upload_corpus(client, KEY)
    corpus = storage.get_corpus(created.json()["corpus"]["id"])
    assert corpus["file_owner"] == "visitor"

    outcome = file_context.delete_corpus_file(corpus)

    assert outcome == {"deleted": False, "reason": "file_owned_by_visitor_key_not_retained"}


def test_context_for_generation_matrix():
    file_corpus = {"context_mode": "file", "file_id": FILE_ID, "file_owner": "server"}
    visitor_corpus = {"context_mode": "file", "file_id": FILE_ID, "file_owner": "visitor"}

    assert file_context.context_for_generation(file_corpus, byok=False) == ("file", "")
    assert file_context.context_for_generation(visitor_corpus, byok=True) == ("file", "")
    assert file_context.context_for_generation(visitor_corpus, byok=False) == (
        "inline",
        "file_owned_by_visitor_key",
    )
    assert file_context.context_for_generation(file_corpus, byok=True) == (
        "inline",
        "file_owned_by_server_key",
    )
    assert file_context.context_for_generation(corpus_dict(), byok=False) == (
        "inline",
        "corpus_has_no_provider_file",
    )


def test_generation_facts_only_reports_measured_fields():
    facts = generation.generation_facts(
        {
            "elapsed_ms": 10,
            "model_reported": "subq-savant-1.4",
            "input_tokens": 5,
            "output_tokens": 6,
            "cached_tokens": None,
            "context_mode": "file",
        }
    )

    assert facts == {
        "model": "subq-savant-1.4",
        "provider": "subq",
        "elapsed_ms": 10,
        "context_mode": "file",
        "input_tokens": 5,
        "output_tokens": 6,
    }
