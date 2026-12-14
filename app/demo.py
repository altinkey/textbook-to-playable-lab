"""Canned demo lab: no network call, clearly labelled as demo.

Used when the client asks for demo mode (or when no SubQ key is configured and
the caller explicitly requests the demo). Never presented as a live generation.
"""

from __future__ import annotations

from typing import Any

DEMO_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Demo lab - isentropic nozzle flow</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; padding:18px; font:16px/1.5 system-ui, sans-serif;
         background:#0f172a; color:#e2e8f0; }
  h1 { font-size:1.15rem; margin:0 0 4px; }
  .tag { display:inline-block; font-size:.72rem; letter-spacing:.08em;
         text-transform:uppercase; background:#334155; color:#f8fafc;
         padding:2px 8px; border-radius:999px; margin-bottom:12px; }
  .grid { display:grid; gap:14px; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); }
  .card { background:#1e293b; border:1px solid #334155; border-radius:10px; padding:14px; }
  .out { font-size:1.6rem; font-variant-numeric:tabular-nums; color:#7dd3fc; }
  label { display:block; margin-bottom:6px; font-weight:600; }
  input[type=range] { width:100%; }
  small { color:#94a3b8; }
</style>
</head>
<body>
  <span class="tag">Demo fixture - not a live model output</span>
  <h1>Isentropic nozzle: pressure ratio and exit Mach</h1>
  <div class="grid">
    <section class="card">
      <label for="ratio">Nozzle pressure ratio p0/pe</label>
      <input id="ratio" type="range" min="1.05" max="6" step="0.05" value="2">
      <div class="out"><span id="mach">1.00</span> M<sub>e</sub></div>
      <small>Gamma fixed at 1.4. Demonstration arithmetic only.</small>
    </section>
    <section class="card">
      <strong>Governing relation</strong>
      <p>Me = sqrt( 2/(g-1) * ( (p0/pe)^((g-1)/g) - 1 ) )</p>
      <small>Source data would be cited from the uploaded corpus in a live run.</small>
    </section>
  </div>
<script>
  (function () {
    var ratio = document.getElementById('ratio');
    var mach = document.getElementById('mach');
    function update() {
      var p = parseFloat(ratio.value);
      var g = 1.4;
      var value = Math.sqrt((2 / (g - 1)) * (Math.pow(p, (g - 1) / g) - 1));
      mach.textContent = value.toFixed(2);
    }
    ratio.addEventListener('input', update);
    update();
  })();
</script>
</body>
</html>
"""


def build_demo_lab(corpus: dict[str, Any], user_request: str) -> dict[str, Any]:
    """Contract-shaped demo lab payload (validation-compatible HTML)."""
    request_note = " ".join(user_request.split())[:120]
    return {
        "title": "Demo lab: isentropic nozzle flow",
        "lesson_markdown": "",
        "equations": [
            {"latex": r"M_e=\sqrt{\frac{2}{\gamma-1}\left[\left(\frac{p_0}{p_e}\right)^{\frac{\gamma-1}{\gamma}}-1\right]}", "label": "Exit Mach from pressure ratio"},
        ],
        "citations": [],
        "controls": [
            {"id": "ratio", "type": "range", "label": "Nozzle pressure ratio p0/pe", "min": 1.05, "max": 6, "step": 0.05, "default": 2},
        ],
        "html": DEMO_HTML,
        "request_note": request_note,
        "corpus_id": corpus["id"],
    }
