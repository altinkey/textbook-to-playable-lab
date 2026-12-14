"""Bounded ingestion: PDF / Markdown -> extracted text + page/section index.

The bounds below are the documented upload limits. Nothing here executes uploaded
content, follows links or touches arbitrary paths.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

import pymupdf  # not `fitz`: that alias is deprecated in PyMuPDF 1.28.

from . import config
from .errors import ApiError

_HEADING_RE = re.compile(r"^\s{0,6}((?:\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s+\S.{0,110})$")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,4}\s+(.+?)\s*#*\s*$")
_SECTION_ID_LIMIT = 200


def _section_id(index: int) -> str:
    return f"s-{index + 1:04d}"


def _heading_of(line: str) -> str | None:
    """Return a heading label for a line, or None for body/data lines."""
    stripped = line.strip()
    if not stripped or len(stripped) > 120:
        return None
    md = _MD_HEADING_RE.match(stripped)
    if md:
        return md.group(1).strip()[:160] or None
    match = _HEADING_RE.match(stripped)
    if not match:
        return None
    label = match.group(1).strip()
    # Reject equation/data lines that merely start with a number.
    if "=" in label or ";" in label or label.rstrip().endswith((".", ":")):
        return None
    return label[:160]


def _normalise_ws(text: str) -> str:
    return " ".join(text.split())


def token_estimate(characters: int) -> dict[str, Any]:
    """Documented local heuristic: ~4 characters per token. Not a tokenizer."""
    return {
        "method": "local_heuristic",
        "value": int(math.ceil(characters / 4.0)) if characters else 0,
    }


def _build_pdf_sections(doc: Any, page_texts: list[str]) -> list[dict[str, Any]]:
    page_count = len(page_texts)
    toc: list[tuple[str, int]] = []
    try:
        for entry in doc.get_toc(simple=True) or []:
            if len(entry) >= 3:
                title = str(entry[1]).strip()
                page = int(entry[2])
                if title and 1 <= page <= page_count:
                    toc.append((title[:160], page))
    except Exception:  # noqa: BLE001 - a broken TOC must not break ingestion
        toc = []

    if not toc:
        for page_no, text in enumerate(page_texts, start=1):
            for line in text.splitlines()[:80]:
                label = _heading_of(line)
                if label:
                    toc.append((label, page_no))

    sections: list[dict[str, Any]] = []
    if toc:
        for title, page in toc:
            sections.append({"label": title, "page_start": page, "page_end": page})
            if len(sections) >= _SECTION_ID_LIMIT:
                break
        for index, section in enumerate(sections):
            if index + 1 < len(sections):
                next_start = sections[index + 1]["page_start"]
                end = next_start - 1 if next_start > section["page_start"] else section["page_start"]
            else:
                end = page_count
            section["page_end"] = max(
                section["page_start"], min(end, page_count)
            )
        sections[0]["page_start"] = 1
        return [
            {"id": _section_id(i), **section} for i, section in enumerate(sections)
        ]

    # No usable headings: group pages into at most 20 evenly sized chunks.
    chunk = max(1, math.ceil(page_count / 20)) if page_count else 1
    for start in range(1, page_count + 1, chunk):
        end = min(page_count, start + chunk - 1)
        label = f"Pages {start}" if start == end else f"Pages {start}-{end}"
        sections.append(
            {
                "id": _section_id(len(sections)),
                "label": label,
                "page_start": start,
                "page_end": end,
            }
        )
    return sections


def _parse_pdf(path: str) -> dict[str, Any]:
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(
            "document_unreadable",
            "The PDF could not be opened.",
            field="file",
        ) from exc
    try:
        if doc.needs_pass:
            raise ApiError(
                "document_unreadable",
                "Encrypted PDFs are not supported.",
                field="file",
            )
        page_count = doc.page_count
        if page_count <= 0:
            raise ApiError(
                "document_unreadable", "The PDF has no pages.", field="file"
            )
        if page_count > config.MAX_PDF_PAGES:
            raise ApiError(
                "document_limit_exceeded",
                f"PDF exceeds the {config.MAX_PDF_PAGES}-page application limit.",
                field="file",
                details={"max_pages": config.MAX_PDF_PAGES, "pages": page_count},
            )
        page_texts: list[str] = []
        total = 0
        for index in range(page_count):
            try:
                text = doc.load_page(index).get_text("text") or ""
            except Exception as exc:  # noqa: BLE001
                raise ApiError(
                    "document_unreadable",
                    f"Page {index + 1} could not be parsed.",
                    field="file",
                ) from exc
            total += len(text)
            if total > config.MAX_CHARS:
                raise ApiError(
                    "document_limit_exceeded",
                    f"Extracted text exceeds the {config.MAX_CHARS}-character limit.",
                    field="file",
                    details={"max_characters": config.MAX_CHARS},
                )
            page_texts.append(text)
        sections = _build_pdf_sections(doc, page_texts)
    finally:
        doc.close()

    text = "\n\n".join(page_texts)
    if not _normalise_ws(text):
        raise ApiError(
            "document_unreadable",
            "No selectable text was found (image-only PDFs are unsupported).",
            field="file",
        )
    return {
        "media_type": "application/pdf",
        "pages": page_count,
        "characters": len(text),
        "page_texts": page_texts,
        "text": text,
        "sections": sections,
    }


def _parse_markdown(data: bytes) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ApiError(
            "document_unreadable", "Markdown must be UTF-8 text.", field="file"
        ) from exc
    if "\x00" in text:
        raise ApiError(
            "document_unreadable", "The file is not plain text.", field="file"
        )
    if len(text) > config.MAX_CHARS:
        raise ApiError(
            "document_limit_exceeded",
            f"Markdown exceeds the {config.MAX_CHARS}-character limit.",
            field="file",
            details={"max_characters": config.MAX_CHARS},
        )
    if not text.strip():
        raise ApiError("document_unreadable", "The file is empty.", field="file")

    blocks: list[tuple[str, str]] = []
    label = "Document"
    buffer: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}(#{1,4})\s+(.+?)\s*#*\s*$", line)
        if match:
            if buffer:
                blocks.append((label, "\n".join(buffer).strip()))
                buffer = []
            label = match.group(2).strip()[:160] or "Section"
            continue
        buffer.append(line)
    if buffer:
        blocks.append((label, "\n".join(buffer).strip()))
    blocks = [block for block in blocks if block[1]] or [("Document", text.strip())]
    blocks = blocks[:_SECTION_ID_LIMIT]

    page_texts = [body for _, body in blocks]
    sections = [
        {
            "id": _section_id(i),
            "label": label,
            "page_start": i + 1,
            "page_end": i + 1,
        }
        for i, (label, _) in enumerate(blocks)
    ]
    joined = "\n\n".join(page_texts)
    return {
        "media_type": "text/markdown",
        "pages": len(sections),
        "characters": len(joined),
        "page_texts": page_texts,
        "text": joined,
        "sections": sections,
    }


def parse_document(path: str, extension: str, data: bytes | None = None) -> dict[str, Any]:
    """Parse one already-validated upload into corpus material."""
    if extension == ".pdf":
        with open(path, "rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise ApiError(
                    "unsupported_media_type",
                    "The file does not start with a PDF header.",
                    field="file",
                )
        return _parse_pdf(path)
    if extension in (".md", ".markdown"):
        if data is None:
            with open(path, "rb") as handle:
                data = handle.read(config.MAX_CHARS * 4 + 1)
        return _parse_markdown(data)
    raise ApiError(
        "unsupported_media_type",
        "Only .pdf, .md and .markdown uploads are accepted.",
        field="file",
    )


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def section_text(page_texts: list[str], section: dict[str, Any]) -> str:
    start = max(1, int(section["page_start"]))
    end = min(len(page_texts), int(section["page_end"]))
    return "\n\n".join(page_texts[start - 1 : end])
