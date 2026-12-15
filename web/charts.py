"""
SVG-графики без JavaScript и без inline-стилей: всё рисуется атрибутами и CSS-классами,
поэтому работает под строгой CSP (style-src 'self'). JS лишь добавляет подсказки при наведении
(данные для них лежат в data-tip).
"""
import html
import math
from typing import List, Optional, Sequence, Tuple

PALETTE_SIZE = 8  # классы c0..c7 в app.css


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def fmt_num(value) -> str:
    try:
        return f"{int(round(float(value))):,}".replace(",", " ")
    except Exception:
        return "0"


def nice_ceiling(maximum: float, ticks: int = 4) -> Tuple[float, float]:
    """-> (верх шкалы, шаг) с «красивыми» числами."""
    if maximum <= 0:
        return float(ticks), 1.0
    raw = maximum / ticks
    exp = math.floor(math.log10(raw))
    base = 10 ** exp
    for mult in (1, 2, 2.5, 5, 10):
        step = mult * base
        if step * ticks >= maximum:
            break
    step = max(step, 1.0)
    return step * ticks, step


def sparkline(values: Sequence[float], width: int = 120, height: int = 36, tone: str = "c0") -> str:
    vals = [float(v) for v in values] or [0.0]
    if len(vals) == 1:
        vals = vals * 2
    hi, lo = max(vals), min(vals)
    span = (hi - lo) or 1.0
    pad = 3
    step = (width - pad * 2) / (len(vals) - 1)
    pts = []
    for i, v in enumerate(vals):
        x = pad + i * step
        y = pad + (height - pad * 2) * (1 - (v - lo) / span) if hi != lo else height / 2
        pts.append((x, y))
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f"{pts[0][0]:.1f},{height} " + line + f" {pts[-1][0]:.1f},{height}"
    lx, ly = pts[-1]
    return (
        f'<svg class="spark {esc(tone)}" viewBox="0 0 {width} {height}" role="img" aria-hidden="true" '
        f'preserveAspectRatio="none">'
        f'<polygon class="spark-area" points="{area}"/>'
        f'<polyline class="spark-line" points="{line}" fill="none"/>'
        f'<circle class="spark-dot" cx="{lx:.1f}" cy="{ly:.1f}" r="2.6"/></svg>'
    )


def bar_chart(
    labels: Sequence[str],
    full_labels: Sequence[str],
    series: Sequence[Tuple[str, Sequence[float]]],
    *,
    width: int = 760,
    height: int = 270,
    unit: str = "",
    stacked: bool = True,
    empty_text: str = "Данных за этот период пока нет",
    title: str = "",
    hrefs: Optional[Sequence[str]] = None,
) -> str:
    """Столбчатая диаграмма. series — [(название, значения)], цвета c0, c1, … по порядку."""
    n = len(labels)
    series = [(name, [float(v) for v in vals]) for name, vals in series]
    totals = [sum(s[1][i] for s in series) if stacked else max((s[1][i] for s in series), default=0)
              for i in range(n)]
    if n == 0 or max(totals, default=0) <= 0:
        return f'<div class="chart-empty">{esc(empty_text)}</div>'

    top, step = nice_ceiling(max(totals))
    left, right, up, down = 46, 10, 12, 30
    plot_w, plot_h = width - left - right, height - up - down
    slot = plot_w / n
    bar_w = max(2.0, min(34.0, slot * 0.68))
    parts: List[str] = []
    parts.append(
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{esc(title or "График")}" '
        f'data-unit="{esc(unit)}">'
    )
    # сетка и шкала
    ticks = int(round(top / step))
    for t in range(ticks + 1):
        val = step * t
        y = up + plot_h - plot_h * (val / top)
        parts.append(f'<line class="gl" x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(f'<text class="axis" x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{esc(fmt_num(val))}</text>')
    # столбцы
    label_every = max(1, math.ceil(n / 14))
    for i in range(n):
        cx = left + slot * i + slot / 2
        x = cx - bar_w / 2
        base = up + plot_h
        parts.append('<g class="col">')
        if stacked:
            for si, (_name, vals) in enumerate(series):
                v = vals[i]
                if v <= 0:
                    continue
                h = plot_h * (v / top)
                base -= h
                parts.append(
                    f'<rect class="bar c{si % PALETTE_SIZE}" x="{x:.1f}" y="{base:.1f}" '
                    f'width="{bar_w:.1f}" height="{h:.1f}" rx="2.5"/>'
                )
        else:
            sub_w = bar_w / max(1, len(series))
            for si, (_name, vals) in enumerate(series):
                v = vals[i]
                if v <= 0:
                    continue
                h = plot_h * (v / top)
                parts.append(
                    f'<rect class="bar c{si % PALETTE_SIZE}" x="{x + si * sub_w:.1f}" y="{up + plot_h - h:.1f}" '
                    f'width="{max(2.0, sub_w - 1):.1f}" height="{h:.1f}" rx="2"/>'
                )
        tip_lines = [str(full_labels[i] if i < len(full_labels) else labels[i])]
        for name, vals in series:
            if vals[i] > 0 or len(series) == 1:
                tip_lines.append(f"{name}: {fmt_num(vals[i])}{(' ' + unit) if unit else ''}")
        if len(series) > 1 and stacked:
            tip_lines.append(f"Всего: {fmt_num(totals[i])}")
        link_attr = f' data-href="{esc(hrefs[i])}"' if hrefs and i < len(hrefs) and hrefs[i] else ""
        if link_attr:
            tip_lines.append("Нажми — подробности ›")
        parts.append(
            f'<rect class="hit{" clickable" if link_attr else ""}" x="{left + slot * i:.1f}" y="{up}" width="{slot:.1f}" height="{plot_h}" '
            f'data-tip="{esc("|".join(tip_lines))}"{link_attr}/>'
        )
        if i % label_every == 0 or i == n - 1:
            parts.append(f'<text class="axis x" x="{cx:.1f}" y="{height - 9}" text-anchor="middle">{esc(labels[i])}</text>')
        parts.append("</g>")
    parts.append("</svg>")
    return "".join(parts)


def legend(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return ""
    items = "".join(
        f'<span class="lg"><i class="dot c{i % PALETTE_SIZE}"></i>{esc(n)}</span>' for i, n in enumerate(names)
    )
    return f'<div class="legend">{items}</div>'


def meter(value: float, maximum: float, tone: str = "c0") -> str:
    pct = 0.0 if maximum <= 0 else max(0.0, min(100.0, value / maximum * 100.0))
    return (
        f'<svg class="meter {esc(tone)}" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'
        f'<rect class="meter-bg" width="100" height="6" rx="3"/>'
        f'<rect class="meter-fill" width="{pct:.1f}" height="6" rx="3"/></svg>'
    )


def hbars(items: Sequence[Tuple[str, float]], *, empty: str = "Нет данных", limit: int = 8,
          total: Optional[float] = None) -> str:
    items = [(k, float(v)) for k, v in items if float(v) > 0][:limit]
    if not items:
        return f'<div class="chart-empty small">{esc(empty)}</div>'
    maximum = max(v for _k, v in items)
    grand = total if total is not None else sum(v for _k, v in items)
    rows = []
    for i, (label, val) in enumerate(items):
        pct = (val / grand * 100.0) if grand else 0.0
        rows.append(
            f'<div class="hrow"><span class="hl" title="{esc(label)}">{esc(label)}</span>'
            f'{meter(val, maximum, "c" + str(i % PALETTE_SIZE))}'
            f'<span class="hv">{esc(fmt_num(val))}<small>{pct:.0f}%</small></span></div>'
        )
    return f'<div class="hbars">{"".join(rows)}</div>'


def donut(items: Sequence[Tuple[str, float]], *, size: int = 150, center_label: str = "") -> str:
    items = [(k, float(v)) for k, v in items if float(v) > 0]
    total = sum(v for _k, v in items)
    if total <= 0:
        return '<div class="chart-empty small">Нет данных</div>'
    r, stroke = 52.0, 18.0
    circ = 2 * math.pi * r
    offset = 0.0
    segs = []
    for i, (label, val) in enumerate(items):
        frac = val / total
        seg = max(0.0, frac * circ - 1.5)
        segs.append(
            f'<circle class="dseg c{i % PALETTE_SIZE}" cx="70" cy="70" r="{r}" fill="none" '
            f'stroke-width="{stroke}" stroke-dasharray="{seg:.2f} {circ - seg:.2f}" '
            f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 70 70)" '
            f'data-tip="{esc(label)}|{esc(fmt_num(val))} · {frac * 100:.0f}%"/>'
        )
        offset += frac * circ
    legend_items = "".join(
        f'<li><i class="dot c{i % PALETTE_SIZE}"></i><span>{esc(k)}</span><b>{esc(fmt_num(v))}</b></li>'
        for i, (k, v) in enumerate(items)
    )
    return (
        f'<div class="donut-wrap"><svg class="donut" viewBox="0 0 140 140" width="{size}" height="{size}" role="img">'
        f'<circle class="donut-bg" cx="70" cy="70" r="{r}" fill="none" stroke-width="{stroke}"/>'
        f'{"".join(segs)}'
        f'<text class="donut-total" x="70" y="68" text-anchor="middle">{esc(fmt_num(total))}</text>'
        f'<text class="donut-cap" x="70" y="84" text-anchor="middle">{esc(center_label)}</text></svg>'
        f'<ul class="donut-legend">{legend_items}</ul></div>'
    )


def heatmap(matrix: Sequence[Sequence[float]], row_labels: Sequence[str], *, unit: str = "скач.") -> str:
    """Тепловая карта «день недели × час». Цвет — класс h0..h5 по доле от максимума."""
    peak = max((v for row in matrix for v in row), default=0)
    if peak <= 0:
        return '<div class="chart-empty">Пока нет данных об активности</div>'
    cw, ch, left, top = 26, 26, 34, 20
    width, height = left + 24 * cw + 6, top + len(matrix) * ch + 6
    parts = [f'<svg class="heat" viewBox="0 0 {width} {height}" role="img" aria-label="Активность по часам и дням недели">']
    for h in range(0, 24, 3):
        parts.append(f'<text class="axis" x="{left + h * cw + cw / 2:.0f}" y="12" text-anchor="middle">{h:02d}</text>')
    for r, row in enumerate(matrix):
        y = top + r * ch
        parts.append(f'<text class="axis" x="{left - 8}" y="{y + ch / 2 + 4:.0f}" text-anchor="end">{esc(row_labels[r])}</text>')
        for h, v in enumerate(row):
            lvl = 0 if v <= 0 else min(5, 1 + int(v / peak * 4.999))
            tip = f"{row_labels[r]}, {h:02d}:00–{(h + 1) % 24:02d}:00|{fmt_num(v)} {unit}"
            parts.append(f'<rect class="cell h{lvl}" x="{left + h * cw + 1}" y="{y + 1}" width="{cw - 2}" height="{ch - 2}" rx="5" data-tip="{esc(tip)}"/>')
    parts.append("</svg>")
    return "".join(parts)
