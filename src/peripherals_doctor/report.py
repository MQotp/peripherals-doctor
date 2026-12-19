"""Export a run as a self-contained HTML page or JSON.

Every string that came from the machine (device names can be set by any USB
gadget) is HTML-escaped. The host name is left out of exported files.
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

from . import __version__
from .models import Category, Health, Report

COLORS = {
    Health.OK: "#1a7f4b", Health.UNKNOWN: "#6b7280", Health.DISABLED: "#6b7280",
    Health.WARNING: "#b7791f", Health.DEGRADED: "#c2570c", Health.MISSING: "#b42318", Health.FAILED: "#b42318",
}


def to_json(report: Report) -> str:
    data = report.to_dict()
    data["system"].pop("hostname", None)
    data["version"] = __version__
    return json.dumps(data, indent=2, ensure_ascii=False)


def _badge(h: Health) -> str:
    return f'<span class="badge" style="--c:{COLORS[h]}">{escape(h.label)}</span>'


def _details(findings: str, metrics: str, actions: str) -> str:
    if not (findings or metrics or actions):
        return ""
    body = f"<ul>{findings}</ul>" if findings else ""
    body += f'<table class="kv">{metrics}</table>' if metrics else ""
    body += f"<p><b>Repair steps</b></p><ul>{actions}</ul>" if actions else ""
    return f"<details><summary>Details</summary>{body}</details>"


def _updates_html(report: Report) -> str:
    if not report.updates:
        return ""
    rows = "".join(
        f"<tr><td>{escape(d.name)}</td><td>{escape(u.get('title', ''))}</td><td>{escape(u.get('date', ''))}</td>"
        f"<td class='muted'>{escape(u.get('source', ''))}</td></tr>" for d, u in report.updates)
    return ('<h2>Driver and firmware updates available</h2><div class="box"><table><thead><tr><th>Device</th>'
            f'<th>Update</th><th>Date</th><th>Source</th></tr></thead><tbody>{rows}</tbody></table></div>')


def to_html(report: Report) -> str:
    s = report.system
    counts = report.counts()
    problems = report.problems
    e = escape

    tiles = [
        ("Devices checked", str(len(report.devices)), "#334155"),
        ("Working", str(counts["ok"]), COLORS[Health.OK]),
        ("Warnings", str(counts["warning"] + counts["degraded"]), COLORS[Health.WARNING]),
        ("Driver updates", str(len(report.updates)), "#2563eb"),
        ("Not working / missing", str(counts["failed"] + counts["missing"]), COLORS[Health.FAILED]),
    ]
    tiles_html = "".join(
        f'<div class="tile"><div class="num" style="color:{c}">{e(v)}</div><div class="lbl">{e(k)}</div></div>'
        for k, v, c in tiles)

    cards = []
    for d in problems:
        findings = "".join(f"<li>{e(f.message)}</li>" for f in d.findings)
        metrics = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in d.metrics.items())
        actions = "".join(f"<li>{e(a)}</li>" for a in d.repair_actions)
        cards.append(f"""
<article class="card" style="--c:{COLORS[d.health]}">
  <header><div><h3>{e(d.name)}</h3><div class="muted">{e(d.category.label)} &middot; {e(d.where)}</div></div>
  {_badge(d.health)}</header>
  {f'<p class="verdict">{e(d.verdict)}</p>' if d.verdict else ''}
  {f'<p><b>Why:</b> {e(d.cause)}</p>' if d.cause else ''}
  {f'<p><b>What to do:</b> {e(d.recommendation)}</p>' if d.recommendation else ''}
  {_details(findings, metrics, actions)}
</article>""")
    problems_html = "".join(cards) or '<p class="ok-all">No problems found. Every detected peripheral is working.</p>'

    rows = []
    for cat in Category:
        devs = [d for d in report.devices if d.category == cat]
        if not devs:
            continue
        rows.append(f'<tr class="group"><td colspan="4">{e(cat.label)}</td></tr>')
        for d in devs:
            info = "; ".join([f.message for f in d.findings] + [f"{k}: {v}" for k, v in d.metrics.items()])
            rows.append(f"<tr><td>{e(d.name)}</td><td>{_badge(d.health)}</td><td>{e(d.where)}</td>"
                        f"<td class='muted'>{e(info)}</td></tr>")

    sysrows = [("Computer", f"{s.manufacturer} {s.model}".strip() or "Unknown"), ("Type", s.chassis),
               ("Operating system", f"{s.os_name} {s.os_version}"), ("Processor", s.cpu),
               ("Memory", f"{s.ram_gb:g} GB" if s.ram_gb else ""), ("Firmware", s.firmware),
               ("Checked", report.finished_at or report.started_at),
               ("Repair performed", "Yes" if report.repaired else "No (scan only)")]
    sys_html = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in sysrows if v)
    log_html = e("\n".join(report.log))

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Peripherals Doctor report - {e(s.model or s.os_name)}</title>
<style>
:root{{--bg:#f6f7f9;--fg:#111827;--card:#fff;--muted:#6b7280;--line:#e5e7eb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1115;--fg:#e5e7eb;--card:#171a21;--muted:#9ca3af;--line:#2a2f3a}}}}
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:1040px;margin:0 auto;padding:32px 20px 64px}}h1{{margin:0 0 4px;font-size:26px}}h2{{margin:36px 0 12px;font-size:18px}}
.muted{{color:var(--muted);font-size:13px}}.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:20px}}
.tile,.card,.box{{background:var(--card);border:1px solid var(--line);border-radius:12px}}.tile{{padding:16px}}.num{{font-size:28px;font-weight:700}}.lbl{{color:var(--muted);font-size:13px}}
.card{{padding:16px 18px;margin-bottom:12px;border-left:4px solid var(--c)}}.card header{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}}
.card h3{{margin:0;font-size:16px}}.verdict{{font-weight:600;color:var(--c);margin:10px 0 6px}}.card p{{margin:6px 0}}
.badge{{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;color:var(--c);border:1px solid var(--c);white-space:nowrap}}
table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}}
.box{{padding:4px 8px;overflow-x:auto}}.kv th{{width:220px;color:var(--muted);font-weight:500}}tr.group td{{font-weight:700;padding-top:16px}}
details{{margin-top:8px}}summary{{cursor:pointer;color:var(--muted)}}pre{{white-space:pre-wrap;font-size:12px;color:var(--muted)}}
.ok-all{{padding:18px;background:var(--card);border:1px solid var(--line);border-radius:12px;color:{COLORS[Health.OK]};font-weight:600}}
</style></head><body><main>
<h1>Peripherals health report</h1>
<div class="muted">{e(f"{s.manufacturer} {s.model}".strip())} &middot; {e(s.os_name)} &middot; generated by Peripherals Doctor {e(__version__)}</div>
<div class="tiles">{tiles_html}</div>
<h2>Problems and diagnosis</h2>{problems_html}
{_updates_html(report)}
<h2>All devices</h2><div class="box"><table><thead><tr><th>Device</th><th>Status</th><th>Where</th><th>Details</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<h2>This computer</h2><div class="box"><table class="kv">{sys_html}</table></div>
<details><summary>Run log</summary><pre>{log_html}</pre></details>
</main></body></html>"""


def save(report: Report, path: str | Path) -> Path:
    path = Path(path)
    text = to_json(report) if path.suffix.lower() == ".json" else to_html(report)
    path.write_text(text, encoding="utf-8")
    return path
