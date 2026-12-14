"""FastAPI application: upload -> parse -> generate -> store -> sandbox -> download.

Loopback-only by deployment command (127.0.0.1:8102). One process, no workers.
"""

from __future__ import annotations

import html
import json
import os
import pathlib
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import config, demo, file_context, generation, ingest, ratelimit, storage, subq, verification
from .errors import ApiError

WRAPPER_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
FRAME_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; font-src 'none'; connect-src 'none'; media-src 'none'; "
    "frame-src 'none'; form-action 'none'; base-uri 'none'"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    config.ensure_dirs()
    storage.init_db()
    # A pending row from a previous process can never finish: its worker thread
    # died with that process. Failing the abandoned rows is what keeps the app
    # from wedging on a lab the gallery and the UI can never resolve.
    storage.recover_stale_pending()
    generation.start()
    try:
        yield
    finally:
        generation.shutdown()


app = FastAPI(
    title=config.SERVICE_NAME,
    version=config.VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    return JSONResponse(
        exc.envelope(request_id),
        status_code=exc.status,
        media_type="application/json; charset=utf-8",
        headers=exc.headers or None,
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    error = ApiError("invalid_json", "The request could not be validated.", field="body")
    return JSONResponse(
        error.envelope(request_id),
        status_code=error.status,
        media_type="application/json; charset=utf-8",
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    code = "lab_not_found" if exc.status_code == 404 else "internal_error"
    message = "Resource not found." if exc.status_code == 404 else "Request failed."
    return JSONResponse(
        {
            "error": {
                "code": code,
                "message": message,
                "field": None,
                "retryable": False,
                "details": {},
            },
            "request_id": request_id,
        },
        status_code=exc.status_code,
        media_type="application/json; charset=utf-8",
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Internal exception text is never returned to the client.
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    error = ApiError("internal_error", "An internal error occurred.")
    return JSONResponse(
        error.envelope(request_id),
        status_code=500,
        media_type="application/json; charset=utf-8",
    )


def _ok(request: Request, payload: dict[str, Any], status: int = 200) -> JSONResponse:
    body = dict(payload)
    body["request_id"] = request.state.request_id
    return JSONResponse(body, status_code=status, media_type="application/json; charset=utf-8")


async def _bounded_body(request: Request, limit: int, code: str, message: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                raise ApiError(
                    code,
                    message,
                    field="file" if code == "upload_too_large" else None,
                    details={"max_bytes": limit},
                )
            chunks.append(chunk)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - client disconnect / malformed stream
        raise ApiError("invalid_json", "The request body could not be read.") from exc
    return b"".join(chunks)


async def _form_from_bytes(request: Request, body: bytes):
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return await Request(request.scope, receive).form()


def _file_context_text(parsed: dict[str, Any]) -> str:
    """Build the text handed to the provider as the document's context.

    Page markers are kept so a citation that names page N is still checkable
    against the same page locally, and so the model can quote by page.
    """
    pages = parsed.get("page_texts") or []
    if not pages:
        return str(parsed.get("text") or "")
    return "".join(
        f"\n\n===== PAGE {index} =====\n{text}"
        for index, text in enumerate(pages, start=1)
    )


def _safe_display_name(raw: str | None, fallback: str) -> str:
    candidate = (raw or fallback or "document").strip()
    candidate = os.path.basename(candidate.replace("\\", "/"))
    candidate = re.sub(r"[\x00-\x1f\x7f]", "", candidate).strip()
    if not candidate:
        candidate = "document"
    if len(candidate) > 120:
        candidate = candidate[:120]
    return candidate


def _corpus_record(corpus: dict[str, Any], include_text: bool = False) -> dict[str, Any]:
    record = {
        "id": corpus["id"],
        "display_name": corpus["display_name"],
        "media_type": corpus["media_type"],
        "sha256": corpus["sha256"],
        "bytes": corpus["bytes"],
        "pages": corpus["pages"],
        "characters": corpus["characters"],
        "sections": corpus["sections"],
        "token_estimate": ingest.token_estimate(corpus["characters"]),
        # File context: the mode that will be used
        # for generations plus whether the provider holds a processed file. The
        # provider file id itself is never exposed.
        "context_mode": corpus.get("context_mode") or "inline",
        "file_context": bool(corpus.get("file_id")),
        "file_status": corpus.get("file_status") or "",
        "file_uploaded_at": corpus.get("file_uploaded_at") or "",
        "file_owner": corpus.get("file_owner") or "",
        "created_at": corpus["created_at"],
    }
    if include_text:
        record["text"] = corpus.get("text", "")
    return record


def _lab_record(lab: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": lab["id"],
        "corpus_id": lab["corpus_id"],
        "status": lab["status"],
        "title": lab["title"],
        "lesson_markdown": lab["lesson_markdown"],
        "equations": lab["equations"],
        "citations": lab["citations"],
        "controls": lab["controls"],
        "citation_count": len(lab["citations"]),
        "equation_count": len(lab["equations"]),
        "html_sha256": lab["html_sha256"],
        "html_bytes": lab["html_bytes"],
        "generation": lab["generation"],
        "verification": lab["verification"],
        "demo": lab["demo"],
        "created_at": lab["created_at"],
        # Retention surface: when this lab stops being
        # retrievable. Derived from created_at + the configured TTL.
        "expires_at": lab.get("expires_at") or storage.expires_at_for(lab["created_at"]),
    }


def _verification_note(block: dict[str, Any]) -> str:
    """One honest line about the numeric check that ran.

    The word "verified" is deliberately absent: the sentence always says what
    was checked (compute_js against cited values, inside the sandbox limits).
    """
    status = block.get("status")
    checks = block.get("checks") if isinstance(block.get("checks"), int) else 0
    passed = block.get("passed") if isinstance(block.get("passed"), int) else 0
    if status == "passed":
        return (
            f"Numeric check: compute_js reproduced {passed} of {checks} cited "
            "values within 2%"
        )
    if status == "failed":
        return (
            f"Numeric check failed: {passed} of {checks} cited values reproduced "
            "- these numbers are unproven"
        )
    if status == "timeout":
        return "Numeric check hit the sandbox time limit - these numbers are unproven"
    if status == "unavailable":
        return "Numeric check unavailable (no sandbox on this host) - numbers are unproven"
    return "No numeric check ran for this lab - numbers are unproven"


def _status_record(lab: dict[str, Any]) -> dict[str, Any]:
    """Minimal poll payload for a lab that is not ready yet."""
    return {
        "id": lab["id"],
        "corpus_id": lab["corpus_id"],
        "status": lab["status"],
        "status_url": f"/api/labs/{lab['id']}",
        "created_at": lab["created_at"],
        "expires_at": lab.get("expires_at") or storage.expires_at_for(lab["created_at"]),
    }


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


def _bounded_int(
    raw: str | None,
    *,
    default: int,
    minimum: int,
    maximum: int,
    field: str,
) -> int:
    """Parse a bounded integer query parameter with a structured error."""
    if raw is None or raw == "":
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        raise ApiError(
            "invalid_json",
            f"{field} must be an integer.",
            field=field,
            details={"default": default, "min": minimum, "max": maximum},
        ) from None
    if value < minimum or value > maximum:
        raise ApiError(
            "invalid_json",
            f"{field} must be between {minimum} and {maximum}.",
            field=field,
            details={"default": default, "min": minimum, "max": maximum},
        )
    return value


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    return _ok(
        request,
        {"status": "ok", "service": config.SERVICE_NAME, "version": config.VERSION},
    )


@app.post("/api/corpora")
async def create_corpus(request: Request) -> JSONResponse:
    # Cheapest gate first: refuse before streaming or parsing an upload.
    ratelimit.enforce(ratelimit.UPLOAD_LIMITER, request)
    body = await _bounded_body(
        request,
        config.MAX_UPLOAD_BYTES + 1024 * 1024,
        "upload_too_large",
        "Upload exceeds the 40 MiB application limit.",
    )
    try:
        form = await _form_from_bytes(request, body)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - malformed multipart
        raise ApiError("invalid_json", "The multipart body could not be parsed.") from exc

    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise ApiError(
            "invalid_json", "A multipart field named 'file' is required.", field="file"
        )
    filename = (getattr(upload, "filename", "") or "").strip()
    extension = os.path.splitext(filename)[1].lower()
    if extension not in config.ALLOWED_UPLOADS:
        raise ApiError(
            "unsupported_media_type",
            "Only .pdf, .md and .markdown uploads are accepted.",
            field="file",
            details={"accepted": sorted(config.ALLOWED_UPLOADS)},
        )

    raw = upload.file.read(config.MAX_UPLOAD_BYTES + 1) if upload.file else b""
    if len(raw) > config.MAX_UPLOAD_BYTES:
        raise ApiError(
            "upload_too_large",
            "Upload exceeds the 40 MiB application limit.",
            field="file",
            details={"max_bytes": config.MAX_UPLOAD_BYTES},
        )
    if not raw:
        raise ApiError("document_unreadable", "The uploaded file is empty.", field="file")

    display_name = _safe_display_name(form.get("display_name"), filename)
    # Optional visitor BYOK key for the upload. It is only used
    # for this request's Authorization header and never stored, logged or
    # returned; the corpus row records which org now owns the provider file.
    visitor_key = form.get("api_key")
    if visitor_key is not None:
        if not isinstance(visitor_key, str) or len(visitor_key.strip()) > config.MAX_API_KEY_CHARS:
            raise ApiError("invalid_json", "api_key is invalid.", field="api_key")
        visitor_key = visitor_key.strip() or None
    key_source = "visitor" if visitor_key else "server"
    upload_key = visitor_key or config.read_subq_key()

    corpus_id = str(uuid.uuid4())
    temp_path = config.TMP_DIR / f"{corpus_id}.upload"
    config.ensure_dirs()
    try:
        temp_path.write_bytes(raw)
        parsed = ingest.parse_document(str(temp_path), extension, raw)
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass
    media_type = parsed["media_type"]

    # Upload the page-marked extracted text once; every later generation reads
    # the whole document by file_id. Any provider failure degrades to the inline
    # excerpt and records that choice rather than failing the upload.
    file_fields = file_context.attach_file(
        api_key=upload_key,
        key_source=key_source,
        filename=display_name or filename,
        data=raw,
        content_type=media_type,
        text=_file_context_text(parsed),
    )

    record = {
        "id": corpus_id,
        "display_name": display_name,
        "media_type": media_type,
        "sha256": ingest.sha256_of(raw),
        "bytes": len(raw),
        "pages": parsed["pages"],
        "characters": parsed["characters"],
        "sections": parsed["sections"],
        "token_estimate": ingest.token_estimate(parsed["characters"]),
        "created_at": _now(),
        **file_fields,
    }
    storage.insert_corpus(record, parsed["text"], parsed["page_texts"])
    return _ok(request, {"corpus": _corpus_record(record)}, status=201)


# One generation job per process. The slot is acquired by the
# request path and released by the background worker's ``finally``: the HTTP
# request no longer waits for the provider (a public tunnel cuts it at ~100 s),
# but a second POST is still refused with 409 while a job is running
# (single-flight).
_GENERATION_LOCK = generation.SLOT


@app.post("/api/labs")
async def create_lab(request: Request) -> JSONResponse:
    # Single-flight guard first: a rejected state conflict should not spend the
    # caller's rate-limit budget. ``try_acquire`` is a non-blocking, atomic
    # claim, so a second request is refused instead of queued.
    if not _GENERATION_LOCK.try_acquire():
        raise ApiError(
            "generation_in_progress",
            "Another lab generation is already running; retry when it finishes.",
            retryable=True,
            headers={"Retry-After": "5"},
        )
    handed_off = False
    try:
        ratelimit.enforce(ratelimit.GENERATION_LIMITER, request)
        response, handed_off = await _create_lab(request)
        return response
    finally:
        # The worker frees the slot when it settles the row. Anything that fails
        # before the job is queued must release it here or the app would wedge.
        if not handed_off:
            _GENERATION_LOCK.release()


async def _read_lab_payload(request: Request) -> dict[str, Any]:
    """Parse and validate the POST /api/labs body (no provider work).

    Everything that can be refused synchronously stays synchronous: a bad body,
    an unknown corpus or a missing key is a plain 4xx and never creates a
    ``pending`` row a client would poll forever.
    """
    body = await _bounded_body(
        request,
        config.MAX_JSON_BODY_BYTES,
        "invalid_json",
        "The JSON body is too large.",
    )
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError("invalid_json", "The request body is not valid JSON.", field="body") from exc
    if not isinstance(payload, dict):
        raise ApiError("invalid_json", "The request body must be a JSON object.", field="body")

    allowed = {"corpus_id", "request", "output_language", "api_key", "demo"}
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ApiError(
            "invalid_json", "Unknown request fields were rejected.", field="body",
            details={"unknown_fields": unknown},
        )

    corpus_id = payload.get("corpus_id")
    if not isinstance(corpus_id, str) or not corpus_id.strip():
        raise ApiError("invalid_json", "corpus_id must be a string.", field="corpus_id")
    user_request = payload.get("request")
    if not isinstance(user_request, str) or not user_request.strip():
        raise ApiError("invalid_json", "request must be a non-empty string.", field="request")
    if len(user_request) > config.MAX_REQUEST_CHARS:
        raise ApiError(
            "invalid_json",
            f"request exceeds the {config.MAX_REQUEST_CHARS}-character limit.",
            field="request",
        )
    output_language = payload.get("output_language", "en")
    if not isinstance(output_language, str) or not re.fullmatch(r"[A-Za-z-]{2,16}", output_language):
        raise ApiError("invalid_json", "output_language is invalid.", field="output_language")
    api_key = payload.get("api_key")
    if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
        raise ApiError("invalid_json", "api_key is invalid.", field="api_key")
    demo_flag = payload.get("demo", False)
    if not isinstance(demo_flag, bool):
        raise ApiError("invalid_json", "demo must be a boolean.", field="demo")

    corpus = storage.get_corpus(corpus_id.strip())
    if corpus is None:
        raise ApiError("corpus_not_found", "No corpus exists with that id.", field="corpus_id")

    return {
        "corpus": corpus,
        "user_request": user_request.strip(),
        "output_language": output_language,
        "api_key": api_key,
        # Which key's organization this call uses; a provider file is only
        # readable by the org that uploaded it.
        "byok": bool(api_key),
        "demo": demo_flag,
    }


async def _create_lab(request: Request) -> tuple[JSONResponse, bool]:
    """Handle a validated generation request.

    Returns the response and whether the single-flight slot was handed to the
    background worker (``True``) or must be released by the route (``False``).
    ``demo: true`` stays synchronous: it is a canned fixture with no provider
    call and nothing to wait for, so it keeps its existing ``201`` contract.
    """
    payload = await _read_lab_payload(request)
    corpus = payload["corpus"]
    user_request = payload["user_request"]

    if payload["demo"]:
        canned = demo.build_demo_lab(corpus, user_request)
        html_text = subq.validate_html(canned["html"])
        lab = {
            "id": str(uuid.uuid4()),
            "corpus_id": corpus["id"],
            "status": "ready",
            "title": canned["title"],
            "lesson_markdown": canned["lesson_markdown"],
            "equations": canned["equations"],
            "citations": canned["citations"],
            "controls": canned["controls"],
            "html_sha256": ingest.sha256_of(html_text.encode("utf-8")),
            "html_bytes": len(html_text.encode("utf-8")),
            "generation": {
                "model": "demo-fixture",
                "provider": "demo",
                "elapsed_ms": 0,
            },
            # Demo mode is a canned fixture with no compute_js, so no numeric
            # check ran. The status says so instead of claiming a check.
            "verification": verification.not_run_block(
                "Demo fixture: no compute_js was generated, so no numeric check ran."
            ),
            "demo": True,
            "created_at": _now(),
        }
        storage.insert_lab(lab, html_text, demo=True)
        return _ok(request, {"lab": _lab_record(lab)}, status=201), False

    key = (payload["api_key"] or "").strip() or config.read_subq_key()
    if not key:
        raise ApiError(
            "upstream_error",
            "No SubQ API key is configured; request demo mode or supply api_key.",
            status=400,
            field="api_key",
            details={"demo_available": True},
        )

    # Reserve the row and the slot before returning, so the client's very next
    # poll always finds the lab (see POST /api/labs).
    lab_id = generation.new_lab_id()
    created_at = _now()
    storage.insert_pending_lab(lab_id, corpus["id"], created_at)
    try:
        generation.submit(
            generation.run_job,
            lab_id,
            corpus["id"],
            key,
            user_request,
            payload["output_language"],
            payload["byok"],
        )
    except RuntimeError:
        storage.mark_lab_failed(
            lab_id,
            {
                "code": "internal_error",
                "message": "The generation worker is unavailable.",
                "retryable": True,
                "details": {},
            },
        )
        raise ApiError("internal_error", "The generation worker is unavailable.") from None

    return (
        _ok(
            request,
            {
                "lab": {
                    "id": lab_id,
                    "corpus_id": corpus["id"],
                    "status": "pending",
                    "status_url": f"/api/labs/{lab_id}",
                    "created_at": created_at,
                    "expires_at": storage.expires_at_for(created_at),
                }
            },
            status=202,
        ),
        True,
    )


@app.get("/api/labs")
async def list_labs(request: Request) -> JSONResponse:
    """Paginated gallery of stored labs, newest first.

    Safe metadata only: no HTML body, lesson text, filesystem path, provider
    payload or generation internals. The studio UI can render the gallery from
    this route without any frontend change to the generation flow.
    """
    limit = _bounded_int(
        request.query_params.get("limit"),
        default=config.GALLERY_DEFAULT_LIMIT,
        minimum=1,
        maximum=config.GALLERY_MAX_LIMIT,
        field="limit",
    )
    offset = _bounded_int(
        request.query_params.get("offset"),
        default=0,
        minimum=0,
        maximum=config.GALLERY_MAX_OFFSET,
        field="offset",
    )
    labs, total = storage.list_labs(limit=limit, offset=offset)
    return _ok(
        request,
        {
            "labs": labs,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "total": total,
                "returned": len(labs),
                "has_more": offset + len(labs) < total,
            },
            # Retention is part of the response, not UI folklore: a client can
            # show the policy and a countdown without guessing.
            "retention": {
                "ttl_seconds": config.lab_ttl_seconds(),
                "max_labs": config.max_labs_retained(),
                "total": storage.retained_total(),
            },
        },
    )


@app.get("/api/labs/{lab_id}")
async def get_lab(request: Request, lab_id: str) -> JSONResponse:
    """Poll one lab.

    Always ``200`` when the id exists, so a client can tell "still working" from
    "this id is wrong": ``status`` is ``pending``, ``ready`` or ``failed``. A
    failed lab carries the same structured error envelope the synchronous route
    used to return inline; no exception text, path or provider payload is
    exposed.
    """
    lab = storage.get_active_lab(lab_id)
    if lab is None:
        raise ApiError("lab_not_found", "No lab exists with that id.")
    if lab["status"] == "ready":
        return _ok(request, {"lab": _lab_record(lab)})
    payload: dict[str, Any] = {"lab": _status_record(lab)}
    if lab["status"] == "failed":
        payload["error"] = lab["error"] or {
            "code": "internal_error",
            "message": "The generation failed.",
            "field": None,
            "retryable": False,
            "details": {},
        }
    return _ok(request, payload)


@app.get("/api/samples")
async def list_samples(request: Request) -> JSONResponse:
    samples: list[dict[str, Any]] = []
    if config.SAMPLE_DIR.is_dir():
        for entry in sorted(config.SAMPLE_DIR.iterdir()):
            if not entry.is_file():
                continue
            extension = entry.suffix.lower()
            if extension not in config.SAMPLE_EXTENSIONS:
                continue
            # Documentation files live beside the corpora but are not offerable
            # as study material in the picker.
            if entry.name.lower().startswith(("readme", "license", ".")):
                continue
            try:
                data = entry.read_bytes()
            except OSError:
                continue
            digest = ingest.sha256_of(data)
            samples.append(
                {
                    "id": f"sample-{digest[:16]}",
                    "display_name": entry.name,
                    "filename": entry.name,
                    "media_type": config.ALLOWED_UPLOADS[extension],
                    "bytes": len(data),
                    "sha256": digest,
                }
            )
    return _ok(request, {"samples": samples, "count": len(samples)})


def _status_page(lab: dict[str, Any]) -> HTMLResponse:
    """Host page for a lab that is not ready yet.

    A pending lab cannot be framed yet, so the wrapper shows the polling state
    and refreshes itself every few seconds with a ``<meta http-equiv="refresh">``
    — no script, so the wrapper CSP stays script-free. A failed lab shows the
    structured code only; the wrapper never renders untrusted provider text.
    """
    pending = lab["status"] == "pending"
    if pending:
        heading = "Generating this lab…"
        detail = (
            "The lab is being generated in the background. This page refreshes "
            "every 4 seconds and shows the result when it is ready."
        )
        refresh = '<meta http-equiv="refresh" content="4">'
    else:
        error = lab.get("error") or {}
        code = html.escape(str(error.get("code") or "internal_error"))
        heading = "This lab could not be generated"
        detail = (
            f"Failure code: <code>{code}</code>. Start a new generation from the studio; "
            "the failure is stored with the lab and can be retried safely."
        )
        refresh = ""
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
{refresh}
<title>{html.escape(heading)}</title>
<style>
  html,body {{ margin:0; height:100%; background:#0f172a; color:#e2e8f0;
    font:16px/1.5 system-ui, sans-serif; }}
  main {{ max-width:42rem; margin:0 auto; padding:48px 20px; }}
  h1 {{ font-size:1.15rem; margin:0 0 12px; }}
  p {{ margin:0; color:#94a3b8; }}
  code {{ color:#7dd3fc; }}
</style>
</head>
<body>
<main>
  <h1>{html.escape(heading)}</h1>
  <p>{detail}</p>
</main>
</body>
</html>
"""
    return HTMLResponse(
        page,
        status_code=200,
        headers={
            "Content-Security-Policy": WRAPPER_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@app.get("/lab/{lab_id}")
async def lab_wrapper(request: Request, lab_id: str) -> HTMLResponse:
    lab = storage.get_active_lab(lab_id)
    if lab is None:
        raise ApiError("lab_not_found", "No lab exists with that id.")
    if lab["status"] != "ready":
        return _status_page(lab)
    title = html.escape(lab["title"])
    check_note = html.escape(_verification_note(lab.get("verification") or {}))
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{title}</title>
<style>
  html,body {{ margin:0; height:100%; background:#0f172a; color:#e2e8f0;
    font:16px/1.4 system-ui, sans-serif; }}
  header {{ display:flex; gap:12px; align-items:center; justify-content:space-between;
    padding:10px 16px; border-bottom:1px solid #334155; flex-wrap:wrap; }}
  h1 {{ font-size:1rem; margin:0; }}
  a {{ color:#7dd3fc; }}
  .meta {{ font-size:.8rem; color:#94a3b8; }}
  iframe {{ display:block; width:100%; height:calc(100% - 57px); border:0;
    background:#fff; }}
</style>
</head>
<body>
<header>
  <h1>{title}</h1>
  <div class="meta">
    {check_note}
    &middot; Sandboxed preview (allow-scripts, no same-origin)
    &middot; <a href="/api/labs/{lab_id}/download" rel="noopener">Download HTML</a>
  </div>
</header>
<iframe title="{title}" src="/lab/{lab_id}/frame"
        sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe>
</body>
</html>
"""
    return HTMLResponse(
        page,
        status_code=200,
        headers={
            "Content-Security-Policy": WRAPPER_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@app.get("/lab/{lab_id}/frame")
async def lab_frame(lab_id: str) -> HTMLResponse:
    lab = storage.get_active_lab(lab_id)
    if lab is None:
        raise ApiError("lab_not_found", "No lab exists with that id.")
    if lab["status"] != "ready":
        return HTMLResponse(
            "<!DOCTYPE html><html><body style=\"margin:0;background:#0f172a\"></body></html>",
            status_code=200,
            headers={
                "Content-Security-Policy": FRAME_CSP,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )
    return HTMLResponse(
        lab["html"],
        status_code=200,
        headers={
            "Content-Security-Policy": FRAME_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/labs/{lab_id}/download")
async def download_lab(lab_id: str) -> Response:
    lab = storage.get_active_lab(lab_id)
    if lab is None:
        raise ApiError("lab_not_found", "No lab exists with that id.")
    if lab["status"] != "ready":
        raise ApiError(
            "download_not_allowed",
            "This lab has no downloadable artifact yet.",
            retryable=lab["status"] == "pending",
            details={"status": lab["status"]},
        )
    slug = re.sub(r"[^A-Za-z0-9]+", "-", lab["title"]).strip("-").lower()[:60] or "lab"
    filename = f"{slug}-{lab_id[:8]}.html"
    return Response(
        content=lab["html"].encode("utf-8"),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# --- Studio UI -------------------------------------------------------------
# Mounted LAST so every API and /lab route registered above wins the match; the
# static mount only catches the leftover paths (/, /styles.css, /app.js, ...).
_FRONTEND_DIR = (pathlib.Path(__file__).resolve().parent.parent / "frontend")
if _FRONTEND_DIR.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(_FRONTEND_DIR), html=True),
        name="studio",
    )
