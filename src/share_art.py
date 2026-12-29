"""The types of drawing a result can get. A game's GameSpec picks one (`art`) and
tells it what to look for in the share its player posted: the game's own marks
and colors, never a word of the answer.

Every drawing is centered on a point and stays inside 170 by 92. A share is
whatever somebody typed, so a drawing takes only the marks it was told of, only
as many as a game has, and gives up (None) on a share without them.
"""
import math
import re
from dataclasses import dataclass

from draw import (BLUE, GREEN, INK, MUTED, ORANGE, PURPLE, RED, ROD, STEEL, TEXT, TRACK, YELLOW,
                  emoji, line, mix, rect, shrunk, text)

ACROSS, DOWN = 170, 92
SQUARES = {'🟩': GREEN, '🟨': YELLOW, '🟧': ORANGE, '🟥': RED, '🟦': BLUE, '🟪': PURPLE,
           '⬜': '#2B4757', '⬛': '#2B4757'}
GROUPS = '#F9DF6D', '#A0C35A', '#B0C4EF', '#BA81C5'    # the easiest first
FIVE_NUMBERS = r'^[^\w\n]*' + r'[^\w\n]+'.join([r'(\d{1,3})'] * 5) + r'[^\w\n]*$'


class Art:
    """A type of drawing. Its fields are what it has to be told about a game,
    and those that say what they find are patterns to look for in a share."""
    one_line = False      # it fits on a line, so several results make a list
    slim = False          # it is narrow, and so is the tile it goes on

    def draw(self, share, cx, cy):
        """The result a share holds, or None for one without it."""
        raise NotImplementedError

    def note(self, share):
        """For a drawing that is the score itself, what to put where the score
        would go, if only ''."""
        return None


# --- What a share is read for ---------------------------------------------------

def rows_of(share, marks, limit):
    """The first `limit` lines made only of these marks."""
    lines = (re.sub(r'[\ufe0f\s]', '', ln) for ln in share.splitlines())
    return [ln for ln in lines if ln and set(ln) <= set(marks)][:limit]


def squares_in(share):
    """The first line made only of squares, or else the first run of them."""
    marks = ''.join(SQUARES)
    found = rows_of(share, marks, 1) or re.findall(f'[{marks}]{{3,}}', share)
    return found[0] if found else None


def wrapped(marks, per_row):
    return [marks[i:i + per_row] for i in range(0, len(marks), per_row)]


# --- What it is drawn with ------------------------------------------------------

def shade(part):
    """From red for nothing, by way of orange and yellow, to green for all of it."""
    stops, at = (RED, ORANGE, YELLOW, GREEN), 3 * min(max(part, 0), 1)
    i = min(int(at), 2)
    return mix(stops[i], stops[i + 1], at - i)


def tiles(rows, colors, cx, cy, size, gap=2.5, r=2.5):
    """A grid of squares, each in the color of its mark, or outlined where that
    has none: smaller if that is what it takes to fit, and None if it would take
    specks."""
    size = min(size, (ACROSS + gap) / max(map(len, rows)) - gap, (DOWN + gap) / len(rows) - gap)
    if size <= 3:
        return None
    step, out = size + gap, ''
    top = cy - (len(rows) * step - gap) / 2
    for i, row in enumerate(rows):
        x0, y = cx - (len(row) * step - gap) / 2, top + i * step
        for j, mark in enumerate(row):
            x, color = x0 + j * step, colors.get(mark)
            out += (rect(x, y, size, size, color, r) if color else
                    f'<rect x="{x + .6:.1f}" y="{y + .6:.1f}" width="{size - 1.2}" '
                    f'height="{size - 1.2}" rx="{r}" fill="none" stroke="{ROD}" '
                    f'stroke-width="1.2"/>')
    return out


def arrow(x, y, up, color):
    tip = -6 if up else 6
    return (f'<path d="M{x} {y - tip}v{2 * tip * .55}M{x - 6} {y + tip * .2}l6 {tip}l6 {-tip}" '
            f'stroke="{color}" stroke-width="3" fill="none" stroke-linecap="round" '
            f'stroke-linejoin="round"/>')


# --- Squares and dots -----------------------------------------------------------

@dataclass(frozen=True)
class Grid(Art):
    """A line of squares a guess, with the guesses left over outlined."""
    colors: dict          # {mark: its color}
    across: int
    down: int
    slim = True

    def draw(self, share, cx, cy):
        rows = [row for row in rows_of(share, self.colors, self.down) if len(row) == self.across]
        unused = [' ' * self.across] * (self.down - len(rows))
        return tiles(rows + unused, self.colors, cx, cy, 13) if rows else None


@dataclass(frozen=True)
class Groups(Art):
    """A line of four a guess, in the colors of the groups they belong to."""
    marks: str            # one a group, the easiest first
    dots: bool = False    # rather than squares
    slim = True

    def draw(self, share, cx, cy):
        rows = [row for row in rows_of(share, self.marks, 7) if len(row) == 4]
        size, corner = 19 if len(rows) <= 4 else 11, 9.5 if self.dots else 4
        colors = dict(zip(self.marks, GROUPS))
        return tiles(rows, colors, cx, cy, size, 3, corner) if rows else None


class Squares(Art):
    """The share's line of squares."""
    one_line = True

    def draw(self, share, cx, cy):
        row = squares_in(share)
        return row and tiles([row], SQUARES, cx, cy, 24 if len(row) <= 6 else 18, 5, 5)


class LinkedSquares(Art):
    """The same, on a chain."""
    one_line = True

    def draw(self, share, cx, cy):
        row = squares_in(share)
        return row and (line(cx - 66, cy, cx + 66, cy, STEEL, 4)
                        + tiles([row[:5]], SQUARES, cx, cy, 25, 8, 7))


@dataclass(frozen=True)
class RankedSquares(Art):
    """The same for a game that ranks each answer in a word."""
    ranks: dict           # {rank: its color, or None for an empty square}
    one_line = True

    def draw(self, share, cx, cy):
        rank = '|'.join(self.ranks)
        found = re.search(f'^(?:{rank})(?: · (?:{rank}))+$', share, re.M)
        return found and tiles([found[0].split(' · ')[:8]], self.ranks, cx, cy, 24, 5, 5)


@dataclass(frozen=True)
class ScoredSquares(Art):
    """The same, under the score itself, or either alone where the share lacks
    the other. The note is a few more words of it."""
    result: str           # finds the score and the note, as groups of those names

    def draw(self, share, cx, cy):
        out, found, row = '', re.search(self.result, share), squares_in(share)
        if found:
            out += text(cx, cy - 17 * bool(row), found['score'], 42, 700, TEXT, 'middle')
        if row:
            out += tiles([row[:8]], SQUARES, cx, cy + 25 * bool(found), 18, 4, 4)
        return out or None

    def note(self, share):
        found = re.search(self.result, share)
        return found and found['note']


class Guesses(Art):
    """A square a guess, over as many lines as it took."""

    def draw(self, share, cx, cy):
        guesses = ''.join(c for c in share if c in SQUARES)[:32]
        size, gap = (24, 5) if len(guesses) <= 6 else (17, 4)
        return tiles(wrapped(guesses, 8), SQUARES, cx, cy, size, gap, 4) if guesses else None


@dataclass(frozen=True)
class Dots(Art):
    """The share's line of dots, seven to a line."""
    colors: dict          # {mark: its color}

    def draw(self, share, cx, cy):
        dots = ''.join(rows_of(share, self.colors, 1))[:28]
        return tiles(wrapped(dots, 7), self.colors, cx, cy, 17, 5, 8.5) if dots else None


@dataclass(frozen=True)
class Steps(Art):
    """A square a guess, for how close it was, with the way to go from there."""
    guesses: str          # finds the arrow and the square of each, or neither for the right one
    one_line = True

    def draw(self, share, cx, cy):
        out, guesses = '', re.findall(self.guesses, share, re.M)[:6]
        for i, (way, close) in enumerate(guesses):
            x = cx + (i - (len(guesses) - 1) / 2) * 28.5
            out += (rect(x - 12, cy - 12, 24, 24, SQUARES[close], 5) + arrow(x, cy, way == '⬆', INK)
                    if way else emoji(x, cy, '✅', 25))
        return out or None


# --- Numbers --------------------------------------------------------------------

@dataclass(frozen=True)
class Columns(Art):
    """A column a round, under its points: the fewer, the shorter and the redder."""
    of: int                       # the most a round is worth
    rounds: str = FIVE_NUMBERS    # finds the points of one or more

    def draw(self, share, cx, cy):
        rounds = [int(n) for found in re.finditer(self.rounds, share, re.M)
                  for n in found.groups()][:5]
        if not rounds:
            return None
        pitch, wide, tall, base = 33, 17, 56, cy + DOWN / 2 - 6
        out = line(cx - 82, base + .5, cx + 82, base + .5, ROD, 1)
        for i, points in enumerate(rounds):
            x, part = cx + (i - (len(rounds) - 1) / 2) * pitch, min(points / self.of, 1)
            h = max(part * tall, 3)
            out += rect(x - wide / 2, base - h, wide, h, shade(part), 4)
            out += text(x, base - h - 11, points, 13, 600, TEXT, 'middle')
        return out


@dataclass(frozen=True)
class Bars(Art):
    """A line an answer: its squares, or one bar as long as its number, and then
    the number."""
    colors: dict = None       # {mark: its color}, if not those of SQUARES
    solid: bool = False       # one bar, in the color of its first mark

    def draw(self, share, cx, cy):
        colors, x, out = self.colors or SQUARES, cx - 62, ''
        rows = re.findall(rf'^([{"".join(colors)}]+) (\d{{1,3}})\b', share, re.M)[:5]
        for i, (marks, number) in enumerate(rows):
            y = cy + (i - (len(rows) - 1) / 2) * 17.5
            if self.solid:
                out += rect(x, y - 7, 6 + min(int(number), 100) * .84, 14, colors[marks[0]], 4)
            else:
                out += ''.join(rect(x + j * 18, y - 7, 15, 14, colors[mark], 3)
                               for j, mark in enumerate(marks[:5]))
            out += text(cx + 62, y, number, 15, 600, TEXT, 'end')
        return out or None


@dataclass(frozen=True)
class Arrows(Art):
    """Which way each guess was off, and how many times over: green for spot on,
    red from a hundred times."""
    guesses: str              # finds the arrow and the number of each

    def draw(self, share, cx, cy):
        out = ''
        for i, (way, times) in enumerate(re.findall(self.guesses, share, re.M)[:3]):
            y, off = cy + (i - 1) * 27, max(float(times.replace(',', '')), 1)
            out += arrow(cx - 40, y, way == '↑', shade(1 - math.log10(off) / 2))
            out += shrunk(cx + 44, y, f'{times}×', 20, 76, 600, TEXT, 'end')
        return out or None


@dataclass(frozen=True)
class Ring(Art):
    """How near the best there is it came, as a ring around the medal it got: the
    less of it, the redder."""
    result: str               # finds the medal and the percentage

    def draw(self, share, cx, cy):
        found = re.search(self.result, share)
        if not found:
            return None
        part, r = min(int(found[2]), 100) / 100, 36

        def ring(color, of_it):
            return (f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" '
                    f'stroke-width="10" stroke-dasharray="{of_it * 2 * math.pi * r:.1f} 999" '
                    f'transform="rotate(-90 {cx} {cy})"/>')
        return ring(TRACK, 1) + ring(shade(part), part) + emoji(cx, cy, found[1], 32)


@dataclass(frozen=True)
class Clock(Art):
    """The time itself, for a game with no more to its result. The note is how
    it was played, if the share says."""
    result: str               # finds both, as groups named time and note

    def draw(self, share, cx, cy):
        found = re.search(self.result, share)
        return found and shrunk(cx, cy, found['time'], 50, ACROSS - 20, 700, TEXT, 'middle')

    def note(self, share):
        found = re.search(self.result, share)
        return found and (found['note'] or '')


# --- Emoji ----------------------------------------------------------------------

@dataclass(frozen=True)
class Symbols(Art):
    """The share's own emoji, five to a line or all on one."""
    marks: str                # finds them
    one_line: bool = False
    nothing: str = None       # the one that gets a dash

    def draw(self, share, cx, cy):
        most, per_row, size = (7, 7, 21) if self.one_line else (15, 5, 25)
        marks = ''.join(re.findall(self.marks, share.replace('\ufe0f', ''), re.M))[:most]
        out, rows = '', wrapped(marks, per_row)
        for i, row in enumerate(rows):
            y = cy + (i - (len(rows) - 1) / 2) * (size + 6)
            for j, mark in enumerate(row):
                x = cx + (j - (len(row) - 1) / 2) * (size + 2.5)
                out += (rect(x - 4, y - 1.5, 8, 3, STEEL, 1.5) if mark == self.nothing
                        else emoji(x, y, mark, size))
        return out or None


@dataclass(frozen=True)
class Caption(Art):
    """One big emoji over a few words of the share, for one without any marks."""
    char: str
    words: str                # finds them

    def draw(self, share, cx, cy):
        found = re.search(self.words, share)
        return found and (emoji(cx, cy - 10, self.char, 48)
                          + shrunk(cx, cy + 32, found[1], 12.5, ACROSS, 500, MUTED, 'middle'))
