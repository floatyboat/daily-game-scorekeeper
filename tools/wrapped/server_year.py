"""One server's year off pull.py's file: every archived result with its place
in the field, every day's crown, and each player's slice of it.

The archive's frozen points decide every place and crown, as they did on the
board that posted them, so nothing here re-scores a day. The year starts at the
server's first archived day: one that joined in October has had two months, not
351 days.
"""
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from paths import DATA, SRC

sys.path.insert(0, SRC)

from game_parser import (ACED, GAME_SPECS, _mmss, crowned, format_travle_score,  # noqa: E402
                         is_poop, performance_tier, score_sort_key, scored_totals)

SPECS = {s.key: s for s in GAME_SPECS}
# The year being wrapped: this one, or in January the one just ended.
# WRAPPED_YEAR=<year> picks another.
YEAR = int(os.environ.get('WRAPPED_YEAR') or date.today().year - (date.today().month == 1))


def as_date(day):
    return datetime.strptime(day, '%Y-%m-%d').date()


def short(day):
    """'Mar 4'."""
    d = as_date(day)
    return f'{d.strftime("%b")} {d.day}'


def normalize(game, score):
    """An archived score in the shape today's parser emits. Older shares froze
    less for a few games: Chainle and Fermi no share of the field, Minute
    Cryptic the bare hint count and then, for some weeks, no par."""
    metric = SPECS[game].metric
    if isinstance(score, list):
        return (*score, None) if metric == 'cryptic' and len(score) == 4 else tuple(score)
    if metric in ('fermi', 'beat'):
        return score, None
    if metric == 'cryptic':
        return score, score, 0, 0, None
    return score


@dataclass(eq=False)
class Result:
    day: str
    game: str
    uid: str
    score: object
    points: int
    total: int
    poop: bool
    aced: bool
    posted: datetime = None   # server-local time, when the history dates it
    place: int = 0            # 1 is the day's best in the game; ties share it
    field: int = 0            # how many played the game that day

    @property
    def key(self):
        """Lower is better."""
        return score_sort_key(SPECS[self.game].metric, self.score)

    @property
    def won(self):
        """First, or level with it, against at least one other player."""
        return self.place == 1 and self.field >= 2 and not self.poop


def placement(r, rows, players):
    """First place is worth a point for each player in the day's scored
    games, and each place below one fewer."""
    return players - sum(o.points > r.points for o in rows)


def per_game(r, rows, players):
    """A point, and one more for each player beaten."""
    return 1 + sum(o.points < r.points for o in rows)


SCALES = {'placement': placement, 'per_game': per_game}   # a failed game pays 0 on both


@dataclass(eq=False)
class Day:
    day: str
    games: dict                                   # game -> {uid: Result}
    totals: dict = field(default_factory=dict)    # uid -> the day's board points
    crowned: list = field(default_factory=list)
    rotation: list = None     # the games that counted, on a day with a rotation
    scoring: str = None       # the scale its points were frozen on, where archived

    @property
    def scored(self):
        """The games that counted toward the day's totals."""
        return self.rotation or sorted(self.games)

    @property
    def scored_players(self):
        return {u for g in self.scored for u in self.games.get(g, {})}

    @cached_property
    def scale(self):
        """The SCALES name that reproduces every point the day froze: the one
        the archive names, or on a day it doesn't, the only one that fits.
        None where no scale fits on its own, so the day can't be added up
        again."""
        rows = [list(self.games[g].values()) for g in self.scored if g in self.games]
        players = len(self.scored_players)
        fits = [name for name, pay in SCALES.items()
                if all(r.points == (0 if r.poop else pay(r, rs, players)) for rs in rows for r in rs)]
        if self.scoring:
            return self.scoring if self.scoring in fits else None
        return fits[0] if len(fits) == 1 else None

    def one_game_short(self, uid):
        """The one scored game this player left out, on a day they failed none
        of the others, where finishing last in it without failing would still
        have won them the day; else None. A fail is no game played, as it is
        none for a streak."""
        mine = [self.games.get(g, {}).get(uid) for g in self.scored]
        missed = [g for g, r in zip(self.scored, mine) if r is None]
        if (len(missed) != 1 or len(self.scored) < 2 or uid in self.crowned or not self.scale
                or any(r.poop for r in mine if r)):
            return None
        rows = list(self.games.get(missed[0], {}).values())
        standing = [r for r in rows if not r.poop]
        totals = dict(self.totals)
        if self.scale == 'placement':
            # Last place pays the players less one for each finish above it;
            # nobody else's place moves.
            totals[uid] = totals.get(uid, 0) + len(self.scored_players) - len(standing)
        else:
            # Last place beats only the failed games, and everyone above it
            # beats one more player.
            totals[uid] = totals.get(uid, 0) + 1 + len(rows) - len(standing)
            for r in standing:
                totals[r.uid] += 1
        return missed[0] if totals[uid] == max(totals.values()) else None

    @property
    def players(self):
        """Everyone with a result, in an order that never changes, so that a
        tie between two of them always goes the same way."""
        return sorted({u for rows in self.games.values() for u in rows})

    @property
    def runners_up(self):
        """Whoever had the best total below the crown."""
        rest = {u: p for u, p in self.totals.items() if u not in self.crowned}
        best = max(rest.values(), default=0)
        return sorted(u for u, p in rest.items() if p == best) if best else []

    def margin(self, uid):
        """How far this player's total sat behind the day's best."""
        return max(self.totals.values(), default=0) - self.totals.get(uid, 0)


def build_day(item, tz, stamps):
    games, puzzles = {}, item.get('puzzles') or {}
    for game, scores in item['games'].items():
        spec = SPECS.get(game)
        if not spec:
            continue
        total = int(puzzles.get(spec.total_key, spec.total)) if spec.total_key else spec.total
        scale = SimpleNamespace(metric=spec.metric, total=total, ace=spec.ace,
                                breakpoints=spec.breakpoints)
        rows = {}
        for uid, rec in scores.items():
            score, stamp = normalize(game, rec['score']), stamps.get(game, {}).get(uid)
            rows[uid] = Result(
                day=item['day'], game=game, uid=uid, score=score, total=total,
                points=int(rec.get('points') or 0), poop=is_poop(spec.metric, score, total),
                aced=performance_tier(scale, score) == ACED,
                posted=datetime.fromisoformat(stamp).astimezone(tz) if stamp else None)
        for r in rows.values():
            r.place = 1 + sum(o.points > r.points for o in rows.values())
            r.field = len(rows)
        games[game] = rows
    totals = scored_totals({g: {u: r.points for u, r in rows.items()}
                            for g, rows in games.items()}, item.get('rotation'))
    return Day(item['day'], games, totals, crowned(totals), item.get('rotation'),
               item.get('scoring'))


class Server:
    """through: the last day to count, to reproduce an earlier run."""

    def __init__(self, guild_id, through='9999-12-31'):
        with open(os.path.join(DATA, f'{guild_id}.json')) as f:
            raw = json.load(f)
        self.title, self.names, self.tz_name = raw['title'], raw['names'], raw['timezone']
        self.timezone_chosen = raw.get('timezone_chosen', True)
        self.day_start, self.window = raw['day_start'], raw['window']
        tz = ZoneInfo(self.tz_name)
        self.all_days = [build_day(it, tz, raw['times'].get(it['day'], {}))
                         for it in sorted(raw['days'], key=lambda it: it['day'])
                         if it['day'] <= through]
        self.days = [x for x in self.all_days if x.day.startswith(str(YEAR))]
        self.by_day = {x.day: x for x in self.days}
        first, last = as_date(self.days[0].day), as_date(self.days[-1].day)
        self.calendar = [(first + timedelta(days=i)).isoformat()
                         for i in range((last - first).days + 1)]
        self.months = range(first.month, last.month + 1)
        self.games = {g for x in self.days for g in x.games}
        self.players = {u: Player(self, u)
                        for u in sorted({u for x in self.days for u in x.players})}

    def name(self, uid):
        return self.names.get(uid, 'someone')

    def results(self, game):
        return [r for x in self.days for r in x.games.get(game, {}).values()]

    def rank(self, player, value):
        """1 + how many players top this one on value(player)."""
        return 1 + sum(value(p) > value(player) for p in self.players.values())

    @cached_property
    def first_posts(self):
        """{game: (day, uid)}: who first posted each game here, where the
        history can date it."""
        out = {}
        for x in self.all_days:
            for game, rows in x.games.items():
                dated = [r for r in rows.values() if r.posted]
                out.setdefault(game, (x.day, min(dated, key=lambda r: r.posted).uid
                                      if dated else None))
        return out


class Player:
    def __init__(self, server, uid):
        self.server, self.uid = server, uid
        self.days = [x for x in server.days if uid in x.players]
        self.results = [rows[uid] for x in server.days for rows in x.games.values()
                        if uid in rows]

    @cached_property
    def contested(self):
        return [r for r in self.results if r.field >= 2]

    @cached_property
    def crowns(self):
        return sum(self.uid in x.crowned for x in self.days)

    @cached_property
    def points(self):
        return sum(x.totals.get(self.uid, 0) for x in self.days)

    @cached_property
    def wins(self):
        return sum(r.won for r in self.contested)

    @cached_property
    def plays(self):
        """Results per game, most played first."""
        return Counter(r.game for r in self.results)

    @cached_property
    def pioneered(self):
        return [g for g, (day, uid) in self.server.first_posts.items()
                if uid == self.uid and day.startswith(str(YEAR))]

    @cached_property
    def meetings(self):
        """{opponent: [(my result, theirs)]}, every game both played that day."""
        out = defaultdict(list)
        for x in self.days:
            for rows in x.games.values():
                for uid, r in rows.items():
                    if uid != self.uid and self.uid in rows:
                        out[uid].append((rows[self.uid], r))
        return out

    def streak(self, game=None):
        """(days, first, last) of the longest run of days with a result that
        wasn't failed, in one game or in any."""
        best, run, start = (0, None, None), 0, None
        for day in self.server.calendar:
            x = self.server.by_day.get(day)
            rows = [x.games.get(game, {})] if x and game else x.games.values() if x else []
            if any(self.uid in r and not r[self.uid].poop for r in rows):
                run, start = run + 1, start or day
                best = max(best, (run, start, day), key=lambda b: b[0])
            else:
                run, start = 0, None
        return best

    @cached_property
    def dated(self):
        """Results posted between local midnight and the day's close. The
        parse also counts a few from outside it (a clock far ahead of the
        server's, yesterday's puzzle the next morning), which say nothing
        about when this player plays."""
        def minutes(r):
            opens = datetime.strptime(r.day, '%Y-%m-%d').replace(
                hour=self.server.day_start, tzinfo=r.posted.tzinfo)
            return (r.posted - opens).total_seconds() / 60
        return [r for r in self.results if r.posted
                and -self.server.day_start * 60 <= minutes(r) <= self.server.window * 60]


def record(pairs):
    """(won, lost, tied) over (mine, theirs) results; equal points are a tie."""
    won = sum(a.points > b.points for a, b in pairs)
    lost = sum(a.points < b.points for a, b in pairs)
    return won, lost, len(pairs) - won - lost


# --- How a result reads -------------------------------------------------------

def show(r):
    """A result as the board prints it."""
    metric, s, total = SPECS[r.game].metric, r.score, r.total
    if metric == 'guesses':
        shown = 'X' if total and s > total else s
        return f'{shown}/{total}' if total else f'{shown}'
    if metric == 'connections':
        return 'VERT 🧗' if s[0] < 0 else 'perfect' if not s[0] else f'{s[0]} mistakes'
    if metric == 'time':
        return _mmss(s)
    if metric == 'timed_win':
        return 'lost' if s[0] else 'won' if s[2] else _mmss(s[3])
    if metric == 'travle':
        return 'perfect' if s[0] < 0 else format_travle_score(s).split(' (')[0]
    if metric == 'cryptic':
        return f'{s[1]} hint{"" if s[1] == 1 else "s"}'
    if metric == 'fermi':
        return f'{s[0]:g}×'
    if metric in ('maptap', 'beat'):
        return f'{s[0]:,}'
    if r.game == 'enclose':
        return f'{s}%'
    if total and total <= 10:
        return f'{s:g}/{total}'
    return f'{s:g}' if isinstance(s, float) else f'{s:,}'


def number(r):
    """One number to average and chart a result by, or None when it has none: a
    miss in Travle, an untimed or lost Gerrymandle, a Fermi with no percentile
    (its multiple runs from 1 into the thousands, so it can't be averaged)."""
    metric, s = SPECS[r.game].metric, r.score
    if metric == 'guesses':
        return min(s, r.total + 1) if r.total else s
    if metric == 'connections':
        return max(s[0], 0)
    if metric in ('maptap', 'beat'):
        return s[0]
    if metric == 'cryptic':
        return s[1]
    if metric == 'timed_win':
        return None if s[0] or s[2] else s[3]
    if metric == 'travle':
        return None if s[0] > 0 else s[1] - s[2] * (s[2] + 1) // 2
    if metric == 'fermi':
        return s[1]
    return s


def higher_is_better(game):
    return SPECS[game].metric in ('score', 'maptap', 'beat')


def show_average(game, value):
    metric = SPECS[game].metric
    if metric in ('time', 'timed_win'):
        return _mmss(round(value))
    if metric == 'travle':
        return f'+{value:.1f}'
    if metric == 'fermi':
        return f'top {round(value)}%'
    if game == 'enclose':
        return f'{value:.1f}%'
    if metric in ('guesses', 'connections', 'cryptic') or value < 10:
        return f'{value:.2f}'
    return f'{value:.1f}' if value < 100 else f'{round(value):,}'
