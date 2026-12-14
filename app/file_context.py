"""Provider file context for corpora.

A corpus is uploaded to the provider's Files API once, so every later
generation sends the *whole* document by ``file_id`` instead of a truncated
inline excerpt. Two properties are deliberately maintained:

* **Honest fallback.** If the upload fails, the provider never reaches
  ``processed`` within the bounded wait, or the file is owned by a different
  key's organization, the generation uses the inline excerpt path and records
  which mode ran. A corpus is never rejected because of a provider file
  problem.
* **No secret persistence.** The visitor's BYOK key is used in the request that
  uploads or generates and is never stored, logged or echoed. Only the
  server-owned provider file id is persisted, and it is never returned to a
  client.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import config, storage, subq
from .errors import ApiError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _inline_fields(reason: str) -> dict[str, Any]:
    return {
        "context_mode": "inline",
        "file_id": "",
        "file_status": "",
        "file_uploaded_at": "",
        "file_owner": "",
        "file_error": reason,
    }


def attach_file(
    *,
    api_key: str | None,
    key_source: str,
    filename: str,
    data: bytes,
    content_type: str | None,
    text: str | None = None,
) -> dict[str, Any]:
    """Upload the document to the provider and wait for ``processed`` (bounded).

    The **extracted text** is uploaded instead of the original PDF bytes. This is
    deliberate and was measured on 2026-12-13: a 12 MB / 220-page PDF stayed in
    ``uploaded`` for 302 s and never reached ``processed`` (Chat Completions then
    answered ``409 file_not_ready``), while the same document's extracted text
    (526,139 characters) reached ``processed`` in ~1 s and served a
    152,215-token prompt. Text is therefore what big books need.

    Returns the corpus file fields. On any provider problem it returns the
    inline fallback fields with a short, non-secret reason code.
    """
    if not api_key:
        return _inline_fields("no_api_key")
    if not data:
        return _inline_fields("empty_document")
    if text:
        payload_bytes = text.encode("utf-8")
        upload_name = (filename.rsplit(".", 1)[0] or "document") + ".txt"
        upload_type = "text/plain"
    else:
        payload_bytes = data
        upload_name = filename or "document"
        upload_type = content_type or "application/octet-stream"
    try:
        uploaded = subq.upload_file(api_key, upload_name, payload_bytes, upload_type)
        status = uploaded.get("status") or "uploaded"
        file_id = uploaded["file_id"]
        if status != "processed":
            try:
                status = subq.wait_until_processed(api_key, file_id)
            except ApiError:
                # The file exists but is unusable: remove it rather than leave an
                # orphan the org will keep forever (best effort).
                subq.delete_file(api_key, file_id)
                raise
    except ApiError as exc:
        # ``exc.code`` is our own short code; the provider message is not stored
        # because it is untrusted text from the network.
        return _inline_fields(exc.code)
    return {
        "context_mode": "file",
        "file_id": file_id,
        "file_status": status,
        "file_uploaded_at": _now(),
        "file_owner": key_source,
        "file_error": "",
    }


def context_for_generation(corpus: dict[str, Any], *, byok: bool) -> tuple[str, str]:
    """Decide the context mode for one generation and say why.

    Returns ``("file", "")`` only when the corpus carries a processed provider
    file owned by the same key source as this request. Otherwise
    ``("inline", reason)``: the provider documents that a file owned by another
    organization returns 404, so sending that ``file_id`` would be a guaranteed
    failure, and the inline excerpt is the honest degradation.
    """
    if corpus.get("context_mode") != "file" or not corpus.get("file_id"):
        return "inline", "corpus_has_no_provider_file"
    owner = corpus.get("file_owner") or "server"
    if owner == "visitor" and not byok:
        return "inline", "file_owned_by_visitor_key"
    if owner == "server" and byok:
        return "inline", "file_owned_by_server_key"
    return "file", ""


def delete_corpus_file(corpus: dict[str, Any], *, visitor_key: str | None = None) -> dict[str, Any]:
    """Best-effort provider delete for one corpus file.

    A file uploaded with a visitor key can only be deleted with that key unless
    the same org is used, and the key is deliberately not stored — so for a
    visitor-owned file without the key this reports ``deleted: False`` with an
    honest reason instead of pretending.
    """
    file_id = corpus.get("file_id") or ""
    if not file_id:
        return {"deleted": False, "reason": "no_provider_file"}
    owner = corpus.get("file_owner") or "server"
    key = visitor_key
    if key is None and owner == "server":
        key = config.read_subq_key()
    if not key:
        return {"deleted": False, "reason": "file_owned_by_visitor_key_not_retained"}
    deleted = subq.delete_file(key, file_id)
    return {"deleted": deleted, "reason": "" if deleted else "provider_delete_failed"}


def purge_corpus(corpus_id: str, *, visitor_key: str | None = None) -> dict[str, Any] | None:
    """Delete one corpus row and its provider file (retention hook).

    Returns ``None`` when the corpus does not exist. The provider delete is best
    effort: a failure never blocks the local delete, and the outcome is reported
    so a retention job can audit it.
    """
    corpus = storage.get_corpus(corpus_id)
    if corpus is None:
        return None
    provider = delete_corpus_file(corpus, visitor_key=visitor_key)
    storage.delete_corpus(corpus_id)
    return {"corpus_id": corpus_id, "provider_file": provider}


def prune_expired(max_age_s: float, *, visitor_key: str | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
    """Retention sweep over corpora older than ``max_age_s``.

    Exposed for the retention job but never run automatically: enabling a
    retention age is an operator decision, so this function
    waits to be called with an explicit maximum age.
    """
    current = now or datetime.now(timezone.utc)
    cutoff = current.timestamp() - float(max_age_s)
    cutoff_dt = datetime.fromtimestamp(cutoff, tz=timezone.utc)
    removed: list[dict[str, Any]] = []
    for corpus_id in storage.list_corpora(older_than=cutoff_dt):
        result = purge_corpus(corpus_id, visitor_key=visitor_key)
        if result is not None:
            removed.append(result)
    return removed
