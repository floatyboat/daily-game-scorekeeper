"""A player's own card, what /stats answers with: everything they have done here.

Its games are in the order the player plays them most and not in the server's
own, because this page is about one person, and its streaks are longest first.
"""
from collections import Counter

from draw import (GOLD, HEAD, MUTED, RED, STEEL, TEAL, TEXT, WIDTH, Tray, bar, column_name, emoji,
                  face, flame, measure, shrunk, split_bar, text, tray_name, trays)
from game_parser import HIGHER_IS_BETTER
from history import SPECS, number, show_average
from leaderboard import all_time, percent, streak_name
from stats import day_before, longest

WIDE = 1090                       # a card with three trays side by side
ROW = 24
FEW = 5                           # rows the lower trays may take however little has been played
CONTESTED = 10                    # times a game takes to have a rate of games won


def stats_card(days, end, today, uid, name):
    """One player's card, or None for somebody without a result. days: every
    closed history.Day of the server's, through the last one on record, `end`.
    today: the one still open, whose results are in but which nobody has won
    yet. name: user id -> what to call them."""
    closed, w = all_time(days, end), all_time([*days, today], today.day)
    mine = [r for r in w.results if r.uid == uid]
    if not mine:
        return None
    played = Counter(r.game for r in mine)
    games = sorted(w.in_order(played), key=lambda g: -played[g])
    only_game = games[0] if len(games) == 1 else None
    runs = _streaks(w, uid, games, end)
    figures = _figures(closed, uid, mine)
    if only_game:
        active, best, _ = runs[0]
        figures += [(w.average(uid, only_game), 'Average', ''),
                    (active or '–', f'Best {best}', '🔥')]
        rows = [[_top(closed, uid, figures, 4)],
                [_results(mine, only_game), _rivals(closed, uid, 6)]]
        return trays(name(uid), 'All time', rows, WIDTH, TEAL)
    figures.append((sum(uid in holders for _, holders in closed.records.values()), 'Records', ''))
    deep = max(-(-len(runs) // 2), min(FEW, len(runs)))
    rows = [[_top(closed, uid, figures, len(figures))],
            [_games_won(closed, uid, games, deep, 266), _rivals(closed, uid, deep, 236),
             _streak_table(runs, deep, 480)]]
    return trays(name(uid), 'All time', rows, WIDE, TEAL)


def _figures(w, uid, mine):
    """[(value, what it is, the mark beside it)], the ones every card opens with."""
    medals = next((s.medals for s in w.standings if s.uid == uid), Counter())
    won = next((r.share for r in w.game_rates(1) if r.uid == uid), None)
    return [*((medals[p] or '–', '', mark) for p, mark in zip((1, 2, 3), '🥇🥈🥉')),
            (longest(w.reigns[0]).get(uid) or '–', 'Longest', '🏆'),
            ('–' if won is None else percent(won), 'Games won', ''),
            (f'{len(mine):,}', 'Results', '')]


def _top(w, uid, figures, per_row):
    """The player's face, ringed in gold while they are the champion, and their
    figures beside it."""
    lines = -(-len(figures) // per_row)
    champion = any(run.uid == uid for run in w.reigns[1])

    def draw(x, y, width):
        r = 35 if lines == 1 else 50
        out = face(uid, x + r + 2, y + 33 * lines + 4 * (lines - 1), r, GOLD if champion else None)
        x0 = x + 2 * r + 38
        step = (x + width - x0) / per_row
        for i, (value, words, mark) in enumerate(figures):
            left, cy = x0 + i % per_row * step, y + 20 + i // per_row * 62
            out += emoji(left + 13, cy, mark, 25) if mark else ''
            out += text(left + (31 if mark else 0), cy, value, 27, 700)
            out += text(left, cy + 29, words, 14, 500, MUTED)
        return out
    return Tray(draw, 62 * lines + 2)


def _games_won(w, uid, games, deep, part):
    """How much of the time they win each game that somebody else plays too."""
    won = {g: r.share for g in games for r in w.game_rates(CONTESTED, g) if r.uid == uid}
    shown = [g for g in games if g in won][:deep]

    def draw(x, y, width):
        out = tray_name('Games won', x, y)
        for i, game in enumerate(shown):
            cy, share = y + HEAD + 11 + i * ROW, won[game]
            out += emoji(x + 9, cy, SPECS[game].emoji, 16)
            out += shrunk(x + 23, cy, SPECS[game].title, 14.5, 108, least=0.74)
            out += bar(x + 138, cy, share * (width - 180), GOLD, 11, width - 180)
            out += text(x + width, cy, percent(share), 15, 700, anchor='end')
        return out
    return Tray(draw, HEAD + len(shown) * ROW - 2, part) if shown else None


def _rivals(w, uid, deep, part=1):
    """Their games against each of the players they have met most: won in gold,
    lost in red."""
    met = sorted(w.against(uid).items(), key=lambda m: (sum(m[1]), m[0]), reverse=True)[:deep]

    def draw(x, y, width):
        out = tray_name('Rivals', x, y)
        for i, (other, (won, lost, tied)) in enumerate(met):
            cy = y + HEAD + 11 + i * ROW
            parts = (won, GOLD), (tied, STEEL), (lost, RED)
            out += text(x + 34, cy, won, 15, 700, anchor='end')
            out += text(x + width - 66, cy, lost, 15, 700)
            out += split_bar(x + 42, x + width - 74, cy, parts, 12)
            out += face(other, x + width - 12, cy, 10.5)
        return out
    return Tray(draw, HEAD + len(met) * ROW - 2, part) if met else None


def _streaks(w, uid, games, end):
    """[(active, best, game)], the longest best first: their days in a row in
    each game they have played and, where the game is None, with anything at all,
    which leads because no game's is longer. One that reached the last closed
    day, `end`, can still go on today. The day before yesterday is the oldest
    that is, however long ago that was."""
    alive, out = max(end, day_before(w.end, 2)), []
    for game in (None, *games):
        mine = [r for r in w.runs(game) if r.uid == uid]
        out.append((max((r.length for r in mine if r.last >= alive), default=0),
                    max((r.length for r in mine), default=0), game))
    return sorted(out, key=lambda line: (line[1], line[0]), reverse=True)


def _streak_table(runs, deep, part):
    """Active and best, in two columns of games under the day streak."""
    def draw(x, y, width):
        out, wide = tray_name('Streaks', x, y), (width - 26) / 2
        for i, (active, best, game) in enumerate(runs):
            left, cy = x + i // deep * (wide + 26), y + HEAD + 11 + i % deep * ROW
            mark, title = streak_name(game)
            out += emoji(left + 9, cy, mark, 16)
            out += shrunk(left + 23, cy, title, 14.5, wide - 105, least=0.74)
            out += (flame(left + wide - 44, cy, active, 15) if active
                    else text(left + wide - 44, cy, '–', 15, 400, STEEL, 'end'))
            out += text(left + wide, cy, best, 15, 700, anchor='end')
        for left in (x, x + wide + 26)[:1 + (len(runs) > deep)]:
            out += column_name(left + wide - 44, y, 'Active') + column_name(left + wide, y, 'Best')
        return out
    return Tray(draw, HEAD + min(len(runs), deep) * ROW - 2, part)


# --- A player of one game -----------------------------------------------------------------

STEPS = [n * 10 ** power for power in range(5) for n in (1, 2, 5)]


def _tally(mine, game):
    """[(what it is, how many)], best first: a player's results by the number of
    guesses, as Wordle shows its own, or in a game of points by even ranges."""
    values = [n for r in mine if (n := number(r)) is not None]
    spec = SPECS[game]
    if spec.metric == 'guesses' and spec.total:
        counts = Counter(values)
        return ([(n, counts[n]) for n in range(1, spec.total + 1)]
                + [('X', counts[spec.total + 1])] * bool(counts[spec.total + 1]))
    if not values:
        return []
    low, high = min(values), max(values)
    step = next((s for s in STEPS if high // s - low // s < 6), STEPS[-1])
    counts = Counter(int(n // step) for n in values)
    slots = range(int(low // step), int(high // step) + 1)

    def label(slot):
        first, last = (show_average(game, n) if spec.metric in ('time', 'timed_win') else f'{n:,}'
                       for n in (slot * step, (slot + 1) * step - 1))
        return first if step == 1 else f'{first}–{last}'
    ranges = [(label(slot), counts[slot]) for slot in slots]
    return ranges[::-1] if spec.metric in HIGHER_IS_BETTER else ranges


def _results(mine, game):
    lines = _tally(mine, game)
    if not lines:
        return None
    most, pitch = max(n for _, n in lines), ROW * min(1, 6 / len(lines))
    labels = max(measure(label, 14, 600) for label, _ in lines)

    def draw(x, y, width):
        out = emoji(x + 9, y + 5, SPECS[game].emoji, 17) + tray_name(SPECS[game].title, x + 24, y)
        x0 = x + max(18, labels + 8)
        room = x + width - 34 - x0
        at, anchor = (x + 5, 'middle') if labels < 10 else (x, 'start')
        for i, (label, n) in enumerate(lines):
            cy, part = y + HEAD + 11 + i * pitch, n / most
            out += text(at, cy, label, 14, 600, MUTED, anchor)
            out += bar(x0, cy, part * room, GOLD if n == most else TEAL, 14)
            out += text(x0 + 8 + part * room, cy, n, 14, 700, TEXT if n else STEEL)
        return out
    return Tray(draw, HEAD + 6 * ROW - 2)
