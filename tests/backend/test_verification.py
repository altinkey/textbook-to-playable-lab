"""Numeric self-check: compute_js in a hardened Node vm.

The claim this module tests is that a stored lab's numbers were reproduced
from the cited source, so the tests cover the three ways that claim can be
false and the ways the sandbox must refuse to be talked into running something
it should not:

* static rejection — a quote that is not in the cited section, an expected
  value the quote does not state, zero checks, a non-numeric field;
* numeric honesty — tolerance boundary, a value that is wrong, NaN/Infinity,
  oversized output, a compute_js that never returns;
* degradation — no Node on the host, a malformed compute_js, and the fact that
  a failed numeric check keeps the lab instead of destroying it.

Everything runs offline: the provider is stubbed and the only child process is
the local Node sandbox.
"""

from __future__ import annotations

import json
import time

import pytest

from app import storage, subq, verification
from app.errors import ApiError

from helpers import FIXTURE_COMPUTE_JS, FIXTURE_QUOTE, corpus_dict, fixture_checks, wait_for_lab
from test_model_output import lab_html
from test_telemetry import stub_result

KEY = "sk-test-not-a-real-key"


# ---------------------------------------------------------------------------
# Payload helpers
# ---------------------------------------------------------------------------


def numeric_payload(compute_js: str = FIXTURE_COMPUTE_JS, checks=None, **overrides) -> dict:
    payload = {
        "lab_title": "Compressible nozzle lab",
        "governing_equations": [{"latex": "M=1", "label": "Choked throat"}],
        "citations": [],
        "controls_schema": [
            {"id": "ratio", "type": "range", "label": "Pressure ratio", "min": 1, "max": 6}
        ],
        "compute_js": compute_js,
        "checks": fixture_checks() if checks is None else checks,
        "standalone_html": lab_html(),
    }
    payload.update(overrides)
    return payload


def one_check(
    expected: float = 0.528,
    *,
    quote: str = FIXTURE_QUOTE,
    section_id: str = "s-0001",
    page: int = 1,
    inputs: dict | None = None,
) -> dict:
    return {
        "inputs": inputs if inputs is not None else {"gamma": 1.4},
        "expected": {"critical_ratio": expected},
        "anchors": [{"section_id": section_id, "page": page, "quote": quote}],
    }


def stub_generation(monkeypatch, payload: dict) -> None:
    content = json.dumps(payload)
    monkeypatch.setattr(subq, "call_subq", lambda *args, **kwargs: stub_result(content))


def start(client, corpus):
    return client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": KEY},
    )


# ---------------------------------------------------------------------------
# Static validation: the number has to come from the cited section
# ---------------------------------------------------------------------------


def test_quote_that_is_not_in_the_cited_section_is_rejected():
    """A mislabelled quote is relocated when the text exists elsewhere, else dropped.

    Policy changed 2026-12-13: an unanchorable check must never cost the user the
    whole lab, so the check is dropped and the lab survives with fewer verifiable
    numbers (the UI badge then says the lab was not numerically checked).
    """
    corpus = corpus_dict()
    checks = [one_check(quote="A critical pressure ratio of 0.528 was stated elsewhere.")]

    out = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    assert out["checks"] == []
    assert verification.verify(out["compute_js"], out["checks"])["status"] == "not_run"


def test_expected_value_that_the_quote_does_not_state_is_rejected():
    """Unchanged outcome: the check is not evidence, so it is not kept."""
    corpus = corpus_dict()
    # A verbatim sentence from the section, but it contains no 0.528.
    checks = [
        one_check(
            quote="Compressible flow through a converging-diverging nozzle is governed by the isentropic relations"
        )
    ]

    out = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    assert out["checks"] == []


def test_zero_checks_is_a_generation_failure():
    corpus = corpus_dict()

    with pytest.raises(ApiError) as caught:
        verification.validate_output(FIXTURE_COMPUTE_JS, [], corpus)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.details["reason"] == "checks_missing"


def test_more_than_three_checks_is_rejected():
    corpus = corpus_dict()

    with pytest.raises(ApiError) as caught:
        verification.validate_output(FIXTURE_COMPUTE_JS, [one_check()] * 4, corpus)

    assert caught.value.details["reason"] == "check_too_many"
    assert caught.value.details["max_checks"] == 3


def test_non_numeric_expected_field_is_rejected():
    corpus = corpus_dict()
    checks = [one_check()]
    checks[0]["expected"]["critical_ratio"] = "0.528"

    with pytest.raises(ApiError) as caught:
        verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    assert caught.value.details["reason"] == "check_non_numeric"


def test_missing_or_impure_compute_js_is_rejected():
    corpus = corpus_dict()
    checks = [one_check()]

    with pytest.raises(ApiError) as caught:
        verification.validate_output(None, checks, corpus)
    assert caught.value.details["reason"] == "compute_js_missing"

    with pytest.raises(ApiError) as caught:
        verification.validate_output("(p) => { const vm = require('vm'); return { critical_ratio: 1 } }", checks, corpus)
    assert caught.value.details["reason"] == "compute_js_forbidden_token"

    with pytest.raises(ApiError) as caught:
        verification.validate_output("0.528", checks, corpus)
    assert caught.value.details["reason"] == "compute_js_not_function"


def test_a_well_formed_check_is_accepted_and_normalised():
    corpus = corpus_dict()
    checks = [one_check(quote="For air   with a specific heat ratio of 1.4 the critical pressure ratio is 0.528")]

    accepted = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    assert accepted["compute_js"] == FIXTURE_COMPUTE_JS
    assert accepted["checks"][0]["expected"] == {"critical_ratio": 0.528}
    # Whitespace is collapsed so the stored quote matches the source text.
    assert "air   with" not in accepted["checks"][0]["anchors"][0]["quote"]


def test_every_expected_value_needs_an_anchor_that_states_it():
    corpus = corpus_dict()
    checks = [one_check()]
    # The quote really does state 0.528; the second expectation is fabricated.
    checks[0]["expected"]["invented_value"] = 0.777

    out = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    # A fabricated companion value makes the check non-evidence: it is dropped
    # rather than failing the generation (policy change 2026-12-13).
    assert out["checks"] == []


def test_expected_values_may_be_spread_across_the_checks_anchors():
    corpus = corpus_dict()
    checks = [
        {
            "inputs": {"gamma": 1.4},
            "expected": {"gamma": 1.4, "critical_ratio": 0.528},
            "anchors": [
                {
                    "section_id": "s-0001",
                    "page": 1,
                    "quote": "For air with a specific heat ratio of 1.4",
                },
                {
                    "section_id": "s-0001",
                    "page": 1,
                    "quote": "the critical pressure ratio is 0.528",
                },
            ],
        }
    ]

    accepted = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)
    assert accepted["checks"][0]["expected"] == {"gamma": 1.4, "critical_ratio": 0.528}
    assert len(accepted["checks"][0]["anchors"]) == 2


def test_an_anchor_that_states_no_expected_value_is_skipped():
    corpus = corpus_dict()
    checks = [one_check()]
    checks[0]["anchors"].insert(
        0,
        {
            "section_id": "s-0001",
            "page": 1,
            "quote": "The mass flow is choked when the throat Mach number reaches one.",
        },
    )

    out = verification.validate_output(FIXTURE_COMPUTE_JS, checks, corpus)

    # The non-evidence anchor is dropped; the check survives on its other anchor.
    assert len(out["checks"]) == 1
    assert len(out["checks"][0]["anchors"]) == 1
    assert out["checks"][0]["expected"] == {"critical_ratio": 0.528}


def test_compute_js_over_the_prompt_budget_is_rejected():
    corpus = corpus_dict()
    code = "(p) => ({ critical_ratio: 0.528 })\n// " + "x" * verification.MAX_COMPUTE_JS_CHARS

    with pytest.raises(ApiError) as caught:
        verification.validate_output(code, [one_check()], corpus)

    assert caught.value.details["reason"] == "compute_js_too_long"
    assert caught.value.details["max_chars"] == verification.MAX_COMPUTE_JS_CHARS


# ---------------------------------------------------------------------------
# Sandbox execution: real Node, real numbers
# ---------------------------------------------------------------------------


def test_passing_check_is_recorded_with_its_numbers():
    block = verification.verify(FIXTURE_COMPUTE_JS, [one_check()])

    assert block["status"] == "passed"
    assert block["ran"] is True
    assert block["sandbox"] == "node-vm-ulimit"
    assert (block["checks"], block["passed"], block["failed"]) == (1, 1, 0)
    assert block["failures"] == []
    assert block["worst_rel_error"] == 0.0
    assert block["tolerance"] == {"relative": 0.02, "absolute": 1e-9}
    # The hardened limits are reported, not asserted in prose.
    assert block["limits"]["cpu_seconds"] == 3
    assert block["limits"]["code_generation"] == {"strings": False, "wasm": False}
    assert block["limits"]["per_eval_timeout_ms"] == 1500
    assert block["limits"]["wall_ceiling_ms"] == 5000


def test_two_percent_tolerance_boundary():
    at_limit = verification.verify(
        "(p) => ({ critical_ratio: p.x })",
        [{"inputs": {"x": 1.0199}, "expected": {"critical_ratio": 1.0}, "anchors": []}],
    )
    past_limit = verification.verify(
        "(p) => ({ critical_ratio: p.x })",
        [{"inputs": {"x": 1.0201}, "expected": {"critical_ratio": 1.0}, "anchors": []}],
    )

    assert at_limit["status"] == "passed", at_limit["failures"]
    assert past_limit["status"] == "failed"
    failure = past_limit["failures"][0]
    assert failure["name"] == "critical_ratio"
    assert failure["expected"] == 1.0
    assert failure["actual"] == pytest.approx(1.0201)
    assert failure["rel_error"] == pytest.approx(0.0201, rel=1e-3)


def test_nan_and_infinity_outputs_are_failed_not_stored():
    for code in ("(p) => ({ critical_ratio: 0 / 0 })", "(p) => ({ critical_ratio: 1 / 0 })"):
        block = verification.verify(code, [one_check()])

        assert block["status"] == "failed"
        assert block["checks"] == 1
        assert block["failed"] == 1
        assert block["failures"][0]["reason"] == "non_finite_output"
        assert block["failures"][0]["actual"] is None


def test_infinite_loop_compute_js_hits_the_sandbox_timeout():
    started = time.monotonic()
    block = verification.verify("(p) => { while (true) {} return { critical_ratio: 0.528 } }", [one_check()])
    elapsed = time.monotonic() - started

    assert block["status"] == "timeout"
    assert block["failures"][0]["reason"] == "timeout"
    assert elapsed < verification.WALL_CEILING_S + 1.0, f"verification overran its ceiling: {elapsed:.2f}s"


def test_wall_ceiling_is_enforced_across_checks():
    checks = [one_check(), one_check(), one_check()]

    block = verification.verify(
        "(p) => { while (true) {} return { critical_ratio: 0.528 } }",
        checks,
        wall_ceiling_s=0.5,
    )

    assert block["status"] == "timeout"
    reasons = {failure["reason"] for failure in block["failures"]}
    assert reasons <= {"timeout", "wall_ceiling"}
    assert block["failed"] == 3


def test_oversized_output_is_failed():
    code = (
        "(p) => { const out = {}; const pad = 'x'.repeat(30);"
        " for (let i = 0; i < 128; i++) { out['k' + pad + i] = 0.5; } return out; }"
    )

    block = verification.verify(code, [one_check()])

    assert block["status"] == "failed"
    assert block["failures"][0]["reason"] == "output_too_large"


def test_sandbox_has_no_require_process_or_timers():
    code = (
        "(p) => ({ critical_ratio: (typeof require === 'undefined'"
        " && typeof process === 'undefined' && typeof fetch === 'undefined'"
        " && typeof setTimeout === 'undefined') ? p.x : 0 })"
    )

    block = verification.verify(
        code,
        [{"inputs": {"x": 0.528}, "expected": {"critical_ratio": 0.528}, "anchors": []}],
    )

    assert block["status"] == "passed", block["failures"]


def test_math_is_frozen_and_tampering_is_recorded_as_a_failed_check():
    # ``Math`` is a frozen copy, so a strict-mode assignment inside compute_js
    # throws instead of silently changing the formula.
    block = verification.verify("(p) => { Math.sqrt = null; return { critical_ratio: 1 } }", [one_check()])

    assert block["status"] == "failed"
    assert block["failures"][0]["reason"] == "threw"
    assert block["checks"] == 1


def test_host_realm_constructor_vectors_cannot_reach_the_node_process():
    # Regression for the review finding: a host object handed into the vm
    # exposes the host realm's Function, which codeGeneration does not cover.
    # Math and the inputs are now built inside the guest, so every one of
    # these throws instead of returning a host value.
    vectors = [
        '(p) => ({ critical_ratio: Math.sqrt["con"+"structor"]("return pro"+"cess")().getuid() })',
        '(p) => ({ critical_ratio: Math.sqrt["con"+"structor"]("return pro"+"cess")().version.length })',
        '(p) => ({ critical_ratio: typeof Math.sqrt["con"+"structor"]("return globalThis")().fetch === "function" ? 1 : 0 })',
        '(p) => ({ critical_ratio: Function("return 1")() })',
        '(p) => { try { null.x; } catch (e) {'
        ' return { critical_ratio: e["con"+"structor"]["con"+"structor"]("return pro"+"cess")().getuid() }; }'
        ' return { critical_ratio: 0 }; }',
    ]

    for code in vectors:
        block = verification.verify(code, [one_check()])

        assert block["status"] == "failed", code
        failure = block["failures"][0]
        assert failure["reason"] == "threw", code
        # If a host value had leaked, the number would have been compared and
        # reported as out_of_tolerance with a concrete actual.
        assert failure["actual"] is None, code


def test_guest_math_and_json_inputs_still_compute():
    block = verification.verify(
        "(p) => ({ critical_ratio: Math.sqrt(p.x) / 10 })",
        [{"inputs": {"x": 27.8784}, "expected": {"critical_ratio": 0.528}, "anchors": []}],
    )

    assert block["status"] == "passed", block["failures"]
    assert block["limits"]["guest_built_intrinsics"] is True
    assert block["limits"]["input_transfer"] == "json_text"


def test_a_syntax_error_is_a_generation_failure():
    with pytest.raises(ApiError) as caught:
        verification.verify("(p) => { return { critical_ratio: 0.528 }", [one_check()])

    assert caught.value.code == "model_output_invalid"
    assert caught.value.details["reason"] == "syntax_error"


def test_missing_node_degrades_to_unavailable(monkeypatch):
    monkeypatch.setattr(verification, "resolve_node", lambda: None)

    block = verification.verify(FIXTURE_COMPUTE_JS, [one_check()])

    assert block["status"] == "unavailable"
    assert block["ran"] is False
    assert block["sandbox"] is None
    assert block["checks"] == 0
    assert "not available" in block["detail"]


# ---------------------------------------------------------------------------
# The stored lab: telemetry exposed, a numeric miss keeps the lab
# ---------------------------------------------------------------------------


def test_ready_lab_exposes_a_passing_numeric_check(client, corpus, monkeypatch):
    stub_generation(monkeypatch, numeric_payload())

    created = start(client, corpus)
    assert created.status_code == 202, created.text
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    assert lab["status"] == "ready"
    block = lab["verification"]
    assert block["status"] == "passed"
    assert block["checks"] == 1 and block["passed"] == 1
    assert block["sandbox"] == "node-vm-ulimit"
    assert "compute_js" in block["detail"]

    # The wrapper names what was checked and never claims a bare "verified".
    page = client.get(f"/lab/{lab['id']}").text
    assert "Numeric check: compute_js reproduced 1 of 1 cited values within 2%" in page
    assert "verified" not in page.lower()


def test_a_failing_numeric_check_keeps_the_lab_and_records_the_error(client, corpus, monkeypatch):
    code = "(p) => ({ critical_ratio: 0.4 })"
    stub_generation(monkeypatch, numeric_payload(compute_js=code))

    created = start(client, corpus)
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    assert lab["status"] == "ready", lab.get("error")
    block = lab["verification"]
    assert block["status"] == "failed"
    assert (block["passed"], block["failed"]) == (0, 1)
    failure = block["failures"][0]
    assert failure["name"] == "critical_ratio"
    assert failure["expected"] == 0.528
    assert failure["actual"] == 0.4
    assert failure["rel_error"] == pytest.approx(0.242424, rel=1e-4)
    assert "unproven" in block["detail"]


def test_unavailable_node_still_returns_a_lab(client, corpus, monkeypatch):
    monkeypatch.setattr(verification, "resolve_node", lambda: None)
    stub_generation(monkeypatch, numeric_payload())

    created = start(client, corpus)
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    assert lab["status"] == "ready"
    assert lab["verification"]["status"] == "unavailable"


def test_unverifiable_quote_keeps_the_lab_and_reports_not_run(client, corpus, monkeypatch):
    """An unanchorable quote no longer fails generation (policy 2026-12-13)."""
    payload = numeric_payload(checks=[one_check(quote="The book states 0.528 percent somewhere.")])
    stub_generation(monkeypatch, payload)

    created = start(client, corpus)
    body = wait_for_lab(client, created.json()["lab"]["id"])

    assert body["lab"]["status"] == "ready"
    assert body["lab"]["verification"]["status"] == "not_run"
    assert body["lab"]["verification"]["checks"] == 0


def test_malformed_compute_js_keeps_the_lab_and_reports_not_run(client, corpus, monkeypatch):
    """A model typo in the numeric check must not cost the visitor the lab."""
    stub_generation(monkeypatch, numeric_payload(compute_js="(p) => { return { critical_ratio: 0.528 }"))

    created = start(client, corpus)
    body = wait_for_lab(client, created.json()["lab"]["id"])
    lab = body["lab"]

    assert lab["status"] == "ready", body
    assert lab["verification"]["status"] == "not_run"
    assert lab["verification"]["ran"] is False
    assert "numeric_check_unavailable" in lab["generation"]["degraded"]
    assert lab["generation"]["numeric_reason"] == "syntax_error"
    # The visitor still gets a complete lab page.
    assert lab["html_bytes"] >= 1_500

    frame = client.get(f"/lab/{lab['id']}/frame")
    assert frame.status_code == 200
    assert "<canvas" in frame.text


def test_gallery_row_carries_the_numeric_check_status(client, corpus, monkeypatch):
    stub_generation(monkeypatch, numeric_payload(compute_js="(p) => ({ critical_ratio: 0.4 })"))

    created = start(client, corpus)
    wait_for_lab(client, created.json()["lab"]["id"])

    entry = client.get("/api/labs").json()["labs"][0]
    assert entry["verification_status"] == "failed"
    assert "verification" not in entry


def test_a_lab_stored_before_verification_existed_reports_not_run(client, corpus, monkeypatch):
    stub_generation(monkeypatch, numeric_payload())

    created = start(client, corpus)
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    # Simulate a row written by an older schema (empty column).
    from app import config
    import sqlite3

    conn = sqlite3.connect(str(config.DB_PATH))
    try:
        conn.execute("UPDATE labs SET verification_json = '' WHERE id = ?", (lab["id"],))
        conn.commit()
    finally:
        conn.close()

    stored = storage.get_lab(lab["id"])
    assert stored["verification"]["status"] == "not_run"
    assert stored["verification"]["ran"] is False

    record = client.get(f"/api/labs/{lab['id']}").json()["lab"]
    assert record["verification"]["status"] == "not_run"
