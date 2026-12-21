"""Standalone SVG and a filterable offline report using the same quarterly data."""

from collections import defaultdict
from html import escape
from math import ceil, floor, log10
from pathlib import Path


def _percent(value: float) -> str:
    return f"{100 * value:.3g}%"


def _scale(peak: float) -> float:
    if peak == 0:
        return 0.01
    unit = 10 ** floor(log10(peak))
    return ceil(peak / unit * 2) * unit / 2


def render_svg(rows: list[dict], label: str) -> str:
    """Plot only observed points and break the line at every absent quarter."""
    left, right, height = 104, 1064, 164
    step = (right - left) / max(len(rows) - 1, 1)
    xs = [left + i * step for i in range(len(rows))] if len(rows) > 1 else [(left + right) / 2]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 730" width="1120" height="730" '
        'style="max-width:100%;height:auto;font-family:Segoe UI,Arial,sans-serif" fill="#193249">',
        f'<title>Quarterly funding and infeasibility · {escape(label)}</title>',
        '<rect width="1120" height="730" fill="#ffffff" rx="12"/>',
        '<text x="46" y="44" font-size="25" font-weight="700">Quarterly funding needs</text>',
        f'<text x="46" y="72" font-size="16">{escape(label)}</text>',
        '<path d="M680 45h34" stroke="#006b72" stroke-width="4"/>',
        '<text x="722" y="50" font-size="15">All companies</text>',
        '<path d="M858 45h36" stroke="#bc4d19" stroke-width="3" stroke-dasharray="6 4"/>',
        '<text x="902" y="50" font-size="15">Initial largest only</text>',
    ]
    for top, title, count, keys in (
        (146, "Mean new cash / starting value", "paired_feasible", ("mean_all_fraction", "mean_largest_fraction")),
        (414, "Infeasible share of evaluated cases", "evaluated", ("all_infeasible_share", "largest_infeasible_share")),
    ):
        observed = [r[k] for r in rows for k in keys if r[k] is not None]
        scale = _scale(max(observed, default=0.0))
        svg.append(f'<text x="46" y="{top - 30}" font-size="18" font-weight="600">{title}</text>')
        for i in range(5):
            y = top + height * (1 - i / 4)
            svg.append(f'<path d="M{left} {y}H{right}" stroke="#d8e3e7"/>')
            svg.append(f'<text x="{left - 12}" y="{y + 5}" text-anchor="end" font-size="13">'
                       f'{_percent(scale * i / 4)}</text>')
        for x, row in zip(xs, rows, strict=True):
            if not row[count]:
                width = min(step * 0.8, 30)
                svg.append(f'<rect x="{x - width / 2}" y="{top}" width="{width}" height="{height}" '
                           f'fill="#e8edf2"><title>{row["archive_period"]} · No observations</title></rect>')
        if not observed:
            svg.append(f'<text x="584" y="{top + 85}" text-anchor="middle">No observations</text>')
        for key, color, dash, radius in zip(keys, ("#006b72", "#bc4d19"), ("none", "7 5"), (5, 3), strict=True):
            previous = None
            for x, row in zip(xs, rows, strict=True):
                value = row[key]
                if value is None:
                    previous = None
                    continue
                y = top + height * (1 - value / scale)
                if previous is not None:
                    svg.append(f'<path d="M{previous}L{x} {y}" fill="none" stroke="{color}" '
                               f'stroke-width="{radius - 1}" stroke-dasharray="{dash}"/>')
                tip = f'{row["archive_period"]} · {value:.4%} · {row[count]} cases'
                svg.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{color}"><title>{tip}</title></circle>')
                previous = f"{x} {y}"
    for i, (x, row) in enumerate(zip(xs, rows, strict=True)):
        if i % max(1, ceil(len(rows) / 30)) == 0:
            svg.append(f'<text transform="translate({x + 3} 602) rotate(-48)" text-anchor="end" '
                       f'font-size="13">{row["archive_period"]}</text>')
    svg.extend([
        '<text x="46" y="679" font-size="14">Funding includes genuine zero contributions on cases feasible '
        'under both rules. Infeasibility uses all evaluated cases.</text>',
        '<text x="46" y="705" font-size="14">Gray bands mark quarters without observations. '
        'Unavailable cases and solver errors are excluded from both measures.</text>',
        '</svg>',
    ])
    return "\n".join(svg)


def write_chart(output: Path, quarterly: list[dict], comparisons: list[dict]) -> None:
    charts = defaultdict(list)
    charts["All purchase lists and caps"] = quarterly
    for row in comparisons:
        label = f'{row["menu"].title()} purchase list · {row["company_cap"]:.1%} cap'
        charts[label].append(row)
    options, panels = [], []
    for i, (label, rows) in enumerate(charts.items()):
        svg = render_svg(rows, label)
        if i == 0:
            (output / "quarterly.svg").write_text(svg, encoding="utf-8")
        options.append(f'<option>{escape(label)}</option>')
        panels.append('<section' + (' hidden' if i else '') + '>' + svg + '</section>')
    page = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dilute · Quarterly funding</title>
<style>body{font:16px Segoe UI,Arial,sans-serif;color:#193249;background:#eef3f5;
max-width:1120px;margin:2rem auto;padding:0 1rem}select{font:inherit;padding:.5rem;
border:1px solid #a9bcc8;border-radius:6px;background:white;margin:0 0 1rem .6rem}</style>
<label>Study group <select onchange="document.querySelectorAll('section').forEach((p,i)=>p.hidden=i!==this.selectedIndex)">
""" + "".join(options) + "</select></label>" + "".join(panels) + "</html>"
    (output / "quarterly.html").write_text(page, encoding="utf-8")
