"""Server-owned lab skeleton and static acceptance gate.

The single-shot design asked one model reply to be a perfect HTML document and
failed in a new way on every new request (a 90-byte stub, a blank canvas with
working sliders, an unsized canvas). This module removes that failure mode from
the critical path:

* :func:`render_lab` builds **the whole page** from vetted, dependency-free
  markup: header, controls, a ``<canvas width="640" height="320">``, a readout
  row and an equation/citation footer. The model supplies only content (title,
  summary, 1-3 parameters, a sampling function) and can never make the page
  structurally invalid.
* :func:`accept_lab` is the static acceptance gate. It is pure analysis - no
  browser, no Node, no network - and it is applied to both render paths, so a
  "ready" lab is always a document with a doctype, a sized canvas, a control, an
  inline script and a draw call.

Everything the model writes is escaped: text through :func:`html.escape`, JSON
data through :func:`json.dumps` with ``<``/``>``/``&`` written as unicode
escapes, and ``series_js`` is refused here if it could close the script element
(``</script``) or open an HTML comment. A summary containing ``</script>`` or
``<img onerror>`` is therefore inert text.

The page is plain inline CSS + ES5 JavaScript: no external asset, no ``fetch``,
no same-origin assumption, and it lays out from 320 px to desktop.
"""

from __future__ import annotations

import html as html_module
import json
import math
import re
from typing import Any, Iterable

TEMPLATE_VERSION = "lab-shell-v1"

# The gate's size window. Below MIN a page is a stub; above
# MAX it stops being a lesson and starts being a document dump.
MIN_BYTES = 1_500
MAX_BYTES = 8_000

# Content budgets. They bound the page before the gate is applied so the
# assembled document always fits inside MAX_BYTES.
MAX_SUMMARY_CHARS = 2_400
MAX_EQUATIONS = 4
MAX_EQUATION_CHARS = 180
MAX_CITATIONS = 4
MAX_QUOTE_CHARS = 240
# Field caps applied before escaping, so one pathological field cannot spend the
# whole byte budget on HTML entities (each ``&quot;`` costs six bytes and the
# title is rendered twice).
MAX_TITLE_CHARS = 160
MAX_PARAM_KEY_CHARS = 40
MAX_PARAM_LABEL_CHARS = 80
MAX_PARAM_UNIT_CHARS = 20

# The one parameter set used when the model supplies nothing usable, so a page
# always has a control that moves the curve.
DEFAULT_PARAM: dict[str, Any] = {
    "key": "rate",
    "label": "Rate",
    "min": 0.2,
    "max": 3.0,
    "step": 0.1,
    "default": 1.0,
    "unit": "",
}

# Server-authored fallback series. It is deliberately a damped oscillation that
# reads the parameters, so the sliders keep working and the visitor never gets a
# flat line in place of a plot.
FALLBACK_SERIES_JS = """function (p) {
 var k = Object.keys(p), v = [], i, t, a, w, d, n = 72, x = [], y = [];
 for (i = 0; i < 3; i++) { v.push(isFinite(Number(p[k[i]])) ? Math.abs(Number(p[k[i]])) : NaN); }
 a = 0.6 + 1.4 * (isFinite(v[0]) ? v[0] : 1);
 w = 1 + 2 * (isFinite(v[1]) ? v[1] : (isFinite(v[0]) ? v[0] : 1));
 d = 0.02 + 0.2 * (isFinite(v[2]) ? v[2] : 0.5);
 for (i = 0; i < n; i++) {
  t = i / (n - 1) * 10;
  x.push(t); y.push(a * Math.exp(-d * t) * Math.cos(w * t));
 }
 return { x: x, y: y };
}"""


# Request-aware server fallbacks. Each keeps the x-axis and dependent variable
# honest when a model series is unusable.
FALLBACK_ORBIT_SERIES_JS = """function (p) {
 var k = Object.keys(p), r = Math.max(0.01, Math.abs(Number(p[k[0]]))), m = k[1] ? Math.max(0.01, Math.abs(Number(p[k[1]]))) : 1;
 var x = [], y = [], i, q;
 for (i = 0; i < 72; i++) { q = r * i / 71; x.push(q); y.push(Math.sqrt(6.6743e-11 * m / Math.max(0.01, q))); }
 return {x:x,y:y};
}"""
FALLBACK_PRESSURE_SERIES_JS = """function (p) {
 var k = Object.keys(p), h = Math.max(0, Number(p[k[0]])), rho = k[1] ? Math.max(0.01, Math.abs(Number(p[k[1]]))) : 1000;
 var x = [], y = [], i, q;
 for (i = 0; i < 72; i++) { q = h * i / 71; x.push(q); y.push(101325 + rho * 9.81 * q); }
 return {x:x,y:y};
}"""
FALLBACK_TIME_SERIES_JS = """function (p) {
 var k = Object.keys(p), span = Math.max(0.1, Math.abs(Number(p[k[0]]))), mass = k[1] ? Math.max(0.1, Math.abs(Number(p[k[1]]))) : 1, damp = k[2] ? Math.max(0, Math.abs(Number(p[k[2]]))) : 0.4;
 var x = [], y = [], i, t, w = 3 / Math.sqrt(mass);
 for (i = 0; i < 120; i++) { t = span * i / 119; x.push(t); y.push(Math.exp(-damp * t / (2 * mass)) * Math.cos(w * t)); }
 return {x:x,y:y};
}"""


# --- escaping -------------------------------------------------------------


def escape_text(value: Any) -> str:
    """Escape untrusted text for an HTML text node or attribute value."""
    return html_module.escape(str(value), quote=True)


def _json_for_script(payload: Any) -> str:
    """Serialise data for an inline ``<script>`` block.

    ``json.dumps`` alone is not safe here: a string containing ``</script>``
    would close the element. ``<``, ``>`` and ``&`` are written as JavaScript
    unicode escapes, which are equivalent inside a JSON/JS string literal and
    invisible to the HTML tokenizer. ``ensure_ascii`` also escapes U+2028/2029.
    """
    text = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def series_js_is_embeddable(code: str) -> bool:
    """False when ``code`` could end the ``<script>`` element it is embedded in."""
    lowered = code.lower()
    if "</script" in lowered or "<script" in lowered:
        return False
    if "<!--" in lowered or "-->" in lowered:
        return False
    return True


# --- the page -------------------------------------------------------------

_CSS = """
:root{--ink:#111820;--muted:#5b6875;--line:#c8d2dc;--acc:#1a63c8}
*{box-sizing:border-box}html,body{margin:0;padding:0}
body{font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:#fbfcfd}
main{max-width:960px;margin:0 auto;padding:22px 16px 34px}
h1{font-size:clamp(20px,4.4vw,28px);line-height:1.25;margin:0 0 8px}
#summary{margin:0;color:var(--muted);font-size:15px;max-width:70ch}
h2{font-size:14px;color:var(--muted);margin:22px 0 8px}
.controls{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));margin-top:18px}
label{display:flex;justify-content:space-between;gap:8px;font-size:14px;font-weight:600}
.val{font-weight:400;color:var(--muted)}
input[type=range]{width:100%;height:44px;margin:0;accent-color:var(--acc)}
canvas{display:block;width:100%;height:auto;border:1px solid var(--line);border-radius:8px;background:#fff}
.readout{display:flex;flex-wrap:wrap;gap:6px 18px;margin-top:10px;font-size:14px;color:var(--muted)}
.readout b{color:var(--ink)}
ul{margin:0;padding-left:20px}li{margin:5px 0}
code{font:14px ui-monospace,Menlo,monospace;background:#eef2f6;padding:1px 4px}
.sources li{font-size:13px;color:var(--muted)}.sources q{color:var(--ink);font-style:italic}
footer{margin-top:24px;font-size:12px;color:var(--muted);border-top:1px solid var(--line);padding-top:10px}
@media(max-width:480px){main{padding:16px 10px 26px}.readout{flex-direction:column}}
"""

_JS = """
(function () {
"use strict";
var P = __PARAMS__, S = __SERIES__, XL = __XLABEL__, YL = __YLABEL__, XK = __XKEY__;
var W = 640, H = 320, L = 58, R = 16, T = 16, B = 42, PW = W - L - R, PH = H - T - B;
var cv = document.getElementById('plot'), cx = cv.getContext('2d');
function set(id, v) { var e = document.getElementById(id); if (e) { e.textContent = v; } }
function fmt(v) {
 if (typeof v !== 'number' || !isFinite(v)) { return '-'; }
 if (!v) { return '0'; }
 return Math.abs(v) >= 1000 || Math.abs(v) < 0.01 ? v.toExponential(1) : String(Math.round(v * 1e3) / 1e3);
}
function solveAt(xs, ys, v) {
 var i, a, b;
 for (i = 0; i + 1 < xs.length; i++) {
  a = xs[i]; b = xs[i + 1];
  if (a !== b && (v - a) * (v - b) <= 0) { return ys[i] + (ys[i + 1] - ys[i]) * (v - a) / (b - a); }
 }
 return null;
}
function draw() {
 var p = {}, i, e, u, d, xs, ys, n = 0, sm = 0, st = false;
 var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity, sx, sy, a, b;
 var XM = null;
 for (i = 0; i < P.length; i++) { if (P[i].key === XK) { XM = P[i]; } }
 for (i = 0; i < P.length; i++) {
  e = document.getElementById('p-' + P[i].key);
  p[P[i].key] = e ? parseFloat(e.value) : P[i].default;
  u = P[i].unit ? ' ' + P[i].unit : '';
  set('v-' + P[i].key, fmt(p[P[i].key]) + u);
 }
 cx.fillStyle = '#fff'; cx.fillRect(0, 0, W, H);
 try { d = S(p); } catch (err) { d = null; }
 xs = d && d.x; ys = d && d.y;
 for (i = 0; xs && ys && i < xs.length; i++) {
  a = xs[i]; b = ys[i];
  if (typeof a !== 'number' || typeof b !== 'number' || !isFinite(a) || !isFinite(b)) { continue; }
  if (a < x0) { x0 = a; } if (a > x1) { x1 = a; }
  if (b < y0) { y0 = b; } if (b > y1) { y1 = b; }
  sm += b; n++;
 }
 set('r-n', String(n)); set('r-x', fmt(x0) + ' - ' + fmt(x1));
 set('r-y', fmt(y0) + ' - ' + fmt(y1)); set('r-mean', n ? fmt(sm / n) : '-');
 cx.textAlign = 'center'; cx.font = '14px system-ui,sans-serif'; cx.fillStyle = '#5b6875';
 if (!n) { cx.fillText('No series available', W / 2, H / 2); cx.textAlign = 'left'; return; }
 if (x1 - x0 < 1e-12) { x1 = x0 + 1; }
 var g = (y1 - y0) * 0.08; y0 -= g; y1 += g;
 if (y1 - y0 < 1e-12) { y1 = y0 + 1; }
 sx = function (x) { return L + (x - x0) / (x1 - x0) * PW; };
 sy = function (y) { return T + PH - (y - y0) / (y1 - y0) * PH; };
 cx.strokeStyle = '#c8d2dc'; cx.lineWidth = 1; cx.beginPath();
 cx.moveTo(L, T); cx.lineTo(L, T + PH); cx.lineTo(L + PW, T + PH); cx.stroke();
 cx.fillStyle = '#5b6875'; cx.font = '11px system-ui,sans-serif'; cx.textAlign = 'center';
 cx.fillText(fmt(x0), L, H - B + 16); cx.fillText(fmt((x0 + x1) / 2), L + PW / 2, H - B + 16);
 cx.fillText(fmt(x1), L + PW, H - B + 16); cx.textAlign = 'right';
 cx.fillText(fmt(y1), L - 6, T + 4); cx.fillText(fmt((y0 + y1) / 2), L - 6, T + PH / 2 + 4);
 cx.fillText(fmt(y0), L - 6, T + PH);
 cx.textAlign = 'center'; cx.fillStyle = '#111820'; cx.font = '12px system-ui,sans-serif';
 cx.fillText(XL, L + PW / 2, H - 6);
 cx.save(); cx.translate(14, T + PH / 2); cx.rotate(-Math.PI / 2); cx.fillText(YL, 0, 0); cx.restore();
 cx.textAlign = 'left'; cx.strokeStyle = '#1a63c8'; cx.lineWidth = 2; cx.beginPath();
 for (i = 0; i < xs.length; i++) {
  a = xs[i]; b = ys[i];
  if (typeof a !== 'number' || typeof b !== 'number' || !isFinite(a) || !isFinite(b)) { continue; }
  if (st) { cx.lineTo(sx(a), sy(b)); } else { cx.moveTo(sx(a), sy(b)); st = true; }
 }
 cx.stroke();
 if (XM) {
  a = Number(p[XK]); b = solveAt(xs, ys, a);
  if (isFinite(a) && b !== null && isFinite(b) && a >= x0 && a <= x1 &&
      x0 >= XM.min - 0.25 * (XM.max - XM.min) && x1 <= XM.max + 0.25 * (XM.max - XM.min)) {
   cx.save(); cx.strokeStyle = 'rgba(26,99,200,0.55)'; cx.lineWidth = 1;
   if (cx.setLineDash) { cx.setLineDash([4, 4]); }
   cx.beginPath(); cx.moveTo(sx(a), T); cx.lineTo(sx(a), T + PH); cx.stroke();
   cx.beginPath(); cx.moveTo(L, sy(b)); cx.lineTo(L + PW, sy(b)); cx.stroke();
   if (cx.setLineDash) { cx.setLineDash([]); }
   cx.fillStyle = '#1a63c8'; cx.beginPath(); cx.arc(sx(a), sy(b), 4.5, 0, Math.PI * 2); cx.fill();
   cx.restore();
   set('r-marker', 'marker at ' + fmt(a));
  }
 }
}
for (var k = 0; k < P.length; k++) {
 (function (id) { var e = document.getElementById('p-' + id); if (e) { e.addEventListener('input', draw); } })(P[k].key);
}
draw();
})();
"""


def _display_number(value: Any) -> str:
    """Stable, compact rendering of a number for markup and labels.

    Bounded on purpose: a model can return ``1e300`` and ``str(int(1e300))`` is
    301 characters, which would spend the page budget on one attribute.
    """
    number = _safe_number(value, 0.0)
    if number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    return f"{number:.6g}"


def _param_markup(params: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for param in params:
        key = escape_text(param["key"])
        unit = param.get("unit") or ""
        blocks.append(
            '<div class="param">'
            f'<label for="p-{key}"><span>{escape_text(param["label"])}</span>'
            f'<span class="val" id="v-{key}">'
            f'{escape_text(_display_number(param["default"]))}'
            f'{escape_text(" " + unit if unit else "")}</span></label>'
            f'<input id="p-{key}" type="range"'
            f' min="{escape_text(_display_number(param["min"]))}"'
            f' max="{escape_text(_display_number(param["max"]))}"'
            f' step="{escape_text(_display_number(param["step"]))}"'
            f' value="{escape_text(_display_number(param["default"]))}">'
            "</div>"
        )
    return "\n".join(blocks)


def _equations_markup(equations: Iterable[dict[str, Any]]) -> str:
    items: list[str] = []
    for equation in equations:
        latex = str(equation.get("latex", ""))[:MAX_EQUATION_CHARS]
        label = str(equation.get("label", ""))[:MAX_EQUATION_CHARS]
        suffix = " &mdash; " + escape_text(label) if label else ""
        items.append(f"<li><code>{escape_text(latex)}</code>{suffix}</li>")
    if not items:
        return ""
    return '<ul class="equations">\n' + "\n".join(items) + "\n</ul>"


def _citations_markup(citations: Iterable[dict[str, Any]]) -> str:
    items: list[str] = []
    for citation in citations:
        raw_quote = str(citation.get("quote", ""))
        quote = raw_quote[:MAX_QUOTE_CHARS]
        if len(raw_quote) > MAX_QUOTE_CHARS:
            quote = quote.rstrip() + " ..."
        section = escape_text(citation.get("section_id", ""))
        page = escape_text(citation.get("page", ""))
        items.append(f"<li>&sect;{section} (p.{page}): <q>{escape_text(quote)}</q></li>")
    if not items:
        return ""
    return '<ul class="sources">\n' + "\n".join(items) + "\n</ul>"


def _clip_text(value: Any, limit: int) -> str:
    """Hard-cap a text field before it is escaped or embedded."""
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _safe_number(value: Any, fallback: float) -> float:
    """A finite float or ``fallback``; model numbers are untrusted."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def _budget_param(raw: Any, key_suffix: str = "") -> dict[str, Any] | None:
    """Coerce one model parameter into the shape the skeleton renders."""
    if not isinstance(raw, dict):
        return None
    key = re.sub(r"[^A-Za-z0-9_-]", "", str(raw.get("key") or ""))[:MAX_PARAM_KEY_CHARS]
    if not key:
        return None
    key = key + key_suffix
    low = _safe_number(raw.get("min"), 0.0)
    high = _safe_number(raw.get("max"), low + 10.0)
    if not high > low:
        low, high = min(low, high), min(low, high) + 10.0
    step = _safe_number(raw.get("step"), (high - low) / 20)
    if not step > 0:
        step = (high - low) / 20
    default = min(max(_safe_number(raw.get("default"), low + (high - low) / 2), low), high)
    return {
        "key": key,
        "label": _clip_text(raw.get("label") or key, MAX_PARAM_LABEL_CHARS),
        "min": low,
        "max": high,
        "step": step,
        "default": default,
        "unit": _clip_text(raw.get("unit") or "", MAX_PARAM_UNIT_CHARS),
    }


def _budget_params(params: Any) -> list[dict[str, Any]]:
    """1-3 unique, safe parameters; a default control when nothing is usable."""
    budgeted: list[dict[str, Any]] = []
    seen: set[str] = set()
    raw_items = [item for item in list(params or ()) if isinstance(item, dict)][:6]
    for raw in raw_items:
        param = _budget_param(raw)
        if param is None:
            continue
        if param["key"] in seen:
            param = _budget_param(raw, key_suffix="_b")
            if param is None or param["key"] in seen:
                continue
        seen.add(param["key"])
        budgeted.append(param)
        if len(budgeted) == 3:
            break
    return budgeted or [dict(DEFAULT_PARAM)]


def _budget_summary(summary: Any) -> str:
    return str(summary or "")[:MAX_SUMMARY_CHARS]


def _budget_blocks(equations: Iterable[Any], citations: Iterable[Any]) -> tuple[list[dict], list[dict]]:
    def _dicts(items: Iterable[Any], limit: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item, dict):
                out.append(dict(item))
            if len(out) == limit:
                break
        return out

    return _dicts(equations, MAX_EQUATIONS), _dicts(citations, MAX_CITATIONS)


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def build_lab(
    *,
    title: str,
    summary: str,
    params: list[dict[str, Any]],
    series_js: str | None,
    series_source: str = "model",
    x_label: str = "x",
    y_label: str = "y",
    x_param: str | None = None,
    equations: Iterable[dict[str, Any]] = (),
    citations: Iterable[dict[str, Any]] = (),
    footer: str | None = None,
    fallback_series_js: str | None = None,
) -> dict[str, Any]:
    """Render the complete lab document and report what was actually shipped.

    Returns ``{"html", "series_source", "reasons", "bytes", "gate_ok"}``.
    ``series_source`` is ``"model"`` (the model's sampling function),
    ``"fallback"`` (the server-authored damped oscillation) or ``"none"``.

    **This function does not fail a request.** Content is budgeted against
    ``MAX_BYTES``: an oversized sampling function is swapped for the server
    series (``series_too_large``), then summary text and blocks are trimmed, and
    the terminal floor render (short title, one control, no prose, server
    series) is small enough to always fit. ``reasons`` records every step taken.
    """
    budgeted_equations, budgeted_citations = _budget_blocks(equations, citations)
    budgeted_params = _budget_params(params)
    # The swept variable: the parameter drawn on the x-axis. Defaults to the
    # first control, so the marker always has a target when the series x values
    # span its range.
    requested_x = _clip_text(x_param, MAX_PARAM_KEY_CHARS) if x_param else ""
    x_key = requested_x if requested_x in {param["key"] for param in budgeted_params} else budgeted_params[0]["key"]
    state: dict[str, Any] = {
        "title": _clip_text(title, MAX_TITLE_CHARS) or "Interactive lab",
        "summary": _budget_summary(summary),
        "params": budgeted_params,
        "x_label": _clip_text(x_label, 60) or "x",
        "y_label": _clip_text(y_label, 60) or "y",
        "x_key": x_key,
        "equations": budgeted_equations,
        "citations": budgeted_citations,
        "footer": footer,
    }
    reasons: list[str] = []
    if series_source == "model" and series_js and series_js_is_embeddable(series_js):
        code = str(series_js).strip()
    else:
        if series_source == "model":
            series_source = "fallback"
        code = (
            fallback_series_js
            if fallback_series_js and series_js_is_embeddable(fallback_series_js)
            else FALLBACK_SERIES_JS
        )

    def render() -> str:
        return _render_once(state, code=code)

    document = render()
    if (
        len(document.encode("utf-8")) > MAX_BYTES
        and series_source == "model"
        and len(code) > len(FALLBACK_SERIES_JS)
    ):
        # A verbose (comment-laden) sampling function is content, not a reason
        # to fail: the server series always draws and is always small, so
        # swapping it frees bytes the lesson text and controls can use. A model
        # series that is already smaller than the fallback is never swapped -
        # that would only make the page bigger.
        code = FALLBACK_SERIES_JS
        series_source = "fallback"
        reasons.append("series_too_large")
        document = render()

    for _ in range(32):
        if len(document.encode("utf-8")) <= MAX_BYTES:
            break
        reason = _shrink(state)
        if reason is None:
            break
        reasons.append(reason)
        document = render()

    if len(document.encode("utf-8")) > MAX_BYTES:
        document = _floor_lab(state)
        series_source = "fallback"
        reasons.append("minimal_shell")

    verdict = accept_lab(document, {"source": "template"})
    if not verdict["ok"]:  # pragma: no cover - the floor render is tested to pass
        reasons.extend(f"gate_{reason}" for reason in verdict["reasons"])
    return {
        "html": document,
        "series_source": series_source,
        "reasons": _dedupe(reasons),
        "bytes": len(document.encode("utf-8")),
        "gate_ok": verdict["ok"],
    }


def render_lab(
    *,
    title: str,
    summary: str,
    params: list[dict[str, Any]],
    series_js: str | None,
    series_source: str = "model",
    x_label: str = "x",
    y_label: str = "y",
    x_param: str | None = None,
    equations: Iterable[dict[str, Any]] = (),
    citations: Iterable[dict[str, Any]] = (),
    footer: str | None = None,
    fallback_series_js: str | None = None,
) -> str:
    """The complete lab document (see :func:`build_lab` for the report)."""
    return build_lab(
        title=title,
        summary=summary,
        params=params,
        series_js=series_js,
        series_source=series_source,
        x_label=x_label,
        y_label=y_label,
        x_param=x_param,
        equations=equations,
        citations=citations,
        footer=footer,
        fallback_series_js=fallback_series_js,
    )["html"]


def _shrink(state: dict[str, Any]) -> str | None:
    """Apply the next deterministic size reduction; ``None`` when exhausted.

    Order protects the two things a lesson needs most: its prose and its
    controls. Prose is trimmed before any block is dropped, whole blocks go
    before the summary, and controls are only shortened/reduced at the end.
    """
    summary = state["summary"]
    if len(summary) > 600:
        state["summary"] = summary[: max(300, int(len(summary) * 0.7))].rstrip()
        return "summary_trimmed"
    if len(summary) > 300:
        state["summary"] = summary[:300].rstrip()
        return "summary_shortened"
    if len(state["citations"]) > 1:
        state["citations"].pop()
        return "citations_trimmed"
    if len(state["equations"]) > 1:
        state["equations"].pop()
        return "equations_trimmed"
    if state["citations"]:
        state["citations"].pop()
        return "citations_dropped"
    if state["equations"]:
        state["equations"].pop()
        return "equations_dropped"
    if len(state["title"]) > 120:
        state["title"] = state["title"][:120].rstrip()
        return "title_trimmed"
    if any(
        len(param["label"]) > 40 or len(param["unit"]) > 8
        for param in state["params"]
    ):
        for param in state["params"]:
            param["label"] = _clip_text(param["label"], 40)
            param["unit"] = _clip_text(param["unit"], 8)
        return "params_trimmed"
    if len(state["summary"]) > 400:
        state["summary"] = state["summary"][:400].rstrip()
        return "summary_shortened"
    if len(state["summary"]) > 200:
        state["summary"] = state["summary"][:200].rstrip()
        return "summary_shortened"
    if state["summary"]:
        state["summary"] = ""
        return "summary_dropped"
    if len(state["title"]) > 80:
        state["title"] = state["title"][:80].rstrip()
        return "title_truncated"
    if len(state["params"]) > 1:
        state["params"] = state["params"][:1]
        return "params_reduced"
    return None


def _floor_lab(state: dict[str, Any]) -> str:
    """The smallest page the skeleton can render and still be a lab.

    Bounded on purpose: an entity-heavy title (``"`` becomes ``&quot;``) can cost
    six bytes per character and would otherwise defeat the floor.
    """
    param = dict(state["params"][0])
    param["label"] = _clip_text(param["label"], 24)
    param["unit"] = _clip_text(param["unit"], 8)
    candidate_title = _clip_text(state["title"], 40) or "Interactive lab"
    title = candidate_title if len(escape_text(candidate_title)) <= 120 else "Interactive lab"
    floor_state = {
        "title": title,
        "summary": "",
        "params": [param],
        "x_label": _clip_text(state.get("x_label"), 40) or "x",
        "y_label": _clip_text(state.get("y_label"), 40) or "y",
        "x_key": param["key"],
        "equations": [],
        "citations": [],
        "footer": None,
    }
    return _render_once(floor_state, code=FALLBACK_SERIES_JS)


def minimal_lab(*, title: str = "Interactive lab", params: Any = None) -> str:
    """Last-resort page for the (tested-unreachable) render failure path."""
    return _floor_lab(
        {
            "title": str(title or "Interactive lab"),
            "summary": "",
            "params": _budget_params(params),
            "x_label": "x",
            "y_label": "y",
            "equations": [],
            "citations": [],
            "footer": None,
        }
    )


def _render_once(state: dict[str, Any], *, code: str) -> str:
    title = state["title"]
    summary = state["summary"]
    params = state["params"]
    summary_block = f'<p id="summary">{escape_text(summary)}</p>' if str(summary).strip() else ""
    equations_block = _equations_markup(state["equations"])
    citations_block = _citations_markup(state["citations"])
    equations_section = f"<h2>Equations</h2>\n{equations_block}\n" if equations_block else ""
    sources_section = f"<h2>Sources</h2>\n{citations_block}\n" if citations_block else ""
    footer_text = state["footer"] or "Interactive lab. Lesson text is the model's own writing; numeric checks are reported separately."
    script = (
        _JS.replace("__PARAMS__", _json_for_script(params))
        .replace("__SERIES__", "(" + code + ")")
        .replace("__XLABEL__", _json_for_script(str(state["x_label"])[:60]))
        .replace("__YLABEL__", _json_for_script(str(state["y_label"])[:60]))
        .replace("__XKEY__", _json_for_script(str(state["x_key"] or "")))
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape_text(title)}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n<body>\n<main>\n"
        "<header>\n"
        f"<h1>{escape_text(title)}</h1>\n"
        f"{summary_block}\n"
        "</header>\n"
        '<section class="controls" aria-label="Controls">\n'
        f"{_param_markup(params)}\n"
        "</section>\n"
        "<section>\n"
        '<canvas id="plot" width="640" height="320" role="img"'
        ' aria-label="Plot of the selected series"></canvas>\n'
        '<div class="readout" id="readout">'
        'Samples <b id="r-n">-</b>'
        ' &middot; x <b id="r-x">-</b>'
        ' &middot; y <b id="r-y">-</b>'
        ' &middot; mean <b id="r-mean">-</b>'
        ' &middot; <b id="r-marker">no marker</b>'
        "</div>\n"
        "</section>\n"
        f"{equations_section}"
        f"{sources_section}"
        f"<footer>{escape_text(footer_text)}</footer>\n"
        "</main>\n"
        f"<script>{script}</script>\n"
        "</body>\n</html>\n"
    )


# --- the acceptance gate ---------------------------------------------------

_CANVAS_RE = re.compile(r"<canvas\b([^>]*)>", re.I)
_ATTR_RE = re.compile(r"([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s\"'>]+)")
_CONTROL_RE = re.compile(r"<input\b[^>]*\btype\s*=\s*[\"']?\s*range\b", re.I)
_BUTTON_RE = re.compile(r"<button\b", re.I)
_INLINE_SCRIPT_RE = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.I | re.S)
_STATEMENT_CALL_RE = re.compile(
    r"(?m)^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\s*\(\s*\)\s*;"
)
_DRAW_OP_RE = re.compile(
    r"\b(?:fillRect|strokeRect|clearRect|lineTo|moveTo|arc|ellipse|fillText|"
    r"fill|stroke|drawImage)\s*\(",
    re.I,
)
_FORBIDDEN_ELEMENT_RE = re.compile(
    r"<\s*(?:iframe|frame|frameset|object|embed|form|base|link)\b", re.I
)
_RESOURCE_URL_RE = re.compile(
    r"(?:\b(?:src|href|action|poster|data|srcset)\s*=\s*[\"']?\s*(?:https?:)?//)"
    r"|(?:url\(\s*[\"']?\s*(?:https?:)?//)"
    r"|(?:@import[^;{}]*//)"
    r"|(?:<script\b[^>]*\bsrc\s*=)",
    re.I,
)
_ANY_URL_RE = re.compile(r"https?://", re.I)
_JAVASCRIPT_URL_RE = re.compile(r"javascript\s*:", re.I)
_DOCTYPE_RE = re.compile(r"^\ufeff?\s*<!doctype\s+html", re.I)


def _has_dims(attributes: str) -> bool:
    found = {name.lower(): value for name, value in _ATTR_RE.findall(attributes)}
    width = found.get("width", "").strip("\"' ")
    height = found.get("height", "").strip("\"' ")
    try:
        return int(float(width)) > 0 and int(float(height)) > 0
    except (TypeError, ValueError):
        return False


def accept_lab(html_text: Any, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Static acceptance gate for a lab document (no browser, no Node).

    Returns ``{"ok": bool, "reasons": [code, ...], "bytes": int, "checks": {...}}``.
    Reasons are short machine codes so the caller can record *why* a model
    document was refused without storing the document itself.

    ``meta`` may carry ``source`` (``"model_html"`` or ``"template"``). For a
    model document every ``http(s)://`` occurrence is refused; for the
    server-rendered template, whose text is escaped, only real resource
    references (attributes, ``url()``, ``@import``) are refused, so a lesson
    that merely mentions a URL still ships. ``strict_urls`` overrides this.
    """
    meta = meta or {}
    reasons: list[str] = []
    text = html_text if isinstance(html_text, str) else ""
    size = len(text.encode("utf-8"))
    checks: dict[str, Any] = {
        "doctype": False,
        "canvas": False,
        "control": False,
        "script": False,
        "draws": False,
        "urls_clean": False,
    }
    if not text:
        return {"ok": False, "reasons": ["empty_document"], "bytes": 0, "checks": checks}

    if _DOCTYPE_RE.match(text):
        checks["doctype"] = True
    else:
        reasons.append("doctype_missing")
    if size < MIN_BYTES:
        reasons.append("too_small")
    if size > MAX_BYTES:
        reasons.append("too_large")

    canvases = _CANVAS_RE.findall(text)
    if canvases and any(_has_dims(attributes) for attributes in canvases):
        checks["canvas"] = True
    elif canvases:
        reasons.append("canvas_dims_missing")
    else:
        reasons.append("canvas_missing")

    if _CONTROL_RE.search(text) or _BUTTON_RE.search(text):
        checks["control"] = True
    else:
        reasons.append("control_missing")

    scripts = [match.group(1) for match in _INLINE_SCRIPT_RE.finditer(text)]
    if scripts:
        checks["script"] = True
        joined = "\n".join(scripts)
        if _STATEMENT_CALL_RE.search(joined) and _DRAW_OP_RE.search(joined):
            checks["draws"] = True
        else:
            reasons.append("draw_missing")
    else:
        reasons.append("script_missing")

    if _FORBIDDEN_ELEMENT_RE.search(text):
        reasons.append("forbidden_element")
    if _JAVASCRIPT_URL_RE.search(text):
        reasons.append("javascript_url")
    strict = bool(meta.get("strict_urls", meta.get("source", "model_html") != "template"))
    urls_clean = not (_ANY_URL_RE.search(text) if strict else _RESOURCE_URL_RE.search(text))
    if urls_clean:
        checks["urls_clean"] = True
    else:
        reasons.append("external_url")

    return {"ok": not reasons, "reasons": reasons, "bytes": size, "checks": checks}


def acceptable_template(document: str) -> str:
    """Return ``document`` or raise if the server skeleton itself fails the gate.

    The skeleton is expected to pass unconditionally; a failure here is a
    programming error, not a model problem, so it is raised loudly instead of
    being shipped or silently swallowed.
    """
    verdict = accept_lab(document, {"source": "template"})
    if not verdict["ok"]:
        raise RuntimeError(f"lab skeleton failed its own acceptance gate: {verdict['reasons']}")
    return document
