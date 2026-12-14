"""Upload limits: exact error code, HTTP status and detail payload.

Every case asserts the *contract* code/status pair rather than whatever the
implementation happens to raise, and the boundary on each side is checked where
it is cheap: 2,000,001 vs 2,000,000 characters, 250 vs 251 PDF pages, 8,000 vs
8,001 request characters.
"""

from __future__ import annotations

import pytest

from app import config, subq
from app.errors import ApiError

from helpers import MIB, error_of, pdf_bytes, upload


def test_contract_limit_constants_are_the_documented_values():
    assert config.MAX_UPLOAD_BYTES == 40 * MIB
    assert config.MAX_PDF_PAGES == 250
    assert config.MAX_CHARS == 2_000_000
    assert config.MAX_HTML_BYTES == 2 * MIB
    assert config.MAX_REQUEST_CHARS == 8_000


def test_upload_over_40_mib_is_413_upload_too_large(client):
    oversized = b"%PDF-1.4\n" + b"x" * (config.MAX_UPLOAD_BYTES + 1024 - 9)
    assert len(oversized) > config.MAX_UPLOAD_BYTES

    response = upload(client, "huge.pdf", oversized, "application/pdf")

    assert response.status_code == 413, response.text
    error = error_of(response)
    assert error["code"] == "upload_too_large"
    assert error["field"] == "file"
    assert error["retryable"] is False
    assert error["details"]["max_bytes"] == 40 * MIB


def test_pdf_over_250_pages_is_422_document_limit_exceeded(client):
    response = upload(client, "long.pdf", pdf_bytes(251), "application/pdf")

    assert response.status_code == 422, response.text
    error = error_of(response)
    assert error["code"] == "document_limit_exceeded"
    assert error["field"] == "file"
    assert error["details"] == {"max_pages": 250, "pages": 251}


def test_pdf_at_250_pages_is_accepted(client):
    response = upload(client, "exactly-250.pdf", pdf_bytes(250), "application/pdf")

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    assert corpus["pages"] == 250
    assert corpus["sections"], "a 250-page PDF must still yield a section index"


def test_markdown_over_2m_characters_is_422_document_limit_exceeded(client):
    body = ("# 1. Introduction\n\n" + ("a" * (2_000_001 - 19))).encode("utf-8")
    assert len(body) > 2_000_000

    response = upload(client, "huge.md", body)

    assert response.status_code == 422, response.text
    error = error_of(response)
    assert error["code"] == "document_limit_exceeded"
    assert error["details"] == {"max_characters": 2_000_000}


def test_html_over_2_mib_is_rejected_as_model_output_invalid():
    markup = "<!DOCTYPE html><html><body>" + ("<p>x</p>" * 300_000) + "</body></html>"
    assert len(markup.encode("utf-8")) > 2 * MIB

    with pytest.raises(ApiError) as caught:
        subq.validate_html(markup)

    assert caught.value.code == "model_output_invalid"
    assert caught.value.status == 422
    assert caught.value.details == {"max_bytes": 2 * MIB}


def test_request_over_8000_characters_is_400_invalid_json(client, corpus):
    response = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "x" * 8001, "demo": True},
    )

    assert response.status_code == 400, response.text
    error = error_of(response)
    assert error["code"] == "invalid_json"
    assert error["field"] == "request"


def test_request_at_8000_characters_is_accepted(client, corpus):
    response = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "y" * 8000, "demo": True},
    )

    assert response.status_code == 201, response.text
    assert response.json()["lab"]["demo"] is True
