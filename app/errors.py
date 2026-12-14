"""Structured error envelope: stable machine ``code``, HTTP status, message."""

from __future__ import annotations

from typing import Any

# Stable contract codes -> HTTP status.
CODE_STATUS: dict[str, int] = {
    "invalid_json": 400,
    "unsupported_media_type": 415,
    "upload_too_large": 413,
    "document_unreadable": 422,
    "document_limit_exceeded": 422,
    "corpus_not_found": 404,
    "generation_in_progress": 409,
    "rate_limited": 429,
    "upstream_rate_limited": 429,
    "upstream_timeout": 504,
    "upstream_error": 502,
    "model_output_invalid": 422,
    "citation_invalid": 422,
    "lab_not_found": 404,
    "download_not_allowed": 400,
    "internal_error": 500,
}


class ApiError(Exception):
    """An error safe to expose through the structured envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
        status: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.retryable = retryable
        self.details = details or {}
        self.status = status or CODE_STATUS.get(code, 500)
        # Response headers that belong with the error (e.g. Retry-After on 429).
        self.headers = headers or {}

    def envelope(self, request_id: str) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "field": self.field,
                "retryable": self.retryable,
                "details": self.details,
            },
            "request_id": request_id,
        }
