"""What every picture the bot posts is drawn with. A picture is the bot's icon
opened up: a calendar page with a colored header and two binder rings, and
inside it the abacus tray, where a small count is a row of beads on a rod.

It is written as SVG and turned into a PNG by resvg: one small wheel and no
browser, so it runs inside a Lambda. Sizes are in units of a 640-wide page.

The game specs import this for their drawings, and most of what reads the specs
never draws, so resvg and fontTools are imported where they are used.
"""
import base64
import re
import unicodedata
from functools import lru_cache
from html import escape
from itertools import groupby, zip_longest
from pathlib import Path
from typing import Callable, NamedTuple

WIDTH, SCALE = 640, 2
SHOWN = 600, 350                  # the most of a lone image Discord's desktop client shows
LONGEST = 8000                    # px; past this a side is drawn at less than SCALE
LEFT = 36                         # a lone tray's inside edge
RING, BAND, EDGE = 12, 62, 16     # how far the rings stand up, the header, the frame
TOP = RING + BAND + EDGE + 14     # a lone tray's first line starts here

INK, TRAY, ROD, TRACK = '#0E2230', '#17323F', '#3F5A69', '#274656'
TEXT, MUTED = '#F4F8F9', '#9DB4BF'
GOLD, SILVER, BRONZE = '#FFD700', '#C9D5DB', '#D88E52'
TEAL, STEEL = '#2DD4BF', '#5C7C8C'
RED, ORANGE, YELLOW, GREEN = '#E4534F', '#EE8A3C', '#F0C541', '#57B560'
BLUE, PURPLE, GREY = '#4B9BE6', '#A06CD5', '#A3B1B8'
LIPS = {GOLD: '#D1A200', TEAL: '#1A9C8E', SILVER: '#93A6B0', BRONZE: '#A3632D', STEEL: '#435E6C'}
MEDAL = {1: GOLD, 2: SILVER, 3: BRONZE}

FONTS = Path(__file__).parent / 'fonts'
RUBIK = {weight: str(FONTS / f'Rubik-{weight}.ttf') for weight in (400, 500, 600, 700)}
TWEMOJI = str(FONTS / 'Twemoji.ttf')
SPARE = str(FONTS / 'DejaVuSans-Bold.ttf')    # what Rubik lacks: people put anything in a name

# A character with all that belongs to it. Most stand alone, but a flag is a pair,
# and an emoji can take a skin tone, a key's frame or the mark that asks for color,
# or have more joined on.
CLUSTER = re.compile('(?:[\U0001f1e6-\U0001f1ff]{2}|[^\ufe0e\ufe0f\u200d])'
                     '(?:[\ufe0f\u20e3\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]'
                     '|\u200d[\u2190-\U0001faff])*')
KEY = '\u20e3'                      # the frame that makes an emoji of a digit
ANCHORS = {'start': 0, 'middle': 0.5, 'end': 1}


# --- Text ---------------------------------------------------------------------

@lru_cache(maxsize=None)
def _widths(path):
    """{character: how wide it is in text of size 1}, for all a font can draw."""
    from fontTools.ttLib import TTFont
    font = TTFont(path, lazy=True)
    advances, em = font['hmtx'], font['head'].unitsPerEm
    return {chr(code): advances[glyph][0] / em for code, glyph in font.getBestCmap().items()}


def _any_font_has(c):
    return c >= ' ' and any(c in _widths(path) for path in (RUBIK[500], TWEMOJI, SPARE))


@lru_cache(maxsize=1024)
def drawable(s):
    """The text as it can be drawn: a letter no font here has gives way to its
    plain form, 𝓐 to A, and what has none is left out rather than drawn as a box."""
    plain = (c if _any_font_has(c) else unicodedata.normalize('NFKC', c) for c in s)
    return ''.join(c for part in plain for c in part if _any_font_has(c))


def _is_emoji(cluster):
    """Whether it comes from the emoji font: what Rubik lacks, or a digit in a key."""
    return (_widths(TWEMOJI).keys() >= set(cluster)
            and (cluster[0] not in _widths(RUBIK[500]) or KEY in cluster))


def _width(words, weight):
    """Words as resvg draws them: in the spare font if it has all of them and
    Rubik does not, and otherwise with only what is missing from it."""
    rubik, spare, chars = _widths(RUBIK[weight]), _widths(SPARE), set(words)
    first = spare if chars <= spare.keys() and not chars <= rubik.keys() else rubik
    return sum(first.get(c, spare.get(c, 0)) for c in words)


@lru_cache(maxsize=4096)
def _pieces(s, weight):
    """The text as it is drawn, its emoji apart from its words: [(piece, its font,
    how wide it is in text of size 1)].

    Left to find the emoji of a line itself, resvg draws a box for it unless both
    fonts make as many glyphs of that line, and an emoji of two characters or an
    'fi' in the words, which Rubik draws as one, is enough to put that out."""
    pieces, clusters = [], CLUSTER.findall(' '.join(drawable(s).split()))
    for is_emoji, run in groupby(clusters, _is_emoji):
        run = [*run]
        if is_emoji:
            pieces.append((''.join(run), 'Twemoji Mozilla', len(run)))
        else:
            words = ''.join(cluster[0] for cluster in run)
            pieces.append((words, 'Rubik', _width(words, weight)))
    return pieces


def measure(s, size, weight=500):
    return sum(width for _, _, width in _pieces(str(s), weight)) * size


def fit(s, size, room, weight=500):
    """The text, or as much of it as fits the room with an ellipsis."""
    if measure(s, size, weight) <= room + 0.01:
        return s
    while s and measure(s.rstrip(' ,') + '…', size, weight) > room:
        s = s[:-1]
    return s.rstrip(' ,') + '…'


def text(x, y, s, size=18, weight=500, fill=TEXT, anchor='start', opacity=1):
    """y is the middle of the capitals, so text lines up with what it sits by."""
    pieces, out = _pieces(str(s), weight), ''
    if len(pieces) > 1:
        x, anchor = x - measure(s, size, weight) * ANCHORS[anchor], 'start'
    for piece, font, width in pieces:
        out += (f'<text x="{x:.1f}" y="{y + size * 0.35:.1f}" font-family="{font}" '
                f'font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}" '
                f'opacity="{opacity}" xml:space="preserve">{escape(piece)}</text>')
        x += width * size
    return out


def shrunk(x, y, s, size, room, weight=600, fill=TEXT, anchor='start', least=0.8):
    """Text down to `least` of its size if it takes that to fit the room, and
    cut only then."""
    size = max(size * least, min(size, size * room / max(measure(s, size, weight), 1)))
    return text(x, y, fit(s, size, room, weight), size, weight, fill, anchor)


def emoji(x, y, char, size=22):
    """Centered on x, y."""
    return (f'<text x="{x:.1f}" y="{y + size * 0.36:.1f}" font-family="Twemoji Mozilla" '
            f'font-size="{size}" text-anchor="middle">{escape(char)}</text>')


def flame(right, y, n, size=18):
    """A live streak, '🔥12', ending at `right`. Two pieces of text: resvg takes
    a whole run from the emoji font when that font covers it, and its digits are
    blank."""
    return (text(right, y, n, size, 700, anchor='end')
            + emoji(right - measure(n, size, 700) - size * 0.55, y - 1, '🔥', size))


# --- Shapes -------------------------------------------------------------------

def rect(x, y, w, h, fill, r=0, opacity=1):
    return (f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(w, 0):.1f}" height="{h:.1f}" rx="{r}" '
            f'fill="{fill}" opacity="{opacity}"/>')


def line(x1, y1, x2, y2, stroke=ROD, width=1.0):
    return (f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="{width}"/>')


def bead(cx, cy, w, h, color):
    """An abacus bead: a rounded block with the icon's darker lip under it."""
    r = min(w, h) * 0.36
    return (rect(cx - w / 2, cy - h / 2, w, h, LIPS[color], r)
            + rect(cx - w / 2, cy - h / 2, w, h * 0.84, color, r))


def mix(a, b, part):
    """The color `part` of the way from a to b."""
    pairs = zip((int(a[i:i + 2], 16) for i in (1, 3, 5)), (int(b[i:i + 2], 16) for i in (1, 3, 5)))
    return '#' + ''.join(f'{round(p + (q - p) * min(max(part, 0), 1)):02x}' for p, q in pairs)


def rod(x1, x2, y):
    return line(x1, y, x2, y, ROD, 2.5)


def bar(x, y, w, color, h=12, track=None):
    """Grows from the left; the track shows the whole it is a share of."""
    out = rect(x, y - h / 2, track, h, TRACK, 4) if track else ''
    if w <= 0:
        return out
    w = max(w, 4)
    if track:
        return out + rect(x, y - h / 2, w, h, color, 4)
    return (f'<path d="M{x:.1f} {y - h / 2:.1f}h{w - 4:.1f}a4 4 0 0 1 4 4v{h - 8}a4 4 0 0 1 -4 4'
            f'h-{w - 4:.1f}z" fill="{color}"/>')


def split_bar(x0, x1, cy, parts, h=14):
    """One bar in parts, [(how many, color)]."""
    parts = [(n, color) for n, color in parts if n]
    unit, out, x = (x1 - x0 - 2 * (len(parts) - 1)) / sum(n for n, _ in parts), '', x0
    for n, color in parts:
        out += rect(x, cy - h / 2, n * unit, h, color, 3.5)
        x += n * unit + 2
    return out


# --- Players ------------------------------------------------------------------

def face(uid, cx, cy, r=17, ring=None):
    """A player's picture in a circle, with a colored ring when it's special."""
    out = f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r + 3}" fill="{ring}"/>' if ring else ''
    put = f'translate({cx - r:.1f} {cy - r:.1f}) scale({r / 50:.3f})'
    return f'{out}<use href="#face-{uid}" transform="{put}"/>'


def faces(uids, right, cy, r=15):
    """Up to three overlapping pictures, the first in front, ending at `right`."""
    shown = uids[:3]
    return ''.join(face(uid, right - r - (len(shown) - 1 - i) * r * 1.25, cy, r, INK)
                   for i, uid in reversed(list(enumerate(shown))))


def place_mark(cx, cy, place):
    """A medal bead for the podium, a plain number below it."""
    if place in MEDAL:
        return (bead(cx, cy, 24, 28, MEDAL[place])
                + text(cx, cy - 1.5, place, 16, 700, INK, 'middle'))
    return text(cx, cy, place, 16, 500, MUTED, 'middle')


# --- The page -----------------------------------------------------------------

class Drawing(NamedTuple):
    """A page before anybody's picture is in it: `body` refers to a player's as
    #face-<user id>, and png() supplies them."""
    width: float
    height: float
    body: str

    @property
    def players(self):
        return set(re.findall(r'#face-(\d+)', self.body))


def narrowest(title, tag, streak=0):
    """The least a page can be across with this header on it."""
    lit = 46 + measure(streak, 23, 700) if streak else 0
    return 2 * (LEFT - 8) + measure(title, 28, 700) + lit + 28 + measure(tag, 17, 600)


def heading(x0, x1, y, title, tag='', streak=0):
    """A header's title from x0, with the server's streak lit beside it, and its
    tag ending at x1."""
    out = text(x0, y, title, 28, 700, INK)
    if streak:
        x = x0 + measure(title, 28, 700) + 30
        out += emoji(x, y - 1, '🔥', 25) + text(x + 16, y, streak, 23, 700, INK)
    return out + (text(x1, y + 1, tag, 17, 600, INK, 'end', 0.72) if tag else '')


def page(title, tag, body, width, height, frames, band=GOLD, streak=0):
    """The whole picture: the header and the trays' frames, [(x, y, w, h)], with
    the body drawn over them."""
    y, across = RING + BAND, width - 22
    top = f'M0 {y}V{RING + 22}a22 22 0 0 1 22 -22H{across}a22 22 0 0 1 22 22V{y}z'
    rest = f'M0 {y}V{height - 22}a22 22 0 0 0 22 22H{across}a22 22 0 0 0 22 -22V{y}z'
    out = f'<path d="{top}" fill="{band}"/><path d="{rest}" fill="{INK}"/>'
    out += ''.join(rect(*frame, TRAY, 14) for frame in frames)
    middle, apart = width / 2, min(width / 4, 154)
    out += ''.join(rect(x - 5.5, 0, 11, 28, INK, 5.5) for x in (middle - apart, middle + apart))
    out += heading(LEFT - 8, width - LEFT + 8, RING + BAND / 2 + 2, title, tag, streak)
    return Drawing(width, height, out + body)


def card(title, tag, body, height, band=GOLD, width=WIDTH, streak=0):
    """A page with a single tray, `height` tall inside. The body draws from TOP
    down."""
    total, y = TOP + height + EDGE + 14, RING + BAND + EDGE
    frame = EDGE, y, width - 2 * EDGE, total - y - EDGE
    return page(title, tag, body, width, total, [frame], band, streak)


# --- Pages of trays -------------------------------------------------------------

GAP, PAD, GUTTER = 12, 16, 38     # between trays, inside one, between two pages side by side
HEAD = 28                         # from a tray's name to its first row


class Tray(NamedTuple):
    """One stat's place on a page of them."""
    draw: Callable        # (x, y, width) -> SVG, from the tray's inside corner
    height: float         # what it takes inside
    part: float = 1       # its share of the row it is in, against the others'


def tray_name(label, x, y):
    return text(x, y + 6, label, 16, 600)


def column_name(x, y, label):
    """Over a column of numbers that ends at x."""
    return text(x, y + 6, label, 13, 600, MUTED, 'end')


def _stack(rows, heights, x, y, width):
    """(drawing, frames, bottom) of rows of trays, down from the corner (x, y)."""
    body, frames = '', []
    for row, height in zip(rows, heights):
        left, room = x, width - GAP * (len(row) - 1)
        for tray in row:
            w = room * tray.part / sum(t.part for t in row)
            frames.append((left, y, w, height + 2 * PAD))
            body += tray.draw(left + PAD, y + PAD, w - 2 * PAD)
            left += w + GAP
        y += height + 2 * PAD + GAP
    return body, frames, y - GAP


def _filled(rows):
    """The trays there is anything for (the others are None), in the rows left
    with one."""
    return [kept for row in rows if (kept := [tray for tray in row if tray])]


def trays(title, tag, rows, width, band=GOLD, streak=0):
    """A page of trays, in rows."""
    rows = _filled(rows)
    body, frames, bottom = _stack(rows, [max(t.height for t in row) for row in rows],
                                  EDGE, RING + BAND + EDGE, width - 2 * EDGE)
    return page(title, tag, body, width, bottom + EDGE, frames, band, streak)


def facing(left, right, width, streak=0):
    """Two pages in one, either side of a divider, each (title, tag, rows of
    trays). Rows across from each other are as tall."""
    top, half = RING + BAND + EDGE, (width - 2 * EDGE - GUTTER) / 2
    middle, second = width / 2, EDGE + half + GUTTER
    (title, tag, rows), (title2, tag2, rows2) = left, right
    rows, rows2 = _filled(rows), _filled(rows2)
    heights = [max(tray.height for row in across for tray in row)
               for across in zip_longest(rows, rows2, fillvalue=())]
    body, frames, bottom = _stack(rows, heights, EDGE, top, half)
    body2, frames2, bottom2 = _stack(rows2, heights, second, top, half)
    bottom, y = max(bottom, bottom2), RING + BAND / 2 + 2
    body += (body2 + heading(LEFT - 8, EDGE + half - 12, y, title, tag, streak)
             + heading(second + 12, width - LEFT + 8, y, title2, tag2)
             + line(middle, RING, middle, RING + BAND, INK, 3)
             + line(middle, top, middle, bottom, STEEL, 3))
    return page('', '', body, width, bottom + EDGE, frames + frames2)


# --- The image ------------------------------------------------------------------

def _face_def(uid, picture):
    if picture:
        data = base64.b64encode(picture).decode()
        inside = f'<image width="100" height="100" href="data:image/png;base64,{data}"/>'
    else:
        inside = f'<rect width="100" height="100" fill="{STEEL}"/>'
    return f'<g id="face-{uid}" clip-path="url(#disc)">{inside}</g>'


def png(drawing, pictures):
    """The finished image. pictures: {user id: the bytes of their picture}; a
    player missing from it is drawn as a plain disc.

    Discord scales an image to what it shows, so a small page would come out
    larger than a full one. Clear space beside it keeps every page to one size."""
    import resvg_py
    defs = ''.join(_face_def(uid, pictures.get(uid)) for uid in sorted(drawing.players))
    small = drawing.height / SHOWN[1] < WIDTH / SHOWN[0]
    width = max(drawing.width, WIDTH) if small else drawing.width
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" '
           f'width="{width:.0f}" height="{drawing.height:.0f}">'
           f'<defs><clipPath id="disc"><circle cx="50" cy="50" r="50"/></clipPath>{defs}</defs>'
           f'{drawing.body}</svg>')
    zoom = min(SCALE, LONGEST / max(width, drawing.height))
    return bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=zoom, skip_system_fonts=True,
                                       font_files=[*RUBIK.values(), TWEMOJI, SPARE]))
