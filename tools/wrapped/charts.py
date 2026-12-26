"""The deck's charts, as strings of SVG on the dark surface.

Thin marks with a rounded data end, hairline grids, text only ever in the text
inks, and color by job: blue is the player, gray the rest of the field, orange
the rival, gold a win, and blue <-> red with a gray midpoint says who leads. No
chart has a key or a subtitle: the labels on its marks have to be enough. The
colors are validated for this surface (contrast and color blindness), so change
them as a set or not at all.
"""
import math
import textwrap
from datetime import datetime
from html import escape

SURFACE, PLANE = '#191919', '#0b0b0b'
INK, INK_2, GRID, AXIS = '#efefef', '#9c9c9c', '#303030', '#474747'
YOU, RIVAL, CROWN = '#338ced', '#e76624', '#d28e05'
CROWN_FILL = '#3a2b0b'    # behind text that says something was won
CONTEXT, EMPTY = '#5c5c5c', '#242424'
MIDPOINT, YOU_LEAD, THEY_LEAD = '#383838', '#519ced', '#eb6263'
RAMP = ('#0f4a96', '#1757ac', '#1b64be', '#2370cd', '#257de0', '#338ced', '#519ced',
        '#6aabf1', '#84b9f3')
FONT = "-apple-system, system-ui, sans-serif"
MONTHS = 'JFMAMJJASOND'
TABULAR = 'style="font-variant-numeric:tabular-nums"'


def svg(width, height, parts):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height:.1f}" '
            f'viewBox="0 0 {width} {height:.1f}" font-family="{FONT}">{"".join(parts)}</svg>')


def text(x, y, s, size=10, fill=INK_2, anchor='start', weight=400, extra=''):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}" font-weight="{weight}" {extra}>{escape(str(s))}</text>')


def rule(x1, x2, y, color=GRID, extra='stroke-width="1"'):
    return (f'<line x1="{x1:.1f}" x2="{x2:.1f}" y1="{y:.1f}" y2="{y:.1f}" '
            f'stroke="{color}" {extra}/>')


def line(points, color, width=2):
    return (f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in points)}" fill="none" '
            f'stroke="{color}" stroke-width="{width}" stroke-linejoin="round" '
            f'stroke-linecap="round"/>')


def rect(x, y, w, h, fill, r=2):
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'rx="{r}" fill="{fill}"/>')


def number(v):
    return f'{v:,.0f}' if float(v).is_integer() else f'{v:g}'


def nice_step(span, count, clock=False):
    """The smallest round step that covers `span` in at most `count` of them;
    on a clock, a round number of seconds or minutes."""
    if clock:
        return next((s for s in (15, 30, 60, 120, 300, 600, 900, 1800) if span / s <= count), 3600)
    if span <= 0:
        return 1
    unit = 10 ** math.floor(math.log10(span / count))
    return next(m * unit for m in (1, 2, 2.5, 5, 10) if span / (m * unit) <= count * 1.0001)


def ticks(lo, hi, count=4, clock=False, whole=False):
    """whole: no ticks between one whole number and the next."""
    step = nice_step(hi - lo, count, clock)
    step = max(1, math.ceil(step)) if whole else step
    return [k * step for k in range(math.ceil(lo / step - 1e-9), math.floor(hi / step + 1e-9) + 1)]


def month_starts(days):
    """[(index, initial)] for the first day shown and each month after it."""
    dates = [datetime.strptime(d, '%Y-%m-%d') for d in days]
    return [(i, MONTHS[d.month - 1]) for i, d in enumerate(dates) if d.day == 1 or not i]


def year_lines(days, series, width, height, fmt=number, ref=None, dots=(), low_is_best=False,
               clock=False, pad_right=96, solo_dots=False):
    """Lines over the year, each named at its end.

    series  [(label at the end, values by day with None for a gap, color)],
            the player's first, drawn on top
    ref     (value, label): a dashed line across, for the server's average
    dots    [(day index, value)]: the single results behind the line, or with
            solo_dots the chart's only marks
    """
    values = [v for _, vs, _ in series for v in vs if v is not None] + [v for _, v in dots]
    values += [ref[0]] if ref else []
    lo, hi = min(values), max(values)
    if lo == hi:
        lo, hi = lo - 1, hi + 1
    marks = ticks(lo, hi, 4, clock, whole=all(float(v).is_integer() for _, v in dots))
    lo, hi = min([lo, *marks]), max([hi, *marks])
    left, top, bottom = max(38, 8 + 6 * max(len(fmt(t)) for t in marks)), 10, 20
    plot_w, plot_h = width - left - pad_right, height - top - bottom

    def X(i):
        return left + plot_w * i / max(len(days) - 1, 1)

    def Y(v):
        up = (v - lo) / (hi - lo)
        return top + plot_h * (up if low_is_best else 1 - up)

    out = []
    for t in marks:
        out += [rule(left, left + plot_w, Y(t)),
                text(left - 6, Y(t) + 3.5, fmt(t), anchor='end', extra=TABULAR)]
    starts = month_starts(days)
    for k, (i, initial) in enumerate(starts):
        # A first month cut short leaves no room for its initial.
        if k or len(starts) < 2 or X(starts[1][0]) - X(i) > 10:
            out.append(text(X(i), height - 5, initial))
    size, fill = (4, YOU) if solo_dots else (2.2, CONTEXT)
    out += [f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="{size}" fill="{fill}" '
            f'fill-opacity="{1 if solo_dots else .55}"/>' for i, v in dots]
    labels = []
    if ref:
        out.append(rule(left, left + plot_w, Y(ref[0]), INK_2,
                        'stroke-width="1.5" stroke-dasharray="6 4"'))
        labels.append((Y(ref[0]), left + plot_w, ref[1], False))
    for k, (label, vs, color) in reversed(list(enumerate(series))):
        run = []
        for i, v in [*enumerate(vs), (len(vs), None)]:
            if v is not None:
                run.append((X(i), Y(v)))
            elif run:
                out.append(line(run, color))
                end, run = run[-1], []
        out.append(f'<circle cx="{end[0]:.1f}" cy="{end[1]:.1f}" r="4" fill="{color}" '
                   f'stroke="{SURFACE}" stroke-width="2"/>')
        labels.append((end[1], end[0], label, k == 0))
    # Names that would collide spread apart, each tied to its line's end.
    below = -99
    for y, x, label, strong in sorted(labels):
        at = max(y, below + 13)
        below = at
        if at - y > 1.5:
            out.append(line([(x + 5, y), (left + plot_w + 5, at)], AXIS, 1))
        out.append(text(left + plot_w + 8, at + 3.5, label, 10.5, INK if strong else INK_2,
                        weight=600 if strong else 400))
    return svg(width, height, out)


def columns(labels, values, width, height, fmt=number, empty_top=1):
    """Vertical bars, the tallest in blue with its value on top. empty_top:
    where the axis ends when every value is 0 (100 for a percentage)."""
    left, top, bottom = 34, 16, 18
    plot_w, plot_h = width - left - 4, height - top - bottom
    best = max(range(len(values)), key=lambda i: values[i])
    marks = ticks(0, values[best] or empty_top, 3 if plot_h >= 50 else 1,
                  whole=all(float(v).is_integer() for v in values))
    hi = max(values[best], marks[-1]) or 1
    out = []
    for t in marks:
        y = top + plot_h * (1 - t / hi)
        out += [rule(left, left + plot_w, y, GRID if t else AXIS),
                text(left - 6, y + 3.5, fmt(t), anchor='end', extra=TABULAR)]
    band = plot_w / len(values)
    w = min(24, band * .62)
    for i, (label, v) in enumerate(zip(labels, values)):
        x, h = left + band * i + (band - w) / 2, plot_h * v / hi
        y = top + plot_h - h
        if h:
            r = min(4, h)
            out.append(f'<path d="M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} '
                       f'H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z" '
                       f'fill="{YOU if i == best else CONTEXT}"/>')
        out.append(text(x + w / 2, height - 4, label, anchor='middle'))
        if i == best and v:
            out.append(text(x + w / 2, y - 4, fmt(v), 10.5, INK, 'middle', 600))
    return svg(width, height, out)


def bars(rows, width, row_h, label_w):
    """Horizontal bars with the count at the tip: rows of (label, value, color)."""
    most = max((v for _, v, _ in rows), default=0) or 1
    out, h = [], min(12, row_h - 5)
    for i, (label, v, color) in enumerate(rows):
        y, w = i * row_h + (row_h - h) / 2, (width - label_w - 34) * v / most
        out.append(text(label_w - 8, y + h / 2 + 4, label, 11,
                        INK_2 if color == CONTEXT else INK, 'end'))
        if w:
            r = min(4, w, h / 2)
            out.append(f'<path d="M{label_w},{y:.1f} H{label_w + w - r:.1f} Q{label_w + w:.1f},{y:.1f} '
                       f'{label_w + w:.1f},{y + r:.1f} V{y + h - r:.1f} Q{label_w + w:.1f},{y + h:.1f} '
                       f'{label_w + w - r:.1f},{y + h:.1f} H{label_w} Z" fill="{color}"/>')
        out.append(text(label_w + w + 6, y + h / 2 + 4, v, 11, INK, weight=600, extra=TABULAR))
    return svg(width, row_h * len(rows), out)


def record_bar(won, lost, tied, width, height=8):
    """Won, tied and lost as one thin bar."""
    parts = [(v, c) for v, c in ((won, YOU), (tied, AXIS), (lost, RIVAL)) if v]
    usable, x, out = width - 2 * (len(parts) - 1), 0, []
    for v, color in parts:
        w = usable * v / (won + lost + tied)
        out.append(rect(x, 0, w, height, color, height / 2))
        x += w + 2
    return svg(width, height, out)


def lead_line(values, width, height):
    """A running head-to-head lead: blue where the player is ahead, orange
    where the rival is, and the final lead at the end."""
    lo, hi = min(0, *values), max(0, *values)
    span = (hi - lo) or 1
    plot_w = width - 40

    def Y(v):
        return 4 + (height - 8) * (hi - v) / span

    points = [(4 + plot_w * i / max(len(values) - 1, 1), Y(v)) for i, v in enumerate(values)]
    out = []
    for side, color in ((max, YOU), (min, RIVAL)):
        area = [(x, Y(side(v, 0))) for (x, _), v in zip(points, values)]
        shape = ' '.join(f'{x:.1f},{y:.1f}' for x, y in [(4, Y(0)), *area, (points[-1][0], Y(0))])
        out.append(f'<polygon points="{shape}" fill="{color}" fill-opacity=".22"/>')
    out += [rule(4, 4 + plot_w, Y(0), AXIS), line(points, INK, 1.5),
            text(9 + plot_w, min(max(points[-1][1] + 3.5, 10), height - 1), f'{values[-1]:+d}',
                 10.5, INK, weight=600)]
    return svg(width, height, out)


CALENDAR_CELL = 9    # px; a two-month season would otherwise stand taller than a year


def calendar(days, width):
    """Weeks across, Monday on top: brighter for more results that day, with
    a gold dot on each day won. days: (day, results, won the day)."""
    offset = datetime.strptime(days[0][0], '%Y-%m-%d').weekday()
    weeks, gap, left, top = -(-(offset + len(days)) // 7), 1.6, 22, 14
    cell = min((width - left) / weeks - gap, CALENDAR_CELL)
    most = max(n for _, n, _ in days)
    out = [text(12, top + row * (cell + gap) + cell * .8, initial, 9, anchor='middle')
           for row, initial in ((0, 'M'), (2, 'W'), (4, 'F'), (6, 'S'))]
    named = None
    for i, (day, n, won) in enumerate(days):
        column, row = divmod(offset + i, 7)
        x, y = left + column * (cell + gap), top + row * (cell + gap)
        shade = RAMP[round((len(RAMP) - 1) * (n - 1) / max(most - 1, 1))] if n else EMPTY
        out.append(rect(x, y, cell, cell, shade, 1.5))
        if won:
            out.append(f'<circle cx="{x + cell / 2:.1f}" cy="{y + cell / 2:.1f}" '
                       f'r="{cell * .2:.2f}" fill="{CROWN}"/>')
        month = datetime.strptime(day, '%Y-%m-%d').strftime('%b')
        if row == 0 and month != named:
            out.append(text(x, 10, month, 9.5))
            named = month
    return svg(width, top + 7 * (cell + gap), out)


def blend(a, b, t):
    pair = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (a, b))
    return '#' + ''.join(f'{round(x + (y - x) * t):02x}' for x, y in zip(*pair))


def who_leads(won_share):
    """Gray when level, deepening to blue or red by a 4-to-1 record."""
    pole = YOU_LEAD if won_share > .5 else THEY_LEAD
    return blend(MIDPOINT, pole, min(abs(won_share - .5) / .3, 1))


def ink_on(fill):
    """White or near-black, whichever reads better inside this fill."""
    r, g, b = (int(fill[i:i + 2], 16) / 255 for i in (1, 3, 5))
    light = .2126 * r ** 2.2 + .7152 * g ** 2.2 + .0722 * b ** 2.2
    return PLANE if light > .18 else '#ffffff'


def grid(names, games, records, width, row_h=34, label_w=96):
    """Rivals down, games across: the record in each, filled by who leads.
    games are (emoji, title); records[row][column] is (won, lost, tied), or
    None for too few meetings."""
    w, out = (width - label_w) / len(games), []
    titles = [textwrap.wrap(title, int(w / 5)) for _, title in games]
    top = 24 + 11 * max(map(len, titles))
    for c, ((emoji, _), lines) in enumerate(zip(games, titles)):
        x = label_w + w * (c + .5)
        out.append(text(x, 15, emoji, 14, INK, 'middle'))
        out += [text(x, 28 + 11 * i, part, 9, anchor='middle') for i, part in enumerate(lines)]
    for r, name in enumerate(names):
        y = top + r * row_h
        out.append(text(label_w - 8, y + row_h / 2 + 4, name, 11.5, INK, 'end'))
        for c, rec in enumerate(records[r]):
            decided = rec and rec[0] + rec[1]
            fill = (EMPTY if not rec else who_leads(rec[0] / decided) if decided else MIDPOINT)
            out.append(rect(label_w + w * c + 2, y + 2, w - 4, row_h - 4, fill, 4))
            if rec:
                out.append(text(label_w + w * (c + .5), y + row_h / 2 + 4, f'{rec[0]}–{rec[1]}',
                                11, ink_on(fill), 'middle', 600, TABULAR))
    return svg(width, top + row_h * len(names), out)


def month_bars(values, width, height):
    """A tiny bar per month, for a table cell."""
    most, band = max(values) or 1, min(width / len(values), 8)
    x0 = width - band * len(values)
    return svg(width, height, [rect(x0 + i * band, height - max(1.5, height * v / most), band - 2,
                                    max(1.5, height * v / most), YOU, 1)
                               for i, v in enumerate(values) if v])
