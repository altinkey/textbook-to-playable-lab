"""Malformed JSON and request-aware fallback regressions."""

from __future__ import annotations

import json

from app import lab_template, subq, verification

from helpers import corpus_dict, wait_for_lab
from test_telemetry import stub_result
from test_provider_errors import chat_response, fake_transport, json_body

KEY = "«redacted:sk-…»"


def repairable_payload() -> dict:
    return {
        "lab_title": "Pressure lab",
        "summary": "Explore how pressure changes with depth in a fluid.",
        "params": [{"key": "depth", "label": "Depth", "min": 0, "max": 10, "step": 1, "default": 5, "unit": "m"}],
        "series_js": "(params) => ({x:[0, params.depth, 10], y:[0, params.depth * 2, 20]})",
        "governing_equations": [],
        "citations": [],
    }


def test_realistic_three_control_page_keeps_lesson_equation_and_source():
    params = [
        {"key": "time", "label": "Time span", "min": 0, "max": 10, "step": 1, "default": 5, "unit": "s"},
        {"key": "mass", "label": "Mass", "min": 1, "max": 5, "step": 0.1, "default": 2, "unit": "kg"},
        {"key": "damping", "label": "Damping", "min": 0, "max": 4, "step": 0.1, "default": 1, "unit": "N s/m"},
    ]
    result = lab_template.build_lab(
        title="Damped oscillator",
        summary=" ".join(["Displacement over time decays as damping removes energy from the oscillator."] * 12),
        params=params,
        series_js="(p) => ({x:[0,1,2], y:[0,1,0]})",
        x_label="Time (s)",
        y_label="Displacement (m)",
        x_param="time",
        equations=[{"latex": "x(t)=A e^{-bt} cos(ωt)", "label": "Damped motion"}],
        citations=[{"section_id": "s-0001", "page": 1, "quote": "A verified source sentence."}],
    )
    assert result["bytes"] <= lab_template.MAX_BYTES
    assert result["gate_ok"]
    assert "Displacement over time" in result["html"]
    assert "Damped motion" in result["html"]
    assert "A verified source sentence." in result["html"]
def test_compact_retry_payload_omits_checks_and_optional_fields(monkeypatch):
    calls = fake_transport(monkeypatch, lambda request: chat_response(json.dumps(repairable_payload())))
    subq.call_subq("test-key", corpus_dict(), "Build a pressure lab.", "en", repair=True)
    body = json_body(calls[0])
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["required"] == ["lab_title", "summary", "params", "series_js", "governing_equations", "citations"]
    assert "checks" not in schema["properties"]
    assert "standalone_html" not in schema["properties"]
def test_truncated_json_is_salvaged_before_provider_retry(client, corpus, monkeypatch):
    content = json.dumps(repairable_payload())[:-1]
    calls: list[bool] = []

    def provider(*args, **kwargs):
        calls.append(bool(kwargs.get("repair")))
        return stub_result(content)

    monkeypatch.setattr(subq, "call_subq", provider)
    created = client.post("/api/labs", json={"corpus_id": corpus["id"], "request": "Build a pressure lab.", "api_key": KEY})
    body = wait_for_lab(client, created.json()["lab"]["id"])

    assert body["lab"]["status"] == "ready", body
    assert body["lab"]["generation"]["salvage"] == "truncated_json"
    assert calls == [False]


def test_unsalvageable_json_uses_one_compact_retry(client, corpus, monkeypatch):
    responses = [
        stub_result('{"lab_title":"Pressure lab","summary":"broken",'),
        stub_result(json.dumps(repairable_payload())),
    ]
    calls: list[bool] = []

    def provider(*args, **kwargs):
        calls.append(bool(kwargs.get("repair")))
        return responses.pop(0)

    monkeypatch.setattr(subq, "call_subq", provider)
    created = client.post("/api/labs", json={"corpus_id": corpus["id"], "request": "Build a pressure lab.", "api_key": KEY})
    body = wait_for_lab(client, created.json()["lab"]["id"])

    assert body["lab"]["status"] == "ready", body
    assert body["lab"]["generation"]["salvage"] == "compact_retry"
    assert calls == [False, True]


def test_both_malformed_replies_still_ship_safe_skeleton(client, corpus, monkeypatch):
    responses = [
        stub_result("[1, 2, 3]"),
        stub_result("not-json"),
    ]

    monkeypatch.setattr(subq, "call_subq", lambda *args, **kwargs: responses.pop(0))
    created = client.post("/api/labs", json={"corpus_id": corpus["id"], "request": "Build a pressure lab.", "api_key": KEY})
    body = wait_for_lab(client, created.json()["lab"]["id"])

    assert body["lab"]["status"] == "ready", body
    assert body["lab"]["generation"]["salvage"] == "safe_skeleton"
    assert body["lab"]["generation"]["series_source"] == "fallback"


def _bad_series_payload(title: str, summary: str, params: list[dict]) -> dict:
    return {
        "lab_title": title,
        "summary": summary,
        "params": params,
        "series_js": "(params) => ({x: [], y: []})",
        "x_label": "Central mass M",
        "y_label": "Orbital speed v",
        "governing_equations": [],
        "citations": [],
    }


def test_orbit_bad_series_falls_back_to_decreasing_speed_over_radius():
    params = [
        {"key": "mass", "label": "Central mass", "min": 1, "max": 10, "step": 1, "default": 5},
        {"key": "radius", "label": "Orbital radius", "min": 1, "max": 10, "step": 1, "default": 5},
    ]
    parsed = subq.parse_and_validate(json.dumps(_bad_series_payload("Satellite orbit", "Plot orbital speed versus radius for a satellite.", params)), corpus_dict())
    parsed = subq.apply_series_verdict(parsed, {"status": "rejected", "reason": "empty_arrays"})
    assert parsed["x_param"] == "radius"
    assert parsed["x_label"] == "Orbital radius (m)"
    out = verification._run_once(verification.resolve_node(), parsed["fallback_series_js"], {"radius": 1, "mass": 5}, 1.0, mode="series")
    assert out["ok"], out
    assert out["series"]["xmin"] < out["series"]["xmax"]
    assert out["series"]["ymin"] < out["series"]["ymax"]
    assert "Math.sqrt" in parsed["fallback_series_js"] and "q" in parsed["fallback_series_js"]


def test_valid_but_mismatched_orbit_series_is_not_shipped():
    params = [
        {"key": "mass", "label": "Central mass", "min": 1, "max": 10, "step": 1, "default": 5},
        {"key": "radius", "label": "Orbital radius", "min": 1, "max": 10, "step": 1, "default": 5},
    ]
    payload = _bad_series_payload("Satellite orbit", "Plot orbital speed versus radius for a satellite.", params)
    payload["series_js"] = "(params) => ({x:[1,2,3], y:[1,2,3]})"
    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())
    report = verification.series_sanity(parsed["series_js"], verification.series_param_sets(parsed["params"]))
    parsed = subq.apply_series_verdict(parsed, report)
    assert parsed["series_source"] == "fallback"
    assert parsed["series_report"]["reason"] == "request_mismatch"
    assert "Orbital radius (m)" in parsed["html"]
