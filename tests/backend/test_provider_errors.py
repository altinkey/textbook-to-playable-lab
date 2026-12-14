"""Provider error mapping with a fake transport.

No network, no SubQ key, no billed call: ``subq.httpx`` is replaced with a shim
whose ``Client`` builds a real ``httpx.Client`` on an ``httpx.MockTransport``,
so the production code path (including httpx exception classes) is exercised
exactly as it would be against the live provider.
"""

from __future__ import annotations

import json
import types

import httpx
import pytest

from app import subq
from app.errors import ApiError

from helpers import corpus_dict, error_of, wait_for_lab

KEY = "sk-test-sentinel-not-a-real-key"


def fake_transport(monkeypatch, handler) -> list[httpx.Request]:
    """Route every ``subq`` request through ``handler``; return the call log."""
    calls: list[httpx.Request] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    def factory(*_args, **_kwargs) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(recording_handler))

    shim = types.SimpleNamespace(
        Client=factory,
        Timeout=httpx.Timeout,
        TimeoutException=httpx.TimeoutException,
        HTTPError=httpx.HTTPError,
    )
    monkeypatch.setattr(subq, "httpx", shim)
    return calls


def chat_response(content: str, *, status: int = 200, usage: dict | None = None) -> httpx.Response:
    body = {
        "model": "subq-savant-1.4",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(status, json=body)


def test_upstream_429_maps_to_upstream_rate_limited(monkeypatch):
    fake_transport(
        monkeypatch,
        lambda request: httpx.Response(429, json={"error": {"message": "quota"}}),
    )

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "upstream_rate_limited"
    assert caught.value.status == 429
    assert caught.value.retryable is True
    assert caught.value.details == {"upstream_status": 429}


def test_socket_timeout_maps_to_upstream_timeout(monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("read timed out", request=request)

    fake_transport(monkeypatch, handler)

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "upstream_timeout"
    assert caught.value.status == 504
    assert caught.value.retryable is True


def test_connection_drop_maps_to_upstream_error(monkeypatch):
    def handler(request):
        raise httpx.RemoteProtocolError("server disconnected", request=request)

    fake_transport(monkeypatch, handler)

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "upstream_error"
    assert caught.value.status == 502
    assert caught.value.retryable is True
    assert caught.value.details == {"reason": "RemoteProtocolError"}


def test_connection_refused_maps_to_upstream_error(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    fake_transport(monkeypatch, handler)

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "upstream_error"
    assert caught.value.status == 502
    assert caught.value.details["reason"] == "ConnectError"


def test_non_json_http_body_is_an_upstream_error(monkeypatch):
    """A broken HTTP response is a transport failure, not a model failure."""
    fake_transport(monkeypatch, lambda request: httpx.Response(200, text="<html>gateway</html>"))

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "upstream_error"
    assert caught.value.status == 502


def test_model_content_that_is_not_json_is_model_output_invalid(monkeypatch):
    """The envelope is fine; the model's own output is not JSON."""
    fake_transport(monkeypatch, lambda request: chat_response("Sure! Here is your lab: ..."))

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")
    with pytest.raises(ApiError) as caught:
        subq.parse_and_validate(result["content"], corpus_dict())

    assert caught.value.code == "model_output_invalid"
    assert caught.value.status == 422


def test_empty_model_content_is_model_output_invalid(monkeypatch):
    fake_transport(monkeypatch, lambda request: chat_response("   "))

    with pytest.raises(ApiError) as caught:
        subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert caught.value.code == "model_output_invalid"
    assert caught.value.status == 422
    assert caught.value.details["finish_reason"] == "stop"


def test_success_passes_usage_through_and_sends_the_key_only_in_the_header(monkeypatch):
    content = '{"lab_title": "x"}'
    calls = fake_transport(
        monkeypatch,
        lambda request: chat_response(
            content, usage={"prompt_tokens": 11, "completion_tokens": 22}
        ),
    )

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert result["content"] == content
    assert result["input_tokens"] == 11
    assert result["output_tokens"] == 22
    assert isinstance(result["elapsed_ms"], int)
    assert len(calls) == 1
    request = calls[0]
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode("utf-8")
    assert request.url == httpx.URL("https://api.subq.ai/v1/chat/completions")
    body = json_body(request)
    assert body["temperature"] == 1
    assert body["model"] == "subq-savant-1.4"


def json_body(request: httpx.Request) -> dict:
    import json

    return json.loads(request.content.decode("utf-8"))


def test_missing_usage_reports_null_tokens(monkeypatch):
    fake_transport(monkeypatch, lambda request: chat_response('{"lab_title": "x"}'))

    result = subq.call_subq(KEY, corpus_dict(), "Build a lab.", "en")

    assert result["input_tokens"] is None
    assert result["output_tokens"] is None


def start_generation(client, corpus, *, key: str | None = KEY) -> str:
    """POST a live generation and return its id.

    The route must hand off immediately with ``202`` and a
    ``status_url``; the generation itself is settled by the background worker.
    """
    body = {"corpus_id": corpus["id"], "request": "Build a lab."}
    if key is not None:
        body["api_key"] = key
    response = client.post("/api/labs", json=body)
    assert response.status_code == 202, response.text
    lab = response.json()["lab"]
    assert lab["status"] == "pending"
    assert lab["status_url"] == f"/api/labs/{lab['id']}"
    return lab["id"]


def test_polled_upstream_429_is_reported_as_upstream_rate_limited(client, corpus, monkeypatch):
    fake_transport(
        monkeypatch,
        lambda request: httpx.Response(429, json={"error": {"message": "quota"}}),
    )

    lab_id = start_generation(client, corpus)
    body = wait_for_lab(client, lab_id)

    assert body["lab"]["status"] == "failed"
    error = body["error"]
    assert error["code"] == "upstream_rate_limited"
    assert error["retryable"] is True
    assert KEY not in json.dumps(body)


def test_polled_timeout_is_reported_as_upstream_timeout(client, corpus, monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("read timed out", request=request)

    fake_transport(monkeypatch, handler)

    lab_id = start_generation(client, corpus)
    body = wait_for_lab(client, lab_id)

    assert body["lab"]["status"] == "failed"
    assert body["error"]["code"] == "upstream_timeout"
    assert body["error"]["retryable"] is True


def test_polled_connection_drop_is_reported_as_upstream_error(client, corpus, monkeypatch):
    def handler(request):
        raise httpx.RemoteProtocolError("peer closed connection", request=request)

    fake_transport(monkeypatch, handler)

    lab_id = start_generation(client, corpus)
    body = wait_for_lab(client, lab_id)

    assert body["lab"]["status"] == "failed"
    error = body["error"]
    assert error["code"] == "upstream_error"
    assert error["details"] == {"reason": "RemoteProtocolError"}
    assert KEY not in json.dumps(body)


def test_polled_invalid_model_json_degrades_to_safe_skeleton(client, corpus, monkeypatch):
    fake_transport(monkeypatch, lambda request: chat_response("not json at all"))

    lab_id = start_generation(client, corpus)
    body = wait_for_lab(client, lab_id)

    assert body["lab"]["status"] == "ready"
    assert body["lab"]["generation"]["salvage"] == "safe_skeleton"
    assert body["lab"]["generation"]["series_source"] == "fallback"


def test_no_configured_key_is_a_400_upstream_error_without_a_provider_call(client, corpus, monkeypatch):
    calls = fake_transport(monkeypatch, lambda request: chat_response("{}"))

    response = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a lab."},
    )

    assert response.status_code == 400, response.text
    error = error_of(response)
    assert error["code"] == "upstream_error"
    assert error["field"] == "api_key"
    assert error["details"] == {"demo_available": True}
    assert calls == [], "no provider call may be attempted without a key"
    # A refused request must not leave a lab behind to poll.
    assert client.get("/api/labs").json()["pagination"]["total"] == 0


def test_session_wide_network_guard_is_active(no_network):
    """The suite cannot silently start depending on a live network."""
    import socket

    with pytest.raises(AssertionError, match="network access attempted"):
        socket.create_connection(("203.0.113.1", 443), timeout=0.01)

    with pytest.raises(AssertionError, match="network access attempted"):
        socket.socket().connect(("203.0.113.1", 443))
