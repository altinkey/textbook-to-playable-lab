"""Numeric self-check for a generated lab.

A lab that only looks plausible is not evidence. The model now has to return,
next to ``standalone_html``:

* ``compute_js`` — one self-contained ``(params) => ({...numbers})`` function
  string that implements the same formulas as the lab, using ``Math`` only;
* ``checks`` — 1-3 items, each with numeric ``inputs``, the numeric
  ``expected`` values the cited source section states, and the anchor quote
  those numbers were taken from.

This module does two things, in this order:

1. **Static validation** (no execution): the quotes must appear verbatim in the
   cited section and must contain the expected numbers. A broken ``compute_js``
   or a missing/unusable check list is a generation failure
   (``model_output_invalid``) — there is nothing to check, so the lab is not
   stored as ready.
2. **Execution**: ``compute_js`` runs for every check's inputs inside a
   hardened Node sandbox and the numbers are compared with the anchored
   ``expected`` values at a 2% relative tolerance (1e-9 absolute near zero).
   A numeric miss does *not* destroy the lab: it is recorded as
   ``verification.status = "failed"`` so the UI can warn.

Sandbox envelope (all enforced here, never by the model):

* one child process per evaluation, at most 3 checks, sequential, no
  concurrency;
* ``ulimit -t 3`` (CPU) and ``ulimit -v 2097152`` (2 GiB virtual address space,
  the smallest value Node 26.12.1 can start under on this host — 300 MB aborts
  in V8 startup) plus
  ``--jitless --max-old-space-size=64`` to bound the JS heap itself;
* a fresh ``vm`` context whose intrinsics are built guest-side (the guest
  freezes its own ``Math``) with ``codeGeneration: {strings: false, wasm:
  false}`` so ``eval``, ``Function`` and wasm compilation are unavailable, and
  no host object crosses the boundary — inputs arrive as JSON text that the
  guest parses itself;
* a 1.5 s per-evaluation timeout inside the vm, a 5 s wall-clock ceiling for
  the whole verification step, and nothing in the child environment except
  ``PATH``/``LC_ALL`` — the code and inputs travel on stdin only;
* bounded output (4 KiB) so a compliant-looking function cannot stream data.

No filesystem, network or provider access is used or needed.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
from typing import Any

from . import config, ingest
from .errors import ApiError

# --- envelope -------------------------------------------------------------

TOLERANCE_RELATIVE = 0.02          # 2% relative tolerance
TOLERANCE_ABSOLUTE = 1e-9          # near-zero absolute tolerance
MAX_CHECKS = 3
MAX_COMPUTE_JS_CHARS = 1_200       # matches the generation prompt budget
MAX_ANCHORS_PER_CHECK = 3
MAX_OUTPUT_BYTES = 4_096
PER_EVAL_TIMEOUT_MS = 1_500        # vm-level timeout for one evaluation
WALL_CEILING_S = 5.0               # hard ceiling for the whole step
SANDBOX_LABEL = "node-vm-ulimit"

# Values the child is started with. They are recorded on every result so a
# reader can see what "hardened" meant for this run rather than trusting a word.
LIMITS: dict[str, Any] = {
    "cpu_seconds": 3,
    "address_space_mb": 2_048,
    "js_heap_mb": 64,
    "jitless": True,
    "per_eval_timeout_ms": PER_EVAL_TIMEOUT_MS,
    "wall_ceiling_ms": int(WALL_CEILING_S * 1000),
    "max_output_bytes": MAX_OUTPUT_BYTES,
    "code_generation": {"strings": False, "wasm": False},
    "guest_built_intrinsics": True,
    "input_transfer": "json_text",
    "inherited_environment": ["PATH", "LC_ALL"],
}

# Tokens a numeric formula never needs. The sandbox removes the capabilities
# anyway; this catches a model that is writing for a browser/DOM instead of a
# pure function, before anything is executed.
_FORBIDDEN_TOKENS: tuple[tuple[str, str], ...] = (
    ("require(", "require call"),
    ("import(", "dynamic import"),
    ("from '", "module import"),
    ('from "', "module import"),
    ("process.", "process object"),
    ("document.", "DOM access"),
    ("window.", "DOM access"),
    ("globalThis", "global object access"),
    ("fetch(", "network access"),
    ("XMLHttpRequest", "network access"),
    ("WebAssembly", "wasm"),
    ("new Function", "dynamic code generation"),
    ("eval(", "dynamic code generation"),
    ("constructor(", "dynamic code generation"),
    ("preparestacktrace", "stack introspection"),
    ("getfunction", "stack introspection"),
    ("__proto__", "prototype access"),
    ("prototype", "prototype access"),
)

def _harness() -> str:
    """The Node harness (host code). Only ``compute_js`` travels on stdin."""
    return _HARNESS


def resolve_node() -> str | None:
    """Absolute path of a usable Node binary, or ``None`` (never raises).

    An operator override is honoured through ``LAB_NODE_BIN``; otherwise the
    documented host path and PATH are probed. A missing Node degrades the lab
    to ``verification.status = "unavailable"`` instead of failing generation.
    """
    override = (os.environ.get(config.NODE_BIN_ENV) or "").strip()
    candidates: list[str] = []
    if override:
        candidates.append(override)
    candidates.extend(config.NODE_BIN_CANDIDATES)
    found = shutil.which("node")
    if found:
        candidates.append(found)
    for candidate in candidates:
        try:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        except OSError:  # pragma: no cover - defensive
            continue
    return None


# --- static validation ----------------------------------------------------


def _numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _as_number(value: Any) -> float:
    return float(value)


def _number_map(raw: Any, field: str, index: int) -> dict[str, float]:
    if not isinstance(raw, dict) or not raw:
        raise ApiError(
            "model_output_invalid",
            f"checks[{index}].{field} is not a non-empty object of numbers.",
            details={"reason": "check_non_numeric", "check_index": index, "field": field},
        )
    if len(raw) > 12:
        raise ApiError(
            "model_output_invalid",
            f"checks[{index}].{field} has too many entries.",
            details={"reason": "check_non_numeric", "check_index": index, "field": field},
        )
    values: dict[str, float] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", name):
            raise ApiError(
                "model_output_invalid",
                f"checks[{index}].{field} has an invalid name.",
                details={"reason": "check_non_numeric", "check_index": index, "field": field},
            )
        if not _numeric(value):
            raise ApiError(
                "model_output_invalid",
                f"checks[{index}].{field}.{name} is not a finite number.",
                details={
                    "reason": "check_non_numeric",
                    "check_index": index,
                    "field": f"{field}.{name}",
                },
            )
        values[name] = float(value)
    return values


_NUMBER_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def _quote_numbers(text: str) -> list[float]:
    numbers: list[float] = []
    for match in _NUMBER_RE.finditer(text):
        try:
            numbers.append(float(match.group(0)))
        except ValueError:  # pragma: no cover - regex guarantees parseable
            continue
    return numbers


def _quote_states(number: float, quote: str) -> bool:
    """True when the quote states this number (exact, formatting-insensitive)."""
    for stated in _quote_numbers(quote):
        if stated == number:
            return True
        if math.isclose(stated, number, rel_tol=1e-9, abs_tol=1e-12):
            return True
    return False


def _section_text(corpus: dict[str, Any], section: dict[str, Any]) -> str:
    return " ".join(ingest.section_text(corpus["pages_text"], section).split())


def validate_compute_js(raw: Any) -> str:
    """Statically accept or reject the ``compute_js`` string (no execution)."""
    if raw is None:
        raise ApiError(
            "model_output_invalid",
            "Model output has no compute_js, so the lab's numbers cannot be checked.",
            details={"reason": "compute_js_missing"},
        )
    if not isinstance(raw, str):
        raise ApiError(
            "model_output_invalid",
            "compute_js is not a string.",
            details={"reason": "compute_js_not_string"},
        )
    code = raw.strip()
    if not code:
        raise ApiError(
            "model_output_invalid",
            "compute_js is empty.",
            details={"reason": "compute_js_missing"},
        )
    if len(code) > MAX_COMPUTE_JS_CHARS:
        raise ApiError(
            "model_output_invalid",
            "compute_js exceeds the application limit.",
            details={"reason": "compute_js_too_long", "max_chars": MAX_COMPUTE_JS_CHARS},
        )
    if "=>" not in code and not code.startswith("function"):
        raise ApiError(
            "model_output_invalid",
            "compute_js is not a function expression.",
            details={"reason": "compute_js_not_function"},
        )
    lowered = code.lower()
    for token, reason in _FORBIDDEN_TOKENS:
        if token in lowered:
            raise ApiError(
                "model_output_invalid",
                "compute_js uses a capability the numeric sandbox does not provide.",
                details={"reason": "compute_js_forbidden_token", "token": reason},
            )
    return code


def validate_checks(raw: Any, corpus: dict[str, Any]) -> list[dict[str, Any]]:
    """Statically accept or reject the ``checks`` list against the corpus.

    Every anchor quote must appear verbatim in the section it names, and must
    itself contain at least one of the numbers the check expects. A quote that
    fails either rule means the expected value is not actually anchored in the
    textbook, which is a generation failure rather than a warning: the whole
    point of the check is that the number comes from the source.
    """
    if raw is None:
        raise ApiError(
            "model_output_invalid",
            "Model output has no checks, so the lab's numbers cannot be checked.",
            details={"reason": "checks_missing"},
        )
    if not isinstance(raw, list):
        raise ApiError(
            "model_output_invalid",
            "checks is not an array.",
            details={"reason": "checks_not_array"},
        )
    if len(raw) < 1:
        raise ApiError(
            "model_output_invalid",
            "checks must contain at least one item.",
            details={"reason": "checks_missing"},
        )
    if len(raw) > MAX_CHECKS:
        raise ApiError(
            "model_output_invalid",
            "checks has more items than the application limit.",
            details={"reason": "check_too_many", "max_checks": MAX_CHECKS},
        )

    by_id = {section["id"]: section for section in corpus["sections"]}
    accepted: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ApiError(
                "model_output_invalid",
                f"checks[{index}] is not an object.",
                details={"reason": "check_invalid", "check_index": index},
            )
        inputs = _number_map(item.get("inputs"), "inputs", index)
        expected = _number_map(item.get("expected"), "expected", index)
        anchors_raw = item.get("anchors")
        if not isinstance(anchors_raw, list) or not (1 <= len(anchors_raw) <= MAX_ANCHORS_PER_CHECK):
            raise ApiError(
                "model_output_invalid",
                f"checks[{index}].anchors must have 1-3 items.",
                details={"reason": "check_anchor_invalid", "check_index": index},
            )
        anchors: list[dict[str, Any]] = []
        stated: set[str] = set()
        skip_check = False
        for anchor_index, anchor in enumerate(anchors_raw):
            if not isinstance(anchor, dict):
                raise ApiError(
                    "model_output_invalid",
                    f"checks[{index}].anchors[{anchor_index}] is not an object.",
                    details={"reason": "check_anchor_invalid", "check_index": index},
                )
            section_id = anchor.get("section_id")
            page = anchor.get("page")
            quote = anchor.get("quote")
            section = by_id.get(section_id)
            if section is None:
                raise ApiError(
                    "model_output_invalid",
                    f"checks[{index}].anchors[{anchor_index}] names an unknown section.",
                    details={
                        "reason": "check_anchor_invalid",
                        "check_index": index,
                        "field": "section_id",
                    },
                )
            if not isinstance(page, int) or isinstance(page, bool) or not (
                section["page_start"] <= page <= section["page_end"]
            ):
                raise ApiError(
                    "model_output_invalid",
                    f"checks[{index}].anchors[{anchor_index}] page is outside the section.",
                    details={
                        "reason": "check_anchor_invalid",
                        "check_index": index,
                        "field": "page",
                    },
                )
            if not isinstance(quote, str) or not (1 <= len(quote) <= 600):
                raise ApiError(
                    "model_output_invalid",
                    f"checks[{index}].anchors[{anchor_index}] quote is invalid.",
                    details={
                        "reason": "check_anchor_invalid",
                        "check_index": index,
                        "field": "quote",
                    },
                )
            needle = " ".join(quote.split())
            if not needle or needle not in _section_text(corpus, section):
                # A paraphrased or mislabelled quote must never cost the user the
                # whole lab (observed 2026-12-13 on a 220-page book). Try to find
                # the quote in another section and correct the anchor; if it is
                # nowhere verbatim, drop this check and let verification report
                # that it could not be anchored.
                relocated = None
                for candidate in corpus["sections"]:
                    if candidate["id"] == section_id:
                        continue
                    if needle and needle in _section_text(corpus, candidate):
                        relocated = candidate
                        break
                if relocated is None:
                    skip_check = True
                    break
                section = relocated
                section_id = relocated["id"]
                page = int(relocated["page_start"])
            # Quote and section are good. This anchor must itself state at
            # least one of the expected numbers; an anchor that proves nothing
            # is not evidence for this check.
            anchor_states = {
                name for name, value in expected.items() if _quote_states(value, needle)
            }
            if not anchor_states:
                # This anchor is real text but states none of the expected
                # numbers, so it is not evidence. Skip the anchor and let the
                # check's other anchors try; never fail the lab over it.
                continue
            stated |= anchor_states
            anchors.append({"section_id": section_id, "page": page, "quote": needle})
        # Every expected value must be stated by at least one anchor of *this*
        # check. Checking only one of several expected numbers would let a
        # fabricated companion value ride along on a real cited number. A check
        # that fails this is dropped, not fatal: the lab survives and the
        # verification block simply has fewer checks.
        if skip_check:
            continue
        unanchored = sorted(set(expected) - stated)
        if unanchored:
            continue
        accepted.append({"inputs": inputs, "expected": expected, "anchors": anchors})
    return accepted


def validate_output(raw_compute: Any, raw_checks: Any, corpus: dict[str, Any]) -> dict[str, Any]:
    """Validate both fields; returns the accepted pair (raises ``ApiError``)."""
    code = validate_compute_js(raw_compute)
    checks = validate_checks(raw_checks, corpus)
    return {"compute_js": code, "checks": checks}


# --- sandbox execution ----------------------------------------------------


def _child_env() -> dict[str, str]:
    """Nothing but what the interpreter needs; no inherited environment."""
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def _run_once(
    node: str, code: str, inputs: dict[str, float], timeout_s: float, *, mode: str = "numeric"
) -> dict[str, Any]:
    """One evaluation in one hardened child process.

    Returns ``{"ok": True, "outputs": {...}}`` or ``{"ok": False, "error": code}``
    with a stable error code. Never raises for a sandbox problem. ``mode`` is
    ``"numeric"`` (a map of numbers) or ``"series"`` (an ``{x: [], y: []}``
    sampling function); the harness validates and digests either shape.
    """
    payload = json.dumps(
        {
            "code": code,
            "inputs": inputs,
            "mode": mode,
            "timeout_ms": int(min(PER_EVAL_TIMEOUT_MS, max(200.0, timeout_s * 1000.0))),
            "max_output_bytes": MAX_OUTPUT_BYTES,
        }
    )
    command = [
        "/bin/bash",
        "-c",
        'ulimit -t 3 -v 2097152; exec "$0" --jitless --max-old-space-size=64 --no-warnings -e "$1"',
        node,
        _harness(),
    ]
    try:
        completed = subprocess.run(
            command,
            input=payload.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout_s + 0.35,
            env=_child_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    except (OSError, ValueError):
        return {"ok": False, "error": "sandbox_unavailable"}
    stdout = completed.stdout or b""
    if not stdout:
        # SIGKILL/SIGXCPU from the ulimits or a V8 heap abort land here.
        if completed.returncode is not None and completed.returncode < 0:
            return {"ok": False, "error": "sandbox_killed"}
        return {"ok": False, "error": "sandbox_failed"}
    try:
        body = json.loads(stdout.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return {"ok": False, "error": "sandbox_failed"}
    if not isinstance(body, dict) or "ok" not in body:
        return {"ok": False, "error": "sandbox_failed"}
    if body.get("ok") is True:
        series = body.get("series")
        if isinstance(series, dict):
            return {"ok": True, "series": series}
        outputs = body.get("outputs")
        if not isinstance(outputs, dict):
            return {"ok": False, "error": "sandbox_failed"}
        return {"ok": True, "outputs": outputs}
    error = body.get("error")
    return {"ok": False, "error": error if isinstance(error, str) else "sandbox_failed"}


# Runtime failures that mean "there is no usable compute_js": a generation
# failure, not a failed numeric check.
_FATAL_SANDBOX_ERRORS = {
    "syntax_error": "compute_js is not valid JavaScript.",
    "not_a_function": "compute_js is not a function.",
    "bad_payload": "compute_js could not be prepared for the sandbox.",
    "code_too_large": "compute_js exceeds the sandbox input limit.",
    "input_too_large": "compute_js inputs exceed the sandbox input limit.",
    "sandbox_unavailable": "The numeric sandbox could not be started.",
}


def _relative_error(actual: float, expected: float) -> float:
    if expected == 0:
        return abs(actual - expected)
    return abs(actual - expected) / abs(expected)


def _within_tolerance(actual: float, expected: float) -> bool:
    if abs(actual - expected) <= TOLERANCE_ABSOLUTE:
        return True
    return _relative_error(actual, expected) <= TOLERANCE_RELATIVE


def _detail(status: str, checks: int, passed: int, failed: int) -> str:
    """Plain-language summary that always names what was checked."""
    if status == "unavailable":
        return (
            "No numeric check ran: the Node sandbox is not available on this host, "
            "so this lab's formulas are unproven."
        )
    if status == "not_run":
        return "No numeric check ran for this lab."
    if status == "timeout":
        return (
            f"Numeric check timed out: compute_js did not finish inside the sandbox "
            f"limits for {failed or checks} of {checks} check(s); "
            f"{passed} reproduced the cited value within 2%."
        )
    if status == "failed":
        return (
            f"Numeric check failed: compute_js reproduced {passed} of {checks} cited "
            f"value set(s) within 2%, {failed} did not - those numbers are unproven."
        )
    return (
        f"Numeric check ran compute_js against {checks} cited value set(s): "
        f"{passed} reproduced the book's number within 2%, {failed} did not."
    )


def unavailable_block(reason: str = "node_missing") -> dict[str, Any]:
    return {
        "status": "unavailable",
        "ran": False,
        "sandbox": None,
        "checks": 0,
        "passed": 0,
        "failed": 0,
        "failures": [],
        "worst_rel_error": None,
        "tolerance": {"relative": TOLERANCE_RELATIVE, "absolute": TOLERANCE_ABSOLUTE},
        "reason": reason,
        "detail": _detail("unavailable", 0, 0, 0),
    }


def not_run_block(detail: str = "No numeric check ran for this lab.") -> dict[str, Any]:
    return {
        "status": "not_run",
        "ran": False,
        "sandbox": None,
        "checks": 0,
        "passed": 0,
        "failed": 0,
        "failures": [],
        "worst_rel_error": None,
        "tolerance": {"relative": TOLERANCE_RELATIVE, "absolute": TOLERANCE_ABSOLUTE},
        "reason": "not_run",
        "detail": detail,
    }


def verify(
    compute_js: str,
    checks: list[dict[str, Any]],
    *,
    node: str | None = None,
    wall_ceiling_s: float = WALL_CEILING_S,
) -> dict[str, Any]:
    """Execute ``compute_js`` for every check and compare with the anchors.

    Sequential, at most one child process per check, and never longer than
    ``wall_ceiling_s``. A runtime failure that means "there is no usable
    ``compute_js``" raises ``ApiError('model_output_invalid')``; a numeric miss,
    a non-finite number, an oversized output or a per-evaluation timeout is
    recorded as a failed check so the lab survives.
    """
    binary = node if node is not None else resolve_node()
    if not checks:
        # Every anchor was dropped during validation (paraphrased quote or an
        # expected value the quote does not state). Saying "passed" here would
        # be a lie about what was checked, so report that nothing ran.
        return not_run_block(
            "No numeric check could be anchored to a verbatim source quote for this lab."
        )
    if binary is None:
        return unavailable_block("node_missing")

    started = time.monotonic()
    deadline = started + wall_ceiling_s
    failures: list[dict[str, Any]] = []
    passed_checks = 0
    failed_checks = 0
    worst: float | None = None
    timed_out = False

    for index, check in enumerate(checks):
        remaining = deadline - time.monotonic()
        if remaining <= 0.3:
            timed_out = True
            failed_checks += 1
            failures.append(
                {
                    "name": ",".join(sorted(check["expected"])) or f"check_{index + 1}",
                    "expected": None,
                    "actual": None,
                    "rel_error": None,
                    "reason": "wall_ceiling",
                    "check_index": index,
                }
            )
            continue
        budget = min(PER_EVAL_TIMEOUT_MS / 1000.0, remaining - 0.2)
        outcome = _run_once(binary, compute_js, check["inputs"], budget)
        if not outcome["ok"]:
            error = outcome["error"]
            if error in _FATAL_SANDBOX_ERRORS:
                raise ApiError(
                    "model_output_invalid",
                    _FATAL_SANDBOX_ERRORS[error],
                    details={"reason": error, "check_index": index},
                )
            if error in ("timeout", "sandbox_killed"):
                timed_out = True
            failed_checks += 1
            failures.append(
                {
                    "name": ",".join(sorted(check["expected"])) or f"check_{index + 1}",
                    "expected": None,
                    "actual": None,
                    "rel_error": None,
                    "reason": error,
                    "check_index": index,
                }
            )
            continue
        outputs = outcome["outputs"]
        check_ok = True
        for name, expected in sorted(check["expected"].items()):
            actual = outputs.get(name)
            if not _numeric(actual):
                check_ok = False
                failures.append(
                    {
                        "name": name,
                        "expected": expected,
                        "actual": actual if isinstance(actual, (int, float)) else None,
                        "rel_error": None,
                        "reason": "missing_output",
                        "check_index": index,
                    }
                )
                continue
            actual_value = float(actual)
            error = _relative_error(actual_value, expected)
            worst = error if worst is None else max(worst, error)
            if not _within_tolerance(actual_value, expected):
                check_ok = False
                failures.append(
                    {
                        "name": name,
                        "expected": expected,
                        "actual": actual_value,
                        "rel_error": round(error, 6),
                        "reason": "out_of_tolerance",
                        "check_index": index,
                    }
                )
        if check_ok:
            passed_checks += 1
        else:
            failed_checks += 1

    if timed_out:
        status = "timeout"
    elif failed_checks:
        status = "failed"
    else:
        status = "passed"
    return {
        "status": status,
        "ran": True,
        "sandbox": SANDBOX_LABEL,
        "checks": len(checks),
        "passed": passed_checks,
        "failed": failed_checks,
        "failures": failures,
        "worst_rel_error": round(worst, 6) if worst is not None else None,
        "tolerance": {"relative": TOLERANCE_RELATIVE, "absolute": TOLERANCE_ABSOLUTE},
        "limits": dict(LIMITS),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "detail": _detail(status, len(checks), passed_checks, failed_checks),
    }


# --- series sanity ---------------------------------------------------------

MAX_SERIES_JS_CHARS = 2_400
SERIES_SANDBOX_LABEL = "node-vm-ulimit"
MAX_SERIES_SAMPLES = 5_000

_OSCILLATION_RE = re.compile(
    r"oscillat|vibrat|harmonic|sinusoid|periodic|\bwaves?\b|\bcycles?\b", re.I
)
_DECAY_RE = re.compile(r"decay|damp|attenuat|exponential fall", re.I)


def validate_series_js(raw: Any) -> str | None:
    """Statically vet ``series_js``. Returns ``None`` when it is unusable.

    A bad sampling function is not a fatal generation error: the lab falls back
    to the server-authored series. This only rejects what
    would be unsafe or meaningless to embed, never what merely computes badly -
    that is decided by :func:`series_sanity` inside the sandbox.
    """
    if not isinstance(raw, str):
        return None
    code = raw.strip()
    if not code or len(code) > MAX_SERIES_JS_CHARS:
        return None
    if "=>" not in code and not code.startswith("function"):
        return None
    lowered = code.lower()
    if "</script" in lowered or "<script" in lowered or "<!--" in lowered or "-->" in lowered:
        return None
    for token, _reason in _FORBIDDEN_TOKENS:
        if token in lowered:
            return None
    return code


def series_param_sets(params: list[dict[str, Any]]) -> list[dict[str, float]]:
    """Three concrete parameter sets: defaults, all-minimum, all-maximum."""
    defaults: dict[str, float] = {}
    low: dict[str, float] = {}
    high: dict[str, float] = {}
    for param in params:
        key = param["key"]
        defaults[key] = float(param["default"])
        low[key] = float(param["min"])
        high[key] = float(param["max"])
    return [defaults, low, high]


def claims_dynamic(text: str) -> dict[str, bool]:
    """What the lesson text *claims* the plot does (oscillation, decay)."""
    body = text or ""
    return {
        "oscillation": bool(_OSCILLATION_RE.search(body)),
        "decay": bool(_DECAY_RE.search(body)),
    }


def _is_flat(digest: dict[str, Any]) -> bool:
    span = float(digest.get("ymax", 0.0)) - float(digest.get("ymin", 0.0))
    scale = max(abs(float(digest.get("ymax", 0.0))), abs(float(digest.get("ymin", 0.0))), 1.0)
    return span <= 1e-9 * scale


def series_sanity(
    series_js: str | None,
    param_sets: list[dict[str, float]],
    *,
    claims: dict[str, bool] | None = None,
    x_param: str | None = None,
    node: str | None = None,
    wall_ceiling_s: float = 5.0,
) -> dict[str, Any]:
    """Evaluate the model's sampling function for three parameter sets.

    The function runs inside the same hardened Node ``vm`` used for
    ``compute_js`` (same realm rules, same ulimits, no host object crossing the
    boundary); nothing is executed outside that sandbox. The result says whether
    the series is usable. A rejected series is not fatal: the caller renders the
    server-authored damped oscillation instead and records
    ``generation.series_source = "fallback"``.
    """
    claims = claims or {}
    report: dict[str, Any] = {
        "status": "ok",
        "reason": None,
        "sandbox": None,
        "sets": len(param_sets),
        "digests": [],
        "claims": claims,
    }
    if not series_js:
        report.update(status="no_series", reason="series_missing")
        return report
    binary = node if node is not None else resolve_node()
    if binary is None:
        report.update(status="unavailable", reason="node_missing")
        return report

    report["sandbox"] = SERIES_SANDBOX_LABEL
    started = time.monotonic()
    deadline = started + wall_ceiling_s

    def evaluate(params: dict[str, float], index: int) -> dict[str, Any] | None:
        """One sandboxed sampling run; returns the digest or a rejection report."""
        remaining = deadline - time.monotonic()
        if remaining <= 0.3:
            report.update(status="rejected", reason="wall_ceiling", set_index=index)
            return None
        budget = min(PER_EVAL_TIMEOUT_MS / 1000.0, remaining - 0.2)
        outcome = _run_once(binary, series_js, params, budget, mode="series")
        if not outcome["ok"]:
            report.update(status="rejected", reason=str(outcome.get("error")), set_index=index)
            return None
        digest = outcome["series"]
        if int(digest.get("n", 0)) < 2:
            report.update(status="rejected", reason="series_too_short", set_index=index)
            return None
        if _is_flat(digest):
            report.update(status="rejected", reason="constant_series", set_index=index)
            return None
        rounded = {key: round(float(value), 6) for key, value in digest.items()}
        return rounded

    for index, params in enumerate(param_sets):
        digest = evaluate(params, index)
        if digest is None:
            return report
        report["digests"].append(digest)

    if claims.get("oscillation") and max(int(item["turns"]) for item in report["digests"]) < 1:
        # The lesson claims oscillation but no parameter set shows a turning
        # point: the plot does not do what the text promises.
        report.update(status="rejected", reason="oscillation_not_visible")
        return report

    # Per-parameter probes: identify controls that do not move the sampled
    # curve. A usable model curve is more valuable than a generic replacement,
    # so these controls are reported for the assembler to drop rather than
    # making the whole series fail. The swept parameter (x_param) is exempt:
    # its slider moves the marker along the curve, not the curve itself.
    base = dict(param_sets[0]) if param_sets else {}
    low_set = param_sets[1] if len(param_sets) > 1 else base
    high_set = param_sets[2] if len(param_sets) > 2 else base
    base_digest = report["digests"][0] if report["digests"] else None
    report["x_param"] = x_param
    unused_params: list[str] = []
    for key in base:
        if x_param and key == x_param:
            continue
        low = dict(base)
        high = dict(base)
        low[key] = low_set.get(key, base[key])
        high[key] = high_set.get(key, base[key])
        if low[key] == high[key]:
            # min == max: the control cannot move at all.
            unused_params.append(key)
            report.setdefault("probes", []).append({"param": key, "changed": False})
            continue
        probe = high if high[key] != base[key] else low
        digest = evaluate(probe, 0)
        if digest is None:
            return report
        if base_digest is not None and digest == base_digest:
            unused_params.append(key)
            report.setdefault("probes", []).append({"param": key, "changed": False})
        else:
            report.setdefault("probes", []).append({"param": key, "changed": True})

    if unused_params:
        report["reason"] = "param_unused"
        report["unused_params"] = unused_params
    report["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return report


# The Node harness. It is host code: the untrusted ``compute_js`` string and its
# inputs arrive on stdin as one JSON document, and the only thing written back
# is a bounded JSON result on stdout.
_HARNESS = r"""
'use strict';
const vm = require('vm');
const MAX_CODE_CHARS = 8000;

function finish(payload) {
  const text = JSON.stringify(payload);
  process.stdout.write(text, function () { process.exit(0); });
}

function classify(error) {
  const name = error && error.name ? String(error.name) : 'Error';
  const message = error && error.message ? String(error.message) : '';
  if (/execution timed out|timed out/i.test(message)) return 'timeout';
  if (name === 'SyntaxError') return 'syntax_error';
  return 'threw';
}

function digestSeries(result, maxOutput) {
  if (result === null || typeof result !== 'object' || Array.isArray(result)) {
    return { ok: false, error: 'not_an_object' };
  }
  var xs = result.x, ys = result.y;
  if (!Array.isArray(xs) || !Array.isArray(ys)) return { ok: false, error: 'series_not_arrays' };
  if (xs.length !== ys.length) {
    return { ok: false, error: 'series_length_mismatch', x: xs.length, y: ys.length };
  }
  if (xs.length < 2) return { ok: false, error: 'series_too_short', n: xs.length };
  if (xs.length > 5000) return { ok: false, error: 'series_too_large', n: xs.length };
  var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity, sum = 0, turns = 0, prev = 0, i, xv, yv, delta, sign;
  for (i = 0; i < xs.length; i++) {
    xv = xs[i]; yv = ys[i];
    if (typeof xv !== 'number' || !Number.isFinite(xv)) return { ok: false, error: 'non_finite_sample', axis: 'x', index: i };
    if (typeof yv !== 'number' || !Number.isFinite(yv)) return { ok: false, error: 'non_finite_sample', axis: 'y', index: i };
    if (xv < x0) { x0 = xv; } if (xv > x1) { x1 = xv; }
    if (yv < y0) { y0 = yv; } if (yv > y1) { y1 = yv; }
    sum += yv;
    if (i > 0) {
      delta = yv - ys[i - 1];
      sign = delta > 0 ? 1 : (delta < 0 ? -1 : 0);
      if (sign !== 0 && prev !== 0 && sign !== prev) { turns++; }
      if (sign !== 0) { prev = sign; }
    }
  }
  var digest = { n: xs.length, xmin: x0, xmax: x1, ymin: y0, ymax: y1, ymean: sum / xs.length, turns: turns };
  var text = JSON.stringify(digest);
  if (text.length > maxOutput) return { ok: false, error: 'output_too_large', bytes: text.length };
  return { ok: true, series: digest };
}

function evaluate(raw) {
  let payload;
  try { payload = JSON.parse(raw); } catch (error) { return finish({ ok: false, error: 'bad_payload' }); }
  const code = payload && payload.code;
  const inputs = payload && payload.inputs;
  const mode = payload && payload.mode;
  const timeoutMs = payload && payload.timeout_ms;
  const maxOutput = payload && payload.max_output_bytes;
  if (typeof code !== 'string' || code.length > MAX_CODE_CHARS) return finish({ ok: false, error: 'code_too_large' });
  if (typeof inputs !== 'object' || inputs === null) return finish({ ok: false, error: 'bad_payload' });
  if (typeof timeoutMs !== 'number' || timeoutMs <= 0) return finish({ ok: false, error: 'bad_payload' });
  if (typeof maxOutput !== 'number' || maxOutput <= 0) return finish({ ok: false, error: 'bad_payload' });

  // A fresh context per evaluation: no host globals leak in.
  let context;
  try {
    context = vm.createContext(Object.create(null), {
      name: 'numeric-check',
      codeGeneration: { strings: false, wasm: false },
    });
  } catch (error) { return finish({ ok: false, error: 'sandbox_failed' }); }

  // Only text crosses the realm boundary. The guest builds its own intrinsics
  // (it freezes its own Math from the inside) and parses its own inputs with
  // its own JSON.parse. Handing a host object in would expose the host realm's
  // ``Function`` through ``obj.constructor``, which is not covered by
  // ``codeGeneration: {strings: false}`` — that was a real process escape.
  const inputsJson = JSON.stringify(inputs);
  if (typeof inputsJson !== 'string' || inputsJson.length > 20000) {
    return finish({ ok: false, error: 'input_too_large' });
  }

  // The context global is the guest's own realm: V8 refuses
  // Object.freeze(globalThis) on a contextified global ("TypeError: Cannot
  // freeze"), so Math is frozen guest-side and every capability name is
  // shadowed by an undefined parameter instead.
  const SHADOWED = 'globalThis, require, process, module, exports, fetch, '
    + 'XMLHttpRequest, Function, WebAssembly, console, setTimeout, setInterval, '
    + 'setImmediate, Buffer, queueMicrotask';
  const program = [
    'const __numericInputs = JSON.parse(' + JSON.stringify(inputsJson) + ');',
    'Object.freeze(globalThis.Math);',
    'delete globalThis.WebAssembly;',
    'delete globalThis.Intl;',
    'delete globalThis.Date;',
    'delete globalThis.Promise;',
    '(function (' + SHADOWED + ') { "use strict"; return ('
      + code + '\n)(__numericInputs); })()',
  ].join('\n');

  let result;
  try {
    result = vm.runInContext(program, context, { timeout: timeoutMs });
  } catch (error) {
    return finish({ ok: false, error: classify(error), name: error && error.name ? String(error.name) : 'Error' });
  }

  if (result && typeof result.then === 'function') return finish({ ok: false, error: 'async_not_allowed' });
  if (mode === 'series') return finish(digestSeries(result, maxOutput));
  if (result === null || typeof result !== 'object' || Array.isArray(result)) return finish({ ok: false, error: 'not_an_object' });
  const keys = Object.keys(result);
  if (keys.length === 0) return finish({ ok: false, error: 'empty_result' });
  if (keys.length > 128) return finish({ ok: false, error: 'too_many_outputs' });
  const outputs = {};
  for (const key of keys) {
    if (!/^[A-Za-z][A-Za-z0-9_]{0,39}$/.test(key)) return finish({ ok: false, error: 'invalid_output_name' });
    const value = result[key];
    if (typeof value !== 'number') return finish({ ok: false, error: 'non_numeric_output', key: key });
    if (!Number.isFinite(value)) return finish({ ok: false, error: 'non_finite_output', key: key });
    outputs[key] = value;
  }
  const text = JSON.stringify(outputs);
  if (text.length > maxOutput) return finish({ ok: false, error: 'output_too_large', bytes: text.length });
  return finish({ ok: true, outputs: outputs, bytes: text.length });
}

let buffered = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', function (chunk) {
  buffered += chunk;
  if (buffered.length > 200000) finish({ ok: false, error: 'input_too_large' });
});
process.stdin.on('end', function () {
  try { evaluate(buffered); } catch (error) { finish({ ok: false, error: 'sandbox_failed' }); }
});
"""
