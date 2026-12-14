"""Model-output validation: HTML containment and citations.

The model is untrusted input. Generated HTML must be a complete, offline,
script-only document; citations are verified against the stored corpus and a
single unverifiable citation is dropped *without* losing the lab.
"""

from __future__ import annotations

import json

import pytest

from app import storage, subq
from app.errors import ApiError

from helpers import FIXTURE_COMPUTE_JS, corpus_dict, error_of, fixture_checks, wait_for_lab

PADDING = "<!-- pad pad pad pad pad pad pad pad -->\n" * 30


def lab_html(head_extra: str = "", body_extra: str = "") -> str:
    """A minimal *valid* lab document, comfortably over the 800-byte floor."""
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>Nozzle lab</title>{head_extra}</head>"
        f"<body>{PADDING}<h1>Nozzle lab</h1>"
        "<label for=\"ratio\">Pressure ratio</label>"
        "<input id=\"ratio\" type=\"range\" min=\"1\" max=\"6\" step=\"0.1\" value=\"2\">"
        "<output id=\"mach\">1.00</output>"
        f"{body_extra}"
        "<script>document.getElementById('ratio').addEventListener('input', function () {"
        "document.getElementById('mach').textContent = this.value; });</script>"
        "</body></html>"
    )


# ---------------------------------------------------------------------------
# HTML containment
# ---------------------------------------------------------------------------


def test_valid_lab_html_is_accepted_and_whitespace_trimmed():
    markup = lab_html()

    assert subq.validate_html(f"  \n{markup}\n  ") == markup.strip()


def test_stub_html_under_800_bytes_is_rejected():
    stub = (
        "<!DOCTYPE html><html><body><input id=\"x\" type=\"range\">"
        "<script>1</script></body></html>"
    )
    assert len(stub.encode("utf-8")) < 800

    with pytest.raises(ApiError) as caught:
        subq.validate_html(stub)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.status == 422
    assert caught.value.details == {"min_bytes": 800, "actual_bytes": len(stub.encode("utf-8"))}


def test_html_without_a_doctype_or_html_tag_is_rejected():
    with pytest.raises(ApiError) as caught:
        subq.validate_html("<div>just a fragment</div>" + PADDING)

    assert caught.value.code == "model_output_invalid"


def test_external_script_is_rejected():
    markup = lab_html(head_extra='<script src="https://cdn.example.com/lib.js"></script>')

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.details == {"reason": "external script"}


def test_external_stylesheet_link_is_rejected():
    markup = lab_html(head_extra='<link rel="stylesheet" href="https://cdn.example.com/a.css">')

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.details == {"reason": "<link> element"}


def test_iframe_is_rejected():
    markup = lab_html(body_extra='<iframe src="https://example.com"></iframe>')

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.details == {"reason": "embedded frame/object/form/base element"}


def test_protocol_relative_src_is_rejected():
    markup = lab_html(body_extra='<img src="//cdn.example.com/x.png">')

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.details["reason"] == "remote src/href"


def test_javascript_url_is_rejected():
    markup = lab_html(body_extra='<a href="javascript:alert(1)">x</a>')

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.details == {"reason": "javascript: URL"}


def test_css_import_and_remote_url_are_rejected():
    with pytest.raises(ApiError) as caught:
        subq.validate_html(lab_html(head_extra="<style>@import 'https://a/b.css';</style>"))
    assert caught.value.details == {"reason": "CSS @import"}

    with pytest.raises(ApiError) as caught:
        subq.validate_html(lab_html(head_extra="<style>body{background:url(https://a/b.png)}</style>"))
    assert caught.value.details == {"reason": "remote CSS url()"}


def test_placeholder_marker_is_rejected():
    markup = lab_html(body_extra="<p>This section is a placeholder for later.</p>")

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.details == {"marker": "placeholder"}


def test_html_without_an_inline_script_is_rejected():
    # Strip the script element entirely: a lab with no JavaScript cannot be
    # interactive, so it must be rejected rather than shipped.
    markup = lab_html().split("<script>")[0] + "</body></html>"
    assert "<script" not in markup
    assert len(markup.encode("utf-8")) > 800

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.message == "standalone_html has no inline script."


def test_html_without_an_interactive_control_is_rejected():
    markup = (
        "<!DOCTYPE html><html><head><title>Static</title></head><body>"
        f"{PADDING}<p>No controls here.</p><script>var a = 1;</script></body></html>"
    )

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.message == "standalone_html has no interactive control."


# ---------------------------------------------------------------------------
# Citation verification and renumbering
# ---------------------------------------------------------------------------


def good_quote(corpus: dict, section_index: int = 0, length: int = 90) -> str:
    section = corpus["sections"][section_index]
    text = subq.ingest.section_text(corpus["pages_text"], section)
    return text.strip()[:length]


def test_unverifiable_citation_is_dropped_and_survivors_renumber():
    corpus = corpus_dict()
    first = corpus["sections"][0]
    second = corpus["sections"][1]
    raw = [
        {"section_id": first["id"], "page": 1, "quote": good_quote(corpus, 0)},
        {"section_id": first["id"], "page": 1, "quote": "This sentence is nowhere in the source."},
        {"section_id": second["id"], "page": 2, "quote": good_quote(corpus, 1)},
    ]

    accepted = subq.validate_citations(raw, corpus)

    assert [c["id"] for c in accepted] == ["c-1", "c-2"]
    assert [c["section_id"] for c in accepted] == ["s-0001", "s-0002"]
    assert all(c["quote"] in " ".join(
        subq.ingest.section_text(corpus["pages_text"], next(
            s for s in corpus["sections"] if s["id"] == c["section_id"])).split()
    ) for c in accepted)


def test_citation_quote_is_whitespace_normalised():
    corpus = corpus_dict()
    section = corpus["sections"][0]
    spaced = good_quote(corpus, 0, 60).replace(" ", "   ")

    accepted = subq.validate_citations(
        [{"section_id": section["id"], "page": 1, "quote": spaced}], corpus
    )

    assert len(accepted) == 1
    assert "  " not in accepted[0]["quote"]


def test_citation_with_wrong_section_page_or_quote_is_dropped():
    corpus = corpus_dict()
    section = corpus["sections"][0]
    quote = good_quote(corpus, 0)
    raw = [
        {"section_id": "s-9999", "page": 1, "quote": quote},          # unknown section
        {"section_id": section["id"], "page": 9, "quote": quote},      # page out of range
        {"section_id": section["id"], "page": 1, "quote": ""},         # empty quote
        {"section_id": section["id"], "page": 1, "quote": "q" * 601},  # quote too long
        "not-an-object",                                                # malformed item
    ]

    assert subq.validate_citations(raw, corpus) == []


def test_malformed_citations_container_is_fatal_but_oversized_list_is_citation_invalid():
    corpus = corpus_dict()
    with pytest.raises(ApiError) as caught:
        subq.validate_citations({"section_id": "s-0001"}, corpus)
    assert caught.value.code == "model_output_invalid"

    with pytest.raises(ApiError) as caught:
        subq.validate_citations([{}] * 21, corpus)
    assert caught.value.code == "citation_invalid"
    assert caught.value.status == 422


def test_parse_and_validate_keeps_a_lab_whose_only_citation_is_unverifiable():
    corpus = corpus_dict()
    payload = {
        "lab_title": "Nozzle pressure ratio",
        "governing_equations": [{"latex": r"M_e=\sqrt{...}", "label": "Exit Mach"}],
        "citations": [
            {"section_id": "s-0001", "page": 1, "quote": "Perhaps paraphrased, not in source."}
        ],
        "controls_schema": [
            {"id": "ratio", "type": "range", "label": "Pressure ratio", "min": 1, "max": 6}
        ],
        "compute_js": FIXTURE_COMPUTE_JS,
        "checks": fixture_checks(),
        "standalone_html": lab_html(),
    }

    parsed = subq.parse_and_validate(json.dumps(payload), corpus)

    assert parsed["title"] == "Nozzle pressure ratio"
    assert parsed["citations"] == []
    assert parsed["html"].startswith("<!DOCTYPE html>")


# ---------------------------------------------------------------------------
# Whole-route behaviour: one bad citation, lab still stored
# ---------------------------------------------------------------------------


def test_endpoint_returns_a_lab_when_a_citation_is_dropped(client, corpus, monkeypatch):
    stored = storage.get_corpus(corpus["id"])
    first, second = stored["sections"][0], stored["sections"][1]

    def stub_call(api_key, stored_corpus, user_request, output_language, **_kwargs):
        payload = {
            "lab_title": "Compressible nozzle lab",
            "governing_equations": [{"latex": "M=1", "label": "Choked throat"}],
            "citations": [
                {"section_id": first["id"], "page": first["page_start"],
                 "quote": subq.ingest.section_text(stored["pages_text"], first).strip()[:90]},
                {"section_id": first["id"], "page": first["page_start"],
                 "quote": "A fabricated quote that is not in the textbook."},
                {"section_id": second["id"], "page": second["page_start"],
                 "quote": subq.ingest.section_text(stored["pages_text"], second).strip()[:90]},
            ],
            "controls_schema": [
                {"id": "ratio", "type": "range", "label": "Pressure ratio", "min": 1, "max": 6}
            ],
            "compute_js": FIXTURE_COMPUTE_JS,
            "checks": fixture_checks(),
            "standalone_html": lab_html(),
        }
        return {
            "content": json.dumps(payload),
            "elapsed_ms": 5,
            "input_tokens": 100,
            "output_tokens": 200,
            "model_reported": "subq-savant-1.4",
        }

    monkeypatch.setattr(subq, "call_subq", stub_call)

    response = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "api_key": "sk-test"},
    )

    assert response.status_code == 202, response.text
    lab = wait_for_lab(client, response.json()["lab"]["id"])["lab"]
    assert lab["status"] == "ready"
    assert [c["id"] for c in lab["citations"]] == ["c-1", "c-2"]
    assert lab["citations"][1]["section_id"] == second["id"]
    assert all("fabricated" not in c["quote"] for c in lab["citations"])
    assert lab["generation"]["provider"] == "subq"
    assert lab["html_bytes"] > 800
