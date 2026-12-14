/* Textbook to Playable Lab — studio shell behaviour (vanilla JS, no dependencies)
 *
 * API contract: see "API in brief" in README.md.
 * Endpoints used: GET /api/labs, POST /api/corpora, POST /api/labs, GET /api/labs/{id},
 * GET /lab/{id}, GET /api/labs/{id}/download, GET /health.
 *
 * Async generation: POST /api/labs answers 202 with a
 * pending lab, so this page polls GET /api/labs/{id} at a 2.5 s cadence, never faster
 * than 2 s, pauses while the tab is hidden and stops on ready / failed / the 8-minute
 * local ceiling / navigation away. No request in the generation path is held open for
 * provider latency, so a server-side job that takes minutes cannot be cut by a proxy.
 *
 * Honesty rules encoded here:
 *  - Demo mode is mock data and is labelled everywhere it surfaces.
 *  - Progress is indeterminate, never a fabricated percentage.
 *  - Elapsed time is measured locally with performance.now(); nothing else is claimed.
 *  - "Stop waiting" stops this page's polling only; it never claims the server
 *    cancelled the job.
 *  - Unknown or unexpected error codes are shown as unknown, never guessed away.
 *  - A visitor key is held in one JavaScript variable for this page only. It is never
 *    written to localStorage, sessionStorage, cookies, IndexedDB, the URL or a log,
 *    and it is only ever sent as the api_key field of POST /api/labs.
 */
'use strict';

(function () {
  /* ------------------------------------------------------------------ *
   * 1. Contract error catalogue (all 15 stable codes from section 2)
   * ------------------------------------------------------------------ */
  const ERROR_CATALOG = {
    invalid_json: {
      message: 'The request body was not valid JSON, so nothing was processed.',
      hint: 'This is a client bug. Reload the page and try again; report it if it repeats.'
    },
    unsupported_media_type: {
      message: 'That file type is not accepted. Upload a PDF or Markdown file.',
      hint: 'Allowed extensions: .pdf, .md, .markdown.'
    },
    upload_too_large: {
      message: 'That upload is larger than the 40 MiB application limit.',
      hint: 'Split the document or compress it before uploading.'
    },
    document_unreadable: {
      message: 'The document could not be read. It may be encrypted, corrupt, or image-only.',
      hint: 'Try a text-based PDF, or export the source as Markdown.'
    },
    document_limit_exceeded: {
      message: 'The document passed the size check but exceeds a parsing limit.',
      hint: 'Limits are 250 pages and 2,000,000 extracted characters.'
    },
    corpus_not_found: {
      message: 'That corpus is not on the server any more.',
      hint: 'Upload or select a corpus again before generating a lab.'
    },
    generation_in_progress: {
      message: 'A generation is already running on this server.',
      hint: 'This server runs one generation at a time. Wait for it to finish and retry.'
    },
    upstream_rate_limited: {
      message: 'The model provider rate-limited the request.',
      hint: 'Wait a moment and retry. No cost was incurred by the failed call if the provider rejects it.'
    },
    upstream_timeout: {
      message: 'The model provider did not answer before the upstream timeout.',
      hint: 'Retry. The 120 s upstream timeout is a provider-side limit, not a UI setting.'
    },
    upstream_error: {
      message: 'The model provider returned an error.',
      hint: 'Retry once; if it persists, the provider may be degraded.'
    },
    model_output_invalid: {
      message: 'The model returned output that failed schema validation, so it was rejected.',
      hint: 'Nothing partial was stored. Rewording the request can help.'
    },
    citation_invalid: {
      message: 'The generated lab cited a section or page that does not exist in the corpus.',
      hint: 'The generation was rejected rather than repaired, by design. Retry the request.'
    },
    lab_not_found: {
      message: 'That lab ID is not on the server.',
      hint: 'Generate a new lab. Stored labs are immutable once ready.'
    },
    download_not_allowed: {
      message: 'That lab cannot be downloaded (not ready, or the artifact is gone).',
      hint: 'Only a validated, ready lab artifact is downloadable.'
    },
    internal_error: {
      message: 'The server hit an unexpected internal error.',
      hint: 'The server did not return exception text. Retry, then report the request ID.'
    }
  };

  /* Client-side codes are prefixed client_ so they are never mistaken for contract codes. */
  const CLIENT_CODES = {
    client_network: {
      message: 'Could not reach the API. No backend seems to be listening on this origin.',
      hint: 'Start the backend on the same origin, or switch to Demo mode to explore the shell.'
    },
    client_timeout: {
      message: 'The page stopped waiting for this one request after 200 s.',
      hint: 'If this happened while polling, the generation itself is not affected — it may still finish; check the gallery.'
    },
    client_poll_timeout: {
      message: 'Stopped waiting after 8 minutes: the job never reported ready or failed.',
      hint: 'The server job may still be running (its upstream call is capped at 420 s). Check the gallery or the lab id before spending another generation.'
    },
    client_poll_unknown_status: {
      message: 'The status endpoint reported a lab.status that is not in the API contract.',
      hint: 'Shown verbatim rather than mapped onto a guessed state. Polling stopped.'
    },
    client_invalid_response: {
      message: 'The API answered with a non-JSON body.',
      hint: 'Usually a proxy or error page rather than the app. Check the server log.'
    },
    client_contract_mismatch: {
      message: 'The API responded with JSON that does not match the API contract.',
      hint: 'Field missing or wrong type. Treat the payload as untrusted and report the mismatch.'
    }
  };

  const ALL_CODES = Object.assign({}, ERROR_CATALOG, CLIENT_CODES);

  const CSR_LIMIT_BYTES = 40 * 1024 * 1024;       // contract section 1
  const CLIENT_TIMEOUT_MS = 200000;               // single request ceiling (uploads), not the job
  const UPSTREAM_TIMEOUT_MS = 420000;             // contract section 1: server-side provider cap
  const POLL_INTERVAL_MS = 2500;                  // contract section 3: 2–3 s recommended cadence
  const POLL_MIN_INTERVAL_MS = 2000;              // this client's hard floor: never faster than 2 s
  const POLL_MAX_WAIT_MS = 8 * 60 * 1000;         // local ceiling, contract asks for a client-side cap
  const POLL_MAX_FAILURES = 5;                    // consecutive transport failures before giving up
  const ACCEPTED_EXT = ['pdf', 'md', 'markdown'];
  const GALLERY_PAGE_SIZE = 12;                   // contract section 3, limit 1-50

  /* ------------------------------------------------------------------ *
   * 2. Demo fixtures — clearly mock, never presented as measurements
   * ------------------------------------------------------------------ */
  const DEMO_SAMPLES = {
    aero: {
      name: 'Aerodynamics primer (demo)',
      pages: 42,
      characters: 212345,
      tokens: 53100,
      sections: [
        { id: 's-0001', label: '1. Airfoils and the four forces', page_start: 1, page_end: 6 },
        { id: 's-0002', label: '2. Lift, circulation and angle of attack', page_start: 7, page_end: 14 },
        { id: 's-0003', label: '3. Drag polars and induced drag', page_start: 15, page_end: 23 },
        { id: 's-0004', label: '4. Wind tunnel measurement practice', page_start: 24, page_end: 33 },
        { id: 's-0005', label: '5. Worked design problems', page_start: 34, page_end: 42 }
      ]
    },
    microgrid: {
      name: 'Microgrid control primer (demo)',
      pages: 37,
      characters: 198420,
      tokens: 49600,
      sections: [
        { id: 's-0001', label: '1. Load and generation balance', page_start: 1, page_end: 5 },
        { id: 's-0002', label: '2. Droop control fundamentals', page_start: 6, page_end: 13 },
        { id: 's-0003', label: '3. Storage dispatch and state of charge', page_start: 14, page_end: 22 },
        { id: 's-0004', label: '4. Islanding and black start', page_start: 23, page_end: 31 },
        { id: 's-0005', label: '5. Case study: 400 kW feeder', page_start: 32, page_end: 37 }
      ]
    },
    orbital: {
      name: 'Orbital re-entry primer (demo)',
      pages: 51,
      characters: 264100,
      tokens: 66000,
      sections: [
        { id: 's-0001', label: '1. Ballistic entry overview', page_start: 1, page_end: 7 },
        { id: 's-0002', label: '2. Drag, heating and the scale height', page_start: 8, page_end: 17 },
        { id: 's-0003', label: '3. Lift-to-drag trade studies', page_start: 18, page_end: 28 },
        { id: 's-0004', label: '4. Thermal protection sizing', page_start: 29, page_end: 40 },
        { id: 's-0005', label: '5. Trajectory worked examples', page_start: 41, page_end: 51 }
      ]
    }
  };

  const DEMO_DIGEST = 'demo-fixture-not-a-real-digest'.padEnd(64, '0');

  /* Demo-mode gallery rows. Mock data only: ids are prefixed demo-, every card carries
   * a DEMO badge, and the demo viewer/download target is the labelled demo-lab.html
   * fixture. Nothing here claims a stored backend lab. */
  const DEMO_GALLERY = [
    {
      id: 'demo-lab-aero-0001',
      title: 'Lift, circulation and angle of attack (demo fixture)',
      corpus_display_name: 'aerodynamics-primer.pdf (demo)',
      created_at: '2026-12-13T17:42:00Z',
      citation_count: 3,
      equation_count: 3,
      demo: true
    },
    {
      id: 'demo-lab-microgrid-0002',
      title: 'Droop control and storage dispatch (demo fixture)',
      corpus_display_name: 'microgrid-control-primer.pdf (demo)',
      created_at: '2026-12-13T16:05:00Z',
      citation_count: 2,
      equation_count: 4,
      demo: true
    },
    {
      id: 'demo-lab-orbital-0003',
      title: 'Ballistic re-entry corridor (demo fixture)',
      corpus_display_name: 'orbital-reentry-primer.pdf (demo)',
      created_at: '2026-12-12T09:18:00Z',
      citation_count: 0,
      equation_count: 1,
      demo: true
    }
  ];

  /* ------------------------------------------------------------------ *
   * 3. DOM handles + state
   * ------------------------------------------------------------------ */
  const $ = (sel, root) => (root || document).querySelector(sel);

  const el = {
    modeBadge: $('#mode-badge'),
    demoBanner: $('#demo-banner'),
    healthBtn: $('#btn-health'),
    healthOut: $('#health-out'),
    fileInput: $('#file-input'),
    displayName: $('#display-name'),
    uploadBtn: $('#btn-upload'),
    corpusTitle: $('#corpus-title'),
    corpusTitleName: $('#corpus-title-name'),
    corpusTitleNote: $('#corpus-title-note'),
    sampleField: $('#sample-field'),
    sampleLiveNote: $('#sample-live-note'),
    sampleSelect: $('#sample-select'),
    sampleBtn: $('#btn-sample'),
    status: $('#status-text'),
    progress: $('#progress'),
    progressNote: $('#progress-note'),
    roPages: $('#ro-pages'),
    roChars: $('#ro-chars'),
    roTokens: $('#ro-tokens'),
    roCache: $('#ro-cache'),
    roNote: $('#ro-note'),
    sectionList: $('#section-list'),
    requestInput: $('#request-input'),
    reqCount: $('#req-count'),
    languageSelect: $('#language-select'),
    byokToggle: $('#btn-byok'),
    byokPanel: $('#byok-panel'),
    byokInput: $('#byok-input'),
    byokUse: $('#byok-use'),
    byokClear: $('#byok-clear'),
    byokStatus: $('#byok-status'),
    byokMsg: $('#byok-msg'),
    generateBtn: $('#btn-generate'),
    pauseBtn: $('#btn-pause'),
    stepBtn: $('#btn-step'),
    resetBtn: $('#btn-reset'),
    reloadBtn: $('#btn-reload'),
    downloadLink: $('#link-download'),
    openLink: $('#link-open'),
    frame: $('#lab-frame'),
    stagePlaceholder: $('#stage-placeholder'),
    stagePending: $('#stage-pending'),
    pendingElapsed: $('#pending-elapsed'),
    stopPoll: $('#btn-stop-poll'),
    pollNote: $('#poll-note'),
    stageFailure: $('#stage-failure'),
    verifyBadge: $('#verify-badge'),
    verifyDetails: $('#verify-details'),
    verifyDetailList: $('#verify-detail-list'),
    panelSandbox: $('#panel-sandbox'),
    failureCode: $('#failure-code'),
    failureMsg: $('#failure-msg'),
    failureHint: $('#failure-hint'),
    retryGenerate: $('#btn-retry-generate'),
    dismissFailure: $('#btn-dismiss-failure'),
    frameNote: $('#frame-note'),
    expiryNote: $('#expiry-note'),
    expiryHead: $('#expiry-head'),
    expiryBody: $('#expiry-body'),
    drawerToggle: $('#btn-drawer'),
    drawerBody: $('#drawer-body'),
    tabs: Array.prototype.slice.call(document.querySelectorAll('[role="tab"]')),
    tabpanels: {
      citations: $('#tabpanel-citations'),
      equations: $('#tabpanel-equations'),
      errors: $('#tabpanel-errors')
    },
    citationList: $('#list-citations'),
    equationList: $('#list-equations'),
    errorList: $('#list-errors'),
    countCitations: $('#count-citations'),
    countEquations: $('#count-equations'),
    countErrors: $('#count-errors'),
    errorSim: $('#error-sim'),
    errorCode: $('#error-code'),
    simBtn: $('#btn-sim-error'),
    galleryCount: $('#gallery-count'),
    galleryStatus: $('#gallery-status'),
    galleryList: $('#gallery-list'),
    galleryEmpty: $('#gallery-state-empty'),
    galleryError: $('#gallery-state-error'),
    galleryErrorCode: $('#gallery-error-code'),
    galleryErrorMsg: $('#gallery-error-msg'),
    galleryRetry: $('#btn-gallery-retry'),
    galleryMore: $('#btn-gallery-more'),
    galleryRetention: $('#gallery-retention'),
    galleryRetentionHead: $('#gallery-retention-head'),
    galleryRetentionBody: $('#gallery-retention-body')
  };

  const state = {
    mode: 'demo',
    // Visitor-supplied SubQ key: page memory only. Nothing here is written to any
    // storage API, cookie, URL or log. A reload drops it with the JS context.
    byokKey: '',
    corpus: null,
    // corpus id -> display name last seen for it in this page (create response or
    // gallery row). A gallery lab names its own corpus even when a different
    // corpus was selected last.
    corpusNames: {},
    lab: null,
    selectedSection: null,
    errors: [],
    frameControls: false,
    paused: false,
    busy: null,          // null | 'corpus' | 'lab' | 'health'
    timer: { id: null, start: 0, label: '' },
    // Polling state for one pending generation job. null when nothing is being polled.
    poll: null,
    lastGenerate: null,  // {corpusId, request, outputLanguage} for the retry button
    lastHealth: null,
    modeUserSet: false,
    // P6 release: retention policy the UI states and counts down against. Defaults
    // mirror the backend (10 min / 50) and are replaced by GET /api/labs `retention`.
    retention: { ttlSeconds: 600, maxLabs: 50, total: 0, known: false },
    gallery: {
      labs: [],
      offset: 0,
      total: 0,
      hasMore: false,
      loading: false,
      error: null,
      demo: false
    }
  };

  /* ------------------------------------------------------------------ *
   * 4. Small helpers
   * ------------------------------------------------------------------ */
  function fmtInt(n) {
    if (typeof n !== 'number' || !isFinite(n)) return '—';
    return n.toLocaleString('en-US');
  }

  function fmtMinSec(ms) {
    const total = Math.max(0, Math.round(ms / 1000));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return m + ':' + String(s).padStart(2, '0');
  }

  function delay(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function extOf(name) {
    const m = String(name || '').toLowerCase().match(/\.([a-z0-9]+)$/);
    return m ? m[1] : '';
  }

  function makeError(code, overrides) {
    const base = ALL_CODES[code] || {
      message: 'Unexpected error code: ' + String(code) + '.',
      hint: 'This code is not in the API contract. Treat it as an unknown failure.'
    };
    return Object.assign({
      code: code,
      known: Boolean(ALL_CODES[code]),
      message: base.message,
      hint: base.hint,
      detail: '',
      requestId: ''
    }, overrides || {});
  }

  function demoTag(text) {
    return text + ' (demo)';
  }

  /* ------------------------------------------------------------------ *
   * 4b. Corpus identity
   *
   * The navigator must name the corpus that is actually loaded — never a label
   * borrowed from whichever control was touched last. POST /api/corpora answers
   * with `display_name`; the card also allows `name`. Both are read, then the
   * visitor's own filename, and a demo label is never a fallback.
   * ------------------------------------------------------------------ */
  function cleanCorpusName(value) {
    if (typeof value !== 'string') return '';
    const s = value.replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();
    return s.length > 120 ? s.slice(0, 119).trim() + '…' : s;
  }

  function stripDemoSuffix(name) {
    return cleanCorpusName(name).replace(/\s*\(demo\)$/i, '').trim();
  }

  function corpusNameFor(corpus, fallbackName) {
    const candidates = [
      corpus && corpus.name,
      corpus && corpus.display_name,
      fallbackName
    ];
    for (let i = 0; i < candidates.length; i++) {
      const cleaned = cleanCorpusName(candidates[i]);
      if (cleaned) return cleaned;
    }
    const id = (corpus && typeof corpus.id === 'string') ? corpus.id : '';
    return id ? 'Unnamed corpus (' + shortId(id) + ')' : 'Corpus name not reported';
  }

  const CORPUS_NOTES = {
    empty: 'Upload a PDF or Markdown file, or load a built-in demo sample.',
    upload: 'Parsed from the file you uploaded; the measurements below belong to this corpus.',
    gallery: 'This lab cites this corpus. Its measurements are not loaded on this page — upload the file to generate again.',
    demo: 'Built-in demo fixture — mock data generated in your browser, not a parsed document.'
  };

  /* Single writer for #corpus-title-name, so every path (upload, demo sample,
   * server reload, gallery lab) passes through the same demo-label rule. */
  function setCorpusTitle(name, opts) {
    const demo = Boolean(opts && opts.demo);
    const source = demo ? 'demo' : ((opts && opts.source) || 'upload');
    if (source === 'empty') {
      el.corpusTitleName.textContent = 'No corpus loaded';
      el.corpusTitle.dataset.source = 'empty';
      el.corpusTitleNote.textContent = CORPUS_NOTES.empty;
      return;
    }
    const base = demo ? stripDemoSuffix(name) : cleanCorpusName(name);
    el.corpusTitleName.textContent = (base || 'Corpus name not reported') + (demo ? ' (demo)' : '');
    el.corpusTitle.dataset.source = source;
    el.corpusTitleNote.textContent = CORPUS_NOTES[source] || CORPUS_NOTES.upload;
    // Remember the id -> name pairing so a gallery lab can be named later even
    // when the corpus itself is no longer loaded in this page.
    const id = opts && opts.corpusId;
    if (typeof id === 'string' && id && base) state.corpusNames[id] = base;
  }

  function clearCorpusReadout() {
    el.roPages.textContent = '—';
    el.roChars.textContent = '—';
    el.roTokens.textContent = '—';
    el.roCache.textContent = '—';
    el.roCache.title = '';
    el.roNote.textContent = 'Token figures, when present, are the server\u2019s local heuristic estimate, not a provider tokenizer count.';
  }

  /* ------------------------------------------------------------------ *
   * 5. Fetch layer — mirrors the "API in brief" routes exactly
   * ------------------------------------------------------------------ */
  const api = {
    base: '',   // same-origin by contract and by CSP connect-src 'self'

    /* One HTTP round trip. Returns {status, body}; body is parsed JSON or throws.
     * The response status is kept because the generation contract turns on it
     * (202 pending vs 201 demo fixture). */
    async request(path, options) {
      const opts = options || {};
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), CLIENT_TIMEOUT_MS);
      let res;
      try {
        res = await fetch((opts.base || '') + path, {
          method: opts.method || 'GET',
          headers: opts.headers,
          body: opts.body,
          signal: controller.signal,
          credentials: 'same-origin',
          cache: 'no-store'
        });
      } catch (err) {
        if (err && err.name === 'AbortError') throw makeError('client_timeout');
        throw makeError('client_network', {
          detail: (err && err.message) ? err.message : 'network error',
          message: 'Could not reach ' + path + ' on ' + window.location.origin + '.'
        });
      } finally {
        clearTimeout(timeoutId);
      }

      const text = await res.text();
      let body = null;
      if (text) {
        try { body = JSON.parse(text); } catch (e) { body = null; }
      }

      if (!res.ok) throw errorFromResponse(res.status, body);
      if (body === null) throw makeError('client_invalid_response', { detail: 'HTTP ' + res.status });
      return { status: res.status, body: body };
    },

    async call(path, options) {
      const res = await api.request(path, options);
      return res.body;
    },

    createCorpus(file, displayName) {
      const form = new FormData();
      form.append('file', file);
      if (displayName) form.append('display_name', displayName);
      return api.call('/api/corpora', { method: 'POST', body: form });
    },

    /* Returns {status, body}. Live mode answers 202 + a pending lab that settles
     * later; only `demo: true` answers 201 with the finished fixture. */
    createLab(payload) {
      // api_key is passed through for this request only; never stored or logged here.
      const body = {
        corpus_id: payload.corpus_id,
        request: payload.request,
        output_language: payload.output_language
      };
      if (payload.api_key) body.api_key = payload.api_key;
      return api.request('/api/labs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
      });
    },

    getLab(id) {
      return api.call('/api/labs/' + encodeURIComponent(id));
    },

    listLabs(offset, limit) {
      return api.call('/api/labs?limit=' + encodeURIComponent(String(limit)) +
        '&offset=' + encodeURIComponent(String(offset)));
    },

    health() {
      return api.call('/health');
    },

    labUrl(id) {
      // Standalone wrapper page (Content-Security-Policy: frame-ancestors 'none'),
      // so it must be opened as its own document, never embedded in the studio.
      return '/lab/' + encodeURIComponent(id);
    },

    /* The intended embed target: /lab/{id}/frame is the sandboxed document without
     * `frame-ancestors 'none'`. The wrapper's clickjacking protection stays intact. */
    labFrameUrl(id) {
      return '/lab/' + encodeURIComponent(id) + '/frame';
    },

    downloadUrl(id) {
      return '/api/labs/' + encodeURIComponent(id) + '/download';
    }
  };

  function errorFromResponse(status, body) {
    const env = body && body.error;
    if (env && typeof env.code === 'string') {
      const code = env.code;
      const known = Object.prototype.hasOwnProperty.call(ALL_CODES, code);
      const err = makeError(known ? code : 'internal_error');
      if (!known) {
        err.code = code;
        err.known = false;
        err.message = 'Unexpected error code "' + code + '" from the API.';
        err.hint = 'Not in the API contract. Shown verbatim rather than guessed.';
      }
      err.serverMessage = typeof env.message === 'string' ? env.message : '';
      err.field = typeof env.field === 'string' ? env.field : '';
      err.retryable = env.retryable === true;
      if (env.details && typeof env.details === 'object') {
        err.detail = Object.keys(env.details)
          .map((k) => k + '=' + String(env.details[k]))
          .join(', ');
      }
      // A provider 401/403 almost always means the key that was sent was rejected.
      // Say so instead of blaming a degraded provider, because that is actionable.
      if (code === 'upstream_error' && /upstream_status=40[13]/.test(err.detail || '')) {
        err.hint = 'SubQ rejected the API key (401/403). If you pasted your own key, check it and press "Use my key" again, or Clear to go back to the demo key.';
      }
      err.requestId = (body && typeof body.request_id === 'string') ? body.request_id : '';
      err.status = status;
      return err;
    }
    return makeError('client_invalid_response', {
      detail: 'HTTP ' + status + ', no error envelope',
      message: 'The API returned HTTP ' + status + ' without the structured error envelope.'
    });
  }

  /* ------------------------------------------------------------------ *
   * 6. Rendering: status, readout, sections, inspector
   * ------------------------------------------------------------------ */
  function setStatus(kind, text) {
    el.status.dataset.state = kind;
    el.status.textContent = text;
  }

  function progressNoteText() {
    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    const poll = state.poll;
    if (poll && poll.active) {
      return 'Polling GET /api/labs/{id} every ' + (POLL_INTERVAL_MS / 1000) + ' s — ' +
        poll.polls + ' status check' + (poll.polls === 1 ? '' : 's') + ' so far. ' +
        'Indeterminate: the server reports a state, never a percentage.';
    }
    let msg = 'Elapsed ' + fmtMinSec(elapsed) + ' — ' + state.timer.label +
      '. Indeterminate: the server reports a state, never a percentage.';
    if (elapsed > UPSTREAM_TIMEOUT_MS) {
      msg = 'Elapsed ' + fmtMinSec(elapsed) + ' — still waiting, past the 420 s server-side ' +
        'provider cap. Check the server log before retrying.';
    }
    return msg;
  }

  function tickProgress() {
    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    const poll = state.poll;
    if (poll && !poll.halted) {
      el.pendingElapsed.textContent = 'generating… elapsed ' + fmtMinSec(elapsed);
    }
    el.progressNote.textContent = progressNoteText();
  }

  function startTimer(label) {
    stopTimer();
    state.timer.start = performance.now();
    state.timer.label = label;
    el.progress.hidden = false;
    tickProgress();
    state.timer.id = setInterval(tickProgress, 1000);
  }

  function stopTimer() {
    if (state.timer.id) clearInterval(state.timer.id);
    state.timer.id = null;
    el.progress.hidden = true;
  }

  function setBusy(kind, label) {
    state.busy = kind;
    const busy = kind !== null;
    el.uploadBtn.disabled = busy || !el.fileInput.files.length;
    el.sampleBtn.disabled = busy;
    el.generateBtn.disabled = busy || !state.corpus;
    el.fileInput.disabled = busy;
    el.sampleSelect.disabled = busy;
    el.healthBtn.disabled = busy;
    if (busy) startTimer(label); else stopTimer();
  }

  function renderCorpus(corpus, demo, opts) {
    state.corpus = corpus;
    state.selectedSection = null;

    const options = opts || {};
    setCorpusTitle(corpusNameFor(corpus, options.fallbackName), {
      demo: Boolean(demo),
      source: options.source || 'upload',
      corpusId: corpus.id
    });

    el.roPages.textContent = fmtInt(corpus.pages) + (demo ? ' (demo)' : '');
    el.roChars.textContent = fmtInt(corpus.characters) + (demo ? ' (demo)' : '');
    if (corpus.token_estimate && typeof corpus.token_estimate.value === 'number') {
      el.roTokens.textContent = fmtInt(corpus.token_estimate.value) +
        ' · ' + (corpus.token_estimate.method || 'unspecified') + (demo ? ' (demo)' : '');
      el.roNote.textContent = 'Token estimate is ' + (corpus.token_estimate.method || 'an unspecified method') +
        ' — approximate, not a provider tokenizer count.' + (demo ? ' Demo fixture value.' : '');
    } else {
      el.roTokens.textContent = 'not reported';
      el.roNote.textContent = 'The API did not report a token estimate for this corpus.';
    }
    el.roCache.textContent = corpus.sha256 ? String(corpus.sha256).slice(0, 16) + '…' : 'not reported';
    el.roCache.title = corpus.sha256 || '';

    renderSections(corpus.sections || []);
    el.generateBtn.disabled = state.busy !== null;
    el.reqCount.textContent = String(el.requestInput.value.length);
  }

  function renderSections(sections) {
    el.sectionList.textContent = '';
    if (!sections.length) {
      const li = document.createElement('li');
      li.className = 'empty-note';
      li.textContent = 'No sections indexed.';
      el.sectionList.appendChild(li);
      return;
    }
    sections.forEach(function (s) {
      const li = document.createElement('li');
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'section-btn';
      btn.setAttribute('aria-pressed', 'false');
      btn.dataset.sectionId = s.id;

      const label = document.createElement('span');
      label.textContent = s.label || s.id;
      const meta = document.createElement('span');
      meta.className = 'section-meta';
      const range = (s.page_start && s.page_end)
        ? 'pages ' + s.page_start + '–' + s.page_end
        : 'page range unavailable';
      meta.textContent = s.id + ' · ' + range;
      btn.appendChild(label);
      btn.appendChild(meta);
      btn.addEventListener('click', function () { selectSection(s.id, true); });
      li.appendChild(btn);
      el.sectionList.appendChild(li);
    });
  }

  function selectSection(sectionId, scroll) {
    state.selectedSection = sectionId;
    const buttons = el.sectionList.querySelectorAll('.section-btn');
    Array.prototype.forEach.call(buttons, function (b) {
      const on = b.dataset.sectionId === sectionId;
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (on && scroll) b.scrollIntoView({ block: 'nearest' });
    });
    const cits = el.citationList.querySelectorAll('[data-section-id]');
    Array.prototype.forEach.call(cits, function (li) {
      li.dataset.highlight = li.dataset.sectionId === sectionId ? 'true' : 'false';
    });
  }

  function sectionLabel(sectionId) {
    if (!state.corpus || !state.corpus.sections) return '';
    const found = state.corpus.sections.filter(function (s) { return s.id === sectionId; })[0];
    return found ? found.label : '';
  }

  function renderCitations(citations) {
    el.citationList.textContent = '';
    el.countCitations.textContent = String(citations.length);
    if (!citations.length) {
      const li = document.createElement('li');
      li.className = 'empty-note';
      li.textContent = 'This lab has no citations.';
      el.citationList.appendChild(li);
      return;
    }
    citations.forEach(function (c) {
      const li = document.createElement('li');
      li.className = 'insp-item';
      li.dataset.kind = 'citation';
      li.dataset.sectionId = c.section_id || '';

      const head = document.createElement('div');
      head.className = 'insp-head';
      const left = document.createElement('span');
      left.textContent = c.id || 'citation';
      const page = (typeof c.page === 'number' && c.page > 0) ? c.page : null;
      const right = document.createElement('span');
      right.className = 'insp-tag' + (page === null ? ' unavailable' : '');
      if (page === null) {
        right.textContent = 'source unavailable';
      } else if (c.section_id) {
        right.textContent = c.section_id + ' · page ' + page;
      } else {
        right.textContent = 'page ' + page;
      }
      head.appendChild(left);
      head.appendChild(right);
      li.appendChild(head);

      const label = sectionLabel(c.section_id);
      if (label) {
        const name = document.createElement('p');
        name.className = 'insp-detail';
        name.textContent = label;
        li.appendChild(name);
      }

      if (c.quote) {
        const quote = document.createElement('blockquote');
        quote.className = 'insp-quote';
        quote.textContent = c.quote;
        li.appendChild(quote);
      }

      if (c.section_id) {
        const jump = document.createElement('button');
        jump.type = 'button';
        jump.className = 'btn btn-quiet';
        jump.textContent = 'Show section';
        jump.addEventListener('click', function () { selectSection(c.section_id, true); });
        li.appendChild(jump);
      }
      el.citationList.appendChild(li);
    });
  }

  function renderEquations(equations) {
    el.equationList.textContent = '';
    el.countEquations.textContent = String(equations.length);
    if (!equations.length) {
      const li = document.createElement('li');
      li.className = 'empty-note';
      li.textContent = 'This lab has no equations.';
      el.equationList.appendChild(li);
      return;
    }
    equations.forEach(function (eq, i) {
      const li = document.createElement('li');
      li.className = 'insp-item';
      li.dataset.kind = 'equation';
      const head = document.createElement('div');
      head.className = 'insp-head';
      const label = document.createElement('span');
      label.textContent = eq.label || ('equation ' + (i + 1));
      const tag = document.createElement('span');
      tag.className = 'insp-tag';
      tag.textContent = 'LaTeX source';
      head.appendChild(label);
      head.appendChild(tag);
      const body = document.createElement('p');
      body.className = 'insp-eq';
      body.textContent = eq.latex || '(empty)';
      li.appendChild(head);
      li.appendChild(body);
      el.equationList.appendChild(li);
    });
  }

  function logError(err, source) {
    state.errors.unshift({ err: err, at: new Date(), source: source || 'ui' });
    state.errors = state.errors.slice(0, 50);
    el.countErrors.textContent = String(state.errors.length);
    renderErrorLog();
  }

  function renderErrorLog() {
    el.errorList.textContent = '';
    if (!state.errors.length) {
      const li = document.createElement('li');
      li.className = 'empty-note';
      li.textContent = 'No errors yet.';
      el.errorList.appendChild(li);
      return;
    }
    state.errors.forEach(function (entry) {
      const e = entry.err;
      const li = document.createElement('li');
      li.className = 'insp-item';
      li.dataset.kind = 'error';
      const head = document.createElement('div');
      head.className = 'insp-head';
      const code = document.createElement('span');
      code.className = 'insp-tag';
      code.textContent = e.code + (e.known ? '' : ' (unknown code)');
      const when = document.createElement('span');
      when.className = 'insp-tag';
      when.textContent = entry.at.toISOString().slice(11, 19) + 'Z · ' + entry.source;
      head.appendChild(code);
      head.appendChild(when);
      const msg = document.createElement('p');
      msg.textContent = e.message;
      li.appendChild(head);
      li.appendChild(msg);
      if (e.hint) {
        const hint = document.createElement('p');
        hint.className = 'insp-detail';
        hint.textContent = e.hint;
        li.appendChild(hint);
      }
      const bits = [];
      if (e.status) bits.push('HTTP ' + e.status);
      if (e.field) bits.push('field=' + e.field);
      if (e.retryable) bits.push('retryable');
      if (e.detail) bits.push(e.detail);
      if (e.requestId) bits.push('request_id=' + e.requestId);
      if (bits.length) {
        const det = document.createElement('p');
        det.className = 'insp-detail';
        det.textContent = bits.join(' · ');
        li.appendChild(det);
      }
      el.errorList.appendChild(li);
    });
  }

  function showError(err, source) {
    logError(err, source);
    setStatus('error', err.code + ' — ' + err.message);
    showTab('errors');
  }

  /* ------------------------------------------------------------------ *
   * 7. Tabs, drawer
   * ------------------------------------------------------------------ */
  function showTab(name) {
    if (!Object.prototype.hasOwnProperty.call(el.tabpanels, name)) return;
    Object.keys(el.tabpanels).forEach(function (key) {
      el.tabpanels[key].hidden = key !== name;
    });
    el.tabs.forEach(function (tab) {
      const on = tab.getAttribute('aria-controls') === 'tabpanel-' + name;
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      tab.tabIndex = on ? 0 : -1;
    });
  }

  function initTabs() {
    el.tabs.forEach(function (tab, index) {
      tab.addEventListener('click', function () {
        const target = tab.getAttribute('aria-controls').replace('tabpanel-', '');
        showTab(target);
      });
      tab.addEventListener('keydown', function (ev) {
        let next = null;
        if (ev.key === 'ArrowRight') next = (index + 1) % el.tabs.length;
        else if (ev.key === 'ArrowLeft') next = (index - 1 + el.tabs.length) % el.tabs.length;
        else if (ev.key === 'Home') next = 0;
        else if (ev.key === 'End') next = el.tabs.length - 1;
        if (next !== null) {
          ev.preventDefault();
          const target = el.tabs[next];
          target.focus();
          showTab(target.getAttribute('aria-controls').replace('tabpanel-', ''));
        }
      });
    });
  }

  function setDrawer(open) {
    el.drawerBody.hidden = !open;
    el.drawerToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    el.drawerToggle.textContent = open ? 'Collapse' : 'Expand';
  }

  /* ------------------------------------------------------------------ *
   * 7b. Visitor BYOK drawer
   *
   * The key lives in `state.byokKey` and, while active, in the value of one
   * password input. There is deliberately no localStorage / sessionStorage /
   * cookie / IndexedDB / URL / console path for it: this section never calls
   * any of those APIs. `POST /api/labs` is the only request that carries it.
   * ------------------------------------------------------------------ */
  function byokLabel(active) {
    return active ? 'Using my key' : 'Using demo key';
  }

  function updateByokStatus() {
    const active = state.byokKey !== '';
    el.byokStatus.textContent = byokLabel(active);
    el.byokStatus.dataset.state = active ? 'own' : 'demo';
    el.byokStatus.title = active
      ? 'Generations in Live API mode are billed to your key. It is not stored anywhere.'
      : 'No visitor key. The server uses its own demo key.';
  }

  function setByokMessage(text) {
    el.byokMsg.textContent = text || '';
  }

  function applyByok() {
    const value = el.byokInput.value.trim();
    if (!value) {
      clearByok('No key entered, so nothing was applied. Still using the demo key.');
      el.byokInput.focus();
      return;
    }
    state.byokKey = value;
    // Keep the field in step with what is actually active (trimmed), so the
    // input can never disagree with the variable that will be sent.
    if (el.byokInput.value !== value) el.byokInput.value = value;
    updateByokStatus();
    setByokMessage('Key active for this tab only. It is sent as api_key on POST /api/labs and nowhere else.');
  }

  function clearByok(message) {
    state.byokKey = '';
    el.byokInput.value = '';
    updateByokStatus();
    setByokMessage(message || 'Key cleared from this tab. Back to the demo key.');
  }

  function setByokPanel(open) {
    el.byokPanel.hidden = !open;
    el.byokToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    el.byokToggle.textContent = open ? 'Hide key drawer' : 'My API key';
    if (open) el.byokInput.focus();
  }

  /* ------------------------------------------------------------------ *
   * 8. Sandbox frame + control bar
   * ------------------------------------------------------------------ */
  function setFrameControls(enabled) {
    state.frameControls = enabled;
    el.pauseBtn.disabled = !enabled;
    el.stepBtn.disabled = !enabled;
    el.resetBtn.disabled = !enabled;
    el.pauseBtn.textContent = state.paused ? 'Resume' : 'Pause';
    if (!enabled) {
      el.frameNote.textContent = 'Frame policy: sandbox="allow-scripts" (no allow-same-origin). ' +
        'This lab has not announced playback support, so pause/step/reset stay disabled.';
    } else {
      el.frameNote.textContent = 'Frame policy: sandbox="allow-scripts" (no allow-same-origin), no top navigation, no external loads. ' +
        'Controls use a narrow postMessage command set.';
    }
  }

  function sendFrameCommand(command) {
    if (!el.frame.contentWindow) return;
    // Opaque sandboxed origin => targetOrigin must be '*'; the payload carries no secrets.
    el.frame.contentWindow.postMessage({ type: 'tpl-control', command: command }, '*');
  }

  function resetFrame() {
    state.paused = false;
    setFrameControls(false);
    el.frame.removeAttribute('srcdoc');
    el.frame.hidden = true;
    el.stagePlaceholder.hidden = false;
    el.frame.src = 'about:blank';
    el.reloadBtn.disabled = true;
    el.downloadLink.setAttribute('aria-disabled', 'true');
    el.downloadLink.href = '#';
    el.downloadLink.removeAttribute('download');
    el.openLink.setAttribute('aria-disabled', 'true');
    el.openLink.href = '#';
  }

  function loadFrame(src, title) {
    el.stagePlaceholder.hidden = true;
    el.frame.hidden = false;
    el.frame.title = title || 'Generated lab sandbox';
    el.frame.src = src;
    el.reloadBtn.disabled = false;
    setFrameControls(false);
  }

  window.addEventListener('message', function (ev) {
    if (!el.frame.contentWindow || ev.source !== el.frame.contentWindow) return;
    const data = ev.data;
    if (!data || typeof data !== 'object' || data.type !== 'tpl-lab-state') return;
    state.paused = data.state === 'paused';
    setFrameControls(true);
    if (typeof data.tick === 'number') {
      el.frameNote.textContent = 'Lab running · tick ' + data.tick + ' · ' + (state.paused ? 'paused' : 'playing');
    }
  });

  el.frame.addEventListener('load', function () {
    if (!el.frame.src || el.frame.src === 'about:blank') return;
    sendFrameCommand('hello');
  });

  /* ------------------------------------------------------------------ *
   * 9. Corpus flows
   * ------------------------------------------------------------------ */
  const demo = {
    parseCorpus(file, displayName) {
      return delay(1100).then(function () {
        const name = displayName || (file ? file.name : 'Pasted corpus');
        const key = el.sampleSelect.value;
        const sample = DEMO_SAMPLES[key] || DEMO_SAMPLES.aero;
        return {
          corpus: {
            id: 'demo-corpus-' + key,
            display_name: name,
            media_type: extOf(name) === 'pdf' ? 'application/pdf' : 'text/markdown',
            sha256: DEMO_DIGEST,
            bytes: file ? file.size : 0,
            pages: sample.pages,
            characters: sample.characters,
            sections: sample.sections.map(function (s) { return Object.assign({}, s); }),
            token_estimate: { method: 'local_heuristic', value: sample.tokens },
            created_at: new Date().toISOString().replace(/\.\d+Z$/, 'Z')
          },
          request_id: 'demo-request-parse'
        };
      });
    },

    createLab(payload) {
      return delay(1600).then(function () {
        const corpus = state.corpus;
        const sample = DEMO_SAMPLES[el.sampleSelect.value] || DEMO_SAMPLES.aero;
        const secs = sample.sections;
        return {
          lab: {
            id: 'demo-lab-' + Date.now().toString(36),
            corpus_id: corpus ? corpus.id : 'demo-corpus',
            status: 'ready',
            title: payload.request ? payload.request.slice(0, 70) : 'Lift and angle of attack (demo lesson)',
            lesson_markdown: '# Demo lesson\n\nFixture content. Not model output.',
            equations: [
              { latex: 'L = \\tfrac{1}{2} \\rho V^{2} S C_L(\\alpha)', label: 'Lift' },
              { latex: 'C_L = C_{L0} + C_{L\\alpha}\\,\\alpha', label: 'Lift slope' },
              { latex: 'C_D = C_{D0} + \\frac{C_L^{2}}{\\pi A e}', label: 'Drag polar' }
            ],
            citations: [
              { id: 'c-1', section_id: secs[1].id, page: secs[1].page_start + 1, quote: 'Circulation around the wing sets the lift magnitude; the angle of attack sets the circulation.' },
              { id: 'c-2', section_id: secs[2].id, page: secs[2].page_start + 4, quote: 'Induced drag grows with the square of the lift coefficient and falls with aspect ratio.' },
              { id: 'c-3', section_id: secs[0].id, page: null, quote: 'Optional citation without a resolvable page: shown as source unavailable, never guessed.' }
            ],
            controls: [
              { id: 'angle', type: 'range', label: 'Angle of attack', min: 0, max: 15, step: 1, default: 5, unit: 'deg' }
            ],
            html_sha256: 'demo-fixture-not-a-real-hash',
            html_bytes: 4200,
            generation: {
              model: 'demo-fixture',
              provider: 'demo',
              elapsed_ms: 0,
              input_tokens: null,
              output_tokens: null
            },
            created_at: new Date().toISOString().replace(/\.\d+Z$/, 'Z'),
            expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString().replace(/\.\d+Z$/, 'Z')
          },
          request_id: 'demo-request-generate'
        };
      });
    },

    getLab(id) {
      return delay(400).then(function () {
        if (state.lab && state.lab.id === id) return { lab: state.lab, request_id: 'demo-request-fetch' };
        throw Object.assign(makeError('lab_not_found'), { detail: 'demo fixture has no lab for that id' });
      });
    }
  };

  function assertCorpusShape(body) {
    const c = body && body.corpus;
    if (!c || typeof c.id !== 'string' || !c.id) {
      throw makeError('client_contract_mismatch', { detail: 'corpus.id missing' });
    }
    if (!Array.isArray(c.sections)) {
      throw makeError('client_contract_mismatch', { detail: 'corpus.sections is not an array' });
    }
    return c;
  }

  function assertLabShape(body) {
    const lab = body && body.lab;
    if (!lab || typeof lab.id !== 'string' || !lab.id) {
      throw makeError('client_contract_mismatch', { detail: 'lab.id missing' });
    }
    ['citations', 'equations', 'controls'].forEach(function (key) {
      if (lab[key] !== undefined && !Array.isArray(lab[key])) {
        throw makeError('client_contract_mismatch', { detail: 'lab.' + key + ' is not an array' });
      }
    });
    return lab;
  }

  async function doParseCorpus() {
    const file = el.fileInput.files && el.fileInput.files[0];
    if (!file) {
      showError(makeError('client_contract_mismatch', {
        message: 'Choose a file first, or load a demo sample instead.',
        hint: 'The upload control needs one .pdf/.md/.markdown file.'
      }), 'ui');
      return;
    }
    const ext = extOf(file.name);
    if (ACCEPTED_EXT.indexOf(ext) === -1) {
      showError(Object.assign(makeError('unsupported_media_type'), { detail: 'extension .' + (ext || '?') }), 'ui');
      return;
    }
    if (file.size > CSR_LIMIT_BYTES) {
      showError(Object.assign(makeError('upload_too_large'), {
        detail: 'bytes=' + file.size + ' > ' + CSR_LIMIT_BYTES
      }), 'ui');
      return;
    }

    setBusy('corpus', 'uploading and parsing ' + file.name);
    setStatus('busy', 'Uploading and parsing ' + file.name + '…');
    try {
      let body;
      if (state.mode === 'demo') {
        body = await demo.parseCorpus(file, el.displayName.value.trim());
      } else {
        body = await api.createCorpus(file, el.displayName.value.trim());
      }
      const corpus = assertCorpusShape(body);
      renderCorpus(corpus, state.mode === 'demo', {
        fallbackName: file.name,   // never a demo label
        source: 'upload'
      });
      setStatus('ready', (state.mode === 'demo' ? 'Demo corpus loaded: ' : 'Corpus ready: ') +
        corpusNameFor(corpus, file.name) + ' · ' + fmtInt(corpus.pages) + ' pages, ' +
        fmtInt(corpus.characters) + ' characters');
      resetLab();
    } catch (err) {
      showError(err, 'corpus');
    } finally {
      setBusy(null);
    }
  }

  /* Built-in fixtures are browser-only demo data. GET /api/samples does exist and
   * lists the server's real sample files, but it returns metadata only — no
   * endpoint serves those files' bytes or sections — so a sample row cannot be
   * turned into a corpus from this page. Live API mode parses only a file the
   * visitor uploads; the fixture controls are hidden there (see applyMode). This
   * guard is therefore a defensive refusal, not a reachable Live-mode control. */
  async function doLoadSample() {
    const key = el.sampleSelect.value;
    const sample = DEMO_SAMPLES[key] || DEMO_SAMPLES.aero;
    setBusy('corpus', 'loading demo sample');
    setStatus('busy', 'Loading demo sample ' + sample.name + '…');
    try {
      if (state.mode !== 'demo') {
        throw makeError('client_contract_mismatch', {
          message: 'Built-in samples load in Demo mode only.',
          hint: 'GET /api/samples lists the server sample files but serves no bytes, so Live API mode parses only a file you upload.'
        });
      }
      await delay(500);
      const corpus = {
        id: 'demo-corpus-' + key,
        display_name: sample.name,
        media_type: 'application/pdf',
        sha256: DEMO_DIGEST,
        bytes: 0,
        pages: sample.pages,
        characters: sample.characters,
        sections: sample.sections.map(function (s) { return Object.assign({}, s); }),
        token_estimate: { method: 'local_heuristic', value: sample.tokens },
        created_at: new Date().toISOString().replace(/\.\d+Z$/, 'Z')
      };
      // Fixtures are always demo data. source:'demo' states that intent explicitly;
      // renderCorpus(demo=true) also tags every measured row "(demo)".
      renderCorpus(corpus, true, { source: 'demo', fallbackName: sample.name });
      setStatus('ready', 'Demo corpus loaded: ' + sample.name + ' · ' + sample.pages +
        ' pages (fixed demo data, not a parsed document)');
      resetLab();
    } catch (err) {
      showError(err, 'sample');
    } finally {
      setBusy(null);
    }
  }

  /* ------------------------------------------------------------------ *
   * 10. Lab flow
   * ------------------------------------------------------------------ */
  function resetLab() {
    state.lab = null;
    state.paused = false;
    clearVerification();
    clearLabExpiry();
    el.countCitations.textContent = '0';
    el.countEquations.textContent = '0';
    el.citationList.textContent = '';
    el.equationList.textContent = '';
    const cl = document.createElement('li');
    cl.className = 'empty-note';
    cl.textContent = 'Citations appear here once a lab is ready. Each one names its corpus section and page, or says the source is unavailable — the UI never invents a page.';
    el.citationList.appendChild(cl);
    const ql = document.createElement('li');
    ql.className = 'empty-note';
    ql.textContent = 'Equations appear here as LaTeX source once a lab is ready.';
    el.equationList.appendChild(ql);
    resetFrame();
  }

  /* Stage states are mutually exclusive: placeholder, pending panel, failure panel,
   * or the iframe. Never two at once, never a spinner with no exit. */
  function hideStageFailure() {
    el.stageFailure.hidden = true;
  }

  function showStageFailure(err, why) {
    el.stagePlaceholder.hidden = true;
    el.frame.hidden = true;
    el.stagePending.hidden = true;
    el.failureCode.textContent = err.code + (err.known ? '' : ' (not in the API contract)');
    el.failureMsg.textContent = (why ? why + ' ' : '') + (err.serverMessage || err.message || '');
    const bits = [];
    if (err.field) bits.push('field=' + err.field);
    if (err.retryable) bits.push('retryable');
    if (err.detail) bits.push(err.detail);
    if (err.requestId) bits.push('request_id=' + err.requestId);
    el.failureHint.textContent = (err.hint || '') + (bits.length ? ' (' + bits.join(' · ') + ')' : '');
    el.stageFailure.hidden = false;
  }

  /* ------------------------------------------------------------------ *
   * 9c. Numeric verification badge
   *
   * The source of truth is `lab.verification`. The badge always names the
   * check that ran: the word "verified" never stands on its own, and an
   * unchecked or failed lab is described as unchecked or unproven. Anchors
   * are not in the verification record, so the badge never invents a page.
   * ------------------------------------------------------------------ */
  function countOrZero(value) {
    return (typeof value === 'number' && isFinite(value) && value > 0) ? Math.floor(value) : 0;
  }

  function fmtNum(n) {
    if (typeof n !== 'number' || !isFinite(n)) return 'n/a';
    const abs = Math.abs(n);
    if (abs !== 0 && (abs < 0.001 || abs >= 100000)) return n.toExponential(2);
    return String(Math.round(n * 10000) / 10000);
  }

  function fmtRelPct(x) {
    if (typeof x !== 'number' || !isFinite(x)) return '';
    const pct = x * 100;
    if (pct === 0) return '0%';
    if (pct < 0.01) return 'less than 0.01%';
    return (Math.round(pct * 100) / 100) + '%';
  }

  function tolerancePct(block) {
    const tol = block && block.tolerance;
    if (!tol || typeof tol.relative !== 'number' || !isFinite(tol.relative) || tol.relative <= 0) return null;
    return Math.round(tol.relative * 10000) / 100;
  }

  /* One model for every surface. `summaryOnly` is for gallery cards, where the
   * list endpoint reports the status but not the per-check detail. */
  function verificationModel(source, opts) {
    const options = opts || {};
    const block = (source && typeof source === 'object') ? source : {};
    const rawStatus = typeof block.status === 'string' ? block.status : '';
    const status = rawStatus || 'not_run';
    const checks = countOrZero(block.checks);
    const passed = countOrZero(block.passed);
    const failed = countOrZero(block.failed);
    const tolPct = tolerancePct(block);
    const tolText = tolPct === null ? '' : ' (' + tolPct + '% tolerance)';
    const failures = Array.isArray(block.failures) ? block.failures.filter(function (f) {
      return f && typeof f === 'object';
    }) : [];
    const details = [];

    if (!rawStatus) {
      return {
        tone: 'neutral',
        status: 'unknown',
        label: 'Not numerically checked — no numeric-check record was reported for this lab.',
        short: 'Numeric check not reported',
        details: []
      };
    }

    if (status === 'passed' && checks > 0) {
      const worst = fmtRelPct(block.worst_rel_error);
      details.push(passed + ' of ' + checks + ' checks reproduced the cited source value' +
        (tolPct === null ? '' : ' within ' + tolPct + '%') +
        (worst ? '; worst relative error ' + worst : '') + '.');
      if (block.sandbox) {
        details.push('Executed in sandbox ' + String(block.sandbox) +
          (typeof block.elapsed_ms === 'number' ? ', ' + fmtInt(block.elapsed_ms) + ' ms' : '') + '.');
      }
      details.push('This shows the numbers reproduce the cited values; it does not prove the generated document uses the same formulas.');
      return {
        tone: 'ok',
        status: 'passed',
        label: 'Numbers checked: ' + passed + '/' + checks + ' match cited source values' +
          tolText + (worst ? ' · worst error ' + worst : '') + '.',
        short: 'Numbers checked ' + passed + '/' + checks + ' vs cited source',
        details: details
      };
    }

    if (status === 'passed') {
      /* Gallery rows report the status without the per-check counts, so this
       * branch never states a ratio it was not given. */
      return {
        tone: 'ok',
        status: 'passed',
        label: 'Numbers checked against the cited source values' + tolText +
          ' — this listing does not include the per-check counts.',
        short: 'Numbers checked vs cited source',
        details: options.summaryOnly
          ? []
          : ['The numeric check ran server-side; the per-check detail is not in this record.']
      };
    }

    if (status === 'failed') {
      const first = failures[0];
      let firstText = '';
      if (first) {
        firstText = ' (' + (typeof first.name === 'string' ? first.name : 'value') +
          ' expected ' + fmtNum(first.expected) + ', got ' + fmtNum(first.actual) + ')';
      }
      if (!options.summaryOnly) {
        failures.slice(0, 3).forEach(function (f) {
          details.push((typeof f.name === 'string' ? f.name : 'value') + ': expected ' +
            fmtNum(f.expected) + ', got ' + fmtNum(f.actual) +
            (typeof f.rel_error === 'number' ? ' (' + fmtRelPct(f.rel_error) + ' off)' : '') +
            (f.reason ? ' — ' + String(f.reason) : '') + '.');
        });
        details.push('The lab is still usable, but these numbers were not reproduced from the cited source.');
      }
      return {
        tone: 'warn',
        status: 'failed',
        label: 'Numbers unproven: ' + (failed || Math.max(checks - passed, 1)) + ' of ' +
          (checks || '?') + ' checks failed' + firstText + '.',
        short: 'Numbers unproven',
        details: details
      };
    }

    if (status === 'timeout') {
      return {
        tone: 'neutral',
        status: status,
        label: 'Not numerically checked — the sandbox timed out while checking this lab.',
        short: 'Not numerically checked',
        details: ['The numeric check hit its sandbox time limit, so no value was compared with the source. The lab itself is unaffected.']
      };
    }

    if (status === 'unavailable') {
      return {
        tone: 'neutral',
        status: status,
        label: 'Not numerically checked — no numeric sandbox was available on the server.',
        short: 'Not numerically checked',
        details: ['The server had no numeric sandbox, so no value was compared with the source.']
      };
    }

    if (status === 'not_run') {
      const demo = options.demo === true;
      return {
        tone: 'neutral',
        status: status,
        label: demo
          ? 'Not numerically checked — demo fixture.'
          : 'Not numerically checked — no check was recorded for this lab.',
        short: 'Not numerically checked',
        details: [demo
          ? 'Demo fixtures are mock data: no model call and no numeric check.'
          : 'This lab was stored before numeric checking ran, or its check record is missing. Nothing is claimed about its numbers.']
      };
    }

    return {
      tone: 'neutral',
      status: 'unknown',
      label: 'Not numerically checked — unrecognised check status "' + status + '", so nothing is claimed.',
      short: 'Numeric check not reported',
      details: ['The client does not understand this check status, so it claims nothing about the numbers.']
    };
  }

  function renderVerification(lab, isDemo) {
    const source = (lab && lab.verification && typeof lab.verification === 'object')
      ? lab.verification
      : ((lab && typeof lab.verification_status === 'string') ? { status: lab.verification_status } : null);
    const model = verificationModel(source, {
      demo: isDemo === true || (lab && lab.demo === true)
    });
    el.verifyBadge.hidden = false;
    el.verifyBadge.dataset.tone = model.tone;
    el.verifyBadge.textContent = model.label;
    el.verifyDetailList.textContent = '';
    model.details.forEach(function (line) {
      const li = document.createElement('li');
      li.textContent = line;
      el.verifyDetailList.appendChild(li);
    });
    el.verifyDetails.hidden = model.details.length === 0;
    if (model.details.length === 0) el.verifyDetails.open = false;
    return model;
  }

  function clearVerification() {
    el.verifyBadge.hidden = true;
    el.verifyBadge.textContent = '';
    el.verifyBadge.dataset.tone = 'neutral';
    el.verifyDetails.hidden = true;
    el.verifyDetails.open = false;
    el.verifyDetailList.textContent = '';
  }

  /* Ready lab: identical rendering to the original synchronous path. */
  function applyReadyLab(lab, isDemo) {
    state.lab = lab;
    /* A new lab always starts from a clean download link: the expiry painter below
     * may disable it again if this lab is already past its window. */
    delete el.downloadLink.dataset.expiredDisabled;
    delete el.downloadLink.dataset.downloadHref;
    renderVerification(lab, isDemo);
    el.stagePending.hidden = true;
    hideStageFailure();
    renderCitations(Array.isArray(lab.citations) ? lab.citations : []);
    renderEquations(Array.isArray(lab.equations) ? lab.equations : []);
    if (isDemo) {
      loadFrame('demo-lab.html', 'Demo lab sandbox (mock data)');
      el.downloadLink.href = 'demo-lab.html';
      el.downloadLink.setAttribute('download', 'demo-lab-fixture.html');
      el.downloadLink.removeAttribute('aria-disabled');
      el.openLink.href = 'demo-lab.html';
      el.openLink.setAttribute('aria-label', 'Open the demo lab fixture in a new tab');
      el.openLink.removeAttribute('aria-disabled');
    } else {
      // Embed the frame route, not the wrapper: /lab/{id} sends
      // `frame-ancestors 'none'` on purpose, so the wrapper is a standalone page only.
      loadFrame(api.labFrameUrl(lab.id), lab.title || 'Generated lab');
      el.downloadLink.href = api.downloadUrl(lab.id);
      el.downloadLink.setAttribute('download', '');
      el.downloadLink.removeAttribute('aria-disabled');
      el.openLink.href = api.labUrl(lab.id);
      el.openLink.removeAttribute('aria-disabled');
      el.openLink.setAttribute('aria-label', 'Open the standalone viewer page for ' + (lab.title || 'this lab') + ' in a new tab');
    }
    renderLabExpiry(lab, isDemo === true || lab.demo === true);
  }

  /* ------------------------------------------------------------------ *
   * 10a. Async generation — poll GET /api/labs/{id}
   *
   * POST /api/labs answers 202 + a pending lab (contract section 3). The job
   * settles server-side, so this page asks for its state instead of holding one
   * request open for provider latency: 2.5 s cadence, never under 2 s, paused
   * while the tab is hidden, and always stopped on ready / failed / the 8-minute
   * ceiling / a user Stop / navigation away.
   * ------------------------------------------------------------------ */
  function shortId(id) {
    const s = String(id || '');
    return s.length > 8 ? s.slice(0, 8) + '…' : s;
  }

  function clockNow() {
    const d = new Date();
    return String(d.getUTCHours()).padStart(2, '0') + ':' +
      String(d.getUTCMinutes()).padStart(2, '0') + ':' +
      String(d.getUTCSeconds()).padStart(2, '0') + 'Z';
  }

  function clearPollTimer() {
    const poll = state.poll;
    if (poll && poll.timerId) clearTimeout(poll.timerId);
    if (poll) poll.timerId = null;
  }

  /* Stop asking the server. Deliberately says nothing about the job itself. */
  function haltPolling() {
    clearPollTimer();
    if (state.poll) state.poll.active = false;
  }

  function startPolling(labId) {
    const now = performance.now();
    state.poll = {
      labId: labId,
      startedAt: now,
      lastPollAt: 0,
      deadlineAt: now + POLL_MAX_WAIT_MS,
      timerId: null,
      active: true,
      halted: false,
      pausedByVisibility: false,
      polls: 0,
      failures: 0
    };
    hideStageFailure();
    el.stagePlaceholder.hidden = true;
    el.frame.hidden = true;
    el.stagePending.hidden = false;
    el.stopPoll.disabled = false;
    el.pendingElapsed.textContent = 'generating… elapsed 0:00';
    el.pollNote.textContent = 'Waiting for the first status check…';
    state.timer.label = 'generating the lab (server job ' + shortId(labId) + ')';
    tickProgress();
    schedulePoll(POLL_INTERVAL_MS);
  }

  function schedulePoll(delayMs) {
    const poll = state.poll;
    if (!poll || !poll.active) return;
    clearPollTimer();
    const wait = Math.max(POLL_MIN_INTERVAL_MS, delayMs || POLL_INTERVAL_MS);
    poll.timerId = setTimeout(runPoll, wait);
  }

  function pollStillMine(poll) {
    return Boolean(state.poll && state.poll === poll && poll.active);
  }

  async function runPoll() {
    const poll = state.poll;
    if (!poll || !poll.active) return;
    poll.timerId = null;
    if (document.hidden) {
      // No background polling: visibilitychange resumes where this left off.
      poll.pausedByVisibility = true;
      return;
    }
    poll.lastPollAt = performance.now();
    poll.polls += 1;
    let body;
    try {
      body = await api.getLab(poll.labId);
    } catch (err) {
      if (!pollStillMine(poll)) return;     // stopped or replaced while the request was open
      poll.failures += 1;
      if (err.code === 'lab_not_found' || err.code === 'client_contract_mismatch' ||
          err.code === 'client_invalid_response') {
        return endPollFailure(err, 'The status endpoint rejected the poll.');
      }
      if (poll.failures >= POLL_MAX_FAILURES) {
        return endPollFailure(err, POLL_MAX_FAILURES + ' consecutive status checks failed.');
      }
      el.pollNote.textContent = 'Status check ' + poll.polls + ' failed (' + err.code +
        '). Retrying in ' + (POLL_INTERVAL_MS / 1000) + ' s…';
      return schedulePoll(POLL_INTERVAL_MS);
    }
    if (!pollStillMine(poll)) return;       // stopped or replaced while the request was open
    poll.failures = 0;

    const lab = body && body.lab;
    if (!lab || typeof lab.status !== 'string') {
      return endPollFailure(makeError('client_contract_mismatch', {
        detail: 'GET /api/labs/{id}: lab.status missing or not a string'
      }), 'The status payload does not match the contract.');
    }

    if (lab.status === 'ready') {
      let ready;
      try {
        ready = assertLabShape(body);
      } catch (err) {
        return endPollFailure(err, 'The ready payload does not match the contract.');
      }
      return endPollReady(ready);
    }
    if (lab.status === 'failed') return endPollFailed(body);
    if (lab.status !== 'pending') {
      return endPollFailure(makeError('client_poll_unknown_status', {
        detail: 'lab.status=' + lab.status
      }), 'Unexpected lab.status value:');
    }

    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    el.pollNote.textContent = 'Status check ' + poll.polls + ' · ' + clockNow() +
      ' · pending. Next check in ' + (POLL_INTERVAL_MS / 1000) + ' s.';
    setStatus('busy', 'Generating lab ' + shortId(poll.labId) + ' elapsed ' + fmtMinSec(elapsed) +
      ' · status pending (check ' + poll.polls + ')');
    if (performance.now() >= poll.deadlineAt) return endPollTimeout();
    schedulePoll(POLL_INTERVAL_MS);
  }

  function endPollReady(lab) {
    const poll = state.poll;
    haltPolling();
    if (poll) poll.halted = true;
    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    state.poll = null;
    applyReadyLab(lab, false);
    setStatus('ready', 'Lab ready' + (state.mode === 'demo' ? ' (demo data)' : '') + ': ' +
      (lab.title || lab.id) + ' · locally measured ' + fmtMinSec(elapsed) + ' from Generate' +
      (lab.generation && lab.generation.model ? ' · model reported: ' + lab.generation.model : ''));
    setBusy(null);
    // The gallery lists ready labs only (contract section 3), so refresh it now.
    if (state.mode === 'live') loadGallery(true);
  }

  function endPollFailed(body) {
    const poll = state.poll;
    haltPolling();
    if (poll) poll.halted = true;
    state.poll = null;
    /* GET answers 200 for every existing id and puts the contract error envelope
     * under `error` when the job failed, so the same renderer handles it. */
    const err = errorFromResponse(200, body);
    resetLab();
    showStageFailure(err, 'The generation job failed on the server.');
    showError(err, 'lab');
    setBusy(null);
  }

  function endPollFailure(err, why) {
    const poll = state.poll;
    haltPolling();
    if (poll) poll.halted = true;
    state.poll = null;
    resetLab();
    showStageFailure(err, why);
    showError(err, 'poll');
    setBusy(null);
  }

  function endPollTimeout() {
    const poll = state.poll;
    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    const err = makeError('client_poll_timeout', {
      detail: 'waited ' + fmtMinSec(elapsed) + ' of an ' + fmtMinSec(POLL_MAX_WAIT_MS) +
        ' client ceiling; lab ' + (poll ? shortId(poll.labId) : 'unknown')
    });
    endPollFailure(err, 'Polling gave up locally. The server job was not cancelled.');
  }

  /* "Stop waiting" stops this page's polling. It must never claim a server cancel. */
  function cancelPollByUser() {
    const poll = state.poll;
    if (!poll || !poll.active) return;
    const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
    haltPolling();
    poll.halted = true;
    el.stopPoll.disabled = true;
    el.pendingElapsed.textContent = 'stopped waiting at ' + fmtMinSec(elapsed) + ' — job may still be running on the server';
    el.pollNote.textContent = 'Stopped polling in this tab after ' + poll.polls + ' status check' +
      (poll.polls === 1 ? '' : 's') + '. The job was NOT cancelled on the server: it may still finish, ' +
      'so check the gallery, or reload /lab/' + poll.labId + ' later.';
    setStatus('empty', 'Stopped waiting locally after ' + fmtMinSec(elapsed) +
      '. The generation job was not cancelled and may still complete — a finished lab appears in the gallery.');
    state.poll = null;
    setBusy(null);
  }

  function onVisibilityChange() {
    const poll = state.poll;
    if (!poll || !poll.active) return;
    if (document.hidden) {
      clearPollTimer();
      poll.pausedByVisibility = true;
      el.pollNote.textContent = 'Polling paused: this tab is hidden. Status checks resume when you return.';
      return;
    }
    if (!poll.pausedByVisibility) return;
    poll.pausedByVisibility = false;
    el.pollNote.textContent = 'Tab visible again — resuming status checks.';
    // Still never faster than the 2 s floor, but skip the wait if one is already due.
    const since = poll.lastPollAt ? performance.now() - poll.lastPollAt : POLL_INTERVAL_MS;
    schedulePoll(POLL_INTERVAL_MS - since);
  }

  async function doGenerate() {
    const request = el.requestInput.value.trim();
    if (!state.corpus) {
      showError(makeError('corpus_not_found', {
        message: 'Load a corpus before generating a lab.',
        hint: 'Use the upload control or a demo sample in the left panel.'
      }), 'ui');
      return;
    }
    if (!request) {
      showError(makeError('invalid_json', {
        message: 'Write a lesson request first (1–8,000 characters).',
        hint: 'The POST /api/labs body requires a non-empty request field.'
      }), 'ui');
      el.requestInput.focus();
      return;
    }

    // A previous poll belongs to a job this click replaces.
    haltPolling();
    state.poll = null;
    hideStageFailure();
    el.stagePending.hidden = true;

    setBusy('lab', 'generating the lab');
    setStatus('busy', state.mode === 'demo' ? 'Generating demo lab (mock)…' : 'Requesting a generation…');
    el.frameNote.textContent = 'Frame policy: sandbox="allow-scripts" (no allow-same-origin), no top navigation, no external loads.';
    // Live mode: if the field holds a key that was never applied, apply it now so the
    // value actually sent always matches what the visitor can see in the drawer.
    if (state.mode !== 'demo' && el.byokInput.value.trim() &&
        el.byokInput.value.trim() !== state.byokKey) {
      applyByok();
    }
    const apiKey = state.byokKey;
    const payload = {
      corpus_id: state.corpus.id,
      request: request,
      output_language: el.languageSelect.value
    };
    state.lastGenerate = payload;
    let handedOffToPolling = false;

    try {
      if (state.mode === 'demo') {
        const body = await demo.createLab(payload);
        const lab = assertLabShape(body);
        applyReadyLab(lab, true);
        const elapsed = state.timer.start ? performance.now() - state.timer.start : 0;
        setStatus('ready', 'Lab ready (demo data): ' + (lab.title || lab.id) +
          ' · locally measured ' + fmtMinSec(elapsed) + ' round trip' +
          (lab.generation && lab.generation.model ? ' · model reported: ' + lab.generation.model : ''));
      } else {
        const res = await api.createLab(Object.assign({}, payload, { api_key: apiKey || undefined }));
        const lab = assertLabShape(res.body);

        if (lab.status === 'pending') {
          /* 202: nothing to render yet. Hand over to the poller and keep the busy
           * state until the job settles; `finally` must not clear it. */
          handedOffToPolling = true;
          startPolling(lab.id);
          setStatus('busy', 'Accepted (HTTP ' + res.status + '): generating lab ' +
            shortId(lab.id) + ' elapsed 0:00 · polling every ' + (POLL_INTERVAL_MS / 1000) + ' s');
          return;
        }
        if (lab.status === 'ready') {
          // Only a `demo: true` request is synchronous by contract; handled for safety.
          applyReadyLab(lab, false);
          setStatus('ready', 'Lab ready: ' + (lab.title || lab.id));
        } else if (lab.status === 'failed') {
          const err = errorFromResponse(res.status, res.body);
          resetLab();
          showStageFailure(err, 'The generation job failed on the server.');
          showError(err, 'lab');
        } else {
          throw makeError('client_contract_mismatch', {
            detail: 'POST /api/labs: lab.status=' + String(lab.status) +
              ' (expected pending, ready or failed)'
          });
        }
      }
    } catch (err) {
      showError(err, 'lab');
      resetLab();
    } finally {
      // The key stays in page memory on purpose (that is what "Using my key" means).
      // It is never written to storage, so a reload or Clear drops it.
      if (!handedOffToPolling) setBusy(null);
    }
  }

  /* ------------------------------------------------------------------ *
   * 11. Health + mode
   * ------------------------------------------------------------------ */
  async function doHealth() {
    if (state.mode === 'demo') {
      el.healthOut.textContent = 'demo mode: no request sent';
      setStatus('busy', 'Demo mode: no backend was contacted. Switch to Live API to check /health.');
      return;
    }
    el.healthBtn.disabled = true;
    el.healthOut.textContent = 'checking…';
    try {
      const body = await api.health();
      const ok = body && body.status === 'ok';
      el.healthOut.textContent = ok ? 'ok · ' + (body.version || 'no version') : 'unexpected payload';
      state.lastHealth = body;
      if (!ok) throw makeError('client_contract_mismatch', { detail: 'health.status != ok' });
      setStatus('ready', 'Backend healthy: ' + (body.service || 'service') + ' v' + (body.version || '?'));
    } catch (err) {
      el.healthOut.textContent = err.code;
      showError(err, 'health');
    } finally {
      el.healthBtn.disabled = false;
    }
  }

  function setModeRadio(mode) {
    const radio = document.querySelector('input[name="datasource"][value="' + mode + '"]');
    if (radio) radio.checked = true;
  }

  function applyMode(mode) {
    state.mode = mode;
    // Switching data source abandons any poll that was running for the other mode.
    haltPolling();
    state.poll = null;
    hideStageFailure();
    el.stagePending.hidden = true;
    const isDemo = mode === 'demo';
    el.demoBanner.hidden = !isDemo;
    el.modeBadge.textContent = isDemo ? 'DEMO DATA' : 'LIVE API';
    el.modeBadge.className = 'badge ' + (isDemo ? 'badge-demo' : 'badge-live');
    el.errorSim.hidden = !isDemo;
    el.healthOut.textContent = isDemo ? 'demo: offline' : 'not checked';
    updateByokStatus();
    resetLab();
    state.corpus = null;
    state.selectedSection = null;
    state.corpusNames = {};   // ids from the other data source mean nothing here
    clearCorpusReadout();
    setCorpusTitle('', { source: 'empty' });
    el.generateBtn.disabled = true;
    el.sectionList.textContent = '';
    const li = document.createElement('li');
    li.className = 'empty-note';
    li.textContent = 'No sections yet.';
    el.sectionList.appendChild(li);
    // Built-in samples are demo fixtures only; in Live API mode the fixture picker
    // is replaced by a note that says so. GET /api/samples lists the server's real
    // sample files, but it serves no bytes, so Live mode parses only an upload.
    el.sampleField.hidden = !isDemo;
    el.sampleBtn.hidden = !isDemo;
    el.sampleLiveNote.hidden = isDemo;
    setStatus('empty', isDemo
      ? 'Demo mode. No corpus loaded — load a demo sample to explore the shell.'
      : 'Live API mode. No corpus loaded. The backend must serve this page on the same origin.');

    /* The gallery is independent of the corpus/lab flow: it owns its own status,
     * error and retry state so a failed list request can never block the rest. */
    if (isDemo) {
      renderDemoGallery();
    } else {
      loadGallery(true);
    }
  }

  /* When this page is served by the backend, upgrade the initial demo view to Live API
   * so the gallery shows real stored labs. Without a backend the probe fails silently
   * and demo mode (with its labelled fixtures) stays exactly as it was. */
  function probeBackend() {
    if (state.modeUserSet || state.mode !== 'demo') return;
    api.health().then(function (body) {
      if (state.modeUserSet || state.mode !== 'demo') return;
      if (!body || body.status !== 'ok') return;
      state.lastHealth = body;
      setModeRadio('live');
      applyMode('live');
      el.healthOut.textContent = 'ok · ' + (body.version || 'no version');
      setStatus('ready', 'Backend ' + (body.service || 'service') + ' v' + (body.version || '?') +
        ' detected on this origin — Live API mode, so the gallery lists stored labs. Demo mode stays available.');
    }).catch(function () {
      /* No backend: demo mode is already the correct state, so nothing is reported. */
    });
  }

  /* ------------------------------------------------------------------ *
   * 12. Lab gallery — GET /api/labs (contract section 3)
   * ------------------------------------------------------------------ */
  const galleryDateFmt = (function () {
    try {
      return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
    } catch (e) {
      return null;
    }
  })();

  function fmtCreatedAt(iso) {
    const raw = typeof iso === 'string' ? iso : '';
    const d = new Date(raw);
    if (!raw || isNaN(d.getTime())) return { text: 'date not reported', iso: '' };
    let text;
    try {
      text = galleryDateFmt ? galleryDateFmt.format(d) : d.toLocaleString();
    } catch (e) {
      text = d.toISOString().replace('.000Z', 'Z');
    }
    return { text: text, iso: raw };
  }

  function plural(n, one, many) {
    return fmtInt(n) + ' ' + (n === 1 ? one : many);
  }

  function setGalleryStatus(kind, text) {
    el.galleryStatus.dataset.state = kind;
    el.galleryStatus.textContent = text;
  }

  function resetGalleryState(mode) {
    state.gallery = {
      labs: [],
      offset: 0,
      total: 0,
      hasMore: false,
      loading: false,
      error: null,
      demo: mode === 'demo'
    };
    el.galleryList.textContent = '';
    el.galleryEmpty.hidden = true;
    el.galleryError.hidden = true;
    el.galleryMore.hidden = true;
    el.galleryRetry.disabled = false;
    el.galleryCount.textContent = 'Not loaded.';
  }

  /* ------------------------------------------------------------------ *
   * 11b. Expiry — a stored lab is deleted at the end of the retention
   * TTL (LAB_TTL_MINUTES, default 10 min) and the shelf keeps at most
   * MAX_LABS_RETAINED (default 50), oldest first. `expires_at` comes
   * from the API; `created_at + ttl` is the only fallback, and when the
   * API reports neither the UI says so instead of inventing a deadline.
   * Demo fixtures simulate the same window and say "simulated".
   * ------------------------------------------------------------------ */
  const MINUTE_MS = 60 * 1000;
  const EXPIRY_URGENT_MS = 2 * MINUTE_MS;   // "download now" threshold
  const EXPIRY_TICK_MS = 15000;             // repaint cadence, minute-level text

  function parseTimeMs(value) {
    if (typeof value !== 'string' || !value) return null;
    const ms = Date.parse(value);
    return isFinite(ms) ? ms : null;
  }

  function retentionPolicy() {
    const r = state.retention || {};
    const ttlSeconds = (typeof r.ttlSeconds === 'number' && r.ttlSeconds >= 0) ? r.ttlSeconds : 600;
    const maxLabs = (typeof r.maxLabs === 'number' && r.maxLabs > 0) ? r.maxLabs : 50;
    const total = (typeof r.total === 'number' && r.total >= 0) ? r.total : 0;
    return { ttlSeconds: ttlSeconds, maxLabs: maxLabs, total: total, known: r.known === true };
  }

  function ttlLabel(ttlSeconds) {
    const ttl = Math.max(0, Math.round(ttlSeconds));
    if (ttl % 60 === 0) return (ttl / 60) + ' minutes';
    return ttl + ' seconds';
  }

  /* "10-minute" for inline use ("past its 10-minute window"). */
  function ttlAdjective(ttlSeconds) {
    const ttl = Math.max(0, Math.round(ttlSeconds));
    if (ttl % 60 === 0) return (ttl / 60) + '-minute';
    return ttl + '-second';
  }

  function clockUtc(ms) {
    const d = new Date(ms);
    return String(d.getUTCHours()).padStart(2, '0') + ':' +
      String(d.getUTCMinutes()).padStart(2, '0') + ' UTC';
  }

  /* expires_at is authoritative; created_at + ttl is a derived fallback. */
  function expiryFor(lab, ttlSeconds) {
    const direct = parseTimeMs(lab && lab.expires_at);
    if (direct !== null) return { at: direct, source: 'expires_at' };
    const created = parseTimeMs(lab && lab.created_at);
    if (created !== null) return { at: created + ttlSeconds * 1000, source: 'created_at' };
    return { at: null, source: 'none' };
  }

  function describeExpiry(atMs, ttlSeconds, opts) {
    const demo = !!(opts && opts.demo === true);
    const ttlText = ttlLabel(ttlSeconds);
    if (atMs === null || atMs === undefined) {
      return {
        tone: 'neutral',
        expired: false,
        text: 'The API did not report an expiry for this lab. Stored labs are deleted after ' + ttlText +
          ', so download it now if you want to keep it.'
      };
    }
    const left = atMs - Date.now();
    if (left <= 0) {
      return {
        tone: 'danger',
        expired: true,
        text: (demo ? 'Simulated expiry at ' + clockUtc(atMs) + ' — the ' + ttlAdjective(ttlSeconds) +
          ' window has passed (demo fixture: nothing was stored).'
          : 'Expired at ' + clockUtc(atMs) + ' — the lab is past its ' + ttlAdjective(ttlSeconds) +
            ' retention window and the server has deleted it, so it can no longer be opened or downloaded.')
      };
    }
    const mins = Math.max(1, Math.ceil(left / MINUTE_MS));
    if (left <= EXPIRY_URGENT_MS) {
      return {
        tone: 'danger',
        expired: false,
        text: (demo ? 'only ' : 'Only ') + mins + ' min left — download HTML now (expires ' +
          clockUtc(atMs) + ')' + (demo ? '; simulated, nothing is stored.' : '.')
      };
    }
    return {
      tone: 'warn',
      expired: false,
      text: demo
        ? mins + ' min left (expires ' + clockUtc(atMs) + ') — simulated; nothing is stored.'
        : 'Expires in ' + mins + ' min (' + clockUtc(atMs) + ') — download HTML before then; after that the lab is deleted.'
    };
  }

  /* A live lab past its TTL is gone server-side, so its download link must not
   * stay live. The original href is kept only to restore it for a newer lab. */
  function disableDownloadForExpiry() {
    const a = el.downloadLink;
    if (!a || a.dataset.expiredDisabled === 'true') return;
    a.dataset.expiredDisabled = 'true';
    a.dataset.downloadHref = a.getAttribute('href') || '';
    a.setAttribute('aria-disabled', 'true');
    a.removeAttribute('download');
    a.setAttribute('href', '#');
    a.title = 'This lab expired and was deleted; its download is no longer available.';
  }

  function enableDownloadForExpiry() {
    const a = el.downloadLink;
    if (!a || a.dataset.expiredDisabled !== 'true') return;
    delete a.dataset.expiredDisabled;
    if (a.dataset.downloadHref) a.setAttribute('href', a.dataset.downloadHref);
    delete a.dataset.downloadHref;
    a.removeAttribute('title');
  }

  function renderLabExpiry(lab, isDemo) {
    if (!el.expiryNote) return;
    const policy = retentionPolicy();
    const ttl = (lab && typeof lab.ttl_seconds === 'number') ? lab.ttl_seconds : policy.ttlSeconds;
    const expiry = expiryFor(lab, ttl);
    el.expiryNote.dataset.expiresAt = expiry.at === null ? '' : String(expiry.at);
    el.expiryNote.dataset.ttlSeconds = String(ttl);
    el.expiryNote.dataset.demo = isDemo ? 'true' : 'false';
    el.expiryNote.dataset.lastPaint = '';
    el.expiryNote.hidden = false;
    paintLabExpiry();
  }

  function clearLabExpiry() {
    if (!el.expiryNote) return;
    el.expiryNote.hidden = true;
    el.expiryNote.dataset.lastPaint = '';
  }

  function paintLabExpiry() {
    const node = el.expiryNote;
    if (!node || node.hidden) return;
    const demo = node.dataset.demo === 'true';
    const at = node.dataset.expiresAt ? Number(node.dataset.expiresAt) : null;
    const ttl = Number(node.dataset.ttlSeconds || retentionPolicy().ttlSeconds);
    const model = describeExpiry(at, ttl, { demo: demo });
    const key = model.tone + '|' + model.text;
    if (node.dataset.lastPaint !== key) {
      node.dataset.lastPaint = key;
      node.dataset.tone = model.tone;
      el.expiryHead.textContent = demo
        ? 'Demo fixture — simulated expiry (nothing is stored)'
        : (model.expired ? 'This lab has expired' : 'Download before this lab expires');
      el.expiryBody.textContent = model.text;
    }
    if (demo) return;
    if (model.expired) disableDownloadForExpiry();
    else enableDownloadForExpiry();
  }

  /* Gallery cards: each ready card carries its own countdown so a reader can tell
   * a fresh lab from one about to vanish before opening anything. */
  function paintExpiryCards() {
    if (!el.galleryList) return;
    const cards = el.galleryList.querySelectorAll('.lab-card-expiry');
    Array.prototype.forEach.call(cards, function (node) {
      const demo = node.dataset.demo === 'true';
      const at = node.dataset.expiresAt ? Number(node.dataset.expiresAt) : null;
      const ttl = Number(node.dataset.ttlSeconds || retentionPolicy().ttlSeconds);
      const model = describeExpiry(at, ttl, { demo: demo });
      const key = model.tone + '|' + model.text;
      if (node.dataset.lastPaint !== key) {
        node.dataset.lastPaint = key;
        node.dataset.tone = model.tone;
        node.textContent = (demo ? 'Demo · ' : '') + model.text;
      }
      const card = node.parentNode;
      if (!card || demo) return;   // demo fixtures are never stored, so never disabled
      if (model.expired) {
        card.dataset.expired = 'true';
        Array.prototype.forEach.call(card.querySelectorAll('a[href]'), function (a) {
          if (a.dataset.expiredDisabled === 'true') return;
          a.dataset.expiredDisabled = 'true';
          a.dataset.href = a.getAttribute('href');
          a.setAttribute('href', '#');
          a.setAttribute('aria-disabled', 'true');
          a.title = 'This lab expired and was deleted; reopen the gallery for current labs.';
        });
      }
    });
  }

  function paintExpiry() {
    paintLabExpiry();
    paintExpiryCards();
    renderGalleryRetention();
  }

  function renderGalleryRetention() {
    if (!el.galleryRetention) return;
    /* A failed list request reports no policy; stay hidden rather than quoting a
     * stale one next to an error panel. */
    if (state.gallery && state.gallery.error) return;
    const p = retentionPolicy();
    const demo = state.mode === 'demo';
    const ttlText = ttlLabel(p.ttlSeconds);
    el.galleryRetention.hidden = false;
    el.galleryRetention.dataset.demo = demo ? 'true' : 'false';

    if (!demo && !p.known) {
      el.galleryRetention.dataset.tone = 'neutral';
      el.galleryRetentionHead.textContent = 'Labs are temporary — download one to keep it';
      el.galleryRetentionBody.textContent = 'This gallery response did not report a retention policy. ' +
        'The app default is ' + ttlText + ' per lab with at most ' + p.maxLabs +
        ' labs kept, so download anything you need now.';
      return;
    }
    if (!demo && p.total >= p.maxLabs) {
      el.galleryRetention.dataset.tone = 'danger';
      el.galleryRetentionHead.textContent =
        'Download now — the shelf is full (' + p.maxLabs + ' of ' + p.maxLabs + ')';
      el.galleryRetentionBody.textContent = 'Every new lab deletes the oldest one immediately, ' +
        'and each lab also expires ' + ttlText + ' after creation. Anything you have not ' +
        'downloaded can disappear on the next generation.';
      return;
    }
    el.galleryRetention.dataset.tone = 'warn';
    el.galleryRetentionHead.textContent = 'Labs are temporary — download one to keep it';
    el.galleryRetentionBody.textContent = (demo ? 'Demo simulation of the live policy: ' : '') +
      'each stored lab is deleted ' + ttlText + ' after it is created, and at most ' +
      p.maxLabs + ' labs are kept (oldest deleted first).' +
      (demo ? ' Nothing is actually stored in demo mode.'
        : (p.total ? ' ' + p.total + ' of ' + p.maxLabs + ' slots used.' : ''));
  }

  /* Untrusted payload: assert the envelope and every row id before rendering. */
  function assertGalleryShape(body) {
    if (!body || !Array.isArray(body.labs)) {
      throw makeError('client_contract_mismatch', { detail: 'GET /api/labs: labs is not an array' });
    }
    const page = body.pagination;
    if (!page || typeof page !== 'object' ||
        typeof page.total !== 'number' || typeof page.offset !== 'number') {
      throw makeError('client_contract_mismatch', { detail: 'GET /api/labs: pagination envelope missing' });
    }
    const labs = body.labs.map(function (lab) {
      if (!lab || typeof lab.id !== 'string' || !lab.id) {
        throw makeError('client_contract_mismatch', { detail: 'GET /api/labs: a lab row has no string id' });
      }
      return lab;
    });
    /* P6 release: `retention` is optional in the contract, so a list that omits it
     * still renders — it just cannot quote the server's numbers. */
    const ret = body.retention;
    const retention = (ret && typeof ret === 'object' &&
      typeof ret.ttl_seconds === 'number' && typeof ret.max_labs === 'number')
      ? {
          ttlSeconds: ret.ttl_seconds,
          maxLabs: ret.max_labs,
          total: typeof ret.total === 'number' ? ret.total : 0,
          known: true
        }
      : null;
    return { labs: labs, offset: page.offset, total: page.total, hasMore: page.has_more === true, retention: retention };
  }

  function buildLabCard(lab) {
    const demoRow = lab.demo === true || state.gallery.demo;
    /* The gallery lists ready labs only (contract section 3). A pending or failed row
     * is still rendered sanely if one ever arrives: badged, and never given a download
     * link for an artifact that cannot exist yet. */
    const status = typeof lab.status === 'string' && lab.status ? lab.status : 'ready';
    const ready = status === 'ready';

    const li = document.createElement('li');
    li.className = 'lab-card' + (ready ? '' : ' lab-card-notready');
    li.dataset.labId = lab.id;
    li.dataset.status = status;

    const title = document.createElement('h3');
    title.className = 'lab-card-title';
    title.textContent = lab.title || (ready ? 'Untitled lab' : 'Untitled ' + status + ' lab');
    li.appendChild(title);

    const tags = document.createElement('p');
    tags.className = 'lab-card-tags';
    if (demoRow) {
      const badge = document.createElement('span');
      badge.className = 'badge badge-demo';
      badge.textContent = 'DEMO';
      badge.title = 'Mock fixture from demo mode: no model call, not a stored lab.';
      tags.appendChild(badge);
    }
    if (!ready) {
      const badge = document.createElement('span');
      badge.className = 'badge ' + (status === 'failed' ? 'badge-danger' : 'badge-warn');
      badge.textContent = status.toUpperCase();
      badge.title = status === 'failed'
        ? 'This generation failed. Its stored error code is shown on /lab/{id}.'
        : 'This generation is still running on the server. It appears here as a normal card once it is ready.';
      tags.appendChild(badge);
      const note = document.createElement('span');
      note.className = 'lab-card-status';
      note.textContent = status === 'failed'
        ? 'no artifact — generation failed'
        : 'still generating on the server';
      tags.appendChild(note);
    }
    if (tags.childNodes.length) li.appendChild(tags);

    const meta = document.createElement('div');
    meta.className = 'lab-card-meta';

    const corpus = document.createElement('p');
    corpus.className = 'lab-card-corpus';
    corpus.textContent = lab.corpus_display_name || 'corpus name not reported';
    meta.appendChild(corpus);

    const when = fmtCreatedAt(lab.created_at);
    const whenEl = document.createElement(when.iso ? 'time' : 'span');
    whenEl.className = 'lab-card-when';
    if (when.iso) {
      whenEl.dateTime = when.iso;
      whenEl.title = when.iso;
    }
    whenEl.textContent = when.text;
    meta.appendChild(whenEl);
    li.appendChild(meta);

    if (ready) {
      const counts = document.createElement('p');
      counts.className = 'lab-card-counts';
      counts.textContent =
        plural(typeof lab.equation_count === 'number' ? lab.equation_count : 0, 'equation', 'equations') +
        ' · ' +
        plural(typeof lab.citation_count === 'number' ? lab.citation_count : 0, 'citation', 'citations');
      li.appendChild(counts);

      /* P6 release: the card states exactly when this lab is deleted, so "download
       * now" is visible before anything is opened. */
      const ttlForCard = (typeof lab.ttl_seconds === 'number') ? lab.ttl_seconds : retentionPolicy().ttlSeconds;
      const expiry = expiryFor(lab, ttlForCard);
      const expiryEl = document.createElement('p');
      expiryEl.className = 'lab-card-expiry';
      expiryEl.dataset.expiresAt = expiry.at === null ? '' : String(expiry.at);
      expiryEl.dataset.ttlSeconds = String(ttlForCard);
      expiryEl.dataset.demo = demoRow ? 'true' : 'false';
      expiryEl.dataset.tone = 'neutral';
      li.appendChild(expiryEl);

      /* The card carries the numeric-check state so a reader can tell a
       * checked lab from an unchecked one before opening anything. The list
       * endpoint reports only the status, so the card never claims a count it
       * was not given. */
      const vsrc = (lab.verification && typeof lab.verification === 'object')
        ? lab.verification
        : ((typeof lab.verification_status === 'string') ? { status: lab.verification_status } : null);
      const vmodel = verificationModel(vsrc, { demo: demoRow, summaryOnly: true });
      const vbadge = document.createElement('p');
      vbadge.className = 'verify-badge verify-badge-card';
      vbadge.dataset.tone = vmodel.tone;
      vbadge.textContent = vmodel.short;
      vbadge.title = vmodel.label;
      li.appendChild(vbadge);
    }

    const actions = document.createElement('div');
    actions.className = 'lab-card-actions';

    /* GET /lab/{id} is the sandboxed viewer page and answers with
     * `Content-Security-Policy: frame-ancestors 'none'`, so it must be opened as its own
     * document; the studio never embeds it. This is a real anchor, keyboard focusable. */
    const open = document.createElement('a');
    open.className = 'btn';
    open.href = demoRow ? 'demo-lab.html' : api.labUrl(lab.id);
    open.target = '_blank';
    open.rel = 'noopener';
    open.textContent = 'Open viewer';
    open.setAttribute('aria-label', 'Open the sandboxed viewer for ' + (lab.title || 'this lab') + ' in a new tab');
    actions.appendChild(open);

    const dl = document.createElement('a');
    dl.className = 'btn btn-quiet';
    dl.href = demoRow ? 'demo-lab.html' : api.downloadUrl(lab.id);
    dl.setAttribute('download', demoRow ? 'demo-lab-fixture.html' : '');
    dl.setAttribute('aria-label', 'Download the validated HTML artifact for ' + (lab.title || 'this lab'));
    dl.textContent = 'Download HTML';
    // No artifact exists for a pending or failed lab (contract section 3, download).
    if (demoRow || ready) actions.appendChild(dl);

    /* Opening a gallery lab in the studio must produce the same badge as
     * a lab that arrived through polling, so both paths share applyReadyLab. */
    if (ready && !demoRow) {
      const studio = document.createElement('button');
      studio.type = 'button';
      studio.className = 'btn btn-quiet';
      studio.textContent = 'Load in studio';
      studio.setAttribute('aria-label', 'Load ' + (lab.title || 'this lab') + ' into the studio panel');
      studio.addEventListener('click', function () { loadLabInStudio(lab.id, studio); });
      actions.appendChild(studio);
    }
    li.appendChild(actions);

    return li;
  }

  /* A gallery lab names the corpus it cites, even when a
   * different corpus was selected last. That corpus's measurements are not on
   * this page (the contract has no GET /api/corpora/{id}), so they are cleared
   * instead of being attributed to the wrong document. */
  function adoptLabCorpus(lab) {
    const id = (lab && typeof lab.corpus_id === 'string') ? lab.corpus_id : '';
    if (!id) return '';
    if (state.corpus && state.corpus.id === id) return '';   // already the loaded one
    const row = state.gallery.labs.filter(function (l) { return l.id === lab.id; })[0];
    const known = cleanCorpusName(lab.corpus_display_name) ||
      cleanCorpusName(row && row.corpus_display_name) ||
      cleanCorpusName(state.corpusNames[id]);
    const name = known || ('Corpus ' + shortId(id) + ' (name not reported)');
    state.corpus = null;
    state.selectedSection = null;
    state.corpusNames[id] = name;
    clearCorpusReadout();
    renderSections([]);
    el.generateBtn.disabled = true;
    setCorpusTitle(name, { source: 'gallery', corpusId: id });
    return name;
  }

  /* The list endpoint carries corpus_display_name per row; keep it so a lab can
   * be attributed to its corpus later without a corpus round trip. */
  function registerCorpusNames(labs) {
    (labs || []).forEach(function (lab) {
      const id = (lab && typeof lab.corpus_id === 'string') ? lab.corpus_id : '';
      const name = cleanCorpusName(lab && lab.corpus_display_name);
      if (id && name) state.corpusNames[id] = name;
    });
  }

  /* A lab loaded from the gallery renders through the same
   * applyReadyLab path as a lab that arrived via polling, so its numeric-check
   * badge is identical. A non-ready row is refused rather than half-rendered. */
  async function loadLabInStudio(labId, trigger) {
    const original = trigger ? trigger.textContent : '';
    if (trigger) {
      trigger.disabled = true;
      trigger.textContent = 'Loading…';
    }
    try {
      const body = await api.getLab(labId);
      const lab = body && body.lab;
      if (!lab || lab.status !== 'ready') {
        throw makeError('client_contract_mismatch', {
          detail: 'GET /api/labs/{id}: lab.status=' + String(lab && lab.status) + ' (expected ready)'
        });
      }
      assertLabShape(body);
      haltPolling();
      state.poll = null;
      const citedCorpus = adoptLabCorpus(lab);
      applyReadyLab(lab, false);
      setStatus('ready', 'Loaded from the gallery: ' + (lab.title || lab.id) +
        (citedCorpus ? ' · corpus: ' + citedCorpus : ''));
      if (el.panelSandbox && typeof el.panelSandbox.scrollIntoView === 'function') {
        el.panelSandbox.scrollIntoView({ block: 'start' });
      }
    } catch (err) {
      showError(err, 'gallery');
    } finally {
      if (trigger) {
        trigger.disabled = false;
        trigger.textContent = original;
      }
    }
  }

  function renderGallery() {
    const g = state.gallery;
    el.galleryList.textContent = '';
    g.labs.forEach(function (lab) {
      el.galleryList.appendChild(buildLabCard(lab));
    });

    el.galleryEmpty.hidden = g.labs.length > 0;
    el.galleryMore.hidden = !g.hasMore;
    el.galleryMore.disabled = false;
    el.galleryMore.textContent = g.hasMore
      ? 'Load more (' + Math.max(0, g.total - g.labs.length) + ' older)'
      : 'Load more';

    el.galleryCount.textContent = g.total === 0 && g.labs.length === 0
      ? '0 labs stored'
      : g.labs.length + ' of ' + g.total + ' labs shown';
    paintExpiryCards();
    renderGalleryRetention();
  }

  function renderDemoGallery() {
    resetGalleryState('demo');
    const g = state.gallery;
    /* P6 release: these fixtures are not stored, so each row gets a simulated
     * expires_at relative to now to demonstrate the countdown — a comfortable
     * window, a "download now" window and a passed one. Nothing is deleted, and
     * every line in the card is prefixed "Demo". */
    const offsets = [7 * MINUTE_MS, 90 * 1000, -2 * MINUTE_MS];
    g.labs = DEMO_GALLERY.map(function (row, i) {
      const at = Date.now() + (offsets[i] || 5 * MINUTE_MS);
      const lab = Object.assign({}, row);
      lab.expires_at = new Date(at).toISOString();
      lab.created_at = new Date(at - 10 * MINUTE_MS).toISOString();
      return lab;
    });
    g.total = g.labs.length;
    g.offset = g.labs.length;
    g.hasMore = false;
    state.retention = { ttlSeconds: 600, maxLabs: 50, total: g.labs.length, known: true };
    renderGallery();
    el.galleryCount.textContent = g.labs.length + ' demo fixtures';
    setGalleryStatus('ready', 'Demo fixtures — ' + g.labs.length +
      ' mock labs rendered in the browser. No backend was contacted; switch to Live API to list stored labs.');
  }

  function renderGalleryFailure(err) {
    const g = state.gallery;
    g.error = err;
    g.hasMore = false;   // Retry re-runs the same offset instead of guessing a next page
    el.galleryRetention.hidden = true;   // no policy was reported, so nothing is quoted
    el.galleryErrorCode.textContent = err.code;
    el.galleryErrorMsg.textContent = (err.message || 'The gallery request failed.') +
      (err.hint ? ' ' + err.hint : '');
    el.galleryError.hidden = false;
    el.galleryMore.hidden = true;
    setGalleryStatus('error', 'Gallery unavailable (' + err.code +
      '). Corpus upload and lab generation are unaffected; fix the cause, then Retry.');
    logError(err, 'gallery');   // session log only — the main status line keeps its own state
  }

  async function loadGallery(reset) {
    let g = state.gallery;
    if (g.loading || state.mode !== 'live') return;

    if (reset) {
      resetGalleryState('live');
      g = state.gallery;
    }

    g.loading = true;
    g.error = null;
    el.galleryRetry.disabled = true;
    el.galleryMore.disabled = true;
    el.galleryError.hidden = true;
    el.galleryEmpty.hidden = true;
    setGalleryStatus('busy', reset ? 'Loading the lab gallery…' : 'Loading more labs…');

    try {
      const body = await api.listLabs(g.offset, GALLERY_PAGE_SIZE);
      const page = assertGalleryShape(body);
      g.labs = reset ? page.labs.slice() : g.labs.concat(page.labs);
      registerCorpusNames(page.labs);
      g.offset = page.offset + page.labs.length;
      g.total = page.total;
      g.hasMore = page.hasMore;
      if (page.retention) state.retention = page.retention;
      else state.retention = { ttlSeconds: 600, maxLabs: 50, total: 0, known: false };
      renderGallery();
      setGalleryStatus('ready', g.labs.length
        ? 'Loaded ' + g.labs.length + ' of ' + g.total + ' labs, newest first' +
          (g.hasMore ? '.' : ' — all loaded.')
        : 'The API reports ' + plural(g.total, 'lab', 'labs') + ' stored.');
    } catch (err) {
      renderGalleryFailure(err);
    } finally {
      g.loading = false;
      el.galleryRetry.disabled = false;
      if (!el.galleryMore.hidden) el.galleryMore.disabled = false;
    }
  }

  /* ------------------------------------------------------------------ *
   * 13. Wiring
   * ------------------------------------------------------------------ */
  function initErrorSimulator() {
    Object.keys(ERROR_CATALOG).forEach(function (code) {
      const opt = document.createElement('option');
      opt.value = code;
      opt.textContent = code;
      el.errorCode.appendChild(opt);
    });
    el.simBtn.addEventListener('click', function () {
      const code = el.errorCode.value;
      const sample = {
        error: {
          code: code,
          message: 'Simulated envelope (demo only) for ' + code + '.',
          field: 'simulated',
          retryable: code === 'upstream_rate_limited' || code === 'upstream_timeout',
          details: { simulated: true }
        },
        request_id: 'demo-simulated-' + code
      };
      const err = errorFromResponse(
        code === 'upload_too_large' ? 413 : code === 'unsupported_media_type' ? 415 : 400,
        sample
      );
      showError(err, 'simulated');
    });
  }

  function init() {
    initTabs();
    showTab('citations');
    initErrorSimulator();
    applyMode('demo');
    /* P6 release: one low-frequency repaint keeps every countdown honest without a
     * request per second. 15 s is well inside the one-minute granularity of the text. */
    setInterval(paintExpiry, EXPIRY_TICK_MS);
    el.uploadBtn.disabled = true;
    el.requestInput.addEventListener('input', function () {
      el.reqCount.textContent = String(el.requestInput.value.length);
    });
    el.fileInput.addEventListener('change', function () {
      el.uploadBtn.disabled = state.busy !== null || !el.fileInput.files.length;
    });

    Array.prototype.forEach.call(document.querySelectorAll('input[name="datasource"]'), function (radio) {
      radio.addEventListener('change', function () {
        if (radio.checked) {
          state.modeUserSet = true;
          applyMode(radio.value);
        }
      });
    });

    el.uploadBtn.addEventListener('click', doParseCorpus);
    el.sampleBtn.addEventListener('click', doLoadSample);
    el.generateBtn.addEventListener('click', doGenerate);
    el.healthBtn.addEventListener('click', doHealth);
    el.stopPoll.addEventListener('click', cancelPollByUser);
    el.retryGenerate.addEventListener('click', function () {
      hideStageFailure();
      doGenerate();
    });
    el.dismissFailure.addEventListener('click', function () {
      hideStageFailure();
      if (!state.lab) el.stagePlaceholder.hidden = false;
    });
    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('pagehide', function () {
      // Navigation away: never leave a poll timer behind.
      haltPolling();
      state.poll = null;
    });

    el.byokToggle.addEventListener('click', function () {
      setByokPanel(el.byokPanel.hidden);
    });
    el.byokUse.addEventListener('click', applyByok);
    el.byokClear.addEventListener('click', function () { clearByok(); });
    el.byokInput.addEventListener('input', function () {
      // Editing or emptying the field drops the active key until it is applied again,
      // so the status chip can never claim a key that is not the one in the box.
      if (state.byokKey && el.byokInput.value.trim() !== state.byokKey) {
        state.byokKey = '';
        updateByokStatus();
        setByokMessage('Field changed. Press "Use my key" to apply the new value, or Clear to drop it.');
      }
    });
    el.byokInput.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        applyByok();
      }
    });
    el.galleryRetry.addEventListener('click', function () { loadGallery(true); });
    el.galleryMore.addEventListener('click', function () { loadGallery(false); });

    el.pauseBtn.addEventListener('click', function () {
      const command = state.paused ? 'resume' : 'pause';
      state.paused = !state.paused;
      el.pauseBtn.textContent = state.paused ? 'Resume' : 'Pause';
      sendFrameCommand(command);
    });
    el.stepBtn.addEventListener('click', function () {
      sendFrameCommand('step');
    });
    el.resetBtn.addEventListener('click', function () {
      state.paused = false;
      el.pauseBtn.textContent = 'Pause';
      sendFrameCommand('reset');
    });
    el.reloadBtn.addEventListener('click', function () {
      const current = el.frame.getAttribute('src');
      if (current) {
        el.frame.src = current + (current.indexOf('?') === -1 ? '?reload=' : '&reload=') + Date.now();
      }
    });

    // Anchors styled as buttons keep aria-disabled for honesty; block the click too.
    [el.openLink, el.downloadLink].forEach(function (a) {
      a.addEventListener('click', function (ev) {
        if (a.getAttribute('aria-disabled') === 'true') ev.preventDefault();
      });
    });

    /* Gallery cards are rebuilt on every render, so an expired card's anchors are
     * guarded by delegation rather than per-node listeners. */
    document.addEventListener('click', function (ev) {
      const target = ev.target;
      const a = target && target.closest ? target.closest('a[aria-disabled="true"]') : null;
      if (a) ev.preventDefault();
    });

    el.drawerToggle.addEventListener('click', function () {
      setDrawer(el.drawerBody.hidden);
    });

    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && !el.drawerBody.hidden) setDrawer(false);
      if (ev.key === 'Escape' && !el.byokPanel.hidden) {
        setByokPanel(false);
        el.byokToggle.focus();
      }
    });

    updateByokStatus();

    probeBackend();
  }

  init();
})();
