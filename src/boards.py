"""The pictures of one day: the scoreboard, every result in a day's only game,
and the top scores so far.

A page is as wide as what is on it, and laid out the way that Discord, which
fits a lone image to draw.SHOWN, shows largest.
"""
import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import Callable

from draw import (INK, LEFT, MEDAL, MUTED, SHOWN, STEEL, TEAL, TEXT, TOP, TRACK, TRAY, WIDTH, bead,
                  card, emoji, face, fit, line, measure, narrowest, place_mark, rect, rod, shrunk,
                  text)
from game_parser import SCORING_OFF, game_sort_key, shown_streak
from history import SPECS, Day, brief, detail, printed, short_date
from share_art import ACROSS
from stats import place

GAP = 9                           # between two tiles


@dataclass(eq=False)
class Board:
    """One day as its pictures need it."""
    day: Day
    name: Callable                               # user id -> what to call them
    server: dict = field(default_factory=dict)   # its own: scoreboard.gather_streaks
    streaks: dict = field(default_factory=dict)  # the players': scoreboard.gather_players_streaks
    closed: bool = False                         # the day is over: nothing more can come in

    def in_order(self, games):
        """Games in the one order every list of the bot's is in."""
        return sorted(games, key=lambda g: game_sort_key(SPECS[g], self.day.games, self.server))

    @cached_property
    def counted(self):
        """The games on it that count toward the day."""
        return self.in_order(g for g in self.day.games if g in self.day.scored)

    @cached_property
    def others(self):
        return self.in_order(g for g in self.day.games if g not in self.day.scored)

    @cached_property
    def ended(self):
        """{game: how long its server streak was}, for those that ended today
        and were long enough to have been on show."""
        return {g: n for g, n in self.server.get('broken', {}).items() if shown_streak(n)}

    @cached_property
    def games_streaks(self):
        """{game: (length, alive)}: the server's streak in each game that has one
        to show, or lost it today."""
        alive = {g: (n, True) for g, n in self.server.get('games', {}).items() if shown_streak(n)}
        return {g: (n, False) for g, n in self.ended.items()} | alive

    @cached_property
    def players(self):
        """Whoever played, in the order the picture has them: most points first, or
        where all there is to show is one game, the best result first."""
        if self.only_game in self.day.games:
            return [r.uid for r in _ranked(self, self.only_game)]
        return sorted(self.day.players, key=lambda u: (-self.day.totals.get(u, 0), self.name(u)))

    @cached_property
    def sat_out(self):
        """Whoever ended a streak by playing nothing at all, the longest first."""
        return [u for u, _ in self.lost(None) if u not in self.day.players]

    def lost(self, game):
        """[(player, streak)] of the players' own streaks in a game that ended, or
        with None their streaks of days, the longest first."""
        ended = [(u, s) for (u, g), s in self.streaks.items() if g == game and not s.alive]
        return sorted(ended, key=lambda pair: (-pair[1].length, self.name(pair[0]), pair[0]))

    @property
    def streak(self):
        """The server's own streak of days, where it is long enough to show."""
        return shown_streak(self.server.get('server', 0))

    @cached_property
    def servers_game(self):
        """The one game this server is about, or None for a server with more: its
        rotation holds a single game, or without a rotation it is the only one
        anybody has played in 30 days."""
        lately = {g for g, n in self.server.get('players_30d', {}).items() if n}
        games = set(self.day.rotation or lately) | self.day.games.keys() | self.ended.keys()
        return games.pop() if len(games) == 1 else None

    @property
    def only_game(self):
        """The one game this day is about, or None for a day with more: the only
        one played on a day that is over, and until then the server's."""
        played = list(self.day.games)
        return played[0] if self.closed and len(played) == 1 else self.servers_game

    def best(self, counted_only=False):
        """[everyone level on the best result in a game, the first one in
        leading] for each game with a result that wasn't failed."""
        games = self.counted if counted_only else self.counted + self.others
        best = [sorted((r for r in self.day.games[g].values() if r.place == 1 and not r.poop),
                       key=lambda r: (r.posted, r.uid)) for g in games]
        return [level for level in best if level]


def drawn(board):
    """The board of a day with a result in it: the scoreboard, or every result
    where they are all in one game."""
    return results_board(board, board.only_game) if board.only_game else scoreboard(board)


# --- Streaks --------------------------------------------------------------------------

def _mark(alive):
    return '🔥' if alive else '💔'


def tag_width(streak, size=11):
    return size * 1.82 + measure(streak.length, size, 700) if streak else 0


def streak_tag(cx, cy, streak, size=11):
    """A player's own streak, on a dark tag that stands out on any medal: lit,
    or broken on the day it ended."""
    wide = tag_width(streak, size)
    return (rect(cx - wide / 2, cy - size * 0.75, wide, size * 1.5, INK, size / 2)
            + emoji(cx - wide / 2 + size * 0.82, cy - 0.3, _mark(streak.alive), size * 0.95)
            + text(cx + wide / 2 - size * 0.45, cy, streak.length, size, 700, anchor='end'))


def faded(drawing):
    """How somebody who sat the day out is drawn."""
    return f'<g opacity="0.45">{drawing}</g>'


# --- The scoreboard -------------------------------------------------------------------

ROW, TITLES = 33, 176             # a game's row, and the least room for the games' names
CELL = 62, 92                     # the least and the most room for a score
COLUMN = 98                       # the most room for a player, unless their scores need it


def scoreboard(board):
    """A player to a column and a game to a row, the ones that count above the
    divider. A streak that ended is on show too: a game's in a row of its own
    where nobody played it, and a player's in a faded column where they sat the
    day out."""
    day, streaks, counted = board.day, board.streaks, board.counted
    title, date = 'Scoreboard', short_date(day.day)
    games = counted + board.others + board.in_order(board.ended.keys() - day.games.keys())
    players = board.players + board.sat_out
    titles = max(TITLES, *(_title_width(board, g) + 14 for g in games))
    pill = min(max(CELL[0], *(_points_width(n, streaks.get((u, None)))
                              for u, n in day.totals.items()),
                   *(_score_width(r, streaks.get((u, g))) for g in games
                     for u, r in day.games.get(g, {}).items())), CELL[1])
    # Columns are as wide as they like until the page is full. Then they narrow
    # to what the scores need, and past that the page grows.
    room = (WIDTH - 2 * LEFT - titles) / len(players)
    cell = max(pill + 6, min(max(COLUMN, pill + 20), room))
    width = max(narrowest(title, date, board.streak), 2 * LEFT + titles + cell * len(players))
    cell = (width - 2 * LEFT - titles) / len(players)
    at = {u: width - LEFT + 2 - (len(players) - i - 0.5) * cell for i, u in enumerate(players)}

    out, y = '', TOP + 14
    for uid, cx in at.items():
        head = face(uid, cx, y, 18) + _label(cx, y + 29, board.name(uid), cell - 4)
        out += head if uid in day.players else faded(head)
    y += 41 + 12.5 * max(len(_label_lines(board.name(u), cell - 4)[0]) for u in players)
    if day.scoring != SCORING_OFF or any((u, None) in streaks for u in players):
        out += _points_row(board, at, y, pill)
        y += 24
    for i, game in enumerate(games):
        if i and i == len(counted):
            out += line(LEFT, y + 8, width - LEFT, y + 8, STEEL, 2.5)
            y += 16
        cy, rows = y + ROW / 2, day.games.get(game, {})
        out += _game_name(board, game, cy, LEFT + titles - 8)
        out += rod(LEFT + titles + 5, width - LEFT - 1, cy)
        for uid, cx in at.items():
            streak = streaks.get((uid, game))
            if uid in rows:
                note = detail(rows[uid], rows.values())
                out += _score_cell(cx, cy, rows[uid], pill, note, streak)
            elif streak:
                wide = tag_width(streak) + 6
                out += rect(cx - wide / 2, cy - 9, wide, 18, TRAY) + streak_tag(cx, cy, streak)
        y += ROW
    return card(title, date, out, y - TOP - 6, width=width, streak=board.streak)


def _points_row(board, at, y, pill):
    """The day's points, on a medal bead for the podium, each with the player's
    streak of days. at: {player: their column}."""
    day, scoring = board.day, board.day.scoring != SCORING_OFF
    out = text(LEFT + 4, y, 'Points', 15, 600, MUTED) if scoring and board.counted else ''
    for uid, cx in at.items():
        streak = board.streaks.get((uid, None))
        if not scoring or uid not in day.scored_players:
            out += streak_tag(cx, y, streak) if streak else ''
            continue
        total, tag = day.totals.get(uid, 0), tag_width(streak)
        medal = MEDAL.get(place(total, day.totals.values())) if total else None
        out += bead(cx, y + 1, pill, 29, medal) if medal else ''
        cy = y - 0.5 * bool(medal)
        if streak:
            beside = pill / 2 - 4.5 - tag / 2 if medal else (measure(total, 18, 700) + 5) / 2
            out += streak_tag(cx + beside, cy, streak)
            cx -= tag / 2 + (1 if medal else 2.5)
        out += text(cx, cy, total, 18, 700, INK if medal else TEXT if total else STEEL, 'middle')
    return out


def _points_width(total, streak):
    """How wide the day's points have to be to stay clear of a streak beside them."""
    return measure(total, 18, 700) + 13 + (tag_width(streak) + 4 if streak else 0)


def _score_width(r, streak):
    """How wide a score has to be to say all of it at full size."""
    return measure(brief(r), 15.5, 700) + 13 + (tag_width(streak) + 6 if streak else 0)


def _score_cell(cx, cy, r, wide, note='', streak=None):
    """One result: a medal bead for the first three places, a plain pill for the
    rest, and the board's own mark for a fail. note: goes under the score, in
    small. streak: the player's own in that game."""
    tag = tag_width(streak)
    if r.poop:
        return (emoji(cx - tag / 2, cy, '💩', 18)
                + (streak_tag(cx + 10, cy, streak) if streak else ''))
    medal, shown = MEDAL.get(r.place), brief(r)
    ink, y = INK if medal else TEXT, cy - 1.5 * bool(medal)
    out = (bead(cx, cy, wide, 27, medal) if medal
           else rect(cx - wide / 2, cy - 13.5, wide, 27, TRACK, 9))
    if streak:
        out += streak_tag(cx + wide / 2 - 4.5 - tag / 2, y, streak)
        cx, wide = cx - tag / 2 - 1, wide - tag - 4
    if note:
        small = min(8.8, 8.8 * (wide - 8) / measure(note, 8.8, 600))
        out += text(cx, y + 6.2, note, small, 600, ink, 'middle')
        y -= 4.2
    size = min(13 if note else 15.5, 15.5 * (wide - 9) / measure(shown, 15.5, 700))
    return out + text(cx, y, shown, size, 700 if medal else 600, ink, 'middle')


def _title_width(board, game):
    """How much of a row a game's name takes, with its streak and its number."""
    streak = board.games_streaks.get(game)
    return (43 + measure(SPECS[game].title, 15.5, 600) + measure(board.day.puzzle(game), 12)
            + (20 + measure(streak[0], 13, 700) if streak else 0))


def _game_name(board, game, cy, right):
    """A game's mark and title at the start of its row, with the server's own
    streak in it, and the number of the day's puzzle, small and ending at `right`."""
    spec, streak = SPECS[game], board.games_streaks.get(game)
    out = (emoji(LEFT + 13, cy, spec.emoji, 20) + text(LEFT + 31, cy, spec.title, 15.5, 600)
           + text(right, cy, board.day.puzzle(game), 12, fill=MUTED, anchor='end'))
    if streak:
        length, alive = streak
        x = LEFT + 36 + measure(spec.title, 15.5, 600)
        out += emoji(x + 7, cy - 1, _mark(alive), 13) + text(x + 15, cy, length, 13, 700, MUTED)
    return out


def _halved(name):
    """A name in two parts, split at the space that leaves them closest to even."""
    words = name.split(' ')
    return min(((' '.join(words[:i]), ' '.join(words[i:])) for i in range(1, len(words))),
               key=lambda parts: max(measure(p, 12, 500) for p in parts))


def _label_lines(name, room):
    """(lines, font size) for a name in a narrow column: shrunk a little, then
    wrapped at a space, and only then cut."""
    def size_for(s):
        return min(12, 12 * room / max(measure(s, 12, 500), 1))
    if size_for(name) >= 10.4:
        return [name], size_for(name)
    if ' ' in name:
        wrapped = max(min(map(size_for, _halved(name))), 10.4)
        return [fit(part, wrapped, room, 500) for part in _halved(name)], wrapped
    size = max(size_for(name), 8.8)
    return [fit(name, size, room, 500)], size


def _label(cx, y, name, room):
    """A small name centered under a face."""
    lines, size = _label_lines(name, room)
    return ''.join(text(cx, y + i * 12.5, part, size, 500, MUTED, 'middle')
                   for i, part in enumerate(lines))


# --- A result, drawn --------------------------------------------------------------------

def _art(r, cx, cy, size=52):
    """A result drawn off its share the way its game says to (GameSpec.art), or
    the game's emoji at `size` where there is no share or nothing in it to draw."""
    spec = SPECS[r.game]
    drawing = spec.art.draw(r.share, cx, cy) if r.share else None
    return drawing or emoji(cx, cy, spec.emoji, size)


def _note(r):
    """What goes where the score would, for a drawing that is the score itself."""
    return SPECS[r.game].art.note(r.share) if r.share else None


def _score(right, y, r, size):
    """A result's score, in the corner over its drawing."""
    note = _note(r)
    return (text(right, y, brief(r), size, 700, anchor='end') if note is None
            else text(right, y, note, 15, 600, MUTED, 'end'))


# --- The results in one game ------------------------------------------------------------

def results_board(board, game):
    """Every result in the day's one game, drawn. A server that plays no other
    gets the game's own page. Anywhere else it is still the scoreboard: the
    game's name, number and streak stand over the results, and the games whose
    streaks ended go under them."""
    date, ended = short_date(board.day.day), board.in_order(board.ended.keys() - {game})
    if game == board.servers_game:
        title = f'{SPECS[game].emoji} {SPECS[game].title} {board.day.puzzle(game)}'
        named, top = [], TOP
    else:
        title, named, top = 'Scoreboard', [game, *ended], TOP + 32
    names = max((_title_width(board, g) for g in named), default=0)
    least = max(narrowest(title, date, board.streak), 2 * LEFT + names)
    several = len(board.day.games[game]) + len(board.sat_out) > 1
    lay_out = _listed if several and SPECS[game].art.one_line else _on_tiles
    out, width, bottom = lay_out(board, game, top, least)
    if named:
        out += _game_name(board, game, TOP + 10, LEFT + names)
    if ended:
        out += _ended_games(board, ended, bottom, width, LEFT + names)
        bottom += 16 + len(ended) * ROW
    return card(title, date, out, bottom - TOP, width=width, streak=board.streak)


def _ended_games(board, games, y, width, numbers):
    """The games whose streaks ended, under a divider, each beside as many of
    those who lost their own in it as there is room for. numbers: where the
    column of the puzzles' numbers ends."""
    out = line(LEFT, y + 14, width - LEFT, y + 14, STEEL, 2.5)
    for i, game in enumerate(games):
        cy, right = y + 22 + (i + 0.5) * ROW, width - LEFT
        out += _game_name(board, game, cy, numbers)
        for uid, own in board.lost(game):
            tag = tag_width(own)
            if right - tag - 22 < numbers + 8:
                break
            out += face(uid, right - tag - 13, cy, 9) + streak_tag(right - tag / 2, cy, own)
            right -= tag + 32
    return out


def _tiled(n, tile_w, tile_h, top, least):
    """(the corner of each of n tiles, the page's width, where its tray can end),
    with as many to a row as shows them largest in a channel. A short last row is
    centered. least: how narrow the page can be."""
    def across(per_row):
        return max(least, 2 * LEFT - 2 + per_row * (tile_w + GAP) - GAP)

    def shown_at(per_row):
        tall = top + math.ceil(n / per_row) * (tile_h + GAP) + 13
        return min(SHOWN[0] / max(across(per_row), WIDTH), SHOWN[1] / tall)
    per_row = max(range(1, n + 1), key=lambda c: (round(shown_at(c), 3), -abs(c - 3)))
    spots = []
    for i in range(n):
        row, in_row = i // per_row, min(per_row, n - i // per_row * per_row)
        x0 = (across(per_row) - in_row * (tile_w + GAP) + GAP) / 2
        spots.append((x0 + (i % per_row) * (tile_w + GAP), top - 4 + row * (tile_h + GAP)))
    return spots, across(per_row), spots[-1][1] + tile_h - 4


def _ranked(board, game):
    """The day's results in a game, best first."""
    return sorted(board.day.games[game].values(), key=lambda r: (r.key, r.uid))


def _days(board, uid, game):
    """A player's streak of days, to go by their name, or None where the one by
    their score says it already, or the server plays nothing else."""
    days = board.streaks.get((uid, None))
    said = game == board.servers_game or days == board.streaks.get((uid, game))
    return None if said else days


def _on_tiles(board, game, top, least):
    """(drawing, the page's width, where its tray can end): a tile for each
    result, the podium ringed in its medal, and faded ones for whoever ended a
    streak by not playing."""
    rows, away = _ranked(board, game), board.sat_out
    days = {r.uid: _days(board, r.uid, game) for r in rows}
    # A slim tile is only as wide as a name, so a streak beside one widens it.
    widest = max(tag_width(streak, 12) for streak in days.values())
    tw, th = (124 + widest if SPECS[game].art.slim else 184), 186
    spots, width, bottom = _tiled(len(rows) + len(away), tw, th, top, least)

    def named(uid, x, y):
        streak = days.get(uid)
        tag = tag_width(streak, 12)
        name = fit(board.name(uid), 14.5, tw - 14 - tag)
        out = text(x + (tw - tag) / 2, y + th - 15, name, 14.5, 600, anchor='middle')
        beside = x + (tw + measure(name, 14.5, 600)) / 2 + 1
        return out + (streak_tag(beside, y + th - 15, streak, 12) if streak else '')
    out = ''
    for r, (x, y) in zip(rows, spots):
        own = board.streaks.get((r.uid, game))
        ring = None if r.poop else MEDAL.get(r.place)
        out += rect(x, y, tw, th, INK, 12) + face(r.uid, x + 29, y + 29, 18, ring)
        out += _score(x + tw - 12, y + (20 if own else 29), r, 21)
        out += streak_tag(x + tw - 6 - tag_width(own, 14) / 2, y + 41.5, own, 14) if own else ''
        out += _art(r, x + tw / 2, y + 105) + named(r.uid, x, y)
    for uid, (x, y) in zip(away, spots[len(rows):]):
        out += rect(x, y, tw, th, INK, 12, 0.5)
        out += faded(face(uid, x + tw / 2, y + 66, 26) + named(uid, x, y))
        out += streak_tag(x + tw / 2, y + 118, board.streaks[uid, None], 18)
    return out, width, bottom


def _listed(board, game, top, least):
    """The same in a list, for results that fit on a line."""
    rows, away, step = _ranked(board, game), board.sat_out, 42
    names = {uid: fit(board.name(uid), 18, 150) for uid in [*(r.uid for r in rows), *away]}
    days = {r.uid: _days(board, r.uid, game) for r in rows}
    own = {r.uid: board.streaks.get((r.uid, game)) for r in rows}
    own |= {uid: board.streaks[uid, None] for uid in away}
    # A column is as wide as the widest thing in it: whose result it is, their
    # streak in the game, and the score.
    whose = max(measure(name, 18, 600) + tag_width(days.get(uid), 14)
                for uid, name in names.items())
    tags = max(tag_width(streak, 14) for streak in own.values())
    scores = max(measure(brief(r), 23, 700) for r in rows)
    width = max(least, 2 * LEFT + 76 + whose + 24 + ACROSS + 22 + tags + 9 + scores)
    right = width - LEFT - scores - 9

    def tag(streak, cx, y):
        return streak_tag(cx, y, streak, 14) if streak else ''

    def named(uid, y):
        beside = LEFT + 84 + measure(names[uid], 18, 600) + tag_width(days.get(uid), 14) / 2
        return (face(uid, LEFT + 50, y, 16) + text(LEFT + 76, y, names[uid], 18, 600)
                + tag(days.get(uid), beside, y))

    def in_game(uid, y):
        return tag(own[uid], right - tag_width(own[uid], 14) / 2, y)
    out, y = '', top + 14
    for r in rows:
        out += place_mark(LEFT + 12, y, r.place) + named(r.uid, y) + in_game(r.uid, y)
        out += _art(r, right - tags - 22 - ACROSS / 2, y, 22)
        out += text(width - LEFT, y, brief(r), 23, 700, anchor='end')
        y += step
    for uid in away:
        out += faded(named(uid, y)) + in_game(uid, y)
        y += step
    return out, width, y - 26


# --- Top scores ------------------------------------------------------------------------

PANEL_W, PANEL_H = 184, 188


def top_scores(board, counted_only=False):
    """The best result so far in each game, the games that count first, or on a
    server that plays one game the three best in it. Of level results the first
    one in is the one drawn. None while there is nothing in to show."""
    if board.only_game in board.day.games:
        return _podium(board, board.only_game)
    best = board.best(counted_only)
    if not best:
        return None
    title, date = 'Top scores', short_date(board.day.day)
    spots, width, bottom = _tiled(len(best), PANEL_W, PANEL_H, TOP, narrowest(title, date))
    out = ''.join(_panel(board, r, level, x, y) for (r, *level), (x, y) in zip(best, spots))
    return card(title, date, out, bottom - TOP, TEAL, width)


def _number_width(number):
    return measure(number, 12, 700) + 10


def _number_tag(x, cy, number):
    """Which of a game's puzzles it was, dark on a light tag that starts at x."""
    wide = _number_width(number)
    return (rect(x, cy - 9, wide, 18, MUTED, 6)
            + text(x + wide / 2, cy, number, 12, 700, INK, 'middle'))


def _panel_title(x, y, title, room):
    """A game's name beside its number: smaller if it takes that to fit, and on
    two lines where one would be too small to read."""
    if ' ' in title and measure(title, 11, 600) > room:
        over, under = _halved(title)
        return shrunk(x, y - 7, over, 13, room) + shrunk(x, y + 7, under, 13, room)
    return shrunk(x, y, title, 16, room, least=0.55)


def _panel(board, r, level, x, y):
    """One drawn result: the game, the result itself, and whose score it was.
    level: everyone else who has matched it."""
    spec, number = SPECS[r.game], board.day.puzzle(r.game)
    tag = _number_width(number)
    out = rect(x, y, PANEL_W, PANEL_H, INK, 12) + emoji(x + 21, y + 21, spec.emoji, 19)
    out += _panel_title(x + 37, y + 21, spec.title, PANEL_W - 54 - tag)
    out += _number_tag(x + PANEL_W - 11 - tag, y + 21, number)
    out += _art(r, x + PANEL_W / 2, y + 84)
    behind = level[:2]
    for i, other in reversed(list(enumerate(behind, 1))):
        out += face(other.uid, x + 32 + i * 15, y + PANEL_H - 32, 21, INK)
    left, name = x + 62 + 15 * len(behind), board.name(r.uid)
    everyone = ', '.join([name] + [board.name(o.uid) for o in level])
    if measure(everyone, 14 * 0.8, 500) > PANEL_W - (left - x) - 10:
        everyone = f'{name} +{len(level)}' if level else name
    out += face(r.uid, x + 32, y + PANEL_H - 32, 21, INK if behind else None)
    out += shrunk(left + 1, y + PANEL_H - 46, everyone, 14, PANEL_W - (left - x) - 10, 500, MUTED)
    note, room = _note(r), x + PANEL_W - 10 - left
    return out + (shrunk(left, y + PANEL_H - 22, printed(r), 30, room, 700) if note is None
                  else shrunk(left + 1, y + PANEL_H - 24, note, 17, room, 600, least=0.6))


def _podium(board, game):
    rows = [r for r in _ranked(board, game) if not r.poop][:3]
    if not rows:
        return None
    title = f'{SPECS[game].emoji} Top scores {board.day.puzzle(game)}'
    date = short_date(board.day.day)
    spots, width, bottom = _tiled(len(rows), PANEL_W, PANEL_H, TOP, narrowest(title, date))
    out = ''
    for r, (x, y) in zip(rows, spots):
        out += rect(x, y, PANEL_W, PANEL_H, INK, 12) + place_mark(x + 26, y + 32, r.place)
        out += _score(x + PANEL_W - 14, y + 33, r, 40)
        out += _art(r, x + PANEL_W / 2, y + 98)
        out += face(r.uid, x + 27, y + PANEL_H - 27, 16)
        out += shrunk(x + 51, y + PANEL_H - 27, board.name(r.uid), 16, PANEL_W - 61)
    return card(title, date, out, bottom - TOP, TEAL, width)
