"""SubQ provider client, strict output validation and self-contained HTML checks.

The API key is only ever placed in the outbound Authorization header. It is
not logged, stored, echoed or included in telemetry.
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any

import httpx

from . import config, ingest, lab_template, verification
from .errors import ApiError

# --------------------------------------------------------------------------
# Request schema (strict) for subq-savant-1.4 structured output
# --------------------------------------------------------------------------

LAB_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "lab_title",
        "summary",
        "params",
        "series_js",
        "governing_equations",
        "citations",
        "compute_js",
        "checks",
    ],
    "properties": {
        "lab_title": {"type": "string", "minLength": 3, "maxLength": 200},
        "summary": {"type": "string", "minLength": 60, "maxLength": 4000},
        "params": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "label", "min", "max", "step", "default"],
                "properties": {
                    "key": {"type": "string", "minLength": 1, "maxLength": 40},
                    "label": {"type": "string", "minLength": 1, "maxLength": 120},
                    "min": {"type": "number"},
                    "max": {"type": "number"},
                    "step": {"type": "number"},
                    "default": {"type": "number"},
                    "unit": {"type": "string", "maxLength": 20},
                },
            },
        },
        "series_js": {"type": "string", "minLength": 40, "maxLength": 2400},
        "x_param": {"type": "string", "maxLength": 40},
        "x_label": {"type": "string", "maxLength": 60},
        "y_label": {"type": "string", "maxLength": 60},
        "governing_equations": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["latex", "label"],
                "properties": {
                    "latex": {"type": "string", "minLength": 1, "maxLength": 500},
                    "label": {"type": "string", "minLength": 1, "maxLength": 160},
                },
            },
        },
        "citations": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["section_id", "page", "quote"],
                "properties": {
                    "section_id": {"type": "string", "minLength": 1, "maxLength": 16},
                    "page": {"type": "integer", "minimum": 1},
                    "quote": {"type": "string", "minLength": 1, "maxLength": 600},
                },
            },
        },
        # Optional: a model-authored document is a bonus path, never a
        # requirement. When it is absent or fails the acceptance gate, the
        # server renders the lab from the fields above.
        "standalone_html": {"type": "string", "minLength": 80},
        "compute_js": {"type": "string", "minLength": 10, "maxLength": 1200},
        "checks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["inputs", "expected", "anchors"],
                "properties": {
                    "inputs": {
                        "type": "object",
                        "minProperties": 1,
                        "maxProperties": 12,
                        "additionalProperties": {"type": "number"},
                    },
                    "expected": {
                        "type": "object",
                        "minProperties": 1,
                        "maxProperties": 12,
                        "additionalProperties": {"type": "number"},
                    },
                    "anchors": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["section_id", "page", "quote"],
                            "properties": {
                                "section_id": {"type": "string", "minLength": 1, "maxLength": 16},
                                "page": {"type": "integer", "minimum": 1},
                                "quote": {"type": "string", "minLength": 1, "maxLength": 600},
                            },
                        },
                    },
                },
            },
        },
    },
}

# A malformed/truncated first reply gets one deliberately small repair request.
# It omits checks and optional fields so the provider has room to finish the
# object instead of reproducing the same output-ceiling failure.
REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["lab_title", "summary", "params", "series_js", "governing_equations", "citations"],
    "properties": {
        "lab_title": {"type": "string", "minLength": 3, "maxLength": 120},
        "summary": {"type": "string", "minLength": 1, "maxLength": 300},
        "params": {**LAB_SCHEMA["properties"]["params"], "maxItems": 2},
        "series_js": LAB_SCHEMA["properties"]["series_js"],
        "governing_equations": {**LAB_SCHEMA["properties"]["governing_equations"], "maxItems": 1},
        "citations": {**LAB_SCHEMA["properties"]["citations"], "maxItems": 1},
    },
}

_SYSTEM_PROMPT = (
    "You turn textbook excerpts into one interactive lesson. Reply only with "
    "JSON matching the supplied schema. The application renders the page for "
    "you: you supply content, it supplies the HTML shell. "
    "Rules for summary: 2-5 short paragraphs (150-1600 characters) of plain "
    "text, no HTML, no markdown headings, that explain the idea and what the "
    "plot shows. It is displayed as the lesson text. "
    "Rules for params: 1-3 numeric controls, each with key (a bare JS "
    "identifier like 'mass'), label, min, max, step, default inside the range, "
    "and an optional unit. Their only job is to change the series: never "
    "declare a control the series does not read. The first param is the swept "
    "variable plotted on the x-axis - name its key in x_param - and the x "
    "values your series returns must cover that param's min..max range. Every "
    "other param should actually change the y values; if a control is unused, "
    "the server keeps the valid curve and removes that inert control from the UI. "
    "Rules for series_js: ONE pure JavaScript function expression of the form "
    "(params) => ({x: number[], y: number[]}) that samples 20-600 points using "
    "Math only. It reads its inputs from the params object by those exact keys "
    "(params.mass) and must produce different curves for different inputs. "
    "Never a constant: no straight horizontal line, no empty arrays, no NaN. If "
    "the lesson is about oscillation or decay, the curve must visibly oscillate "
    "or decay. It must be self-contained: no DOM, no document or window, no "
    "fetch, no require or import, no process or globalThis, no Date, no async, "
    "no side effects. x_label and y_label are short axis captions with units. "
    "Rules for compute_js: ONE JavaScript function expression of the form "
    "(params) => ({name: number, ...}) that computes the lesson's numbers using "
    "Math only, pure and self-contained, implementing the same formulas as the "
    "series and using the same parameter keys. "
    "Rules for citations: cite only section_id values from the provided "
    "section list, use a page inside that section's page range, and copy the "
    "quote verbatim with a copy-paste of one continuous sentence from the "
    "source text (1-600 characters). Never paraphrase, shorten mid-sentence or "
    "merge two sentences: an unverified quote is discarded and your citation is "
    "lost. Do not invent sections, pages or quotes. governing_equations must "
    "use LaTeX strings. "
    "Rules for checks: return 1-3 checks. Each check has numeric inputs, the "
    "numeric expected outputs that the source section actually states (a "
    "worked example or a stated result, never a value you computed yourself), "
    "and 1-3 anchors. Every anchor quote must be copied verbatim from that "
    "section and must itself contain the stated number, for example "
    "'omega_0 = sqrt(50 / 2) = 5.0 rad/s'. A quote that does not contain the "
    "number cannot anchor it; a number that is not in the source must not be "
    "used as an expected value. "
    "standalone_html is optional: omit it unless you are confident you can "
    "write a complete, working HTML5 document (doctype first, inline CSS and "
    "JavaScript, a <canvas> with explicit width and height, a range input and a "
    "draw call on load, no external resources). A document that is missing any "
    "of those is discarded and the server renders its own page from the fields "
    "above, so never spend effort on a placeholder document."
)

_REPAIR_SYSTEM_PROMPT = (
    "Return only compact JSON for a working interactive lesson. Include exactly "
    "lab_title, summary (at most 300 characters), 1-2 params, series_js, at most "
    "one governing_equations item and one citation. Omit checks, compute_js, "
    "standalone_html and all optional fields. series_js must be a pure JavaScript "
    "(params) => ({x: number[], y: number[]}) function using Math only."
)

_HTML_FORBIDDEN: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"<\s*(iframe|frame|frameset|object|embed|form|base)\b", re.I), "embedded frame/object/form/base element"),
    (re.compile(r"<\s*link\b", re.I), "<link> element"),
    (re.compile(r"<\s*script\b[^>]*\bsrc\s*=", re.I), "external script"),
    (re.compile(r"(?<![\w-])(?:src|href)\s*=\s*[\"']\s*(?:https?:)?//", re.I), "remote src/href"),
    (re.compile(r"javascript\s*:", re.I), "javascript: URL"),
    (re.compile(r"@import\b", re.I), "CSS @import"),
    (re.compile(r"url\(\s*[\"']?\s*(?:https?:)?//", re.I), "remote CSS url()"),
    (re.compile(r"(?<![\w-])action\s*=\s*[\"']\s*https?://", re.I), "remote form action"),
]


def validate_html(html_text: Any) -> str:
    """Validate model HTML locally. Returns the accepted markup."""
    if not isinstance(html_text, str):
        raise ApiError("model_output_invalid", "standalone_html is not a string.")
    body = html_text.strip()
    # Salvage a document the model wrapped in a code fence or prefixed with a
    # sentence of commentary: keep the markup itself rather than failing the
    # whole generation (observed 2026-12-13 as "not an HTML document").
    fence = re.match(r"^```[a-zA-Z]*\s*\n(.*?)(?:\n```\s*)?$", body, re.S)
    if fence:
        body = fence.group(1).strip()
    if not body.lstrip().lower().startswith(("<!doctype", "<html")):
        start = re.search(r"<!doctype\s+html|<html\b", body, re.I)
        if start:
            body = body[start.start():].strip()
    # A canvas with no width/height renders at 300x150 CSS pixels and any code
    # that measures it can draw into a zero-sized bitmap, which shows the visitor
    # a blank plot (observed 2026-12-13). Give unsized canvases explicit pixels.
    body = re.sub(
        r"<canvas\b(?![^>]*\bwidth=)([^>]*)>",
        lambda m: f'<canvas width="640" height="320"{m.group(1)}>',
        body,
        flags=re.I,
    )
    if len(body.encode("utf-8")) > config.MAX_HTML_BYTES:
        raise ApiError(
            "model_output_invalid",
            "Generated HTML exceeds the 2 MiB application limit.",
            details={"max_bytes": config.MAX_HTML_BYTES},
        )
    lowered = body[:2000].lower()
    if not (lowered.lstrip().startswith("<!doctype html") or "<html" in lowered):
        raise ApiError("model_output_invalid", "standalone_html is not an HTML document.")
    if len(body.encode("utf-8")) < 800:
        raise ApiError(
            "model_output_invalid",
            "standalone_html is a stub, not a working lab.",
            details={"min_bytes": 800, "actual_bytes": len(body.encode("utf-8"))},
        )
    if "<script" not in body.lower():
        raise ApiError("model_output_invalid", "standalone_html has no inline script.")
    if not re.search(r"<\s*(input|button|select|canvas|range)\b", body, re.I):
        raise ApiError(
            "model_output_invalid",
            "standalone_html has no interactive control.",
        )
    for marker in ("placeholder", "will contain the full", "lorem ipsum", "todo:"):
        if marker in body.lower():
            raise ApiError(
                "model_output_invalid",
                "Generated HTML contains a placeholder instead of the lab.",
                details={"marker": marker},
            )
    for pattern, reason in _HTML_FORBIDDEN:
        if pattern.search(body):
            raise ApiError(
                "model_output_invalid",
                "Generated HTML contains disallowed content.",
                details={"reason": reason},
            )
    return body


def _strip_code_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped


def build_prompt(
    corpus: dict[str, Any], user_request: str, output_language: str, *, use_file: bool = False
) -> str:
    """Build the text part of the user message.

    In file mode the whole document travels as a provider
    ``file`` part and the text carries only the request, the metadata and the
    section list — no excerpt, so nothing is truncated. In inline mode the
    legacy excerpt path is kept as the honest fallback and says so when it had
    to cut the text.
    """
    section_lines = "\n".join(
        f"- {s['id']}: {s['label']} (pages {s['page_start']}-{s['page_end']})"
        for s in corpus["sections"]
    )
    header = (
        f"Lesson request: {user_request}\n"
        f"Output language: {output_language}\n\n"
        f"Source document: {corpus['display_name']} "
        f"({corpus['pages']} pages, {corpus['characters']} characters)\n\n"
        f"Sections (use these exact ids):\n{section_lines}\n\n"
    )
    if use_file:
        body = (
            "The complete source document is attached as a file on this message. "
            "Read the whole document; it is not excerpted or truncated. Quote the "
            "attached document verbatim.\n\n"
        )
    else:
        excerpt = corpus["text"]
        truncated = len(excerpt) > config.MAX_PROMPT_CHARS
        if truncated:
            excerpt = excerpt[: config.MAX_PROMPT_CHARS]
        body = (
            "Source text"
            + (" (truncated to fit the prompt budget)" if truncated else "")
            + f":\n<<<\n{excerpt}\n>>>\n\n"
        )
    return (
        header
        + body
        + "Keep the lesson focused: 1-3 numeric params, one series, at most 2 "
        "equations, at most 2 citations with verbatim quotes, a short "
        "explanation, and a plain-text summary under 1600 characters.\n"
        "Also return compute_js (one pure (params) => ({...numbers}) function "
        "using Math only, under 1200 characters, implementing the same formulas "
        "as the lab) and 1-2 checks anchored in verbatim quotes that state the "
        "expected numbers.\n"
        "Return JSON with lab_title, summary, params, series_js, x_param, "
        "x_label, y_label, governing_equations, citations, compute_js and checks. "
        "standalone_html is optional and usually omitted: the server renders the page. "
        "Be compact: the whole JSON must fit in about 4000 tokens."
    )


def build_repair_prompt(
    corpus: dict[str, Any], user_request: str, output_language: str, *, use_file: bool = False
) -> str:
    """Small second-chance prompt used only after malformed model JSON."""
    section_lines = ", ".join(str(s["id"]) for s in corpus["sections"])
    source = "The complete source document is attached." if use_file else "Use the supplied source excerpt."
    return (
        f"Lesson request: {user_request}\nOutput language: {output_language}\n"
        f"Source document: {corpus['display_name']}; sections: {section_lines}.\n{source}\n"
        "Return the compact JSON object now. Use only the exact fields requested by "
        "the repair schema; no markdown, commentary, checks or optional fields."
    )


def cache_key_for(corpus: dict[str, Any]) -> str:
    """Stable provider prompt-cache key for one document (its SHA-256)."""
    return f"{config.PROMPT_CACHE_KEY_PREFIX}{corpus['sha256']}"


def upload_file(
    api_key: str, filename: str, data: bytes, content_type: str | None = None
) -> dict[str, Any]:
    """Upload one document to ``POST /v1/files`` with purpose=assistants.

    Raises ApiError on any failure; the caller treats that as "use the inline
    fallback", never as a reason to reject the corpus. The key is only placed
    in the Authorization header.
    """
    if not data:
        raise ApiError("file_upload_failed", "The document is empty.")
    if len(data) > config.FILE_MAX_BYTES:
        raise ApiError(
            "file_upload_failed",
            "The document exceeds the provider's 50 MiB file ceiling.",
            details={"max_bytes": config.FILE_MAX_BYTES},
        )
    headers = {"Authorization": f"Bearer {api_key}"}
    files = {"file": (filename or "document", data, content_type or "application/octet-stream")}
    try:
        with httpx.Client(timeout=httpx.Timeout(config.FILE_UPLOAD_TIMEOUT_S, connect=10.0)) as client:
            response = client.post(
                config.SUBQ_FILES_URL,
                headers=headers,
                files=files,
                data={"purpose": "assistants"},
            )
    except httpx.TimeoutException as exc:
        raise ApiError("file_upload_failed", "The provider file upload timed out.") from exc
    except httpx.HTTPError as exc:
        raise ApiError(
            "file_upload_failed",
            "The provider file upload failed.",
            details={"reason": type(exc).__name__},
        ) from exc
    if response.status_code >= 400:
        raise ApiError(
            "file_upload_failed",
            "The provider rejected the file upload.",
            details={
                "upstream_status": response.status_code,
                "upstream_message": _error_message(response),
            },
        )
    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise ApiError("file_upload_failed", "The provider returned an unexpected upload response.") from exc
    file_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(file_id, str) or not file_id.startswith("file_"):
        raise ApiError("file_upload_failed", "The provider did not return a file id.")
    status = payload.get("status") if isinstance(payload.get("status"), str) else "uploaded"
    return {"file_id": file_id, "status": status}


def file_status(api_key: str, file_id: str) -> str:
    """One ``GET /v1/files/{id}``. Raises ApiError on transport/HTTP failure."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=httpx.Timeout(config.FILE_UPLOAD_TIMEOUT_S, connect=10.0)) as client:
            response = client.get(f"{config.SUBQ_FILES_URL}/{file_id}", headers=headers)
    except httpx.TimeoutException as exc:
        raise ApiError("file_upload_failed", "The provider file status poll timed out.") from exc
    except httpx.HTTPError as exc:
        raise ApiError(
            "file_upload_failed",
            "The provider file status poll failed.",
            details={"reason": type(exc).__name__},
        ) from exc
    if response.status_code >= 400:
        raise ApiError(
            "file_upload_failed",
            "The provider could not report the file status.",
            details={"upstream_status": response.status_code},
        )
    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise ApiError("file_upload_failed", "The provider returned an unexpected file status.") from exc
    status = payload.get("status") if isinstance(payload, dict) else None
    return status if isinstance(status, str) else "unknown"


def wait_until_processed(
    api_key: str,
    file_id: str,
    *,
    max_wait_s: float | None = None,
    poll_s: float | None = None,
) -> str:
    """Poll the file until ``processed`` within a bounded wait.

    Returns the final provider status (``processed`` on success). Raises
    ApiError when the file reports ``error`` or the bounded wait expires, so the
    caller can fall back to the inline excerpt instead of shipping a file the
    model cannot read.
    """
    budget = config.FILE_UPLOAD_MAX_WAIT_S if max_wait_s is None else max_wait_s
    deadline = time.monotonic() + budget
    interval = config.FILE_UPLOAD_POLL_S if poll_s is None else poll_s
    status = "uploaded"
    while True:
        status = file_status(api_key, file_id)
        if status == "processed":
            return status
        if status == "error":
            raise ApiError(
                "file_upload_failed",
                "The provider could not extract text from the uploaded document.",
                details={"provider_status": status},
            )
        if time.monotonic() + interval > deadline:
            raise ApiError(
                "file_upload_failed",
                "The uploaded document was not processed within the bounded wait.",
                details={"provider_status": status, "max_wait_s": int(budget)},
            )
        time.sleep(interval)


def delete_file(api_key: str, file_id: str) -> bool:
    """Best-effort ``DELETE /v1/files/{id}``. Never raises, never logs the key."""
    if not file_id:
        return False
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0)) as client:
            response = client.delete(f"{config.SUBQ_FILES_URL}/{file_id}", headers=headers)
        return 200 <= response.status_code < 300
    except Exception:  # noqa: BLE001 - cleanup must never break a request
        return False


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        return response.text[:300]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("type") or ""
            return str(message)[:300]
        if isinstance(error, str):
            return error[:300]
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail[:300]
    return json.dumps(payload)[:300]


def call_subq(
    api_key: str,
    corpus: dict[str, Any],
    user_request: str,
    output_language: str,
    *,
    context_mode: str | None = None,
    repair: bool = False,
) -> dict[str, Any]:
    """One bounded, non-retried generation call. Raises ApiError on failure.

    ``context_mode`` is ``"file"`` (the whole document is sent as a provider
    ``file`` part by ``file_id``, no excerpt, no truncation) or ``"inline"``
    (the legacy excerpt fallback). It defaults to file mode only when the corpus
    actually carries a ``file_id``; a file mode request without an id degrades
    to inline instead of sending a part the provider would reject.
    """
    has_file = bool(corpus.get("file_id"))
    mode = context_mode or ("file" if has_file else "inline")
    if mode == "file" and not has_file:
        mode = "inline"

    prompt_text = (
        build_repair_prompt(corpus, user_request, output_language, use_file=(mode == "file"))
        if repair
        else build_prompt(corpus, user_request, output_language, use_file=(mode == "file"))
    )
    if mode == "file":
        # The file part comes first so the cached prompt prefix (system prompt +
        # document) is identical across generations of the same book; the
        # request-specific text follows it.
        user_content: Any = [
            {"type": "file", "file_id": corpus["file_id"]},
            {"type": "text", "text": prompt_text},
        ]
    else:
        user_content = prompt_text

    payload = {
        "model": config.SUBQ_MODEL,
        "temperature": 1,
        "max_tokens": config.UPSTREAM_MAX_TOKENS,
        # Bound reasoning spend so the completion budget reaches the JSON body.
        "reasoning_effort": "low",
        # Verified in the SubQ Chat Completions reference (2026-12-13): a stable
        # per-prefix key; the body field wins over the x-session-id header.
        "prompt_cache_key": cache_key_for(corpus),
        "messages": [
            {"role": "system", "content": _REPAIR_SYSTEM_PROMPT if repair else _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "playable_lab_repair" if repair else "playable_lab",
                "strict": True,
                "schema": REPAIR_SCHEMA if repair else LAB_SCHEMA,
            },
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    started = time.monotonic()
    try:
        with httpx.Client(timeout=httpx.Timeout(config.UPSTREAM_TIMEOUT_S, connect=10.0)) as client:
            response = client.post(config.SUBQ_URL, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise ApiError(
            "upstream_timeout",
            "The SubQ request timed out.",
            retryable=True,
        ) from exc
    except httpx.HTTPError as exc:
        raise ApiError(
            "upstream_error",
            "The SubQ request failed before a response was received.",
            details={"reason": type(exc).__name__},
            retryable=True,
        ) from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)

    if response.status_code == 429:
        raise ApiError(
            "upstream_rate_limited",
            "SubQ rate limited this request.",
            retryable=True,
            details={"upstream_status": 429},
        )
    if response.status_code >= 400:
        raise ApiError(
            "upstream_error",
            "SubQ returned an error response.",
            retryable=response.status_code >= 500,
            details={
                "upstream_status": response.status_code,
                "upstream_message": _error_message(response),
            },
        )

    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        raise ApiError(
            "upstream_error",
            "SubQ returned an unexpected response shape.",
            details={"upstream_status": response.status_code},
        ) from exc
    usage = data.get("usage") if isinstance(data, dict) else None
    finish_reason = None
    try:
        finish_reason = data["choices"][0].get("finish_reason")
    except Exception:  # noqa: BLE001
        finish_reason = None
    if not isinstance(content, str) or not content.strip():
        raise ApiError(
            "model_output_invalid",
            "SubQ returned empty content.",
            details={
                "finish_reason": finish_reason,
                "completion_tokens": usage.get("completion_tokens") if isinstance(usage, dict) else None,
            },
        )

    input_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    output_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    # OpenAI-compatible providers report prompt-cache hits here; SubQ may omit the
    # whole block, so this stays None rather than being guessed.
    prompt_details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    cached_tokens = prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else None

    def _count(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return {
        "content": _strip_code_fences(content),
        "elapsed_ms": elapsed_ms,
        "input_tokens": _count(input_tokens),
        "output_tokens": _count(output_tokens),
        "cached_tokens": _count(cached_tokens),
        "model_reported": data.get("model") if isinstance(data.get("model"), str) else None,
        "context_mode": mode,
    }


def salvage_truncated_json(content: Any) -> str | None:
    """Close a structurally truncated JSON object without inventing values."""
    if not isinstance(content, str):
        return None
    text = _strip_code_fences(content).strip()
    start = text.find("{")
    if start < 0:
        return None
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in text[start:]:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            stack.append("]" if char == "[" else "}")
        elif char in "]}":
            if not stack or stack[-1] != char:
                return None
            stack.pop()
    if in_string or not stack:
        return None
    candidate = text + "".join(reversed(stack))
    try:
        json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return candidate


def parse_and_validate(content: str, corpus: dict[str, Any]) -> dict[str, Any]:
    """Parse model JSON and validate every field locally (never trust upstream).

    Current design: the server owns the page. The model supplies
    ``lab_title``, ``summary``, ``params``, ``series_js`` plus the existing
    ``compute_js``, ``governing_equations``, ``citations`` and ``checks``;
    ``standalone_html`` is optional and only used when it passes the acceptance
    gate. Everything except "no usable content at all" degrades into a working
    lab instead of failing the request.
    """
    try:
        obj = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ApiError(
            "model_output_invalid",
            "Model output was not valid JSON.",
            details={
                "reason": exc.__class__.__name__,
                "content_length": len(content),
                "content_head": content[:160],
                "content_tail": content[-80:],
            },
        ) from exc
    if not isinstance(obj, dict):
        raise ApiError(
            "model_output_invalid",
            "Model output is not a JSON object.",
            details={"reason": "not_object"},
        )

    title = _first_text(obj, ("lab_title", "title"), 200)
    summary = _lesson_text(obj, ("summary", "lesson_markdown"), lab_template.MAX_SUMMARY_CHARS)
    params = normalise_params(obj.get("params", obj.get("controls_schema")))
    series_js = verification.validate_series_js(obj.get("series_js"))
    if not title and not summary.strip() and not series_js:
        # Nothing usable at all: there is no lab to build a page from.
        raise ApiError(
            "model_output_invalid",
            "Model output has no usable lesson content.",
            details={"reason": "no_usable_content"},
        )
    degraded: list[str] = []
    if not title:
        title = _derive_title(summary, corpus)
        degraded.append("title_missing")
    if not summary.strip():
        summary = f"An interactive plot of {title}."
        degraded.append("summary_missing")
    if not params:
        params = [dict(lab_template.DEFAULT_PARAM)]
        degraded.append("params_missing")
    if not series_js:
        degraded.append("series_js_missing")
    # Which control is plotted on x (the swept variable). The model names it in
    # x_param; it must be one of the declared keys, and the first control is the
    # documented default.
    param_keys = {param["key"] for param in params}
    x_param = _first_text(obj, ("x_param",), 40)
    if x_param not in param_keys:
        if x_param:
            degraded.append("x_param_unknown")
        x_param = params[0]["key"]

    equations, dropped_equations = normalise_equations(obj.get("governing_equations"))
    if dropped_equations:
        degraded.append("equations_dropped")
    citations = _citations_lenient(obj.get("citations"), corpus)
    numeric = _numeric_lenient(obj.get("compute_js"), obj.get("checks"), corpus)
    if numeric.pop("degraded", None):
        degraded.append("numeric_check_unavailable")

    model_html, render_reasons = _model_document(obj.get("standalone_html"))
    if model_html is None and render_reasons != ["html_absent"]:
        degraded.append("model_html_rejected")

    parsed: dict[str, Any] = {
        "title": title,
        "summary": summary,
        "lesson_markdown": summary,
        "equations": equations,
        "citations": citations,
        "controls": [_as_control(param) for param in params],
        "params": params,
        "x_param": x_param,
        "x_label": _first_text(obj, ("x_label",), 60) or "x",
        "y_label": _first_text(obj, ("y_label",), 60) or params[0]["key"],
        "series_js": series_js,
        "series_source": "model" if series_js else "fallback",
        "series_report": {"status": "not_executed" if series_js else "no_series"},
        "compute_js": numeric["compute_js"],
        "checks": numeric["checks"],
        "model_html": model_html,
        "render_source": "model_html" if model_html else "template",
        "render_reasons": render_reasons,
        "degraded": degraded,
        "template_version": lab_template.TEMPLATE_VERSION,
    }
    parsed["html"] = _assemble_guarded(parsed)
    return parsed


def _assemble_guarded(parsed: dict[str, Any]) -> str:
    """Assemble the page; never let a render problem cost the visitor their lab.

    ``lab_template.build_lab`` budgets every input and is not expected to raise,
    but one rule is absolute: a parseable reply always yields a page. If rendering
    still fails, the minimal server shell ships instead.
    """
    try:
        return assemble_lab(parsed)
    except Exception:  # noqa: BLE001 - degrade, never fail the request
        parsed["render_source"] = "template"
        parsed["series_source"] = "fallback"
        parsed["series_budget_forced"] = True
        parsed["render_reasons"] = _merge_reasons(parsed.get("render_reasons"), ["assembly_fallback"])
        _append_degraded(parsed, ["assembly_fallback"])
        return lab_template.minimal_lab(
            title=parsed.get("title") or "Interactive lab", params=parsed.get("params")
        )


def _merge_reasons(existing: Any, extra: list[str]) -> list[str]:
    merged: list[str] = []
    for value in list(existing or []) + list(extra):
        text = str(value)[:40]
        if text and text not in merged:
            merged.append(text)
    return merged[:10]


def _append_degraded(parsed: dict[str, Any], codes: list[str]) -> None:
    degraded = parsed.setdefault("degraded", [])
    for code in codes:
        if code not in degraded:
            degraded.append(code)


def assemble_lab(parsed: dict[str, Any], series_source: str | None = None) -> str:
    """Render the page for ``parsed``, honouring the chosen render path."""
    if series_source is not None:
        parsed["series_source"] = series_source
    if parsed.get("render_source") == "model_html" and parsed.get("model_html"):
        return parsed["model_html"]
    result = lab_template.build_lab(
        title=parsed["title"],
        summary=parsed["summary"],
        params=parsed["params"],
        series_js=parsed.get("series_js"),
        series_source=parsed.get("series_source", "model"),
        x_label=parsed.get("x_label", "x"),
        y_label=parsed.get("y_label", "y"),
        x_param=parsed.get("x_param"),
        equations=parsed["equations"],
        citations=parsed["citations"],
        fallback_series_js=parsed.get("fallback_series_js"),
    )
    # Record what the shipped page actually draws, not what we wished it drew.
    parsed["series_source"] = result["series_source"]
    reasons = result.get("reasons") or []
    if reasons:
        parsed["render_reasons"] = _merge_reasons(parsed.get("render_reasons"), reasons)
        _append_degraded(parsed, reasons)
    if "series_too_large" in reasons:
        # The model series is fine but too big to embed; keep it from being
        # relabelled as the shipped series by a later series-sanity verdict.
        parsed["series_budget_forced"] = True
    if not result.get("gate_ok", True):  # pragma: no cover - floor render always gates
        _append_degraded(parsed, ["template_gate_incomplete"])
    return result["html"]


def apply_series_verdict(parsed: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Fold a sandbox series verdict into ``parsed`` and re-render if needed.

    A usable model series always wins. If probes find an inert declared control,
    the control is removed from the server-owned UI and the model curve is kept.
    A rejected or unavailable series keeps the model's page only if that page was
    model-authored (it passed the gate on its own); the template path always
    re-renders with the server series so the visitor is never shown a flat line.
    """
    parsed["series_report"] = report
    status = report.get("status")
    if status == "ok" and _series_contradicts_request(parsed):
        report = dict(report)
        report.update(status="rejected", reason="request_mismatch")
        parsed["series_report"] = report
        status = "rejected"
    if status == "ok":
        unused = [str(item) for item in report.get("unused_params") or []]
        if unused and parsed.get("render_source") != "model_html":
            declared = list(parsed.get("params") or [])
            kept = [param for param in declared if param.get("key") not in unused]
            # Keep one control if a broken model declared every control unused;
            # the page contract still requires a usable interactive lab. The
            # model series remains authoritative for the plotted curve.
            if not kept and declared:
                kept = [declared[0]]
            dropped = [param["key"] for param in declared if param not in kept]
            if dropped:
                parsed["params"] = kept
                parsed["controls"] = [_as_control(param) for param in kept]
                parsed["dropped_controls"] = _merge_reasons(
                    parsed.get("dropped_controls"), dropped
                )
                parsed["html"] = _assemble_guarded(parsed)
        # A valid model series that was budgeted out of the page is not what the
        # page draws: keep the truthful ``fallback`` label.
        if not parsed.get("series_budget_forced"):
            parsed["series_source"] = "model"
        return parsed
    if status in ("no_series", "rejected", "unavailable"):
        model_page = parsed.get("render_source") == "model_html"
        if status == "rejected" or not model_page:
            parsed["series_source"] = "fallback"
            _apply_fallback_labels(parsed)
            parsed["html"] = _assemble_guarded(parsed)
        elif model_page:
            # The shipped page is the model's own document drawing its own plot;
            # neither a server fallback nor a verified model series describes it.
            parsed["series_source"] = "model"
        if status == "rejected":
            parsed.setdefault("degraded", []).append("series_fallback")
        return parsed
    return parsed


def _series_contradicts_request(parsed: dict[str, Any]) -> bool:
    """Reject a finite curve whose declared axes contradict the requested lab."""
    body = " ".join(str(parsed.get(name) or "") for name in ("title", "summary", "x_label", "y_label")).lower()
    x = str(parsed.get("x_label") or "").lower()
    if re.search(r"orbit|orbital|satellite|gravity", body) and re.search(r"radius|distance", body):
        return "radius" not in x and "radius" not in str(parsed.get("x_param") or "").lower()
    if re.search(r"fluid|pressure|hydrostatic", body) and "depth" in body:
        return "depth" not in x and "depth" not in str(parsed.get("x_param") or "").lower()
    if re.search(r"time|oscillat|decay|damp", body) and re.search(r"displacement|response|position", body):
        return "time" not in x and "time" not in str(parsed.get("x_param") or "").lower()
    return False


def _fallback_for_request(parsed: dict[str, Any]) -> str:
    """Select a server-authored curve and x control for the requested quantity."""
    body = " ".join(str(parsed.get(name) or "") for name in ("title", "summary", "x_label", "y_label")).lower()
    params = list(parsed.get("params") or [])
    def move_key(pattern: str) -> None:
        for index, param in enumerate(params):
            if re.search(pattern, str(param.get("key") or "").lower()) or re.search(pattern, str(param.get("label") or "").lower()):
                if index:
                    params.insert(0, params.pop(index))
                parsed["params"] = params
                parsed["controls"] = [_as_control(item) for item in params]
                parsed["x_param"] = params[0]["key"]
                return
    if re.search(r"orbit|orbital|satellite|gravity", body):
        move_key(r"radius|distance|\br\b")
        parsed["x_label"] = "Orbital radius (m)"
        parsed["y_label"] = "Orbital speed (m/s)"
        return lab_template.FALLBACK_ORBIT_SERIES_JS
    if re.search(r"fluid|pressure|hydrostatic", body) and "depth" in body:
        move_key(r"depth|height|\bh\b")
        parsed["x_label"] = "Depth (m)"
        parsed["y_label"] = "Pressure (Pa)"
        return lab_template.FALLBACK_PRESSURE_SERIES_JS
    if re.search(r"time|oscillat|decay|damp", body):
        move_key(r"time|span|duration")
        parsed["x_label"] = "Time (s)"
        parsed["y_label"] = "Displacement (m)" if "displacement" in body else "Response"
        return lab_template.FALLBACK_TIME_SERIES_JS
    return lab_template.FALLBACK_SERIES_JS


def _apply_fallback_labels(parsed: dict[str, Any]) -> None:
    parsed["fallback_series_js"] = _fallback_for_request(parsed)
    """Keep a request-aware fallback from contradicting the lesson text."""
    body = " ".join(
        str(parsed.get(name) or "")
        for name in ("title", "summary", "x_label", "y_label")
    ).lower()
    if not re.search(r"\btime\b|over\s+time|vs\.?\s*time", body):
        return
    if not re.search(r"displacement|oscillat|decay|damp|response", body):
        return
    parsed["x_label"] = "time (s)"
    parsed["y_label"] = "displacement (m)" if "displacement" in body else "response"


def _first_text(obj: dict[str, Any], names: tuple[str, ...], limit: int) -> str:
    for name in names:
        value = obj.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()[:limit]
    return ""


def _lesson_text(obj: dict[str, Any], names: tuple[str, ...], limit: int) -> str:
    """Plain-text lesson body; HTML tags in a summary are stripped, not kept."""
    for name in names:
        value = obj.get(name)
        if isinstance(value, str) and value.strip():
            text = re.sub(r"<[^>]{1,200}>", " ", value)
            text = re.sub(r"[ \t]*\n[ \t]*", "\n", text).strip()
            return text[:limit]
    return ""


def _derive_title(summary: str, corpus: dict[str, Any]) -> str:
    first = re.split(r"(?<=[.!?])\s+", summary.strip())[0] if summary.strip() else ""
    first = first.strip().rstrip(".!?")
    if 3 <= len(first) <= 90:
        return first
    return f"Interactive lesson: {corpus.get('display_name', 'source document')}"[:90]


def normalise_params(raw: Any) -> list[dict[str, Any]]:
    """Keep 1-3 usable numeric parameters; drop anything unusable."""
    if not isinstance(raw, list):
        return []
    params: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if len(params) >= 3:
            break
        if not isinstance(item, dict):
            continue
        key = item.get("key", item.get("id"))
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", key):
            continue
        if key in seen:
            continue
        label = item.get("label")
        label = label.strip()[:80] if isinstance(label, str) and label.strip() else key
        numbers = {}
        for field in ("min", "max", "step", "default"):
            value = item.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if math.isfinite(float(value)):
                    numbers[field] = float(value)
        low = numbers.get("min", 0.0)
        high = numbers.get("max", low + 10.0)
        if not high > low:
            low, high = min(low, high), min(low, high) + 10.0
        step = numbers.get("step", (high - low) / 20)
        if not step > 0:
            step = (high - low) / 20
        default = min(max(numbers.get("default", low + (high - low) / 2), low), high)
        unit = item.get("unit")
        seen.add(key)
        params.append(
            {
                "key": key,
                "label": label,
                "min": low,
                "max": high,
                "step": step,
                "default": default,
                "unit": unit.strip()[:20] if isinstance(unit, str) else "",
            }
        )
    return params


def _as_control(param: dict[str, Any]) -> dict[str, Any]:
    """The public record shape the frontend already renders."""
    return {
        "id": param["key"],
        "type": "range",
        "label": param["label"],
        "min": param["min"],
        "max": param["max"],
        "step": param["step"],
        "default": param["default"],
        "unit": param["unit"],
    }


def normalise_equations(raw: Any) -> tuple[list[dict[str, Any]], bool]:
    """Keep up to ``MAX_EQUATIONS`` valid equations; report whether any dropped."""
    if not isinstance(raw, list):
        return [], bool(raw)
    kept: list[dict[str, Any]] = []
    dropped = False
    for item in raw:
        if len(kept) >= lab_template.MAX_EQUATIONS:
            dropped = True
            break
        if not isinstance(item, dict):
            dropped = True
            continue
        latex = item.get("latex")
        label = item.get("label")
        if not isinstance(latex, str) or not latex.strip() or len(latex) > 500:
            dropped = True
            continue
        if not isinstance(label, str) or not label.strip() or len(label) > 160:
            dropped = True
            continue
        kept.append({"latex": latex.strip(), "label": label.strip()})
    return kept, dropped


def _citations_lenient(raw: Any, corpus: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    try:
        return validate_citations(raw[:20], corpus)
    except ApiError:
        return []


def _numeric_lenient(raw_compute: Any, raw_checks: Any, corpus: dict[str, Any]) -> dict[str, Any]:
    """Accept the numeric self-check or report that it could not be accepted.

    A lab whose ``compute_js``/``checks`` cannot be validated still renders; the
    verification block then says ``not_run`` with the reason, so the visitor sees
    a working lab and the UI says the numbers are unproven.
    """
    try:
        accepted = verification.validate_output(raw_compute, raw_checks, corpus)
    except ApiError as exc:
        reason = str((exc.details or {}).get("reason") or exc.code)
        return {"compute_js": "", "checks": [], "degraded": reason}
    return accepted


def _model_document(raw: Any) -> tuple[str | None, list[str]]:
    """Return a model document only when it passes the acceptance gate."""
    if not isinstance(raw, str) or not raw.strip():
        return None, ["html_absent"]
    body = _salvage_document(raw)
    verdict = lab_template.accept_lab(body, {"source": "model_html"})
    if verdict["ok"]:
        return body, []
    return None, list(verdict["reasons"])[:8]


def _salvage_document(html_text: str) -> str:
    """Strip a code fence or leading commentary around a model document."""
    body = html_text.strip()
    fence = re.match(r"^```[a-zA-Z]*\s*\n(.*?)(?:\n```\s*)?$", body, re.S)
    if fence:
        body = fence.group(1).strip()
    if not body.lstrip().lower().startswith(("<!doctype", "<html")):
        start = re.search(r"<!doctype\s+html|<html\b", body, re.I)
        if start:
            body = body[start.start():].strip()
    return body


def validate_citations(raw: Any, corpus: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep only citations that verify against the source text.

    A model that paraphrases a quote, or mislabels a section, must not cost the
    user the whole lab — that made generation fail 422 on otherwise good output
    (observed 2026-12-13). Item-level problems are therefore dropped instead of
    rejected; only a malformed citations container is fatal. Dropped citations
    are never replaced or invented, so the UI can only ever show citations whose
    quote matched the source text.
    """
    if not isinstance(raw, list):
        raise ApiError("model_output_invalid", "citations is not an array.")
    if len(raw) > 20:
        raise ApiError("citation_invalid", "Too many citations.")
    by_id = {section["id"]: section for section in corpus["sections"]}
    accepted: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        section_id = item.get("section_id")
        page = item.get("page")
        quote = item.get("quote")
        section = by_id.get(section_id)
        if section is None:
            continue
        if not isinstance(page, int) or isinstance(page, bool):
            continue
        if not (section["page_start"] <= page <= section["page_end"]):
            continue
        if not isinstance(quote, str) or not (1 <= len(quote) <= 600):
            continue
        haystack = " ".join(ingest.section_text(corpus["pages_text"], section).split())
        needle = " ".join(quote.split())
        if not needle or needle not in haystack:
            continue
        accepted.append(
            {
                "id": f"c-{len(accepted) + 1}",
                "section_id": section_id,
                "page": page,
                "quote": needle,
            }
        )
    return accepted
