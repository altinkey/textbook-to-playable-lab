"""Sandbox delivery (``/lab/{id}``, ``/api/labs/{id}/download``).

Generated HTML is untrusted. It is only ever delivered inside an iframe with
``sandbox="allow-scripts"`` and *no* ``allow-same-origin``, behind a restrictive
CSP, and the download is an attachment with ``nosniff``.
"""

from __future__ import annotations

import re

import pytest

from app import storage

from helpers import error_of


@pytest.fixture()
def demo_lab(client, corpus):
    """A stored lab created through the demo path (no provider call)."""
    response = client.post(
        "/api/labs",
        json={"corpus_id": corpus["id"], "request": "Build a nozzle lab.", "demo": True},
    )
    assert response.status_code == 201, response.text
    return response.json()["lab"]


def test_wrapper_sets_restrictive_csp(demo_lab, client):
    response = client.get(f"/lab/{demo_lab['id']}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    csp = response.headers["content-security-policy"]
    directives = {part.strip().split(" ")[0]: part.strip() for part in csp.split(";")}
    assert directives["default-src"] == "default-src 'none'"
    assert directives["frame-src"] == "frame-src 'self'"
    assert directives["frame-ancestors"] == "frame-ancestors 'none'"
    assert directives["form-action"] == "form-action 'none'"
    assert directives["base-uri"] == "base-uri 'none'"
    assert "connect-src" not in directives
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_wrapper_iframe_is_sandboxed_without_allow_same_origin(demo_lab, client):
    page = client.get(f"/lab/{demo_lab['id']}").text

    iframe = re.search(r"<iframe\b[^>]*>", page)
    assert iframe is not None, page
    tag = iframe.group(0)
    assert 'sandbox="allow-scripts"' in tag
    assert "allow-same-origin" not in tag
    assert "allow-same-origin" not in page
    # The frame is served from the same host but a sandboxed, opaque origin.
    assert f'src="/lab/{demo_lab["id"]}/frame"' in tag
    assert 'referrerpolicy="no-referrer"' in tag


def test_wrapper_escapes_the_lab_title(demo_lab, client):
    hostile = dict(demo_lab, title='<script>alert("x")</script>')
    storage.insert_lab(
        dict(hostile, id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        "<!DOCTYPE html><html><body><p>ok</p><script>1</script></body></html>",
        demo=True,
    )

    page = client.get("/lab/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee").text

    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page


def test_frame_body_is_the_stored_html_with_a_script_only_csp(demo_lab, client):
    stored = storage.get_lab(demo_lab["id"])

    response = client.get(f"/lab/{demo_lab['id']}/frame")

    assert response.status_code == 200
    assert response.text == stored["html"]
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'unsafe-inline'" in csp
    assert "connect-src 'none'" in csp
    assert "frame-src 'none'" in csp
    assert "img-src data:" in csp
    assert response.headers["x-content-type-options"] == "nosniff"


def test_download_is_an_attachment_with_nosniff(demo_lab, client):
    stored = storage.get_lab(demo_lab["id"])

    response = client.get(f"/api/labs/{demo_lab['id']}/download")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/octet-stream")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert disposition.endswith(f'-{demo_lab["id"][:8]}.html"')
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.content.decode("utf-8") == stored["html"]


@pytest.mark.parametrize("suffix", ["", "/frame", "/download", "/../../etc/passwd"])
def test_unknown_or_traversing_lab_id_is_404(client, suffix):
    path = f"/lab/not-a-lab{suffix}" if suffix != "/../../etc/passwd" else "/lab/../../etc/passwd"
    response = client.get(path, follow_redirects=False)

    assert response.status_code in (404, 405), (path, response.status_code, response.text)
    if response.status_code == 404 and response.headers.get("content-type", "").startswith(
        "application/json"
    ):
        assert error_of(response)["code"] == "lab_not_found"


def test_unknown_lab_download_json_error(client):
    response = client.get("/api/labs/00000000-0000-4000-8000-000000000000/download")

    assert response.status_code == 404
    assert error_of(response)["code"] == "lab_not_found"
