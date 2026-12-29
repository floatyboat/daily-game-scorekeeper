"""One server's year off pull.py's file: every archived day (src/history.py)
with the time each result came in, and each player's slice of them.

The year starts at the server's first archived day: one that joined in October
has had two months, not 351 days.
"""
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import cached_property, lru_cache
from zoneinfo import ZoneInfo

from paths import DATA
from game_parser import HIGHER_IS_BETTER
from history import SPECS, as_date, build_day

# The year being wrapped: this one, or in January the one just ended.
# WRAPPED_YEAR=<year> picks another.
YEAR = int(os.environ.get('WRAPPED_YEAR') or date.today().year - (date.today().month == 1))


def higher_is_better(game):
    return SPECS[game].metric in HIGHER_IS_BETTER


# --- What might have been -----------------------------------------------------

def runners_up(day):
    """Whoever had the best total below the crown."""
    rest = {u: p for u, p in day.totals.items() if u not in day.crowned}
    best = max(rest.values(), default=0)
    return sorted(u for u, p in rest.items() if p == best) if best else []


def margin(day, uid):
    """How far this player's total sat behind the day's best."""
    return max(day.totals.values(), default=0) - day.totals.get(uid, 0)


def placement(r, rows, players):
    """First place is worth a point for each player in the day's scored
    games, and each place below one fewer."""
    return players - sum(o.points > r.points for o in rows)


def per_game(r, rows, players):
    """A point, and one more for each player beaten."""
    return 1 + sum(o.points < r.points for o in rows)


SCALES = {'placement': placement, 'per_game': per_game}   # a failed game pays 0 on both


@lru_cache(maxsize=None)
def scale_of(day):
    """The SCALES name that reproduces every point the day froze: the one the
    archive names, or on a day it doesn't, the only one that fits. None where no
    scale fits on its own, so the day can't be added up again."""
    rows = [list(day.games[g].values()) for g in day.scored if g in day.games]
    players = len(day.scored_players)
    fits = [name for name, pay in SCALES.items()
            if all(r.points == (0 if r.poop else pay(r, rs, players)) for rs in rows for r in rs)]
    if day.scoring:
        return day.scoring if day.scoring in fits else None
    return fits[0] if len(fits) == 1 else None


def one_game_short(day, uid):
    """The one scored game this player left out, on a day they failed none of
    the others, where finishing last in it without failing would still have won
    them the day; else None. A fail is no game played, as it is none for a
    streak."""
    mine = [day.games.get(g, {}).get(uid) for g in day.scored]
    missed = [g for g, r in zip(day.scored, mine) if r is None]
    if (len(missed) != 1 or len(day.scored) < 2 or uid in day.crowned or not scale_of(day)
            or any(r.poop for r in mine if r)):
        return None
    rows = list(day.games.get(missed[0], {}).values())
    standing = [r for r in rows if not r.poop]
    totals = dict(day.totals)
    if scale_of(day) == 'placement':
        # Last place pays the players less one for each finish above it;
        # nobody else's place moves.
        totals[uid] = totals.get(uid, 0) + len(day.scored_players) - len(standing)
    else:
        # Last place beats only the failed games, and everyone above it
        # beats one more player.
        totals[uid] = totals.get(uid, 0) + 1 + len(rows) - len(standing)
        for r in standing:
            totals[r.uid] += 1
    return missed[0] if totals[uid] == max(totals.values()) else None


# --- The year -----------------------------------------------------------------

def dated(day, stamps, tz):
    """The day with the server-local time each result came in, where the
    channel's history has it: stamps is {game: {uid: ISO time}}."""
    for game, by_player in stamps.items():
        for uid, stamp in by_player.items():
            if uid in day.games.get(game, {}):
                day.games[game][uid].posted = datetime.fromisoformat(stamp).astimezone(tz)
    return day


class Server:
    """through: the last day to count, to reproduce an earlier run."""

    def __init__(self, guild_id, through='9999-12-31'):
        with open(os.path.join(DATA, f'{guild_id}.json')) as f:
            raw = json.load(f)
        self.title, self.names, self.tz_name = raw['title'], raw['names'], raw['timezone']
        self.timezone_chosen = raw.get('timezone_chosen', True)
        self.day_start, self.window = raw['day_start'], raw['window']
        tz = ZoneInfo(self.tz_name)
        self.all_days = [dated(build_day(it), raw['times'].get(it['day'], {}), tz)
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
