"""Settings, resource limits and secret loading for the lab service.

The API key is read from the project-local .env file only. It is never
written to logs, responses, storage or telemetry.
"""

from __future__ import annotations

import os
import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
DATA_DIR = APP_DIR / "data"
TMP_DIR = DATA_DIR / "tmp"
# A lab's HTML is stored in the SQLite `html` column; this directory is the
# optional on-disk artifact location the retention sweep also cleans, so a
# materialised copy can never outlive its row (the retention sweep).
ARTIFACTS_DIR = DATA_DIR / "artifacts"
DB_PATH = DATA_DIR / "app.db"
SAMPLE_DIR = PROJECT_ROOT / "sample_books"
ENV_PATH = PROJECT_ROOT / ".env"

SERVICE_NAME = "textbook-to-playable-lab"
VERSION = "0.1.0"

# Upload and request limits (see "API in brief" in README.md).
MAX_UPLOAD_BYTES = 40 * 1024 * 1024          # one local upload
MAX_PDF_PAGES = 250
MAX_CHARS = 2_000_000
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_REQUEST_CHARS = 8_000
MAX_JSON_BODY_BYTES = 256 * 1024

# Prompt budget for the inline corpus excerpt (heuristic, keeps one call cheap).
# Only the *fallback* path uses it: file mode sends the whole document by
# ``file_id`` and never truncates.
MAX_PROMPT_CHARS = 60_000

# Provider file upload. Provider API: POST /v1/files (multipart
# ``file`` + ``purpose=assistants``), status uploaded -> processed, 50 MiB
# ceiling, DELETE /v1/files/{id}. The poll is bounded so a slow extraction can
# never hold POST /api/corpora open indefinitely.
SUBQ_FILES_URL = "https://api.subq.ai/v1/files"
FILE_UPLOAD_TIMEOUT_S = 60.0
FILE_UPLOAD_POLL_S = 2.0
FILE_UPLOAD_MAX_WAIT_S = 60.0
FILE_MAX_BYTES = 50 * 1024 * 1024  # provider ceiling, also enforced locally
# A visitor BYOK key is accepted on the corpus route (upload) and the lab route
# (generation); it is never persisted. Bounded so a huge string is refused
# before it reaches an Authorization header.
MAX_API_KEY_CHARS = 400
# Body field verified in the SubQ Chat Completions reference (2026-12-13): a
# stable key per reusable prompt prefix raises cache-hit likelihood. The corpus
# SHA-256 makes repeat generations on the same book share one key.
PROMPT_CACHE_KEY_PREFIX = "corpus-"
# Savant reasons before it answers and reasoning tokens share the output cap, so
# a low cap returns finish_reason=length with empty content (observed 2026-12-13
# at 9000/12000 tokens). Keep the cap generous and the timeout long enough for a
# full standalone HTML lab; a 5-page corpus still exceeded 240 s on 2026-12-13,
# so the ceiling is 420 s.
UPSTREAM_TIMEOUT_S = 420.0
# Long non-streaming generations were dropped by the provider mid-flight
# (RemoteProtocolError at ~5 min on 2026-12-13). Keeping the cap moderate makes
# the call finish inside the stable window; the prompt asks for a compact lab.
UPSTREAM_MAX_TOKENS = 20_000
SUBQ_URL = "https://api.subq.ai/v1/chat/completions"
SUBQ_MODEL = "subq-savant-1.4"

ALLOWED_UPLOADS = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}

SAMPLE_EXTENSIONS = (".pdf", ".md", ".markdown")

# Gallery pagination (GET /api/labs).
GALLERY_DEFAULT_LIMIT = 20
GALLERY_MAX_LIMIT = 50
GALLERY_MAX_OFFSET = 1_000_000

# Gallery retention. The owner-directed policy
# is 10 minutes and 50 labs; both are read from the process environment on each
# call so an operator can retune a shared public demo without editing code and
# a test can exercise a short TTL. An unparsable or negative value falls back to
# the default instead of silently disabling retention.
LAB_TTL_MINUTES_DEFAULT = 10
MAX_LABS_RETAINED_DEFAULT = 50
LAB_TTL_MINUTES_ENV = "LAB_TTL_MINUTES"
MAX_LABS_RETAINED_ENV = "MAX_LABS_RETAINED"


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def lab_ttl_minutes() -> int:
    """Retention TTL in whole minutes (0 is valid: expire immediately)."""
    return _env_int(LAB_TTL_MINUTES_ENV, LAB_TTL_MINUTES_DEFAULT, 0)


def lab_ttl_seconds() -> int:
    return lab_ttl_minutes() * 60


def max_labs_retained() -> int:
    """Upper bound on settled lab rows kept on the shelf (at least 1)."""
    return _env_int(MAX_LABS_RETAINED_ENV, MAX_LABS_RETAINED_DEFAULT, 1)

# Per-IP rate limiting on the expensive routes.
RATE_LIMIT_WINDOW_S = 600.0
RATE_LIMIT_GENERATIONS = 5
RATE_LIMIT_UPLOADS = 20
# Upper bound on tracked addresses per limiter, so the in-process dict cannot
# grow without limit under address rotation.
RATE_LIMIT_MAX_KEYS = 1024
# Extra TCP peers (beyond loopback) allowed to assert X-Forwarded-For. Empty by
# default: a non-loopback peer can never spoof its identity.
TRUSTED_PROXIES: frozenset[str] = frozenset()

# Numeric self-check sandbox. Node is looked up on PATH first; an
# operator may point LAB_NODE_BIN at a build outside PATH. Nothing is installed
# or fetched at runtime.
NODE_BIN_ENV = "LAB_NODE_BIN"
NODE_BIN_CANDIDATES = (
    "/usr/local/bin/node",
    "/usr/bin/node",
)


def ensure_dirs() -> None:
    """Create private data directories (owner-only)."""
    for path in (DATA_DIR, TMP_DIR, ARTIFACTS_DIR):
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _parse_dotenv(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if value[:1] == value[-1:] and value[:1] in ("'", '"') and len(value) >= 2:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def read_subq_key() -> str | None:
    """Return SUBQ_API_KEY from the project .env, or None.

    Deliberately does not consult os.environ: the project .env is the single
    source. No logging of the value or its length.
    """
    try:
        text = ENV_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    key = _parse_dotenv(text).get("SUBQ_API_KEY", "").strip()
    return key or None
