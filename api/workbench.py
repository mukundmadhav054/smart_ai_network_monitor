"""Nano Banana-wireframed AIOps & SRE Incident Workbench UI served at GET /."""
from __future__ import annotations


def render_aiops_workbench_html() -> str:
    return """<!doctype html>
<html lang="en" class="dark">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Smart AI Network Monitor · AIOps Workbench</title>
  <style>
    :root { color-scheme: dark; --bg:#020617; --card:#0f172a; --border:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --cyan:#22d3ee; --green:#10b981; --amber:#f59e0b; --red:#ef4444; --violet:#8b5cf6; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); }
    .wrap { max-width:1440px; margin:0 auto; padding:16px; display:flex; flex-direction:column; gap:14px; }
    .topbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:12px 16px; background:var(--card); border:1px solid var(--border); border-radius:12px; }
    .pill { display:inline-flex; align-items:center; gap:6px; padding:3px 10px; border-radius:999px; font-size:11px; font-weight:600; border:1px solid var(--border); background:#0b1220; }
    .pill.ok { color:#34d399; border-color:rgba(16,185,129,.35); background:rgba(16,185,129,.12); }
    .pill.warn { color:#fbbf24; border-color:rgba(245,158,11,.35); background:rgba(245,158,11,.12); }
    .pill.bad { color:#f87171; border-color:rgba(239,68,68,.35); background:rgba(239,68,68,.12); }
    .pill.info { color:#38bdf8; border-color:rgba(56,189,248,.35); background:rgba(56,189,248,.12); }
    .grid-top { display:grid; grid-template-columns:1fr 1.15fr; gap:14px; }
    .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:14px; display:flex; flex-direction:column; gap:10px; }
    .card h2 { margin:0; font-size:12px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }
    .btn { cursor:pointer; border:1px solid var(--border); background:#1e293b; color:var(--text); border-radius:8px; padding:6px 11px; font-size:11px; font-weight:600; }
    .btn:hover { background:#334155; }
    .btn.amber { background:#d97706; border-color:#f59e0b; color:#fff; }
    input.tok { border:1px solid var(--border); background:#020617; color:var(--text); border-radius:8px; padding:5px 10px; font-size:11px; width:170px; }
    .shap-row { display:flex; align-items:center; gap:10px; font-size:12px; font-family:ui-monospace,monospace; }
    .shap-bar-bg { flex:1; height:8px; background:#020617; border-radius:999px; overflow:hidden; border:1px solid var(--border); }
    .grid-bot { display:grid; grid-template-columns:300px 1fr; gap:14px; align-items:start; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    th, td { text-align:left; padding:7px 6px; border-bottom:1px solid var(--border); font-family:ui-monospace,monospace; }
    th { color:var(--muted); font-family:ui-sans-serif,sans-serif; font-size:11px; text-transform:uppercase; }
    @media (max-width:1050px) { .grid-top, .grid-bot { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div style="display:flex;align-items:center;gap:10px;font-weight:700;font-size:16px;flex-wrap:wrap;">
        <span>Smart AI Network Monitor</span>
        <span class="pill info">5-Node Diamond FRR Lab</span>
        <span class="pill">EWMA-MAD + Page-Hinkley + Multivariate IForest</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <span id="authPill" class="pill ok">Fail-Closed Auth: Active</span>
        <span id="cooldownPill" class="pill ok">Cooldown Lock: Ready</span>
      </div>
    </header>

    <section class="grid-top">
      <div class="card">
        <h2>Network Topology &amp; Root Cause Analysis <span id="rcaBadge" class="pill ok">Nominal</span></h2>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn" onclick="setScenario('normal')">Normal</button>
          <button class="btn" onclick="setScenario('sudden_spike')">Sudden Spike</button>
          <button class="btn" onclick="setScenario('slow_burn_drift')">Slow-Burn Drift</button>
          <button class="btn" onclick="setScenario('diurnal_burst')">Diurnal Benign</button>
          <button class="btn" onclick="setScenario('upstream_cascade')">Upstream Cascade</button>
        </div>
        <svg id="topoSvg" viewBox="0 0 560 250" width="100%" height="230" style="background:#020617;border-radius:10px;border:1px solid var(--border);">
          <line id="l-h1-r1" x1="70" y1="125" x2="175" y2="125" stroke="#38bdf8" stroke-width="2.5"/>
          <line id="l-r1-r2" x1="175" y1="125" x2="310" y2="55" stroke="#38bdf8" stroke-width="2.5"/>
          <line id="l-r1-r3" x1="175" y1="125" x2="310" y2="195" stroke="#38bdf8" stroke-width="2.5"/>
          <line id="l-r2-r3" x1="310" y1="55" x2="310" y2="195" stroke="#475569" stroke-width="1.8" stroke-dasharray="4 3"/>
          <line id="l-r2-h2" x1="310" y1="55" x2="475" y2="125" stroke="#38bdf8" stroke-width="2.5"/>
          <line id="l-r3-h2" x1="310" y1="195" x2="475" y2="125" stroke="#38bdf8" stroke-width="2.5"/>
          <g><circle cx="70" cy="125" r="18" fill="#0f172a" stroke="#34d399" stroke-width="2"/><text x="70" y="158" fill="#cbd5e1" font-size="11" text-anchor="middle">host1</text></g>
          <g><circle id="n-r1" cx="175" cy="125" r="20" fill="#0f172a" stroke="#38bdf8" stroke-width="2.5"/><text x="175" y="160" fill="#e2e8f0" font-size="11" text-anchor="middle">r1</text></g>
          <g><circle id="n-r2" cx="310" cy="55" r="20" fill="#0f172a" stroke="#38bdf8" stroke-width="2.5"/><text x="310" y="27" fill="#e2e8f0" font-size="11" text-anchor="middle">r2</text></g>
          <g><circle id="n-r3" cx="310" cy="195" r="20" fill="#0f172a" stroke="#10b981" stroke-width="2.5"/><text x="310" y="232" fill="#e2e8f0" font-size="11" text-anchor="middle">r3 (bypass)</text></g>
          <g><circle cx="475" cy="125" r="18" fill="#0f172a" stroke="#34d399" stroke-width="2"/><text x="475" y="158" fill="#cbd5e1" font-size="11" text-anchor="middle">host2</text></g>
        </svg>
        <div id="rcaSummary" style="font-size:12px;color:var(--muted);">No active root-cause fault.</div>
      </div>

      <div class="card">
        <h2>Multivariate Telemetry &amp; ML Anomaly Detection <span id="mlMethod" class="pill info">nominal</span></h2>
        <svg id="chartSvg" viewBox="0 0 540 135" width="100%" height="135" style="background:#020617;border-radius:10px;border:1px solid var(--border);"></svg>
        <h2>SHAP-Style Feature Attribution <span id="sevScore" class="pill">Score: 0.0</span></h2>
        <div id="shapBars" style="display:flex;flex-direction:column;gap:8px;"></div>
      </div>
    </section>

    <section class="card">
      <h2>
        <span>Closed-Loop Intent &amp; Safe Ansible Remediation</span>
        <span style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <span class="pill info">Canary: r2</span>
          <span id="verifyPill" class="pill">Dry-Run: Not Run</span>
          <input id="apiTokenInput" class="tok" type="password" placeholder="X-API-Token (optional)" aria-label="Remediation API Token" />
          <button class="btn amber" onclick="triggerDryRun()">Run Dry-Run Remediation</button>
        </span>
      </h2>
      <div id="remStatusMsg" style="font-size:12px;color:var(--muted);">No remediation executed yet.</div>
      <div class="grid-bot">
        <div style="border:1px solid var(--border);background:#020617;border-radius:10px;padding:12px;">
          <div style="font-size:11px;color:var(--muted);text-transform:uppercase;">Observed Latency / Verification</div>
          <div id="sloCompare" style="font-size:20px;font-weight:700;margin:8px 0;color:#94a3b8;">
            Not measured
          </div>
          <div id="sloNote" style="font-size:11px;color:var(--muted);">Run remediation and post-check to record SLO delta.</div>
        </div>
        <div style="overflow:auto;max-height:190px;">
          <table>
            <thead><tr><th>Time</th><th>Intent</th><th>Mode</th><th>Verification Note</th><th>Status</th></tr></thead>
            <tbody id="auditRows"></tbody>
          </table>
        </div>
      </div>
    </section>
  </div>

  <script>
    async function refresh() {
      try {
        const d = await (await fetch('/api/workbench')).json();
        const ml = d.r2_detection;
        document.getElementById('mlMethod').textContent = ml.method + (ml.drift_detected ? ' (DRIFT)' : '');
        document.getElementById('mlMethod').className = 'pill ' + (ml.is_anomaly ? 'bad' : 'ok');
        const sev = document.getElementById('sevScore');
        sev.textContent = 'Score: ' + ml.severity_score.toFixed(1);
        sev.className = 'pill ' + (ml.severity_score >= 65 ? 'bad' : ml.severity_score >= 30 ? 'warn' : 'ok');

        const rca = d.root_cause;
        const rcaBadge = document.getElementById('rcaBadge');
        if (rca) {
          rcaBadge.textContent = 'Root Cause: ' + rca.root_cause_node;
          rcaBadge.className = 'pill bad';
          document.getElementById('rcaSummary').textContent = rca.summary + ' · ' + rca.bypass_path;
          document.getElementById('l-r1-r2').setAttribute('stroke', '#ef4444');
          document.getElementById('l-r1-r3').setAttribute('stroke', '#10b981');
          document.getElementById('l-r3-h2').setAttribute('stroke', '#10b981');
          document.getElementById('n-r2').setAttribute('stroke', '#ef4444');
          document.getElementById('n-r1').setAttribute('stroke', rca.root_cause_node === 'r1' ? '#ef4444' : '#38bdf8');
        } else {
          rcaBadge.textContent = 'Nominal';
          rcaBadge.className = 'pill ok';
          document.getElementById('rcaSummary').textContent = 'All 5 Diamond FRR nodes nominal (' + d.scenario + ').';
          ['l-r1-r2','l-r1-r3','l-r3-h2'].forEach(id => document.getElementById(id).setAttribute('stroke', '#38bdf8'));
          document.getElementById('n-r2').setAttribute('stroke', '#38bdf8');
          document.getElementById('n-r1').setAttribute('stroke', '#38bdf8');
        }

        const lats = d.series.latency_ms.slice(-40);
        const loss = d.series.loss_pct.slice(-40);
        const maxLat = Math.max(100, ...lats);
        const pLat = lats.map((v, i) => ((i / Math.max(1, lats.length - 1)) * 520 + 10).toFixed(1) + ',' + (120 - (v / maxLat) * 100).toFixed(1)).join(' ');
        const pLoss = loss.map((v, i) => ((i / Math.max(1, loss.length - 1)) * 520 + 10).toFixed(1) + ',' + (120 - Math.min(1, v / 5) * 90).toFixed(1)).join(' ');
        document.getElementById('chartSvg').innerHTML =
          '<polyline fill="none" stroke="#38bdf8" stroke-width="2.2" points="' + pLat + '"/>' +
          '<polyline fill="none" stroke="#f59e0b" stroke-width="1.8" points="' + pLoss + '"/>';

        const curLat = lats.length ? lats[lats.length - 1] : null;
        if (curLat !== null) {
          document.getElementById('sloCompare').textContent = 'Current r2: ' + curLat.toFixed(1) + ' ms';
          document.getElementById('sloCompare').style.color = curLat > 80 ? '#f87171' : '#34d399';
        }

        document.getElementById('shapBars').innerHTML = (ml.attributions || []).map(a => {
          const pct = Math.min(100, Math.round(a.importance * 100));
          const col = Math.abs(a.z_sigma) >= 3 ? '#ef4444' : Math.abs(a.z_sigma) >= 1.5 ? '#f59e0b' : '#10b981';
          return '<div class="shap-row"><span style="width:130px">' + a.feature + '</span>' +
            '<span style="width:65px;color:' + col + '">' + (a.z_sigma >= 0 ? '+' : '') + a.z_sigma.toFixed(1) + 'σ</span>' +
            '<div class="shap-bar-bg"><div style="height:100%;width:' + pct + '%;background:' + col + '"></div></div>' +
            '<span style="width:36px;text-align:right">' + a.importance.toFixed(2) + '</span></div>';
        }).join('');

        document.getElementById('auditRows').innerHTML = d.audit_log.map(r =>
          '<tr><td>' + r.ts + '</td><td>' + r.intent + '</td><td>' + (r.dry_run ? 'dry-run' : 'live') +
          '</td><td>' + r.slo_note + '</td><td><span class="pill ' + (r.ok ? 'ok' : 'bad') + '">' + r.status + '</span></td></tr>'
        ).join('');
      } catch {}
    }

    async function setScenario(name) {
      await fetch('/api/scenario', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ scenario: name })
      });
      refresh();
    }

    async function triggerDryRun() {
      const token = document.getElementById('apiTokenInput').value.trim();
      const headers = { 'content-type': 'application/json' };
      if (token) headers['X-API-Token'] = token;
      const res = await fetch('/remediate', {
        method: 'POST',
        headers,
        body: JSON.stringify({ symptom: 'high_latency', dry_run: true, canary: true })
      });
      const pill = document.getElementById('verifyPill');
      const msg = document.getElementById('remStatusMsg');
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: 'HTTP ' + res.status }));
        pill.textContent = 'Dry-Run: Error ' + res.status;
        pill.className = 'pill bad';
        msg.textContent = 'Remediation rejected (' + res.status + '): ' + (err.detail || res.statusText);
        return;
      }
      const data = await res.json();
      pill.textContent = data.return_code === 0 ? 'Dry-Run: RC 0' : 'Dry-Run: RC ' + data.return_code;
      pill.className = 'pill ' + (data.return_code === 0 ? 'ok' : 'bad');
      msg.textContent = 'Executed: ' + (data.command || []).join(' ') + ' (rc=' + data.return_code + ')';
      refresh();
    }

    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>"""
