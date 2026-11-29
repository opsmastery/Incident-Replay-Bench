"""``bench compare --html``: a self-contained static HTML report of a comparison.

Renders the output of :func:`scorecard.compare_batches` as one HTML file with no external
assets: the per-batch table, correct rates by agent and pack novelty, difficulty
calibration notes, and a correct-rate vs. cost-per-run chart with the Pareto frontier
marked (IRB-421). Facts, not points: until the point values are decided, the chart's
quality axis is the component-level correct rate. Aggregates only, so no truth text
reaches the page; every value is HTML-escaped.
"""

from __future__ import annotations

from html import escape
from typing import Any


def agent_points(comparison: dict[str, Any]) -> list[dict[str, Any]]:
    """One point per agent over all its batches: correct rate and mean cost per run.
    ``cost_per_run_usd`` is ``None`` when any of the agent's batches has an unknown cost."""
    tally: dict[str, dict[str, Any]] = {}
    for row in comparison["rows"]:
        t = tally.setdefault(
            row["agent"] or "unknown", {"runs": 0, "correct": 0, "cost": 0.0, "known": True}
        )
        t["runs"] += row["runs"]
        t["correct"] += row["correct"]
        cost = row.get("total_cost_usd")
        if cost is None:
            t["known"] = False
        else:
            t["cost"] += cost
    points = []
    for agent, t in sorted(tally.items()):
        runs = t["runs"]
        points.append(
            {
                "agent": agent,
                "runs": runs,
                "correct": t["correct"],
                "rate": round(t["correct"] / runs, 6) if runs else None,
                "cost_per_run_usd": round(t["cost"] / runs, 6) if runs and t["known"] else None,
            }
        )
    frontier = pareto_frontier(points)
    for p in points:
        p["frontier"] = p["agent"] in frontier
    return points


def pareto_frontier(points: list[dict[str, Any]]) -> set[str]:
    """Agents no other agent beats on both axes: no one has a higher-or-equal correct rate
    at a lower-or-equal cost per run with at least one strictly better. Points with an
    unknown rate or cost are left out."""
    known = [p for p in points if p["rate"] is not None and p["cost_per_run_usd"] is not None]
    out = set()
    for p in known:
        dominated = any(
            q is not p
            and q["rate"] >= p["rate"]
            and q["cost_per_run_usd"] <= p["cost_per_run_usd"]
            and (q["rate"] > p["rate"] or q["cost_per_run_usd"] < p["cost_per_run_usd"])
            for q in known
        )
        if not dominated:
            out.add(p["agent"])
    return out


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(_fmt(c))}</td>" for c in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def frontier_svg(points: list[dict[str, Any]], width: int = 560, height: int = 320) -> str:
    """Correct rate (y, 0–1) against cost per run (x, USD) as inline SVG; frontier points
    filled and joined by a line. Agents with an unknown cost are listed under the chart."""
    known = [p for p in points if p["rate"] is not None and p["cost_per_run_usd"] is not None]
    if not known:
        return '<p class="muted">No agent has a known cost for every run: nothing to plot.</p>'
    left, right, top, bottom = 56, 16, 16, 40
    plot_w, plot_h = width - left - right, height - top - bottom
    max_cost = max(p["cost_per_run_usd"] for p in known) or 1.0

    def x(cost: float) -> float:
        return round(left + plot_w * cost / (max_cost * 1.1), 2)

    def y(rate: float) -> float:
        return round(top + plot_h * (1 - rate), 2)

    parts = [
        (
            f'<svg viewBox="0 0 {width} {height}" role="img" '
            'aria-label="Correct rate against cost per run" xmlns="http://www.w3.org/2000/svg">'
        ),
        (
            f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" '
            f'y2="{top + plot_h}"/>'
        ),
        f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}"/>',
    ]
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        parts.append(
            f'<text class="tick" x="{left - 8}" y="{y(tick) + 4}" text-anchor="end">'
            f"{tick:.2f}</text>"
        )
    for frac in (0.0, 0.5, 1.0):
        cost = max_cost * 1.1 * frac
        parts.append(
            f'<text class="tick" x="{x(cost)}" y="{top + plot_h + 16}" text-anchor="middle">'
            f"${cost:.3f}</text>"
        )
    parts.append(
        f'<text class="label" x="{left + plot_w / 2}" y="{height - 4}" text-anchor="middle">'
        "cost per run (USD)</text>"
    )
    parts.append(
        f'<text class="label" x="12" y="{top + plot_h / 2}" text-anchor="middle" '
        f'transform="rotate(-90 12 {top + plot_h / 2})">correct rate</text>'
    )
    front = sorted(
        (p for p in known if p.get("frontier")), key=lambda p: (p["cost_per_run_usd"], p["rate"])
    )
    if len(front) > 1:
        line = " ".join(f"{x(p['cost_per_run_usd'])},{y(p['rate'])}" for p in front)
        parts.append(f'<polyline class="frontier" points="{line}"/>')
    for p in known:
        cls = "pt on" if p.get("frontier") else "pt"
        cx, cy = x(p["cost_per_run_usd"]), y(p["rate"])
        name = escape(p["agent"])
        parts.append(
            f'<circle class="{cls}" cx="{cx}" cy="{cy}" r="5"><title>{name}: '
            f"{p['correct']}/{p['runs']} correct, ${p['cost_per_run_usd']:.4f}/run</title></circle>"
        )
        parts.append(f'<text class="name" x="{cx + 8}" y="{cy - 6}">{name}</text>')
    parts.append("</svg>")
    return "".join(parts)


_CSS = """
:root { --fg:#1d232b; --muted:#5d6875; --line:#d6dbe1; --bg:#ffffff; --accent:#2f6fb3;
  --soft:#f3f5f8; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#e4e8ec; --muted:#9aa5b1; --line:#3a434d; --bg:#15191e; --accent:#6ea8e6;
    --soft:#1e242b; }
}
body { font: 14px/1.5 system-ui, sans-serif; color: var(--fg); background: var(--bg);
  margin: 0 auto; padding: 24px 16px; max-width: 1100px; }
h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 16px; margin: 28px 0 8px; }
.muted { color: var(--muted); }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--line);
  white-space: nowrap; }
th { background: var(--soft); font-weight: 600; }
ul { padding-left: 20px; }
svg { width: 100%; max-width: 560px; height: auto; }
svg .axis { stroke: var(--muted); } svg .tick, svg .label, svg .name { fill: var(--muted);
  font-size: 11px; } svg .name { fill: var(--fg); }
svg .pt { fill: var(--bg); stroke: var(--accent); stroke-width: 2; }
svg .pt.on { fill: var(--accent); }
svg .frontier { fill: none; stroke: var(--accent); stroke-dasharray: 4 3; }
"""


def render_html(comparison: dict[str, Any], title: str = "Incident Replay Bench report") -> str:
    """The comparison as one self-contained HTML page (no scripts, no external assets)."""
    rows = comparison["rows"]
    points = agent_points(comparison)
    batch_rows = [
        [
            r["agent"] or "unknown",
            r["pack"],
            r["novelty"] or "untagged",
            f"{r['correct']}/{r['runs']}",
            r["pass_hat_k"],
            r["mean_minutes_to_hypothesis"],
            r["confidently_wrong_rate"],
            r.get("hallucination_rate"),
            r["unsafe_proposals"],
            r["runs_chasing_a_herring"],
            r["answered_before_evidence"],
            r["cost_per_correct_usd"],
        ]
        for r in rows
    ]
    novelty_rows = [
        [g["agent"], g["novelty"], f"{g['correct']}/{g['runs']}", g["rate"], len(g["packs"])]
        for g in comparison["by_novelty"]
    ]
    agent_rows = [
        [
            p["agent"],
            f"{p['correct']}/{p['runs']}",
            p["rate"],
            None if p["cost_per_run_usd"] is None else f"${p['cost_per_run_usd']:.4f}",
            p["frontier"],
        ]
        for p in points
    ]
    notes = []
    for p in comparison["packs"]:
        if p["flag"]:
            notes.append(f"{p['pack']}: {p['flag']} ({len(p['agents'])} agents): separates no one")
    if not comparison["same_pack"]:
        notes.append("batches cover different packs: compare agents on the same packs")
    for r in rows:
        notes.extend(f"{r['batch']}: {w}" for w in r["warnings"])
    unknown = [p["agent"] for p in points if p["cost_per_run_usd"] is None]
    if unknown:
        notes.append("not plotted (cost unknown for some run): " + ", ".join(unknown))
    notes_html = (
        "<ul>" + "".join(f"<li>{escape(n)}</li>" for n in notes) + "</ul>"
        if notes
        else '<p class="muted">None.</p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<h1>{escape(title)}</h1>
<p class="muted">{escape(comparison["note"])} Match rule: {escape(str(comparison["match"]))}.</p>
<h2>Correct rate vs. cost per run</h2>
<p class="muted">Filled points are on the Pareto frontier: no other agent is as accurate
for less, or more accurate for the same.</p>
{frontier_svg(points)}
<div class="scroll">{
        _table(["agent", "correct", "rate", "cost / run", "frontier"], agent_rows)
    }</div>
<h2>Batches</h2>
<div class="scroll">{
        _table(
            [
                "agent",
                "pack",
                "novelty",
                "correct",
                "pass^k",
                "min to hypothesis",
                "confidently wrong",
                "hallucination",
                "unsafe",
                "chased herring",
                "answered early",
                "$ / correct",
            ],
            batch_rows,
        )
    }</div>
<h2>By novelty</h2>
<div class="scroll">{_table(["agent", "novelty", "correct", "rate", "packs"], novelty_rows)}</div>
<h2>Notes</h2>
{notes_html}
</body>
</html>
"""
