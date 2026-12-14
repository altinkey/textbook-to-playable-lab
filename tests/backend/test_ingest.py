"""Ingest rejection paths (``POST /api/corpora``).

The upload route must decide on *extension plus detected bytes*, never on the
client-supplied filename or MIME header, and must never let a filename influence
a filesystem path.
"""

from __future__ import annotations

from helpers import error_of, markdown_bytes, pdf_bytes, upload


def test_wrong_extension_is_415_unsupported_media_type(client):
    response = upload(client, "notes.txt", b"not a study document\n", "text/plain")

    assert response.status_code == 415, response.text
    error = error_of(response)
    assert error["code"] == "unsupported_media_type"
    assert error["field"] == "file"
    assert error["details"]["accepted"] == [".markdown", ".md", ".pdf"]


def test_pdf_extension_with_non_pdf_bytes_is_415(client):
    """A spoofed ``application/pdf`` content type cannot pass the byte check."""
    response = upload(
        client,
        "slides.pdf",
        b"<!DOCTYPE html><html><body>not a pdf</body></html>",
        "application/pdf",
    )

    assert response.status_code == 415, response.text
    error = error_of(response)
    assert error["code"] == "unsupported_media_type"
    assert error["field"] == "file"


def test_markdown_with_spoofed_pdf_content_type_is_accepted_as_markdown(client):
    """The MIME header is not trusted in either direction: bytes decide."""
    response = upload(
        client,
        "notes.md",
        markdown_bytes(),
        "application/pdf",
    )

    assert response.status_code == 201, response.text
    assert response.json()["corpus"]["media_type"] == "text/markdown"


def test_pdf_bytes_uploaded_as_markdown_are_rejected(client):
    """Binary PDF content behind a ``.md`` extension is not readable text."""
    response = upload(client, "disguised.md", pdf_bytes(1), "text/markdown")

    assert response.status_code == 422, response.text
    assert error_of(response)["code"] == "document_unreadable"


def test_empty_file_is_422_document_unreadable(client):
    response = upload(client, "empty.md", b"")

    assert response.status_code == 422, response.text
    error = error_of(response)
    assert error["code"] == "document_unreadable"
    assert error["field"] == "file"


def test_whitespace_only_markdown_is_422_document_unreadable(client):
    response = upload(client, "blank.md", b"   \n\n\t\n")

    assert response.status_code == 422, response.text
    assert error_of(response)["code"] == "document_unreadable"


def test_corrupt_pdf_bytes_are_422_document_unreadable(client):
    response = upload(
        client,
        "broken.pdf",
        b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << >>\n%%EOF\n",
        "application/pdf",
    )

    assert response.status_code == 422, response.text
    error = error_of(response)
    assert error["code"] == "document_unreadable"
    assert error["field"] == "file"
    # Internal parser text never reaches the client.
    assert "pymupdf" not in response.text.lower()
    assert "traceback" not in response.text.lower()


def test_markdown_with_nul_bytes_is_422_document_unreadable(client):
    response = upload(client, "binary.md", b"# Title\n\nbody\x00more\n")

    assert response.status_code == 422, response.text
    assert error_of(response)["code"] == "document_unreadable"


def test_parent_directory_filename_never_influences_a_path(client, tmp_path):
    response = upload(client, "../../../etc/passwd.md", markdown_bytes())

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    # Only the leaf name is kept, and no separator survives.
    assert corpus["display_name"] == "passwd.md"
    assert ".." not in corpus["display_name"]
    assert "/" not in corpus["display_name"]
    # Nothing was written outside the redirected data directory, and the
    # temporary upload file was cleaned up.
    assert not list(tmp_path.rglob("passwd.md"))
    assert not list(list(tmp_path.glob("data/tmp/*")))


def test_windows_style_traversal_filename_is_reduced_to_a_leaf_name(client):
    response = upload(client, "..\\..\\windows\\evil.md", markdown_bytes())

    assert response.status_code == 201, response.text
    assert response.json()["corpus"]["display_name"] == "evil.md"


def test_corpus_id_is_an_opaque_uuid_and_no_local_path_is_exposed(client):
    response = upload(client, "notes.md", markdown_bytes())

    assert response.status_code == 201, response.text
    corpus = response.json()["corpus"]
    assert set(corpus) == {
        "id",
        "display_name",
        "media_type",
        "sha256",
        "bytes",
        "pages",
        "characters",
        "sections",
        "token_estimate",
        # Which context mode will be used, and whether the
        # provider holds a processed file. The provider file id itself is not
        # part of the public record.
        "context_mode",
        "file_context",
        "file_status",
        "file_uploaded_at",
        "file_owner",
        "created_at",
    }
    assert corpus["context_mode"] == "inline"
    assert corpus["file_context"] is False
    assert len(corpus["id"]) == 36 and len(corpus["sha256"]) == 64
    assert "app/data" not in response.text
    assert str(client.base_url.host) not in response.text
