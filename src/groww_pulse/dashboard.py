"""`pulse dashboard`: one self-contained HTML page over the database (Phase 6).

Read-only, with counts and averages only: no review text, so nothing to leak. Charts are
inline SVG drawn here, with a few lines of script for the tooltips. Nothing is loaded from
the network. Every chart has a table view, and five themes are five small charts, so no
reader has to tell five colours apart.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from html import escape

from groww_pulse.analyze.trends import Trends, VersionPoint, WeekPoint
from groww_pulse.compose.render import date_range

W, H = 420, 200  # every chart has the same viewBox, so text is one size
LEFT, RIGHT, TOP, BOTTOM = 34, 44, 14, 24
PLOT_W, PLOT_H = W - LEFT - RIGHT, H - TOP - BOTTOM

Series = tuple[str, str, list[float | None]]  # name, CSS class, value per week

# light-dark() and not a media rule, whose "@" the PII lint would read as a user handle.
STYLE = """
:root { color-scheme: light dark; --page: light-dark(#f7f7f7, #101010);
  --surface: light-dark(#ffffff, #191919); --text: light-dark(#191919, #efefef);
  --muted: light-dark(#666666, #9c9c9c); --grid: light-dark(#e6e6e6, #333333);
  --s1: light-dark(#257de0, #338ced); --s2: light-dark(#f47230, #e76624); }
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--text);
  font: 15px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width: 1080px; margin: 0 auto; padding: 32px 20px 56px; }
h1 { font-size: 26px; line-height: 1.2; margin: 0 0 4px; }
h2 { font-size: 18px; margin: 36px 0 2px; }
h3 { font-size: 15px; margin: 0; }
p { margin: 0 0 12px; } .muted { color: var(--muted); }
.grid { display: grid; gap: 16px;
  grid-template-columns: repeat(auto-fit, minmax(min(340px, 100%), 1fr)); }
.tiles { grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); margin-top: 20px; }
.card { background: var(--surface); border-radius: 10px; padding: 16px; min-width: 0; }
.value { font-size: 28px; font-weight: 600; line-height: 1.3; }
.small { font-size: 13px; }
svg { display: block; width: 100%; height: auto; max-width: 560px; overflow: visible; }
svg text { fill: var(--muted); font-size: 12px; } svg text.end { fill: var(--text); }
.gridline { stroke: var(--grid); stroke-width: 1; }
.line { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.line.s1 { stroke: var(--s1); } .line.s2 { stroke: var(--s2); }
.dot { stroke: var(--surface); stroke-width: 2; } .s1 { fill: var(--s1); }
.s2 { fill: var(--s2); } .line.s1, .line.s2 { fill: none; }
.hit rect.area { fill: transparent; } .hit .cross { stroke: var(--muted); opacity: 0; }
.hit:hover .cross, .hit:focus .cross { opacity: 1; } .hit { outline: none; }
.hit:hover .bar, .hit:focus .bar { opacity: .75; }
.legend { display: flex; gap: 16px; flex-wrap: wrap; } .key { display: inline-block;
  width: 16px; height: 2px; vertical-align: middle; margin-right: 6px; }
.key.s1 { background: var(--s1); } .key.s2 { background: var(--s2); }
details { margin-top: 12px; } summary { cursor: pointer; }
.scroll { overflow-x: auto; } table { border-collapse: collapse; width: 100%; }
th, td { text-align: right; padding: 5px 10px; border-bottom: 1px solid var(--grid);
  font-variant-numeric: tabular-nums; white-space: nowrap; }
th:first-child, td:first-child { text-align: left; } th { font-weight: 600; }
a { color: inherit; } ul { padding-left: 20px; margin: 8px 0 0; }
#tip { position: fixed; pointer-events: none; background: var(--text); color: var(--surface);
  border-radius: 6px; padding: 6px 10px; font-size: 13px; white-space: pre-line; z-index: 2; }
"""

SCRIPT = """
const tip = document.getElementById("tip");
function show(target, x, y) {
  const hit = target.closest && target.closest("[data-tip]");
  if (!hit) { tip.hidden = true; return; }
  tip.textContent = hit.dataset.tip; tip.hidden = false;
  const box = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - box.width - 8)) + "px";
  tip.style.top = Math.max(8, y - box.height - 10) + "px";
}
addEventListener("pointermove", e => show(e.target, e.clientX, e.clientY));
addEventListener("focusin", e => {
  const r = e.target.getBoundingClientRect(); show(e.target, r.left + r.width / 2, r.top + 20);
});
addEventListener("focusout", () => { tip.hidden = true; });
"""


def _pct(value: float | None) -> str:
    return "–" if value is None else f"{value:.0%}"


def _num(value: float | None) -> str:
    return "–" if value is None else f"{value:.1f}"


def _short(week: WeekPoint) -> str:
    return week.week.label.split("-")[1]


def _axis(low: float, high: float, ticks: Sequence[float], fmt: Callable[[float], str]) -> str:
    parts = []
    for tick in ticks:
        y = _y(tick, low, high)
        parts.append(
            f'<line class="gridline" x1="{LEFT}" x2="{W - RIGHT}" y1="{y}" y2="{y}"/>'
            f'<text x="{LEFT - 6}" y="{y + 4}" text-anchor="end">{escape(fmt(tick))}</text>'
        )
    return "".join(parts)


def _y(value: float, low: float, high: float) -> int:
    return round(TOP + PLOT_H * (1 - (value - low) / (high - low)))


def _week_labels(weeks: list[WeekPoint], step: float) -> str:
    """Every third week, counted back from the newest."""
    return "".join(
        f'<text x="{round(LEFT + step * (i + 0.5))}" y="{H - 6}" text-anchor="middle">'
        f"{_short(w)}</text>"
        for i, w in enumerate(weeks)
        if (len(weeks) - 1 - i) % 3 == 0
    )


def _svg(label: str, body: str, height: int = H) -> str:
    return f'<svg viewBox="0 0 {W} {height}" role="group" aria-label="{escape(label)}">{body}</svg>'


def _hit(tip: str, body: str) -> str:
    text = escape(tip, quote=True)
    return (
        f'<g class="hit" tabindex="0" role="img" data-tip="{text}" aria-label="{text}">{body}</g>'
    )


def line_chart(
    label: str,
    weeks: list[WeekPoint],
    series: list[Series],
    *,
    low: float,
    high: float,
    ticks: Sequence[float],
    fmt: Callable[[float | None], str],
) -> str:
    step = PLOT_W / len(weeks)
    xs = [round(LEFT + step * (i + 0.5)) for i in range(len(weeks))]
    body = _axis(low, high, ticks, fmt) + _week_labels(weeks, step)
    for _, css, values in series:
        run: list[str] = []
        for i, value in enumerate([*values, None]):  # the None closes the last run
            if value is not None:
                run.append(f"{xs[i]},{_y(value, low, high)}")
            elif run:
                body += f'<polyline class="line {css}" points="{" ".join(run)}"/>'
                run = []
        known = [i for i, v in enumerate(values) if v is not None]
        if known:
            x, value = xs[known[-1]], values[known[-1]]
            assert value is not None
            y = _y(value, low, high)
            body += f'<circle class="dot {css}" cx="{x}" cy="{y}" r="5"/>'
            body += f'<text class="end" x="{x + 10}" y="{y + 4}">{fmt(value)}</text>'
    for i, week in enumerate(weeks):
        lines = [week.week.label] + [
            f"{name}: {fmt(values[i]) if values[i] is not None else 'not classified yet'}"
            for name, _, values in series
        ]
        body += _hit(
            "\n".join(lines),
            f'<rect class="area" x="{round(LEFT + step * i)}" y="{TOP}" '
            f'width="{round(step)}" height="{PLOT_H}"/>'
            f'<line class="cross" x1="{xs[i]}" x2="{xs[i]}" y1="{TOP}" y2="{TOP + PLOT_H}"/>',
        )
    return _svg(label, body)


def _nice_top(value: float, steps: Sequence[float]) -> float:
    return next((s for s in steps if s >= value), steps[-1])


def column_chart(label: str, weeks: list[WeekPoint]) -> str:
    top = _nice_top(
        max(w.reviews for w in weeks), [40, 100, 200, 400, 1000, 1200, 2000, 4000, 10**5]
    )
    step = PLOT_W / len(weeks)
    body = _axis(0, top, [0, top / 2, top], lambda v: f"{v:,.0f}") + _week_labels(weeks, step)
    thick = min(24, round(step * 0.6))
    for i, week in enumerate(weeks):
        y = _y(week.reviews, 0, top)
        x = round(LEFT + step * (i + 0.5) - thick / 2)
        bar = ""
        if week.reviews:
            bar = _rounded_top(x, y, thick, TOP + PLOT_H - y)
        if i == len(weeks) - 1:
            bar += (
                f'<text class="end" x="{x + thick // 2}" y="{y - 5}" text-anchor="middle">'
                f"{week.reviews:,}</text>"
            )
        body += _hit(
            f"{week.week.label}\n{week.reviews:,} reviews",
            f'<rect class="area" x="{round(LEFT + step * i)}" y="{TOP}" '
            f'width="{round(step)}" height="{PLOT_H}"/>{bar}',
        )
    return _svg(label, body)


def _rounded_top(x: int, y: int, w: int, h: int) -> str:
    r = min(4, h)
    return (
        f'<path class="bar s1" d="M{x} {y + h} v{-(h - r)} q0 {-r} {r} {-r} '
        f'h{w - 2 * r} q{r} 0 {r} {r} v{h - r} z"/>'
    )


def version_chart(label: str, versions: list[VersionPoint]) -> str:
    row, left, right = 26, 66, 48
    top = max(0.05, max(v.low_share for v in versions))
    body = ""
    for i, v in enumerate(versions):
        y = i * row + 4
        length = round((W - left - right) * v.low_share / top)
        bar = ""
        if length:
            r = min(4, length)
            bar = (
                f'<path class="bar s1" d="M{left} {y} h{length - r} q{r} 0 {r} {r} v{16 - 2 * r} '
                f'q0 {r} {-r} {r} h{-(length - r)} z"/>'
            )
        body += _hit(
            f"Version {v.version}\n{v.low_share:.1%} rated 1–2 stars\n"
            f"average {v.avg_rating:.2f}, {v.reviews:,} reviews",
            f'<rect class="area" x="0" y="{y - 4}" width="{W}" height="{row}"/>'
            f'<text x="{left - 8}" y="{y + 12}" text-anchor="end">{escape(v.version)}</text>{bar}'
            f'<text class="end" x="{left + length + 6}" y="{y + 12}">{v.low_share:.1%}</text>',
        )
    return _svg(label, body, len(versions) * row + 4)


def _table(head: list[str], rows: list[list[str]]) -> str:
    cells = "".join(f"<th>{escape(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    return (
        '<details class="small"><summary>Show as a table</summary><div class="scroll"><table>'
        f"<thead><tr>{cells}</tr></thead><tbody>{body}</tbody></table></div></details>"
    )


def _tile(label: str, value: str, note: str) -> str:
    return (
        f'<div class="card"><div class="muted small">{escape(label)}</div>'
        f'<div class="value">{escape(value)}</div>'
        f'<div class="muted small">{escape(note)}</div></div>'
    )


def _tiles(weeks: list[WeekPoint]) -> str:
    now, before = weeks[-1], weeks[-2] if len(weeks) > 1 else None

    def versus(text: Callable[[WeekPoint], str]) -> str:
        return f"{text(before)} the week before" if before and before.reviews else "first week"

    return (
        '<div class="grid tiles">'
        + _tile("Reviews", f"{now.reviews:,}", versus(lambda w: f"{w.reviews:,}"))
        + _tile("Average rating", f"{_num(now.avg_rating)} ★", versus(lambda w: _num(w.avg_rating)))
        + _tile("Rated 1–2 stars", _pct(now.low_share), versus(lambda w: _pct(w.low_share)))
        + _tile("Detailed reviews", f"{now.detailed:,}", versus(lambda w: f"{w.detailed:,}"))
        + "</div>"
    )


def _themes(t: Trends) -> str:
    out = (
        "<h2>Themes</h2><p class='muted'>Share of each week's detailed reviews (English, more "
        "than 8 words). All charts use the same scale.</p>"
    )
    if not t.theme_names or not any(w.themes for w in t.weeks):
        return out + "<p>No classified weeks yet. Run <code>pulse classify</code>.</p>"
    shares = {
        tid: [w.themes[tid][1] if w.themes else None for w in t.weeks] for tid in t.theme_names
    }
    top = _nice_top(
        max(v for values in shares.values() for v in values if v is not None), [0.2, 0.4, 0.6, 1.0]
    )
    if t.unclassified_weeks:
        out += (
            f"<p class='small'>Not classified yet, so left blank: "
            f"{escape(', '.join(t.unclassified_weeks))}. <code>pulse classify</code> fills them "
            "in.</p>"
        )
    out += '<div class="grid">'
    for tid, name in t.theme_names.items():
        chart = line_chart(
            f"{name}: weekly share of detailed reviews",
            t.weeks,
            [(name, "s1", shares[tid])],
            low=0,
            high=top,
            ticks=[0, top / 2, top],
            fmt=_pct,
        )
        out += f'<div class="card"><h3>{escape(name)}</h3>{chart}</div>'
    out += "</div>"
    rows = [
        [w.week.label]
        + [f"{w.themes[tid][1]:.0%} ({w.themes[tid][0]})" if w.themes else "–" for tid in shares]
        for w in reversed(t.weeks)
    ]
    return out + _table(["Week", *t.theme_names.values()], rows)


def _versions(t: Trends) -> str:
    out = (
        "<h2>App versions</h2><p class='muted'>Share of reviews rated 1–2 stars, newest "
        "version first, for versions with at least 30 reviews.</p>"
    )
    if not t.versions:
        return out + "<p>No version has enough reviews yet.</p>"
    chart = version_chart("Share of 1-2 star reviews by app version", t.versions)
    rows = [
        [v.version, f"{v.reviews:,}", f"{v.avg_rating:.2f}", f"{v.low_share:.1%}"]
        for v in t.versions
    ]
    return (
        f'{out}<div class="card">{chart}</div>'
        f"<p class='muted small' style='margin-top:8px'>{t.no_version:,} reviews don't name a "
        "version and aren't shown.</p>"
        + _table(["Version", "Reviews", "Average rating", "1–2 stars"], rows)
    )


def render_dashboard(t: Trends, today: date) -> str:
    weeks, now = t.weeks, t.weeks[-1].week
    ratings: list[Series] = [
        ("All reviews", "s1", [w.avg_rating for w in weeks]),
        ("Detailed reviews", "s2", [w.detailed_avg for w in weeks]),
    ]
    rating_chart = line_chart(
        "Average star rating by week", weeks, ratings, low=1, high=5, ticks=[1, 3, 5], fmt=_num
    )
    legend = "".join(f'<span><i class="key {css}"></i>{name}</span>' for name, css, _ in ratings)
    weekly = _table(
        ["Week", "Reviews", "Average", "1–2 stars", "Detailed", "Detailed average"],
        [
            [
                w.week.label,
                f"{w.reviews:,}",
                _num(w.avg_rating),
                _pct(w.low_share),
                f"{w.detailed:,}",
                _num(w.detailed_avg),
            ]
            for w in reversed(weeks)
        ],
    )
    pulses = "".join(
        f'<li><a href="{escape(p.doc_url, quote=True)}">{escape(p.week)}</a></li>' for p in t.pulses
    )
    pulses = f"<ul>{pulses}</ul>" if pulses else "<p class='muted'>None published yet.</p>"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Groww Reviews Dashboard</title>
<style>{STYLE}</style>
</head>
<body>
<main>
<h1>Groww Reviews Dashboard</h1>
<p class="muted">Week {now.label} ({date_range(now.start, now.end)}),
public Google Play reviews</p>
{_tiles(weeks)}
<h2>Reviews and ratings</h2>
<p class="muted">Detailed reviews score lower because short reviews are mostly praise.</p>
<div class="grid">
<div class="card"><h3>Reviews per week</h3>{column_chart("Reviews per week", weeks)}</div>
<div class="card"><h3>Average star rating</h3>{rating_chart}
<div class="legend small">{legend}</div></div>
</div>
{weekly}
{_themes(t)}
{_versions(t)}
<h2>Published weekly pulses</h2>
{pulses}
<p class="muted small" style="margin-top:36px">Updated {today.isoformat()}.
Counts and averages only; no review text.</p>
</main>
<div id="tip" role="status" hidden></div>
<script>{SCRIPT}</script>
</body>
</html>
"""
