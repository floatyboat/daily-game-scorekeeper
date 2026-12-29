"""A result drawn from the share its player posted, the way the Wordle app draws
a grid: each game's own marks and colors, never a word of the answer.

Every drawing is centered on a point and stays inside 170 by 92. A share is
whatever somebody typed, so a drawing takes only the marks it knows, only as
many as its game has, and gives up (None) on a share without them.
"""
import math
import re

from draw import GOLD, MUTED, ROD, STEEL, TEAL, TEXT, TRACK, bead, emoji, line, rect, text
from history import SPECS

ACROSS, DOWN = 170, 92
SQUARES = {'🟩': '#57B560', '🟨': '#F0C541', '🟧': '#EE8A3C', '🟥': '#E4534F',
           '🟦': '#4B9BE6', '🟪': '#A06CD5', '⬜': '#2B4757', '⬛': '#2B4757'}
WORDLE = {'🟩': '#538D4E', '🟨': '#B59F3B', '⬛': '#3A3A3C', '⬜': '#3A3A3C'}
CONNECTIONS = {'🟨': '#F9DF6D', '🟩': '#A0C35A', '🟦': '#B0C4EF', '🟪': '#BA81C5'}
DOTS = {'⚪': '#E9EFF2', '🟣': '#9C6ADE'}
CATCH = {'🌟', '🦑', '🏮', '🐟', '🫧', '⬛'}
RARITY = ('Miss', 'Common', 'Uncommon', 'Rare', 'Elusive', 'Farflung')


def art(r, cx, cy, size=52):
    """A result (history.Result) drawn off its share, or its game's emoji at
    `size` where there is no share or nothing in it to draw."""
    drawn = DRAWN[r.game](r.share, cx, cy) if r.share and r.game in DRAWN else None
    return drawn or emoji(cx, cy, SPECS[r.game].emoji, size)


# --- What a share is read for ---------------------------------------------------

def rows_of(share, marks, limit):
    """The first `limit` lines made only of these marks."""
    lines = (re.sub(r'[\ufe0f\s]', '', ln) for ln in share.splitlines())
    return [ln for ln in lines if ln and set(ln) <= set(marks)][:limit]


# --- What it is drawn with ------------------------------------------------------

def tiles(rows, colors, cx, cy, size, gap=2.5, r=2.5, blank_rows=0):
    """A grid of colored squares, with the unused rows outlined as the app does."""
    step, total = size + gap, len(rows) + blank_rows
    top, out = cy - (total * step - gap) / 2, ''
    for i, row in enumerate([*rows, *[None] * blank_rows]):
        n = len(row or rows[0])
        x0, y = cx - (n * step - gap) / 2, top + i * step
        for j in range(n):
            x = x0 + j * step
            out += (rect(x, y, size, size, colors[row[j]], r) if row else
                    f'<rect x="{x + .6:.1f}" y="{y + .6:.1f}" width="{size - 1.2}" '
                    f'height="{size - 1.2}" rx="{r}" fill="none" stroke="{ROD}" stroke-width="1.2"/>')
    return out


def one_row(row, cx, cy, size, gap, r):
    """A single line of squares, smaller if that is what it takes to fit."""
    size = min(size, (ACROSS + gap) / len(row) - gap)
    return tiles([row], SQUARES, cx, cy, size, gap, r) if size > 3 else None


def columns(values, ceiling, cx, cy):
    """A short column per round, its value on top."""
    pitch, w, tall = 33, 17, 56
    out, x0, base = '', cx - (len(values) - 1) * pitch / 2, cy + DOWN / 2 - 6
    for i, v in enumerate(values):
        x, h = x0 + i * pitch, min(max(v / ceiling * tall, 3), tall)
        out += rect(x - w / 2, base - h, w, h, GOLD if v >= ceiling else TEAL, 4)
        out += text(x, base - h - 11, v, 13, 600, TEXT, 'middle')
    return out + line(cx - 82, base + .5, cx + 82, base + .5, ROD, 1)


def symbols(chars, cx, cy, per_row, size):
    out, rows = '', [chars[i:i + per_row] for i in range(0, len(chars), per_row)]
    for i, row in enumerate(rows):
        for j, c in enumerate(row):
            out += emoji(cx + (j - (len(row) - 1) / 2) * (size + 2.5),
                         cy + (i - (len(rows) - 1) / 2) * (size + 6), c, size)
    return out


def captioned(char, words, cx, cy):
    """One big mark over a few words, for a result with no grid of its own."""
    return emoji(cx, cy - 10, char, 48) + text(cx, cy + 32, words, 12.5, 500, MUTED, 'middle')


# --- One a game -----------------------------------------------------------------

def _wordle(share, cx, cy):
    rows = [row for row in rows_of(share, WORDLE, 6) if len(row) == 5]
    return tiles(rows, WORDLE, cx, cy, 13, blank_rows=6 - len(rows)) if rows else None


def _connections(share, cx, cy):
    rows = [row for row in rows_of(share, CONNECTIONS, 7) if len(row) == 4]
    return tiles(rows, CONNECTIONS, cx, cy, 19 if len(rows) <= 4 else 11, 3, 4) if rows else None


def _krillion(share, cx, cy):
    catch = rows_of(share, CATCH, 1)
    if not catch:
        return None
    out, step = '', 23.5
    for i, c in enumerate(catch[0][:7]):
        x = cx + (i - (min(len(catch[0]), 7) - 1) / 2) * step
        out += rect(x - 4, cy - 1.5, 8, 3, STEEL, 1.5) if c == '⬛' else emoji(x, cy, c, 21)
    return out


def _maptap(share, cx, cy):
    rounds = [int(n) for n in re.findall(r'(\d{1,3})(?=[^\w\s.,:])', share.split('Final')[0])]
    return columns(rounds[-5:], 100, cx, cy) if len(rounds) >= 5 else None


def _chronophoto(share, cx, cy):
    rounds = [int(n) for n in re.findall(r'Round \d: (\d{1,4})\b', share)][:5]
    return columns(rounds, 1000, cx, cy) if rounds else None


def _perceptle(share, cx, cy):
    rounds = re.search(r'^\W*\d{1,3}(?: +[^\w\s]+ +\d{1,3}){4}$', share, re.M)
    return columns([int(n) for n in re.findall(r'\d+', rounds[0])], 100, cx, cy) if rounds else None


def _sizeitup(share, cx, cy):
    rows = re.findall(r'^([🟥⬜]{5}) (\d{1,3})\b', share, re.M)[:5]
    out = ''
    for i, (squares, value) in enumerate(rows):
        y = cy + (i - (len(rows) - 1) / 2) * 17.5
        for j, c in enumerate(squares):
            color = SQUARES['🟥'] if c == '🟥' else TRACK
            out += rect(cx - 62 + j * 18, y - 7, 15, 14, color, 3)
        out += text(cx + 62, y, value, 15, 600, TEXT, 'end')
    return out or None


def _farflung(share, cx, cy):
    """A stack of beads per place: none for a miss, five for the rarest."""
    rarity = '|'.join(RARITY)
    words = re.search(rf'^(?:{rarity})(?: · (?:{rarity})){{4}}$', share, re.M)
    if not words:
        return None
    out = ''
    for i, word in enumerate(words[0].split(' · ')):
        x, level = cx + (i - 2) * 33, RARITY.index(word)
        out += line(x, cy - 40, x, cy + 40, ROD, 2.5)
        out += ''.join(bead(x, cy + 33 - n * 15.5, 24, 14, GOLD if level == 5 else TEAL)
                       for n in range(level))
    return out


def _chain(share, cx, cy):
    rows = rows_of(share, SQUARES, 1)
    if not rows:
        return None
    return line(cx - 66, cy, cx + 66, cy, STEEL, 4) + one_row(rows[0][:5], cx, cy, 25, 8, 7)


def _eraly(share, cx, cy):
    rows, year = rows_of(share, SQUARES, 1), re.search(r'travelled to ([\w ]{1,12})', share)
    if not rows:
        return None
    return (text(cx, cy - 22, year[1].strip(), 24, 700, TEXT, 'middle') if year else '') + one_row(
        rows[0][:8], cx, cy + 18, 18, 4, 4)


def _squares(share, cx, cy):
    rows = rows_of(share, SQUARES, 1) or re.findall(r'[🟩🟨🟧🟥⬜⬛🟦]{3,}', share)[:1]
    return one_row(rows[0], cx, cy, 24 if len(rows[0]) <= 6 else 18, 5, 5) if rows else None


def _fermi(share, cx, cy):
    rounds = re.findall(r'^\d\d ([↑↓]) ([\d.,]{1,9}×)', share, re.M)[:3]
    out = ''
    for i, (way, off) in enumerate(rounds):
        y, tip = cy + (i - 1) * 27, -6 if way == '↑' else 6
        arrow = f'M{cx - 40} {y - tip}v{2 * tip * .55}M{cx - 46} {y + tip * .2}l6 {tip}l6 {-tip}'
        out += (f'<path d="{arrow}" stroke="{TEAL}" stroke-width="3" fill="none" '
                f'stroke-linecap="round" stroke-linejoin="round"/>')
        out += text(cx + 44, y, off, 20, 600, TEXT, 'end')
    return out or None


def _dots(share, cx, cy):
    """A dot a letter, seven to a row."""
    dots = ''.join(rows_of(share, DOTS, 1))[:28]
    rows = [dots[i:i + 7] for i in range(0, len(dots), 7)]
    return tiles(rows, DOTS, cx, cy, 17, 5, 8.5) if rows else None


def _ticks(share, cx, cy):
    marks = re.search(r'[✅❌]+', share)
    return symbols(marks[0][:15], cx, cy, per_row=5, size=25) if marks else None


def _catfishing(share, cx, cy):
    rows = [ln for ln in share.splitlines() if '🐟' in ln or '🐈' in ln]
    catch = ''.join(c for c in ''.join(rows) if ord(c) > 0x2FFF)
    return symbols(catch[:10], cx, cy, per_row=5, size=24) if catch else None


def _pips(share, cx, cy):
    """The clock is the whole result, so what is left to show is how hard it was."""
    level = re.search(r'Pips #\d+ (\w{1,12})', share)
    return captioned('⏱', level[1], cx, cy) if level else None


def _gerrymandle(share, cx, cy):
    how = re.search(r'Perfect game|Used \d{1,3} hints?', share)
    return captioned('⏱', how[0], cx, cy) if how and re.search(r'\d:\d\d', share) else None


def _enclose(share, cx, cy):
    """How much of the best pen there is, as a ring around the share's own medal."""
    found = re.search(r'([^\w\s])\ufe0f?\s+(\d{1,3})%', share)
    if not found:
        return None
    part, r = min(int(found[2]), 100) / 100, 36

    def ring(color, of_it):
        return (f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" '
                f'stroke-width="10" stroke-dasharray="{of_it * 2 * math.pi * r:.1f} 999" '
                f'transform="rotate(-90 {cx} {cy})"/>')
    return ring(TRACK, 1) + ring(GOLD if part == 1 else TEAL, part) + emoji(cx, cy, found[1], 32)


def _climb(share, cx, cy):
    """Where the climb got to: the line under the height."""
    reached = re.search(r'\d m\b[^\n]*\n[^\w\n]*(\w[^\n]{0,27})', share)
    return captioned('🏔', reached[1], cx, cy) if reached else None


DRAWN = {'wordle': _wordle, 'connections': _connections, 'sports': _connections,
         'krillion': _krillion, 'maptap': _maptap, 'chronophoto': _chronophoto,
         'perceptle': _perceptle, 'sizeitup': _sizeitup, 'farflung': _farflung, 'chainle': _chain,
         'eraly': _eraly, 'dialed_color': _squares, 'dialed_color2': _squares, 'bandle': _squares,
         'biscuit': _squares, 'quizl': _squares, 'fermi': _fermi, 'minutecryptic': _dots,
         'travle': _ticks, 'guesstination': _ticks, 'hintercontinental': _ticks, 'pips': _pips,
         'gerrymandle': _gerrymandle, 'enclose': _enclose, 'targonclimb': _climb,
         'catfishing': _catfishing}
