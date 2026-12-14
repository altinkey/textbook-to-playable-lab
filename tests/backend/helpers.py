"""Plain helpers shared by the backend tests (no fixtures, no app state)."""

from __future__ import annotations

import functools

import pymupdf

MIB = 1024 * 1024

MARKDOWN_SAMPLE = (
    "# 1. Introduction\n\n"
    "Compressible flow through a converging-diverging nozzle is governed by the\n"
    "isentropic relations. The mass flow is choked when the throat Mach number\n"
    "reaches one and the pressure ratio exceeds the critical value. For air with a\n"
    "specific heat ratio of 1.4 the critical pressure ratio is 0.528.\n\n"
    "# 2. Nozzle relations\n\n"
    "The exit Mach number follows from the area ratio and the specific heat ratio\n"
    "of the working fluid. Thrust rises with mass flow and exit velocity.\n"
)


def markdown_bytes(sections: int = 2) -> bytes:
    """A small valid Markdown document with predictable sections."""
    if sections == 2:
        return MARKDOWN_SAMPLE.encode("utf-8")
    chunks = [
        f"# Section {index + 1}\n\nBody text for section {index + 1}.\n"
        for index in range(sections)
    ]
    return "\n".join(chunks).encode("utf-8")


def upload(client, filename: str, data: bytes, content_type: str = "text/markdown"):
    """POST one file to /api/corpora."""
    return client.post("/api/corpora", files={"file": (filename, data, content_type)})


@functools.lru_cache(maxsize=4)
def pdf_bytes(pages: int) -> bytes:
    """A real, parseable PDF with ``pages`` pages of selectable text."""
    document = pymupdf.open()
    try:
        for index in range(pages):
            page = document.new_page()
            page.insert_text((72, 72), f"{index + 1}. Section {index + 1}")
            page.insert_text(
                (72, 96),
                f"This is page {index + 1} of the limit test document. "
                "Compressible flow is governed by the isentropic relations.",
            )
        return document.tobytes()
    finally:
        document.close()


def error_of(response) -> dict:
    """The contract error object from a JSON error envelope."""
    body = response.json()
    assert "error" in body, body
    return body["error"]


def wait_for_lab(client, lab_id: str, timeout: float = 15.0) -> dict:
    """Poll ``GET /api/labs/{id}`` until the background job settles.

    Returns the terminal poll body (``lab.status`` is ``ready`` or ``failed``).
    The worker is a real thread, so tests wait on the observable status instead
    of sleeping for a fixed time; a lab that never settles fails the test rather
    than hanging it.
    """
    import time

    deadline = time.monotonic() + timeout
    body: dict = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/labs/{lab_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        status = body.get("lab", {}).get("status")
        if status in ("ready", "failed"):
            return body
        time.sleep(0.01)
    raise AssertionError(f"lab {lab_id} still pending after {timeout}s: {body}")


def corpus_dict(**overrides) -> dict:
    """An in-memory corpus record shaped like ``storage.get_corpus`` output."""
    pages_text = [
        "Compressible flow through a converging-diverging nozzle is governed by "
        "the isentropic relations. The mass flow is choked when the throat Mach "
        "number reaches one. For air with a specific heat ratio of 1.4 the "
        "critical pressure ratio is 0.528.",
        "The exit Mach number follows from the area ratio and the specific heat "
        "ratio of the working fluid. Thrust rises with mass flow and exit "
        "velocity.",
    ]
    record = {
        "id": "11111111-2222-4333-8444-555555555555",
        "display_name": "nozzles.md",
        "media_type": "text/markdown",
        "sha256": "0" * 64,
        "bytes": 512,
        "pages": 2,
        "characters": sum(len(page) for page in pages_text),
        "sections": [
            {"id": "s-0001", "label": "1. Introduction", "page_start": 1, "page_end": 1},
            {"id": "s-0002", "label": "2. Nozzle relations", "page_start": 2, "page_end": 2},
        ],
        "pages_text": pages_text,
        "text": "\n\n".join(pages_text),
        "created_at": "2026-12-13T00:00:00Z",
    }
    record.update(overrides)
    return record


# --- numeric self-check fixtures -------------------------------------------

# ``compute_js`` for the fixture corpus: it reproduces the critical pressure
# ratio the source states, so a well-formed payload yields a passing check.
FIXTURE_COMPUTE_JS = "(p) => ({ critical_ratio: 0.528 * (p.gamma / 1.4) })"

FIXTURE_QUOTE = (
    "For air with a specific heat ratio of 1.4 the critical pressure ratio is 0.528"
)


def fixture_checks() -> list[dict]:
    """One numeric check anchored in a sentence of the fixture corpus."""
    return [
        {
            "inputs": {"gamma": 1.4},
            "expected": {"critical_ratio": 0.528},
            "anchors": [{"section_id": "s-0001", "page": 1, "quote": FIXTURE_QUOTE}],
        }
    ]
