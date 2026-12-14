"""Server-owned lab skeleton, acceptance gate and series sanity.

The systemic fix under test: the model supplies *content*, the server owns the
*page*. Nothing here opens a socket or calls the provider - the gate is static
analysis, the series check runs in the hardened Node vm, and the end-to-end cases
drive the route with a stubbed ``subq.call_subq``.
"""

from __future__ import annotations

import json

import pytest

from app import lab_template, subq, verification

from helpers import (
    FIXTURE_COMPUTE_JS,
    FIXTURE_QUOTE,
    corpus_dict,
    fixture_checks,
    wait_for_lab,
)

GOOD_SERIES = """(p) => {
  var x = [], y = [], i, t;
  for (i = 0; i < 80; i++) {
    t = i / 10;
    x.push(t);
    y.push(p.mass * Math.cos(p.damping * t) * Math.exp(-0.05 * t));
  }
  return { x: x, y: y };
}"""

SUMMARY = (
    "A mass on a spring oscillates and its amplitude decays with time. "
    "The plot shows displacement against time for the chosen mass and damping. "
    "Increase the damping to watch the oscillations die away faster."
)

STUB_HTML = (
    "<!DOCTYPE html><html><body><h1>Lab</h1><p>Loading</p>"
    "<script>var x = 1;</script></body></html>"
)


def v2_payload(**overrides) -> dict:
    payload = {
        "lab_title": "Damped oscillator",
        "summary": SUMMARY,
        "params": [
            {"key": "mass", "label": "Mass", "min": 0.5, "max": 5, "step": 0.1, "default": 2, "unit": "kg"},
            {"key": "damping", "label": "Damping", "min": 0.5, "max": 3, "step": 0.1, "default": 1, "unit": "1/s"},
        ],
        "series_js": GOOD_SERIES,
        "x_label": "time (s)",
        "y_label": "displacement (m)",
        "governing_equations": [{"latex": "m x'' + b x' + k x = 0", "label": "Damped oscillator"}],
        "citations": [{"section_id": "s-0001", "page": 1, "quote": FIXTURE_QUOTE}],
        "compute_js": FIXTURE_COMPUTE_JS,
        "checks": fixture_checks(),
    }
    payload.update(overrides)
    return payload


def params(count: int) -> list[dict]:
    base = [
        {"key": "mass", "label": "Mass", "min": 0.5, "max": 5, "step": 0.1, "default": 2, "unit": "kg"},
        {"key": "damping", "label": "Damping", "min": 0.5, "max": 3, "step": 0.1, "default": 1, "unit": "1/s"},
        {"key": "stiffness", "label": "Stiffness", "min": 1, "max": 20, "step": 0.5, "default": 5, "unit": "N/m"},
    ]
    return base[:count]


# ---------------------------------------------------------------------------
# The skeleton and the gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2, 3])
def test_skeleton_renders_and_passes_the_gate_for_every_param_count(count):
    document = lab_template.render_lab(
        title="Damped oscillator",
        summary=SUMMARY,
        params=params(count),
        series_js=GOOD_SERIES,
        x_label="time (s)",
        y_label="displacement (m)",
        equations=[{"latex": "x'' + 2b x' + w^2 x = 0", "label": "Motion"}],
        citations=[
            {"section_id": "s-0001", "page": 1, "quote": FIXTURE_QUOTE},
            {"section_id": "s-0002", "page": 2, "quote": "Thrust rises with mass flow and exit velocity."},
        ],
    )

    verdict = lab_template.accept_lab(document, {"source": "template"})

    assert verdict["ok"], verdict["reasons"]
    assert verdict["checks"] == {
        "doctype": True,
        "canvas": True,
        "control": True,
        "script": True,
        "draws": True,
        "urls_clean": True,
    }
    assert len(document.encode()) >= lab_template.MIN_BYTES
    assert len(document.encode()) <= lab_template.MAX_BYTES
    assert document.count('type="range"') == count
    assert '<canvas id="plot" width="640" height="320"' in document
    # The plot is drawn on load, before any interaction.
    assert "\ndraw();\n" in document
    assert "addEventListener('input', draw)" in document


def test_gate_rejects_each_structural_defect():
    good = lab_template.render_lab(
        title="T", summary=SUMMARY, params=params(1), series_js=GOOD_SERIES
    )
    assert lab_template.accept_lab(good, {"source": "template"})["ok"]

    no_doctype = good.replace("<!DOCTYPE html>", "")
    assert "doctype_missing" in lab_template.accept_lab(no_doctype, {"source": "template"})["reasons"]

    unsized = good.replace('width="640"', "").replace('height="320"', "")
    assert "canvas_dims_missing" in lab_template.accept_lab(unsized, {"source": "template"})["reasons"]

    no_control = good.replace('type="range"', 'type="text"')
    assert "control_missing" in lab_template.accept_lab(no_control, {"source": "template"})["reasons"]

    no_script = good.split("<script>")[0] + "</body></html>"
    assert "script_missing" in lab_template.accept_lab(no_script, {"source": "template"})["reasons"]

    no_draw = good.replace("\ndraw();\n", "\n")
    assert "draw_missing" in lab_template.accept_lab(no_draw, {"source": "template"})["reasons"]

    short = good[:1400]
    assert "too_small" in lab_template.accept_lab(short, {"source": "template"})["reasons"]

    external = good.replace("</head>", '<script src="https://cdn.example.com/x.js"></script></head>')
    assert "external_url" in lab_template.accept_lab(external, {"source": "model_html"})["reasons"]

    jsurl = good.replace("</head>", '<a href="javascript:alert(1)">x</a></head>')
    assert "javascript_url" in lab_template.accept_lab(jsurl, {"source": "model_html"})["reasons"]


def test_template_text_stays_inside_the_gate_byte_budget():
    """A long lesson is trimmed, and the trimmed page is still a valid lab."""
    document = lab_template.render_lab(
        title="Very long lesson",
        summary="Sentence about the oscillator and its decay. " * 120,
        params=params(3),
        series_js=GOOD_SERIES,
        equations=[{"latex": "x" * 180, "label": "y" * 180} for _ in range(4)],
        citations=[
            {"section_id": "s-0001", "page": 1, "quote": "q" * 240} for _ in range(4)
        ],
    )

    assert len(document.encode()) <= lab_template.MAX_BYTES
    assert lab_template.accept_lab(document, {"source": "template"})["ok"]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_the_assembled_page_can_never_overflow_the_gate(count):
    """Adversarial-but-possible content: the template path returns a lab, not an error.

    Every field is at its worst (a title and labels made of quotes and markup,
    a summary at its cap, four maximum blocks, a verbose sampling function).
    ``build_lab`` must budget it into a page that passes its own gate.
    """
    evil = '"<>&' * 60
    hostile = [
        {"key": f"k{index}", "label": evil, "min": -1, "max": 1, "step": 0.01, "default": 0, "unit": evil}
        for index in range(count)
    ]
    result = lab_template.build_lab(
        title=evil,
        summary=("Sentence about the decaying oscillator. " * 90),
        params=hostile,
        series_js=verbose_series(),
        equations=[{"latex": evil, "label": evil} for _ in range(4)],
        citations=[{"section_id": "s-0001", "page": 1, "quote": evil} for _ in range(4)],
    )

    assert result["bytes"] <= lab_template.MAX_BYTES
    assert result["gate_ok"], result["reasons"]
    verdict = lab_template.accept_lab(result["html"], {"source": "template"})
    assert verdict["ok"], verdict["reasons"]
    # The page still has its plot and its control.
    assert '<canvas id="plot" width="640" height="320"' in result["html"]
    assert 'type="range"' in result["html"]
    assert "\ndraw();\n" in result["html"]


def verbose_series(series_padding: int = 30) -> str:
    """A realistic verbose sampling function: valid, under the 2,400-char cap.

    Comment-laden replies like this are why the size budget exists: the function
    is perfectly usable but does not fit in an 8,000-byte page next to a
    prompt-sized lesson.
    """
    comment = "  // sample the damped response for the selected mass and damping\n"
    body = (
        "  var x = [], y = [], i, t;\n"
        "  for (i = 0; i < 60; i++) { t = i / 6; x.push(t);\n"
        "    y.push(p.mass * Math.cos(p.damping * t) * Math.exp(-0.05 * t)); }\n"
        "  return { x: x, y: y };\n"
    )
    code = "(p) => {\n" + comment * series_padding + body + "}"
    assert len(code) <= verification.MAX_SERIES_JS_CHARS
    return code


def test_an_oversized_model_series_is_budgeted_out_not_failed():
    payload = v2_payload(summary=(SUMMARY + " ") * 5, series_js=verbose_series())
    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())

    assert parsed["render_source"] == "template"
    assert parsed["series_source"] == "fallback"
    assert "series_too_large" in parsed["render_reasons"]
    assert "series_too_large" in parsed["degraded"]
    document = parsed["html"]
    assert len(document.encode()) <= lab_template.MAX_BYTES
    assert lab_template.accept_lab(document, {"source": "template"})["ok"]
    # The lesson itself is still there.
    assert "Damped oscillator" in document


def test_a_budgeted_out_series_is_not_relabelled_by_a_passing_sanity_report():
    payload = v2_payload(summary=(SUMMARY + " ") * 5, series_js=verbose_series())
    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())
    parsed = subq.apply_series_verdict(parsed, {"status": "ok", "reason": None})

    # The shipped page draws the server series even though the model's is valid.
    assert parsed["series_source"] == "fallback"


def test_an_unavailable_series_check_on_a_model_page_reports_the_model_series():
    """The recorded series fact must describe the shipped page (review note)."""
    document = lab_template.render_lab(
        title="Model page", summary=SUMMARY, params=params(1), series_js=GOOD_SERIES
    )
    parsed = subq.parse_and_validate(json.dumps(v2_payload(standalone_html=document)), corpus_dict())
    assert parsed["render_source"] == "model_html"

    parsed = subq.apply_series_verdict(parsed, {"status": "unavailable", "reason": "node_missing"})

    # The model's own document is what ships and it draws its own plot, so
    # "fallback" would be a false statement about the page.
    assert parsed["series_source"] == "model"
    assert parsed["html"] == document.strip()


# ---------------------------------------------------------------------------
# Contract v2 parsing: the visitor always gets a page
# ---------------------------------------------------------------------------


def test_stub_standalone_html_falls_back_to_the_template():
    payload = v2_payload(standalone_html=STUB_HTML)
    assert len(STUB_HTML.encode()) < 150

    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())

    assert parsed["render_source"] == "template"
    assert "model_html_rejected" in parsed["degraded"]
    assert lab_template.accept_lab(parsed["html"], {"source": "template"})["ok"]
    assert "Damped oscillator" in parsed["html"]


def test_model_html_without_canvas_dimensions_is_rejected():
    document = (
        "<!DOCTYPE html><html><head><title>t</title></head><body>"
        "<p>" + "padding " * 300 + "</p>"
        "<canvas id='c'></canvas><input type='range' min='0' max='1'>"
        "<script>function draw(){}; draw();</script></body></html>"
    )
    parsed = subq.parse_and_validate(json.dumps(v2_payload(standalone_html=document)), corpus_dict())

    assert parsed["render_source"] == "template"
    assert "canvas_dims_missing" in parsed["render_reasons"]


def test_model_html_with_an_external_url_is_rejected():
    document = (
        "<!DOCTYPE html><html><head><title>t</title>"
        '<script src="https://cdn.example.com/lib.js"></script></head><body>'
        "<p>" + "padding " * 300 + "</p>"
        "<canvas width='640' height='320'></canvas><input type='range' min='0' max='1'>"
        "<script>function draw(){}; draw();</script></body></html>"
    )
    parsed = subq.parse_and_validate(json.dumps(v2_payload(standalone_html=document)), corpus_dict())

    assert parsed["render_source"] == "template"
    assert "external_url" in parsed["render_reasons"]


def test_a_passing_model_document_is_used_as_is():
    document = lab_template.render_lab(
        title="Model page", summary=SUMMARY, params=params(1), series_js=GOOD_SERIES
    )
    parsed = subq.parse_and_validate(json.dumps(v2_payload(standalone_html=document)), corpus_dict())

    assert parsed["render_source"] == "model_html"
    assert parsed["html"] == document.strip()


def test_only_a_payload_with_no_usable_content_fails():
    with pytest.raises(Exception) as caught:
        subq.parse_and_validate(json.dumps({"unrelated": True}), corpus_dict())
    assert getattr(caught.value, "code", "") == "model_output_invalid"
    assert caught.value.details["reason"] == "no_usable_content"

    # A payload with only a title is still a lab: defaults fill the gaps.
    parsed = subq.parse_and_validate(json.dumps({"lab_title": "A lesson"}), corpus_dict())
    assert parsed["render_source"] == "template"
    assert parsed["series_source"] == "fallback"
    assert parsed["params"][0]["key"] == "mass" or parsed["params"][0]["key"]
    assert lab_template.accept_lab(parsed["html"], {"source": "template"})["ok"]


def test_assembled_page_carries_the_lesson_text_equation_and_citation_verbatim():
    import html as html_module

    parsed = subq.parse_and_validate(json.dumps(v2_payload()), corpus_dict())
    document = parsed["html"]
    rendered = html_module.unescape(document)

    assert SUMMARY in rendered
    # Quotes in the equation are HTML-escaped in the source and verbatim once
    # rendered: the escape is what keeps the text inert, not a rewrite of it.
    assert "m x'' + b x' + k x = 0" in rendered
    assert FIXTURE_QUOTE in rendered
    assert "Mass" in rendered and "Damping" in rendered
    assert "time (s)" in rendered and "displacement (m)" in rendered
    assert parsed["lesson_markdown"] == SUMMARY


def test_injected_markup_in_model_text_is_escaped_never_rendered():
    payload = v2_payload(
        summary='Watch </script><img src=x onerror="alert(1)"> the plot.',
        params=[
            {
                "key": "mass",
                "label": "</script><img src=x onerror=alert(1)>",
                "min": 1,
                "max": 2,
                "step": 0.1,
                "default": 1.5,
            }
        ],
    )
    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())
    document = parsed["html"]

    # No unescaped script-closing sequence and no live <img> element: the model
    # text is inert.
    assert document.count("</script>") == 1
    assert "<img" not in document
    assert "&lt;img" in document
    assert "onerror=alert(1)&gt;" in document
    assert lab_template.accept_lab(document, {"source": "template"})["ok"]


def test_axis_labels_and_x_key_cannot_break_out_of_the_inline_script():
    hostile = '</script><p id="outside">outside</p><script>alert(1)</script>'
    hostile_params = [
        {
            "key": hostile,
            "label": "Mass",
            "min": 1,
            "max": 2,
            "step": 0.1,
            "default": 1.5,
            "unit": "kg",
        }
    ]
    document = lab_template.render_lab(
        title="Safe labels",
        summary="A plotted lesson.",
        params=hostile_params,
        series_js=GOOD_SERIES,
        x_label=hostile,
        y_label=hostile,
        x_param=hostile,
    )

    # The only literal closing tag is the template's intended terminator. The
    # hostile strings must stay encoded inside the script and cannot create DOM.
    assert document.count("</script>") == 1
    assert '<p id="outside">outside</p>' not in document
    assert "\\u003c/script\\u003e" in document
    assert "\\u003cp id=\\\"outside\\\"\\u003e" in document
    assert lab_template.accept_lab(document, {"source": "template"})["ok"]


# ---------------------------------------------------------------------------
# Series sanity (hardened node vm)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "series, reason",
    [
        ("(p) => ({x: [0, 1, 2], y: [0, NaN, 1]})", "non_finite_sample"),
        ("(p) => ({x: [], y: []})", "series_too_short"),
        ("(p) => ({x: [0, 1, 2], y: [1, 1, 1]})", "constant_series"),
        ("(p) => ({x: [0, 1, 2], y: [0, 1]})", "series_length_mismatch"),
    ],
)
def test_bad_series_is_rejected_by_the_sandbox(series, reason):
    report = verification.series_sanity(series, verification.series_param_sets(params(2)))

    assert report["status"] == "rejected"
    assert report["reason"] == reason


def test_series_that_ignores_its_params_is_kept_and_reports_dropped_controls():
    report = verification.series_sanity(
        "(p) => ({x: [0, 1, 2], y: [0, 1, 0]})", verification.series_param_sets(params(2))
    )

    assert report["status"] == "ok"
    assert report["reason"] == "param_unused"
    assert report["unused_params"] == ["mass", "damping"]


def test_a_series_that_ignores_one_declared_param_is_kept():
    """Keep the valid curve and let assembly drop the inert control."""
    uses_only_mass = """(p) => {
      var x = [], y = [], i;
      for (i = 0; i < 40; i++) { x.push(i); y.push(p.mass * Math.cos(i / 5)); }
      return { x: x, y: y };
    }"""
    report = verification.series_sanity(
        uses_only_mass, verification.series_param_sets(params(2))
    )

    assert report["status"] == "ok"
    assert report["reason"] == "param_unused"
    assert report["unused_params"] == ["damping"]


def test_the_server_fallback_series_moves_every_control():
    """When a model series is rejected, the page must still have no dead slider."""
    report = verification.series_sanity(
        lab_template.FALLBACK_SERIES_JS, verification.series_param_sets(params(3))
    )

    assert report["status"] == "ok"
    assert [probe["param"] for probe in report["probes"]] == ["mass", "damping", "stiffness"]


def test_a_series_that_uses_every_declared_param_passes_the_probes():
    report = verification.series_sanity(GOOD_SERIES, verification.series_param_sets(params(2)))

    assert report["status"] == "ok"
    assert {probe["param"] for probe in report["probes"]} == {"mass", "damping"}
    assert all(probe["changed"] for probe in report["probes"])


def test_the_swept_param_may_only_move_the_marker():
    """The x param is exempt from the reshape probe; the others are not."""
    swept_only = """(p) => {
      var x = [], y = [], i;
      for (i = 0; i < 40; i++) { x.push(i); y.push(p.density * Math.sin(i / 4)); }
      return { x: x, y: y };
    }"""
    sets = verification.series_param_sets(
        [
            {"key": "depth", "label": "Depth", "min": 0, "max": 10, "step": 0.1, "default": 5},
            {"key": "density", "label": "Density", "min": 0.5, "max": 2, "step": 0.1, "default": 1},
        ]
    )

    assert verification.series_sanity(swept_only, sets)["status"] == "ok"
    assert verification.series_sanity(swept_only, sets)["unused_params"] == ["depth"]
    report = verification.series_sanity(swept_only, sets, x_param="depth")
    assert report["status"] == "ok"
    assert [probe["param"] for probe in report["probes"]] == ["density"]


def test_a_oscillation_claim_without_a_turning_point_is_rejected():
    flat_but_trending = """(p) => {
      var x = [], y = [], i;
      for (i = 0; i < 40; i++) { x.push(i); y.push(10 - i * p.damping); }
      return { x: x, y: y };
    }"""
    report = verification.series_sanity(
        flat_but_trending,
        verification.series_param_sets(params(2)),
        claims={"oscillation": True},
    )

    assert report["status"] == "rejected"
    assert report["reason"] == "oscillation_not_visible"


def test_good_series_passes_and_is_executed_in_the_sandbox():
    report = verification.series_sanity(GOOD_SERIES, verification.series_param_sets(params(2)))

    assert report["status"] == "ok"
    assert report["sandbox"] == verification.SERIES_SANDBOX_LABEL
    assert len(report["digests"]) == 3
    assert all(item["n"] >= 2 for item in report["digests"])


def test_series_js_with_a_script_closing_sequence_is_never_embedded():
    assert verification.validate_series_js("(p) => ({x:[1],y:[1]})</script>") is None
    parsed = subq.parse_and_validate(
        json.dumps(v2_payload(series_js="(p) => ({x:[1],y:[1]})</script><script>alert(1)")),
        corpus_dict(),
    )
    assert parsed["series_source"] == "fallback"
    assert parsed["html"].count("</script>") == 1


def test_series_fallback_is_flagged_in_the_generation_block():
    from app import generation

    parsed = subq.parse_and_validate(
        json.dumps(v2_payload(series_js="(p) => ({x: [0, 1], y: [5, 5]})")), corpus_dict()
    )
    report = verification.series_sanity(
        parsed["series_js"], verification.series_param_sets(parsed["params"])
    )
    parsed = subq.apply_series_verdict(parsed, report)

    assert parsed["series_source"] == "fallback"
    facts = generation.generation_facts(
        {"elapsed_ms": 1, "model_reported": "subq-savant-1.4"}, parsed
    )
    assert facts["series_source"] == "fallback"
    assert facts["series_status"] == "rejected"
    assert facts["series_reason"] == "constant_series"
    assert "series_fallback" in facts["degraded"]
    assert lab_template.accept_lab(parsed["html"], {"source": "template"})["ok"]


def test_time_domain_request_fallback_keeps_time_and_displacement_axes():
    payload = v2_payload(
        summary="Plot the damped oscillator displacement over time.",
        x_label="mass",
        y_label="angular frequency omega_d",
        series_js="(p) => ({x: [0, 1, 2], y: [1, 1, 1]})",
    )
    parsed = subq.parse_and_validate(json.dumps(payload), corpus_dict())
    report = verification.series_sanity(
        parsed["series_js"], verification.series_param_sets(parsed["params"])
    )
    parsed = subq.apply_series_verdict(parsed, report)

    assert parsed["series_source"] == "fallback"
    assert parsed["x_label"] == "time (s)"
    assert parsed["y_label"] == "displacement (m)"
    assert "time (s)" in parsed["html"]
    assert "displacement (m)" in parsed["html"]


def test_missing_series_time_request_uses_request_aware_fallback():
    parsed = subq.parse_and_validate(
        json.dumps(
            {
                "lab_title": "Damped oscillator",
                "summary": "Show displacement over time for a damped oscillator.",
                "params": v2_payload()["params"],
                "x_label": "mass",
                "y_label": "angular frequency",
            }
        ),
        corpus_dict(),
    )
    report = verification.series_sanity(
        parsed["series_js"], verification.series_param_sets(parsed["params"])
    )
    parsed = subq.apply_series_verdict(parsed, report)

    assert parsed["series_source"] == "fallback"
    assert parsed["x_label"] == "time (s)"
    assert parsed["y_label"] == "displacement (m)"


# ---------------------------------------------------------------------------
# End to end through the route with a stubbed provider
# ---------------------------------------------------------------------------


def stub_provider(monkeypatch, content):
    from app import subq as provider

    monkeypatch.setattr(
        provider,
        "call_subq",
        lambda *args, **kwargs: {
            "content": content,
            "elapsed_ms": 5,
            "input_tokens": 10,
            "output_tokens": 20,
            "model_reported": "subq-savant-1.4",
        },
    )


def test_a_stub_model_reply_still_yields_a_ready_plotted_lab(client, corpus, monkeypatch):
    # No summary, no series, and a 150-byte "document": the worst real reply we
    # have seen. The visitor must still get a working lab.
    stub_provider(
        monkeypatch,
        json.dumps(
            {
                "lab_title": "Compressible nozzle lab",
                "governing_equations": [{"latex": "M=1", "label": "Choked throat"}],
                "citations": [],
                "controls_schema": [{"id": "ratio", "type": "range", "label": "Pressure ratio"}],
                "compute_js": FIXTURE_COMPUTE_JS,
                "checks": fixture_checks(),
                "standalone_html": STUB_HTML,
            }
        ),
    )

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": "sk-test"},
    )
    assert created.status_code == 202, created.text
    body = wait_for_lab(client, created.json()["lab"]["id"])
    lab = body["lab"]

    assert lab["status"] == "ready", body
    assert lab["generation"]["render_source"] == "template"
    assert lab["generation"]["series_source"] == "fallback"
    assert lab["html_bytes"] >= lab_template.MIN_BYTES
    assert lab["html_bytes"] <= lab_template.MAX_BYTES
    # The stored artifact is a lab page, not a stub: fetch it and gate it.
    frame = client.get(f"/lab/{lab['id']}/frame")
    assert frame.status_code == 200
    assert "<canvas" in frame.text
    assert lab_template.accept_lab(frame.text, {"source": "template"})["ok"]


def test_end_to_end_model_document_with_a_url_falls_back(client, corpus, monkeypatch):
    document = (
        "<!DOCTYPE html><html><head><title>t</title>"
        '<link rel="stylesheet" href="https://cdn.example.com/a.css"></head><body>'
        "<p>" + "padding " * 300 + "</p>"
        "<canvas width='640' height='320'></canvas><input type='range'>"
        "<script>function draw(){}; draw();</script></body></html>"
    )
    stub_provider(monkeypatch, json.dumps(v2_payload(standalone_html=document)))

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a lab.", "api_key": "sk-test"},
    )
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    assert lab["status"] == "ready"
    assert lab["generation"]["render_source"] == "template"
    assert "external_url" in lab["generation"]["render_reasons"]
    assert lab["lesson_markdown"] == SUMMARY
    assert [c["id"] for c in lab["citations"]] == ["c-1"]


def test_an_unused_param_keeps_model_series_and_drops_dead_control_end_to_end(client, corpus, monkeypatch):
    """A valid curve wins; assembly removes the control it does not use."""
    inert = """(p) => {
      var x = [], y = [], i;
      for (i = 0; i < 60; i++) { x.push(i / 6); y.push(p.mass * Math.cos(i / 6)); }
      return { x: x, y: y };
    }"""
    stub_provider(monkeypatch, json.dumps(v2_payload(series_js=inert, x_param="mass")))

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a lab.", "api_key": "sk-test"},
    )
    body = wait_for_lab(client, created.json()["lab"]["id"])
    lab = body["lab"]

    assert lab["status"] == "ready", body
    generation = lab["generation"]
    assert generation["series_source"] == "model"
    assert generation["series_status"] == "ok"
    assert generation["series_reason"] == "param_unused"
    assert generation["dropped_controls"] == ["damping"]
    # The shipped page has only the active control and still has a plotted curve.
    frame = client.get(f"/lab/{lab['id']}/frame")
    assert frame.text.count('type="range"') == 1
    assert lab_template.accept_lab(frame.text, {"source": "template"})["ok"]


def test_the_page_carries_a_marker_for_the_swept_param():
    parsed = subq.parse_and_validate(json.dumps(v2_payload(x_param="mass")), corpus_dict())
    document = parsed["html"]

    assert parsed["x_param"] == "mass"
    # The swept key reaches the page script and the marker drawing code is there.
    assert '"mass"' in document.split("XK = ")[1].split(";")[0]
    assert "solveAt(" in document
    assert "setLineDash" in document
    assert 'id="r-marker"' in document
    assert lab_template.accept_lab(document, {"source": "template"})["ok"]


def test_an_unknown_x_param_falls_back_to_the_first_control():
    parsed = subq.parse_and_validate(
        json.dumps(v2_payload(x_param="not_a_param")), corpus_dict()
    )

    assert parsed["x_param"] == "mass"
    assert "x_param_unknown" in parsed["degraded"]


def test_end_to_end_good_series_keeps_the_model_series(client, corpus, monkeypatch):
    stub_provider(monkeypatch, json.dumps(v2_payload()))

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a lab.", "api_key": "sk-test"},
    )
    lab = wait_for_lab(client, created.json()["lab"]["id"])["lab"]

    assert lab["status"] == "ready"
    assert lab["generation"]["series_source"] == "model"
    assert lab["generation"]["series_status"] == "ok"
    assert lab["generation"]["render_source"] == "template"
    assert lab["controls"][0]["id"] == "mass"


def test_end_to_end_verbose_series_still_yields_a_ready_plotted_lab(client, corpus, monkeypatch):
    """The exact reply shape that used to fail the whole request as internal_error.

    Usable content plus a statically valid but verbose (comment-laden) sampling
    function: the page must be budgeted down to the server series, not failed.
    """
    payload = v2_payload(summary=(SUMMARY + " ") * 5, series_js=verbose_series())
    stub_provider(monkeypatch, json.dumps(payload))

    created = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a lab.", "api_key": "sk-test"},
    )
    assert created.status_code == 202, created.text
    body = wait_for_lab(client, created.json()["lab"]["id"])
    lab = body["lab"]

    assert lab["status"] == "ready", body
    generation = lab["generation"]
    assert generation["render_source"] == "template"
    assert generation["series_source"] == "fallback"
    assert "series_too_large" in generation["render_reasons"]
    assert lab["html_bytes"] <= lab_template.MAX_BYTES

    frame = client.get(f"/lab/{lab['id']}/frame")
    assert frame.status_code == 200
    assert lab_template.accept_lab(frame.text, {"source": "template"})["ok"]
    assert 'type="range"' in frame.text
    assert "\ndraw();\n" in frame.text
