"""The leaderboard, as one image: the last 30 days beside everything before.

Each half is a page of trays with one stat to a tray (draw.Tray). A tray with
nothing to show yet is None, and the page closes up around it.
"""
from collections import Counter

from draw import (GOLD, HEAD, INK, MEDAL, MUTED, STEEL, TEAL, TEXT, TRACK, TRAY, Tray, bar, bead,
                  column_name, emoji, face, faces, facing, flame, measure, mix, place_mark, rect,
                  rod, shrunk, split_bar, text, tray_name)
from game_parser import HIGHER_IS_BETTER, shown_streak
from history import SPECS, as_date, brief, number, short_date
from stats import Window, longest, place

BOTH = 1610                       # fills Discord's preview with two pages side by side
LINE, STEP = 32, 27.5             # a player's row in a table, and a row in a small tray
PLAYERS, DEEP = 8, 7              # rows in a table, and in a small tray, at the most


def leaderboard(days, end, name, streak=0):
    """The leaderboard through the day `end`, or None while nobody has a point
    in its 30 days. days: every history.Day of the server's. name: user id ->
    what to call them. streak: the server's own."""
    w, ever = Window(days, end), all_time(days, end)
    rows = [s for s in w.standings if s.points][:PLAYERS]
    if not rows:
        return None
    winners = sorted((s for s in ever.standings if s.medals[1]),
                     key=lambda s: (-s.medals[1], s.uid))[:PLAYERS]
    game = min(w.games) if len(w.games) == 1 else None
    lately, always = [s.uid for s in rows], [s.uid for s in winners]
    if game:
        results = spread if SPECS[game].total == 6 else every_result
        recent = [[rivals(w, lately, len(rows), 320), results(w, game, lately, 440)]]
        older = [[day_streaks(ever, always, 320), results(ever, game, always, 440)]]
    else:
        recent = [[champs(w, 410), rivals(w, lately, DEEP, 350)],
                  [closest_finishes(w, 410), streaks(w, 1, 350, active_first=True)]]
        older = [[records(ever)], [streaks(ever, 2)]]
    return facing(
        (f'{SPECS[game].emoji} Leaderboard' if game else 'Leaderboard', '30 days',
         [[standings(w, rows, name, game, len(winners))], *recent]),
        ('All time', f'Since {as_date(ever.history[0].day):%b %Y}',
         [[careers(ever, winners, name, game)], *older]),
        BOTH, streak)


def all_time(days, end):
    """The window from the first of `days` through `end`."""
    first = days[0].day if days else end
    return Window(days, end, (as_date(end) - as_date(first)).days + 1)


# --- Pieces of a tray ---------------------------------------------------------------

def percent(share):
    return f'{round(100 * share)}%'


def _percents(rates):
    return {r.uid: percent(r.share) for r in rates}


def games_won(w, least):
    """{uid: how many games they have won}. Where the server has only ever played
    one game those are the days they won, which are always beside it, so there it
    is how much of the time, for whoever has played `least` times."""
    if len(w.games) == 1:
        return _percents(w.game_rates(least))
    return {uid: f'{n:,}' for uid, n in w.games_won().items()}


def _count(x, y, n, size, weight, anchor):
    """A number in a table, or a dim dash where there is none."""
    if not n:
        return text(x, y, '–', size, 400, STEEL, anchor)
    return text(x, y, n if isinstance(n, str) else f'{n:,}', size, weight, anchor=anchor)


def _over(right, y, label):
    """A column's name on two short lines, to keep its numbers' column narrow."""
    first, _, last = label.rpartition(' ')
    return (text(right, y + 14, last, 12.5, 600, MUTED, 'end')
            + (text(right, y - 1, first, 12.5, 600, MUTED, 'end') if first else ''))


def _player(uid, name, rank, x, y, room=126, marks=()):
    """The start of a player's row, up to 70 + room: their place, face and name,
    and beside it whatever is live, [(emoji, number)]."""
    marks = [(m, n, 19 + measure(n, 15, 700)) for m, n in marks if n]
    taken = sum(wide + 9 for *_, wide in marks)
    out = place_mark(x + 12, y, rank) + face(uid, x + 47, y, 13.5)
    out += shrunk(x + 70, y, name, 17, room - taken)
    left = x + 70 + min(measure(name, 17, 600), room - taken) + 9
    for m, n, wide in marks:
        out += emoji(left + 8, y - 0.5, m, 15.5) + text(left + 17.5, y, n, 15, 700)
        left += wide + 9
    return out


def streak_name(game):
    """(emoji, title) of a streak: in one game, or of days with anything played."""
    return (SPECS[game].emoji, SPECS[game].title) if game else ('📅', 'Day streak')


def _held(game, uids, left, right, cy):
    """The start of a row in a small tray, from `left` to `right`: a game, and
    the faces of whoever has the number that comes after."""
    mark, title = streak_name(game)
    taken = 30 + 14 * (min(len(uids), 3) - 1)
    return (emoji(left + 9, cy, mark, 17) + faces(uids, right, cy, 11)
            + shrunk(left + 23, cy, title, 14.5, right - taken - left - 23))


# --- The last 30 days ---------------------------------------------------------------

def standings(w, rows, name, game=None, beside=0):
    """The table on top: medals, a bead for each day played, how often and how
    much they win, and points. game: a one-game server's, whose average takes
    the place of games won. beside: the rows of the table next to it, whose
    height it fills."""
    pitch = LINE * min(max(beside / len(rows), 1), 1.25)
    won = w.games_won()
    # Each by how far it stands from the right, and left out while it has nothing in it.
    columns = [column for column in (
        (114, 'Days won', _percents(w.day_rates(5))),
        (58, 'Average', {s.uid: w.average(s.uid, game) for s in rows}) if game else
        (58, 'Games won', {s.uid: won[s.uid] for s in rows})) if any(column[2].values())]
    reigning = {r.uid: r.length for r in w.reigns[1]}
    alive = {r.uid: shown_streak(r.length) for r in w.current(w.runs())}
    points = [s.points for s in w.standings]

    def draw(x, y, width):
        medals, right = (x + 286, x + 317, x + 348), x + width
        x0, x1 = x + 372, right - 168
        step = (x1 - x0) / len(w.calendar)
        out = ''.join(emoji(cx, y + 7, m, 19) for cx, m in zip(medals, '🥇🥈🥉'))
        out += (text(x0, y + 14, short_date(w.calendar[0]), 12.5, 600, MUTED)
                + _over(x1, y, short_date(w.calendar[-1]).replace(' ', '\u00a0')))
        out += ''.join(_over(right - back, y, label) for back, label, _ in columns)
        out += _over(right, y, 'Points')
        for i, s in enumerate(rows):
            cy = y + HEAD + 14 + (pitch - LINE) / 2 + i * pitch
            out += _player(s.uid, name(s.uid), place(s.points, points), x, cy, 198,
                           (('🏆', reigning.get(s.uid)), ('🔥', alive.get(s.uid))))
            out += ''.join(_count(cx, cy, s.medals[p], 17, 700, 'middle')
                           for p, cx in enumerate(medals, 1))
            out += rod(x0, x1, cy)
            for d, day in enumerate(w.calendar):
                if day in s.finishes:
                    color = MEDAL.get(s.finishes[day], STEEL)
                    out += bead(x0 + (d + 0.5) * step, cy, step - 1.2, 22, color)
            out += ''.join(_count(right - back, cy, shown[s.uid], 16.5, 600, 'end')
                           for back, _, shown in columns if s.uid in shown)
            out += text(right, cy, s.points, 20, 700, anchor='end')
        return out
    return Tray(draw, HEAD + len(rows) * LINE - 5)


def rivals(w, players, deep, part):
    """Wins, ties and wins between the pairs who meet most."""
    pairs = w.rivalries(players)[:deep]

    def draw(x, y, width):
        out, x0, x1 = tray_name('Rivals', x, y), x + 62, x + width - 62
        for i, (a, b, (won, lost, tied)) in enumerate(pairs):
            cy = y + HEAD + 13 + i * STEP
            out += face(a, x + 12, cy, 12) + face(b, x + width - 12, cy, 12)
            out += text(x0 - 7, cy, won, 16, 700, anchor='end') + text(x1 + 7, cy, lost, 16, 700)
            out += split_bar(x0, x1, cy, ((won, GOLD), (tied, STEEL), (lost, TEAL)))
        return out
    return Tray(draw, HEAD + len(pairs) * STEP - 3, part) if pairs else None


def champs(w, part):
    """Who has won each game most, and how many times, in two columns."""
    games = w.in_order(w.champions)[:2 * DEEP]
    deep = -(-len(games) // 2)

    def draw(x, y, width):
        out, wide = tray_name('Champs', x, y), (width - 18) / 2
        # The faces line up, clear of the longest number.
        long = max(measure(w.champions[game][0], 15, 700) for game in games) + 6
        for i, game in enumerate(games):
            left, cy = x + i // deep * (wide + 18), y + HEAD + 13 + i % deep * STEP
            (most, uids), right = w.champions[game], left + wide
            if i % deep == 0:
                out += column_name(right, y, 'Wins')
            out += _held(game, uids, left, right - long, cy)
            out += text(right, cy, most, 15, 700, anchor='end')
        return out
    return Tray(draw, HEAD + deep * STEP - 3, part) if games else None


def closest_finishes(w, part):
    """The least there has been between first and second in a game: the closest
    ones, from the games that seldom end level."""
    close = w.close_games
    games = w.in_order(sorted(close, key=lambda g: (close[g][:2], g))[:DEEP])

    def draw(x, y, width):
        out, middle = tray_name('Closest finishes', x, y), x + width - 96
        for i, game in enumerate(games):
            cy, (*_, first, second) = y + HEAD + 13 + i * STEP, close[game]
            out += emoji(x + 9, cy, SPECS[game].emoji, 17)
            out += shrunk(x + 23, cy, SPECS[game].title, 14.5, 116)
            out += text(middle - 95, cy, short_date(first.day), 13, 500, MUTED, 'end')
            out += (face(first.uid, middle - 74, cy, 10, GOLD)
                    + face(second.uid, x + width - 13, cy, 10, GOLD if second.won else None))
            out += text(middle - 5, cy, brief(first), 15.5, 700, anchor='end')
            out += text(middle + 5, cy, brief(second), 15.5, 700)
            out += text(middle, cy, '–', 15.5, 500, MUTED, 'middle')
        return out
    return Tray(draw, HEAD + len(games) * STEP - 3, part) if games else None


def _streaks_in(w, game=None):
    """{player: (active, best)}: their streak in a game, or of days with anything
    played, as it stands and at its longest in the window."""
    runs = [r for r in w.runs(game) if r.last >= w.calendar[0] and r.length >= 2]
    active = longest(r for r in runs if r.last == w.end)
    return {uid: (active.get(uid, 0), best) for uid, best in sorted(longest(runs).items())}


def streaks(w, columns, part=1, active_first=False):
    """The longest streaks there are, whoever's and in whatever game: by their
    best or, with active_first, by how long they are still going, and the other
    settles a tie. Above them all is the longest of days with anything played."""
    def order(lengths):
        return lengths if active_first else lengths[::-1]

    days = _streaks_in(w)
    if not days:
        return None
    top = max(days.values(), key=order)
    games = [(lengths, [uid], game) for game in w.in_order(w.games)
             for uid, lengths in _streaks_in(w, game).items()]
    lines = [(top, [uid for uid in days if days[uid] == top], None),
             *sorted(games, key=lambda line: order(line[0]), reverse=True)][:DEEP * columns]
    deep = -(-len(lines) // columns)

    def draw(x, y, width):
        out, wide = tray_name('Streaks', x, y), (width - 24 * (columns - 1)) / columns
        for i in range(-(-len(lines) // deep)):
            left, shown = x + i * (wide + 24), lines[i * deep:(i + 1) * deep]
            active, right = left + wide - 48, left + wide
            out += column_name(active, y, 'Active') + column_name(right, y, 'Best')
            # The faces of a column line up, clear of its longest number.
            lit = max(measure(now, 15.5, 700) for (now, _), *_ in shown) + 24
            for j, ((now, best), uids, game) in enumerate(shown):
                cy = y + HEAD + 13 + j * STEP
                out += _held(game, uids, left, active - lit, cy)
                out += (flame(active, cy, now, 15.5) if now
                        else text(active, cy, '–', 15.5, 400, STEEL, 'end'))
                out += text(right, cy, best, 15.5, 700, anchor='end')
        return out
    return Tray(draw, HEAD + deep * STEP - 3, part)


# --- One game's trays -----------------------------------------------------------------

def _numbers(w, game, players):
    """{player: their results in a game that have a number}, for those with any."""
    out = {}
    for r in w.results:
        if r.game == game and r.uid in players and number(r) is not None:
            out.setdefault(r.uid, []).append(r)
    return out


def spread(w, game, players, part):
    """How many guesses each player needs: a count for each number of guesses."""
    counts = {uid: Counter(map(number, rows)) for uid, rows in _numbers(w, game, players).items()}
    average = {uid: sum(n * times for n, times in c.items()) / c.total()
               for uid, c in counts.items()}
    total = SPECS[game].total

    def draw(x, y, width):
        x0, gap = x + 34, 3
        size = (width - 34 - 52) / (total + 1) - gap
        out = ''.join(text(x0 + j * (size + gap) + size / 2, y + 6, n, 14, 600, MUTED, 'middle')
                      for j, n in enumerate([*range(1, total + 1), 'X']))
        out += column_name(x + width, y, 'Average')
        for i, uid in enumerate(sorted((u for u in players if u in counts), key=average.get)):
            cy = y + HEAD + 13 + i * STEP
            out += face(uid, x + 13, cy, 12)
            for j in range(total + 1):
                n, left = counts[uid][j + 1], x0 + j * (size + gap)
                if not n:
                    out += rect(left, cy - 12, size, 24, TRACK, 5, 0.45)
                    continue
                of_most = n / max(counts[uid].values())
                ink = INK if of_most > 0.45 else TEXT
                out += rect(left, cy - 12, size, 24, mix(TRACK, TEAL, of_most), 5)
                out += text(left + size / 2, cy, n, 14, 600, ink, 'middle')
            out += text(x + width, cy, f'{average[uid]:.2f}', 16, 700, anchor='end')
        return out
    return Tray(draw, HEAD + len(counts) * STEP - 3, part) if counts else None


def every_result(w, game, players, part):
    """Each result as a bead on its player's rod, better to the right, the wins
    in gold."""
    results = _numbers(w, game, players)
    values = [number(r) for rows in results.values() for r in rows]
    if not values:
        return None
    worst, best = min(values), max(values)
    if SPECS[game].metric not in HIGHER_IS_BETTER:
        worst, best = best, worst

    def along(r):
        """How far from the worst to the best, from 0 to 1."""
        return (number(r) - worst) / (best - worst) if best != worst else 1

    def draw(x, y, width):
        x0, x1 = x + 34, x + width - 50
        out = tray_name('Every result', x, y) + column_name(x + width, y, 'Best')
        for i, uid in enumerate(u for u in players if u in results):
            cy = y + HEAD + 13 + i * STEP
            out += face(uid, x + 13, cy, 12) + rod(x0, x1, cy)
            for r in sorted(results[uid], key=lambda r: (r.won, number(r))):
                cx = x0 + 6 + along(r) * (x1 - x0 - 12)
                out += rect(cx - 5.5, cy - 11.5, 11, 23, TRAY, 5)
                out += bead(cx, cy, 8.5, 20, GOLD if r.won else TEAL)
            top = min(results[uid], key=lambda r: r.key)
            out += text(x + width, cy, brief(top), 16, 700, anchor='end')
        return out
    return Tray(draw, HEAD + len(results) * STEP - 3, part)


def day_streaks(w, players, part):
    """The longest run of days for each player, and what is still going."""
    runs = w.runs()
    now, best = {r.uid: r.length for r in w.current(runs)}, longest(runs)
    order = sorted((u for u in best if u in players), key=lambda u: (-best[u], u))

    def draw(x, y, width):
        x0, active, right = x + 34, x + width - 48, x + width
        out = tray_name('Streaks', x, y)
        out += column_name(active, y, 'Active') + column_name(right, y, 'Best')
        for i, uid in enumerate(order):
            cy, long = y + HEAD + 13 + i * STEP, best[uid] / best[order[0]]
            out += face(uid, x + 13, cy, 12) + bar(x0, cy, long * (active - 52 - x0), TEAL, 14)
            out += (flame(active, cy, now[uid], 15.5) if now.get(uid, 0) >= 2
                    else text(active, cy, '–', 15.5, 400, STEEL, 'end'))
            out += text(right, cy, best[uid], 16, 700, anchor='end')
        return out
    return Tray(draw, HEAD + len(order) * STEP - 3, part) if order else None


# --- All time --------------------------------------------------------------------------

def careers(w, rows, name, game=None):
    """A row a player, most days won first. Points are left out: what one was
    worth has changed over the years. game: a one-game server's, whose average
    takes the place of records."""
    held = Counter(uid for _, holders in w.records.values() for uid in holders)
    crowns = [s.medals[1] for s in w.standings]
    # Each by how far it stands from the right, and left out while it has nothing in it.
    columns = [column for column in (
        (236, 'Games won', games_won(w, 20)),
        (172, 'Results', Counter(r.uid for r in w.results)),
        (114, '🔥 Longest', longest(w.runs())), (57, '🏆 Longest', longest(w.reigns[0])),
        (0, 'Average', {s.uid: w.average(s.uid, game) for s in rows}) if game else
        (0, 'Records', held)) if column[2]]

    def draw(x, y, width):
        x0, right = x + 206, x + width
        x1 = right - 394
        out = text(x0, y + 14, 'Days won', 12.5, 600, MUTED)
        out += ''.join(_over(right - back, y, label) for back, label, _ in columns)
        out += ''.join(emoji(right - back, y + 7, m, 19) for m, back in (('🥈', 349), ('🥉', 309)))
        for i, s in enumerate(rows):
            cy, won = y + HEAD + 14 + i * LINE, s.medals[1]
            end = won / max(crowns) * (x1 - x0 - 26)
            out += _player(s.uid, name(s.uid), place(won, crowns), x, cy)
            out += bar(x0, cy, end, GOLD, 15) + text(x0 + max(end, 4) + 8, cy, won, 17, 700)
            out += ''.join(_count(right - back, cy, s.medals[p], 16.5, 600, 'middle')
                           for p, back in ((2, 349), (3, 309)))
            out += ''.join(_count(right - back, cy, shown.get(s.uid), 16.5, 600, 'end')
                           for back, _, shown in columns)
        return out
    return Tray(draw, HEAD + len(rows) * LINE - 5) if rows else None


def records(w, across=5, down=3):
    """The best result ever posted in each game, and who holds it."""
    games, gap = w.in_order(w.records)[:across * down], 7
    high = (DEEP * STEP + 2 - gap * (down - 1)) / down     # full, they fill a small tray's rows
    lines = -(-len(games) // across)

    def draw(x, y, width):
        out, wide = tray_name('Records', x, y), (width - gap * (across - 1)) / across
        for i, game in enumerate(games):
            best, holders = w.records[game]
            left, top = x + i % across * (wide + gap), y + HEAD - 1 + i // across * (high + gap)
            out += rect(left, top, wide, high, INK, 10)
            out += emoji(left + 15, top + 16, SPECS[game].emoji, 14)
            out += shrunk(left + 26, top + 16, SPECS[game].title, 12.5, wide - 32, 600, MUTED)
            out += text(left + 10, top + high - 16, brief(best), 18, 700)
            out += faces(holders, left + wide - 7, top + high - 17, 11)
        return out
    return Tray(draw, HEAD + lines * (high + gap) - gap - 5) if games else None
