"""Generation telemetry.

Two properties are asserted: the provider's own usage numbers are read from the
one documented place (`usage.prompt_tokens_details.cached_tokens`), and a field
the provider did not report is *omitted* from the stored lab record instead of
being filled with a guessed value or a null placeholder.

No test opens a network socket: the provider is a `MockTransport` shim and the
route-level tests stub `subq.call_subq`.
"""

from __future__ import annotations

import json
import types

import httpx

from app import subq

from helpers import FIXTURE_COMPUTE_JS, corpus_dict, fixture_checks, wait_for_lab
from test_model_output import lab_html

KEY = "sk-test-not-a-real-key"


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


def chat_response(content: str, usage: dict | None = None) -> httpx.Response:
    body = {
        "model": "subq-savant-1.4",
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def stub_result(content: str, **extra) -> dict:
    base = {
        "content": content,
        "elapsed_ms": 1234,
        "input_tokens": 100,
        "output_tokens": 200,
        "cached_tokens": None,
        "model_reported": "subq-savant-1.4",
    }
    base.update(extra)
    return base


def stub_payload() -> str:
    return json.dumps(
        {
            "lab_title": "Compressible nozzle lab",
            "governing_equations": [{"latex": "M=1", "label": "Choked throat"}],
            "citations": [],
            "controls_schema": [
                {"id": "ratio", "type": "range", "label": "Pressure ratio", "min": 1, "max": 6}
            ],
            "compute_js": FIXTURE_COMPUTE_JS,
            "checks": fixture_checks(),
            "standalone_html": lab_html(),
        }
    )


# ---------------------------------------------------------------------------
# Provider layer
# ---------------------------------------------------------------------------


def test_cached_tokens_are_read_from_prompt_tokens_details(monkeypatch):
    fake_transport(
        monkeypatch,
        lambda request: chat_response(
            '{"lab_title": "x"}',
            usage={
                "prompt_tokens": 1513,
                "completion_tokens": 6562,
                "prompt_tokens_details": {"cached_tokens": 1024},
            },
        ),
    )

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert result["input_tokens"] == 1513
    assert result["output_tokens"] == 6562
    assert result["cached_tokens"] == 1024
    assert result["model_reported"] == "subq-savant-1.4"
    assert isinstance(result["elapsed_ms"], int)


def test_absent_prompt_token_details_leave_cached_tokens_unmeasured(monkeypatch):
    fake_transport(
        monkeypatch,
        lambda request: chat_response(
            '{"lab_title": "x"}', usage={"prompt_tokens": 11, "completion_tokens": 22}
        ),
    )

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert result["cached_tokens"] is None


def test_non_integer_usage_values_are_not_reported_as_numbers(monkeypatch):
    fake_transport(
        monkeypatch,
        lambda request: chat_response(
            '{"lab_title": "x"}',
            usage={"prompt_tokens": "n/a", "completion_tokens": True},
        ),
    )

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert result["input_tokens"] is None
    assert result["output_tokens"] is None


# ---------------------------------------------------------------------------
# Route layer: stored lab + single-request response
# ---------------------------------------------------------------------------


def test_generation_block_reaches_the_creation_response_and_the_stored_lab(
    client, corpus, monkeypatch
):
    monkeypatch.setattr(
        subq,
        "call_subq",
        lambda *args, **kwargs: stub_result(stub_payload(), cached_tokens=768),
    )

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": "sk-test"},
    )

    assert created.status_code == 202, created.text
    lab_id = created.json()["lab"]["id"]
    assert created.json()["lab"]["status"] == "pending"

    polled = wait_for_lab(client, lab_id)
    assert polled["lab"]["status"] == "ready"
    lab = polled["lab"]
    generation = lab["generation"]
    # Everything the UI telemetry bar needs, without a second request. The
    # provider-reported keys are exact; local render facts sit on top, so
    # the assertion is over the telemetry subset rather than whole-dict equality.
    telemetry = {key: generation[key] for key in (
        "model",
        "provider",
        "elapsed_ms",
        "context_mode",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
    )}
    assert telemetry == {
        "model": "subq-savant-1.4",
        "provider": "subq",
        "elapsed_ms": 1234,
        "context_mode": "inline",
        "input_tokens": 100,
        "output_tokens": 200,
        "cached_tokens": 768,
    }
    # Local render facts: this stub has no summary, no series and a
    # document without a canvas, so the server skeleton rendered the page.
    assert generation["render_source"] == "template"
    assert generation["series_source"] == "fallback"
    assert generation["template_version"]
    assert "canvas_missing" in generation["render_reasons"]
    assert lab["citation_count"] == 0
    assert lab["equation_count"] == 1

    fetched = client.get(f"/api/labs/{lab_id}")
    assert fetched.status_code == 200, fetched.text
    stored = fetched.json()["lab"]
    assert stored["generation"] == generation
    assert stored["citation_count"] == 0
    assert stored["equation_count"] == 1


def test_unreported_telemetry_fields_are_omitted_not_nulled(client, corpus, monkeypatch):
    monkeypatch.setattr(
        subq,
        "call_subq",
        lambda *args, **kwargs: stub_result(
            stub_payload(), input_tokens=None, output_tokens=None, cached_tokens=None
        ),
    )

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": "sk-test"},
    )

    assert created.status_code == 202, created.text
    generation = wait_for_lab(client, created.json()["lab"]["id"])["lab"]["generation"]
    assert generation["model"] == "subq-savant-1.4"
    assert generation["elapsed_ms"] == 1234
    for absent in ("input_tokens", "output_tokens", "cached_tokens"):
        assert absent not in generation
    assert "null" not in json.dumps(generation)


def test_demo_generation_reports_no_invented_usage(client, corpus):
    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Lab one.", "demo": True},
    )

    assert created.status_code == 201, created.text
    generation = created.json()["lab"]["generation"]
    assert generation == {"model": "demo-fixture", "provider": "demo", "elapsed_ms": 0}


def test_gallery_row_carries_model_and_latency_but_no_token_counts(client, corpus, monkeypatch):
    monkeypatch.setattr(
        subq,
        "call_subq",
        lambda *args, **kwargs: stub_result(stub_payload(), cached_tokens=10),
    )
    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": "sk-test"},
    )
    wait_for_lab(client, created.json()["lab"]["id"])

    entry = client.get("/api/labs").json()["labs"][0]

    assert entry["model"] == "subq-savant-1.4"
    assert entry["elapsed_ms"] == 1234
    assert not {"input_tokens", "output_tokens", "cached_tokens"} & set(entry)
