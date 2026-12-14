"""Background generation for ``POST /api/labs``.

A public tunnel cuts an HTTP request at ~100 s, while one live generation takes
100–170 s. The route therefore stops holding the request open: it validates,
reserves the single-flight slot, stores a ``pending`` row and returns ``202``
with a ``status_url``. The provider call runs on one background thread and
promotes that row to ``ready`` or ``failed``.

Design constraints kept from the synchronous version:

* one generation per process — the slot is acquired by the request and released
  by the worker's ``finally``, whether the job succeeds or fails;
* the model output is still parsed and validated locally before anything is
  stored;
* a failure stores only the structured envelope (code/message/retryable), never
  exception text, provider payloads or credentials.

Design note: the page is no longer part of the model's one shot. The server
renders the skeleton, so a thin or malformed model document cannot fail the
request — it is replaced by the template. Every degradation is recorded on the
``generation`` block instead of being hidden.
"""

from __future__ import annotations

import threading
import uuid
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import config, file_context, ingest, lab_template, storage, subq, verification
from .errors import ApiError


class GenerationSlot:
    """Single-flight slot shared by the request path and the worker thread.

    A ``threading.Lock`` is used on purpose: the HTTP handler only ever tries a
    non-blocking acquire (a refusal is ``409``, never a queue), and the worker
    releases it from its own thread in ``finally``. No event-loop scheduling is
    involved, so a closed loop, a client disconnect or a process teardown cannot
    strand the slot.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def busy(self) -> bool:
        return self._lock.locked()

    def try_acquire(self) -> bool:
        return self._lock.acquire(blocking=False)

    def release(self) -> None:
        try:
            self._lock.release()
        except RuntimeError:
            # Already released (double release on an error path); never raise
            # from cleanup.
            pass


SLOT = GenerationSlot()

_pool: ThreadPoolExecutor | None = None
_pool_guard = threading.Lock()


def start() -> None:
    """Create the one-worker pool (idempotent)."""
    global _pool
    with _pool_guard:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="labgen")


def shutdown() -> None:
    """Stop accepting work. An in-flight provider call is not cancelled."""
    global _pool
    with _pool_guard:
        pool, _pool = _pool, None
    if pool is not None:
        # Queued jobs still run: cancelling one would leave its row pending and
        # its single-flight slot held. A running provider call is not aborted.
        pool.shutdown(wait=False, cancel_futures=False)


def submit(job, *args) -> None:
    """Queue one job on the background worker. Raises RuntimeError if stopped."""
    start()
    pool = _pool
    if pool is None:  # pragma: no cover - defensive, start() just created it
        raise RuntimeError("generation worker is not running")
    pool.submit(job, *args)


def safe_error(error: BaseException) -> dict[str, Any]:
    """The storable failure state: the public envelope only."""
    if isinstance(error, ApiError):
        return {
            "code": error.code,
            "message": error.message,
            "field": error.field,
            "retryable": error.retryable,
            "details": error.details,
        }
    return {
        "code": "internal_error",
        "message": "An internal error occurred.",
        "field": None,
        "retryable": False,
        "details": {},
    }


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def generation_facts(result: dict[str, Any], parsed: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the stored `generation` block from observed facts only.

    `elapsed_ms` is measured locally around the provider call; every other value
    comes from the provider response. A field the provider did not report is
    omitted rather than guessed or filled with a placeholder.

    ``parsed`` adds the local render facts: which render path produced the
    page, which series ran, and every bounded degradation reason.
    """
    facts: dict[str, Any] = {
        "model": result.get("model_reported") or config.SUBQ_MODEL,
        "provider": "subq",
        "elapsed_ms": int(result["elapsed_ms"]),
    }
    # Which document-context mode actually ran: "file" means the
    # whole document went as a provider file part, "inline" the excerpt fallback.
    mode = result.get("context_mode")
    if mode in ("file", "inline"):
        facts["context_mode"] = mode
        reason = result.get("context_mode_reason")
        if mode == "inline" and isinstance(reason, str) and reason:
            facts["context_mode_reason"] = reason
    for key in ("input_tokens", "output_tokens", "cached_tokens"):
        value = result.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            facts[key] = value
    if parsed is not None:
        facts["render_source"] = parsed.get("render_source", "template")
        if parsed.get("render_source") == "model_html":
            facts["render_path"] = "model document passed the acceptance gate"
        else:
            facts["render_path"] = "server-rendered skeleton"
            reasons = [str(item)[:40] for item in parsed.get("render_reasons") or []][:8]
            if reasons:
                facts["render_reasons"] = reasons
        facts["series_source"] = parsed.get("series_source", "fallback")
        report = parsed.get("series_report") or {}
        status = report.get("status")
        if isinstance(status, str):
            facts["series_status"] = status
        if report.get("reason"):
            facts["series_reason"] = str(report["reason"])[:40]
        if parsed.get("series_budget_forced"):
            facts["series_embedded"] = False
        dropped_controls = [str(item)[:40] for item in parsed.get("dropped_controls") or []][:8]
        if dropped_controls:
            facts["dropped_controls"] = dropped_controls
        if parsed.get("numeric_unavailable_reason"):
            facts["numeric_reason"] = str(parsed["numeric_unavailable_reason"])[:40]
        if parsed.get("salvage"):
            facts["salvage"] = parsed["salvage"]
        facts["template_version"] = parsed.get("template_version", "")
        degraded = [str(item)[:40] for item in parsed.get("degraded") or []][:12]
        if degraded:
            facts["degraded"] = degraded
    return facts


def run_job(
    lab_id: str,
    corpus_id: str,
    api_key: str,
    user_request: str,
    output_language: str,
    byok: bool = False,
) -> None:
    """Worker entry point: generate one lab and settle its row.

    Runs on the background thread. Every outcome is persisted, and the
    single-flight slot is released in ``finally`` on both paths. ``byok`` says
    whether the caller supplied the key for this call, which decides whether the
    corpus's provider file is readable by this org.
    """
    try:
        corpus = storage.get_corpus(corpus_id)
        if corpus is None:
            raise ApiError("corpus_not_found", "No corpus exists with that id.", field="corpus_id")

        context_mode, context_reason = file_context.context_for_generation(corpus, byok=byok)
        result = subq.call_subq(
            api_key, corpus, user_request, output_language, context_mode=context_mode
        )
        result["context_mode"] = result.get("context_mode") or context_mode
        if result["context_mode"] == "inline" and context_reason and corpus.get("file_id"):
            result["context_mode_reason"] = context_reason
        # A malformed first reply is repairable. Salvage a structurally truncated
        # object before spending a second provider call; otherwise ask once for a
        # compact schema that cannot reproduce the output-ceiling failure.
        try:
            parsed = subq.parse_and_validate(result["content"], corpus)
        except ApiError as exc:
            reason = exc.details.get("reason") if isinstance(exc.details, dict) else None
            repairable = exc.code == "model_output_invalid" and reason in {
                "JSONDecodeError", "not_object"
            }
            if not repairable:
                raise
            salvaged = subq.salvage_truncated_json(result.get("content"))
            if salvaged is not None:
                try:
                    parsed = subq.parse_and_validate(salvaged, corpus)
                    parsed["salvage"] = "truncated_json"
                except ApiError:
                    salvaged = None
            if salvaged is None:
                repaired = subq.call_subq(
                    api_key,
                    corpus,
                    user_request,
                    output_language,
                    context_mode=context_mode,
                    repair=True,
                )
                repaired["context_mode"] = repaired.get("context_mode") or context_mode
                if repaired["context_mode"] == "inline" and context_reason and corpus.get("file_id"):
                    repaired["context_mode_reason"] = context_reason
                result = repaired
                try:
                    parsed = subq.parse_and_validate(result["content"], corpus)
                    parsed["salvage"] = "compact_retry"
                except ApiError as repair_exc:
                    if repair_exc.code != "model_output_invalid":
                        raise
                    # The corpus and request themselves are usable even when both
                    # model replies are not. Build a conservative lab without
                    # executing any provider text.
                    safe_title = (user_request.strip() or "Interactive lesson")[:120]
                    safe_obj = {
                        "lab_title": safe_title,
                        "summary": f"Interactive lab for {user_request.strip() or 'the selected lesson'}."[:300],
                        "params": [dict(lab_template.DEFAULT_PARAM)],
                        "governing_equations": [],
                        "citations": [],
                    }
                    parsed = subq.parse_and_validate(json.dumps(safe_obj), corpus)
                    parsed["salvage"] = "safe_skeleton"
                    parsed.setdefault("degraded", []).append("model_json_unusable")

        report = verification.series_sanity(
            parsed.get("series_js"),
            verification.series_param_sets(parsed["params"]),
            claims=verification.claims_dynamic(f"{parsed['title']} {parsed['summary']}"),
            x_param=parsed.get("x_param"),
        )
        parsed = subq.apply_series_verdict(parsed, report)
        html_text = parsed["html"]
        # Numeric self-check: run compute_js in the hardened
        # sandbox against the anchored expectations. A numeric miss keeps the
        # lab (verification.status = "failed"); a lab whose compute_js could not
        # be accepted keeps the page with verification.status = "not_run".
        # A broken compute_js is a model typo, not a reason to withhold the lab:
        # it degrades to "not_run" instead of failing the request.
        if parsed["compute_js"] and parsed["checks"]:
            try:
                verification_block = verification.verify(parsed["compute_js"], parsed["checks"])
            except ApiError as exc:
                if exc.code != "model_output_invalid":
                    raise
                if "numeric_check_unavailable" not in parsed.setdefault("degraded", []):
                    parsed["degraded"].append("numeric_check_unavailable")
                reason = exc.details.get("reason") if isinstance(exc.details, dict) else None
                if isinstance(reason, str) and reason:
                    parsed["numeric_unavailable_reason"] = reason[:40]
                verification_block = verification.not_run_block(
                    "The lab's numeric self-check could not run, so its numbers are unproven."
                )
        else:
            verification_block = verification.not_run_block(
                "No numeric check could be validated for this lab, so its numbers "
                "are unproven."
            )
        record = {
            "id": lab_id,
            "corpus_id": corpus["id"],
            "status": "ready",
            "title": parsed["title"],
            "lesson_markdown": parsed["lesson_markdown"],
            "equations": parsed["equations"],
            "citations": parsed["citations"],
            "controls": parsed["controls"],
            "verification": verification_block,
            "html_sha256": ingest.sha256_of(html_text.encode("utf-8")),
            "html_bytes": len(html_text.encode("utf-8")),
            "generation": generation_facts(result, parsed),
            "demo": False,
            "created_at": _now(),
        }
        if not storage.mark_lab_ready(lab_id, record, html_text, demo=False):
            # Another writer settled the row first (stale recovery); leave it.
            return
    except BaseException as exc:  # noqa: BLE001 - all outcomes must be persisted
        storage.mark_lab_failed(lab_id, safe_error(exc))
    finally:
        SLOT.release()


def new_lab_id() -> str:
    return str(uuid.uuid4())
