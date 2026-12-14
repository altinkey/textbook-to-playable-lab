# Textbook-to-Playable-Lab

Turn a dense STEM document into a **playable, interactive lab**: upload a PDF or Markdown
textbook, ask for a simulator, and SubQ Savant compiles a self-contained HTML5/Canvas lab that
runs in a sandboxed iframe — with the equations it used, citations back to the page, and a
**numeric check of the model's own `compute_js` against the cited source values**.

A FastAPI service plus a vanilla HTML/CSS/JS studio. No build step, no CDN, no npm packages,
no Docker — one Python virtual environment and one shell script.

![Generated lab: peak entry deceleration vs flight-path angle](lab-screenshot.png)

## Honest limits (read this first)

- **A lab is a teaching aid, not a certified solver.** The numeric self-check proves that the
  model's `compute_js` reproduces the *cited source values* within 2%. It does **not** prove that
  the rendered HTML uses the same formula, and it does not prove the physics model is right.
  Nothing here claims universal correctness.
- **Not every lab is model-authored.** A model document is used only if it passes a static
  acceptance gate (single self-contained document, canvas dimensions, at least one control, inline
  script, draw call, no external URL). Otherwise the server renders its own skeleton page from the
  validated parameters and series, so a thin or malformed model reply still yields a working lab
  you can move. The lab metadata records which path was used (`generation.render_path`,
  `generation.series_source`).
- **Falling back is explicit, not hidden.** A `series_js` that returns NaN, an empty array, a
  constant or mismatched-length arrays is rejected and replaced by a server-side series
  (`series_source: "fallback"` with a recorded reason). A control the model declares but its series
  never reads is dropped from the UI and listed in `generation.dropped_controls`. A check that
  cannot be honoured yields `verification.status: "not_run"` instead of a false pass.
- **Stored labs expire.** The gallery keeps labs for **10 minutes** and at most **50** of them
  (process environment: `LAB_TTL_MINUTES`, `MAX_LABS_RETAINED`, re-read on each call and validated
  against a minimum). Download the HTML if you want to keep it. Expired labs return `404`, so a
  shared link to a lab dies with it.
- **The sandbox is hardened, not audited.** Model-written JavaScript runs in a Node `vm` guest realm
  with code generation off, no host objects and CPU/address-space limits — and the lab page renders
  with `sandbox="allow-scripts"` (no `allow-same-origin`) under its own restrictive CSP.

## Run it locally

Verified on Linux x86_64 with CPython 3.14.9 — the interpreter that resolved and installed this
lockfile. `requirements.txt` is hash-locked for linux x86_64 wheels; on another platform or
interpreter version, resolve your own lockfile from `requirements.in` rather than editing hashes.
The numeric self-check needs a `node` binary on `PATH` (or `LAB_NODE_BIN=/path/to/node`). No key is
bundled.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.txt

cp .env.example .env      # then put your own SubQ key in SUBQ_API_KEY
chmod 600 .env

./start.sh                # foreground, http://127.0.0.1:${PORT:-8102}
```

`start.sh` refuses to start when `SUBQ_API_KEY` is missing or empty, runs in the foreground, and
binds **loopback only** — it never exposes a public interface. Put a tunnel or reverse proxy in
front of it yourself if you want to share it.

Without a server key the app still starts in **Demo** mode in the browser (fixtures, nothing
leaves the page). Live API mode needs either the `.env` key or a key pasted into the UI.

## Bring your own key — and take it back

This build ships **no API key**. You supply your own.

- A key pasted into the UI's "My API key" drawer lives in that tab's memory only, is sent **only**
  on the generation request, and is dropped on reload or **Clear**. The server does not persist it,
  log it, or store it in the database — it transits the server to the provider and is discarded.
- The key does travel through this server process to `api.subq.ai` over HTTPS. **I cannot guarantee
  the safety of a key you type into a web page, and this is not an audited secret manager.**
- Use a short-lived, low-quota key made for this purpose, and **revoke it in your SubQ console when
  you are done**. Never commit a real `.env`, and never paste a key into an issue, chat or screenshot.

`SECURITY.md` has the longer version.

## How Savant's long context is used

The model must see the **entire document in one request**: equations in one chapter, boundary
conditions in another, constants in an appendix. Chunked retrieval cannot assemble that
consistently.

- The document is uploaded to the provider as a **file** (`POST /v1/files` → `file_id` part on
  `/v1/chat/completions`), not a truncated excerpt. A character-budget excerpt exists only as a
  degraded path and is recorded as such.
- One structured-output call returns the lesson, governing equations, citations, a pure
  `compute_js` and check values.
- Every citation must resolve to a real section/page of that same document; a quote that is not
  verbatim in the cited section is discarded, never invented.
- A prompt-cache key from the corpus SHA-256 makes repeat generations on the same book cheaper.

Measured once, on 2026-12-13, against a 220-page / 200-section textbook corpus (OpenStax
*University Physics Volume 1*, CC BY 4.0 — **not** bundled with this repository):

| Fact | Value |
|---|---|
| Context in one request | 152,215 input tokens (provider `file` part, no truncation) |
| Citations produced | §13.4 *Satellite Orbits and Energy* (p.8) and `g = 9.81 m/s²` (p.147) — 139 pages apart |
| Generation | 114.8 s, 8,784 output tokens, `context_mode: file` |
| Numeric check | `passed`, 1/1 |

That is a single observed run with one provider build, not a benchmark of typical latency or cost.
Provider pricing and rate limits are whatever SubQ currently publishes.

## API in brief

| Route | Purpose |
|---|---|
| `GET /` | the studio UI |
| `GET /health` | safe status counters |
| `GET /api/samples` | metadata for the bundled sample corpora (no bytes served) |
| `POST /api/corpora` | one PDF/Markdown upload → corpus id, page/section index, token estimate |
| `POST /api/labs` | `{corpus_id, request, output_language?, api_key?}` → `202` + pending lab |
| `GET /api/labs/{id}` | lab record: status, params, series, citations, verification, expiry |
| `GET /api/labs` | gallery (safe metadata only, paginated, plus `retention`) |
| `GET /lab/{id}` | standalone wrapper page |
| `GET /lab/{id}/frame` | the embed target rendered in the sandboxed iframe |
| `GET /api/labs/{id}/download` | the lab HTML as an attachment |

Generation is asynchronous: poll `GET /api/labs/{id}` until `ready` or `failed`. Errors are
structured JSON. Per-IP limits apply (5 generations and 20 uploads per 10 minutes) with
`429` + `Retry-After`. Uploads are bounded (40 MiB, 250 pages, 2,000,000 characters) and the
filename never influences a filesystem path.

## Layout

```
app/            FastAPI service: ingest, provider client, validation, verification sandbox, storage
frontend/       studio UI (vanilla HTML/CSS/JS, no CDN), served at /
sample_books/   four original teaching corpora used as built-in demo inputs
tests/backend/  offline pytest suite (no network, no key, no server)
tests/frontend/ offline colour-contrast check and a loopback QA stub for the UI
start.sh        foreground launcher (loopback only, refuses to boot without a key)
requirements.*  hash-locked lockfile + the direct-dependency input
```

## Tests

The backend suite is fully offline: it redirects the app's data directory into a temp path, points
`ENV_PATH` at a non-existent file so no real key can be picked up, blocks outbound sockets, and
drives the app in-process. No generation request, no key, no server, no network.

```bash
.venv/bin/python -m pytest tests/backend -q          # package: 220 passed
.venv/bin/python tests/frontend/contrast_check.py    # WCAG contrast ratios, 7.7:1 – 14.2:1
node --check frontend/app.js                         # syntax check of the studio script
```

`tests/frontend/qa_stub_server.py --port 18765` serves the real `frontend/` files plus fixed fake
JSON, so the live-API UI (countdown, retention banner, download links) can be exercised in a
browser without a backend or a model call. Loopback only; not imported by `app/`.

## Credits and licences

See `CREDITS.md`. PyMuPDF is AGPL-3.0 — check that licence against your own distribution plans;
`requirements.txt` is hash-locked and pinning is deliberate.
