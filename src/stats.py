"""The long run as numbers, off a server's days (history.Day): who leads, how
often each player wins, who they are level with, and how long every streak ran.
Every place, crown and point is the one that day's board froze, so nothing here
re-scores a day.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from game_parser import game_sort_key
from history import SPECS, as_date, brief, number, show_average

RECENT = 30                 # days in a window, unless it is told otherwise
ENOUGH = 3                  # meetings in a game, or between two players, that say something
LEVEL_OFTEN = 0.2           # a game that ends level this often has no close finish to speak of


def day_before(day, n=1):
    return (as_date(day) - timedelta(days=n)).isoformat()


def place(value, values):
    """1 + how many of `values` beat this one, so a tie shares its place."""
    return 1 + sum(v > value for v in values)


@dataclass
class Standing:
    uid: str
    points: int = 0
    medals: Counter = field(default_factory=Counter)   # place -> days finished there
    finishes: dict = field(default_factory=dict)       # day -> place


@dataclass
class Rate:
    uid: str
    won: int
    played: int

    @property
    def share(self):
        return self.won / self.played


@dataclass
class Run:
    """A streak: how long, whose, in what, and the days it spans."""
    length: int
    uid: str
    game: str
    first: str
    last: str


class Window:
    """The last `length` calendar days through `end`, with all that came before
    them behind it. days: every Day the server has had, oldest first."""

    def __init__(self, days, end, length=RECENT):
        self.end = end
        self.calendar = [day_before(end, n) for n in range(length - 1, -1, -1)]
        self.history = [d for d in days if d.day <= end]
        self.days = [d for d in self.history if d.day >= self.calendar[0]]

    # --- Who won ----------------------------------------------------------------

    @cached_property
    def fields(self):
        """Every game of every day in the window, as its {uid: Result}."""
        return [rows for d in self.days for rows in d.games.values()]

    @cached_property
    def results(self):
        return [r for rows in self.fields for r in rows.values()]

    @cached_property
    def games(self):
        return {r.game for r in self.results}

    @cached_property
    def standings(self):
        """Everyone who played a game that counted, most points first."""
        out = {}
        for d in self.days:
            for uid in d.scored_players:
                s = out.setdefault(uid, Standing(uid))
                s.points += d.totals.get(uid, 0)
                if d.totals.get(uid):
                    s.finishes[d.day] = place(d.totals[uid], d.totals.values())
                    s.medals[s.finishes[d.day]] += 1
        return sorted(out.values(), key=lambda s: (-s.points, -s.medals[1], s.uid))

    def day_rates(self, minimum):
        """Days won out of days with another player in the games that counted."""
        won, played = Counter(), Counter()
        for d in self.days:
            if len(d.scored_players) >= 2:
                played.update(d.scored_players)
                won.update(d.crowned)
        return best_rates(won, played, minimum)

    def games_won(self, game=None):
        """{uid: how many games they won}, in all of them or in one."""
        return Counter(r.uid for r in self.results if r.won and game in (None, r.game))

    def game_rates(self, minimum, game=None):
        """Games won out of games somebody else played that day too, in all of
        them or in one."""
        played = Counter(r.uid for r in self.results if r.field >= 2 and game in (None, r.game))
        return best_rates(self.games_won(game), played, minimum)

    @cached_property
    def champions(self):
        """{game: (the most wins, who has that many)}, for the games contested
        ENOUGH times."""
        out = {}
        for game in self.games:
            won = self.games_won(game)
            contested = sum(len(d.games.get(game, {})) >= 2 for d in self.days)
            if contested >= ENOUGH and won:
                most = max(won.values())
                out[game] = most, sorted(uid for uid in won if won[uid] == most)
        return out

    # --- Who they beat -------------------------------------------------------------

    def against(self, uid):
        """{other player: [won, lost, level]} over every game both played."""
        out = defaultdict(lambda: [0, 0, 0])
        for rows in self.fields:
            mine = rows.get(uid)
            for other, theirs in rows.items() if mine else ():
                if other != uid:
                    out[other][0 if mine.place < theirs.place else
                               1 if mine.place > theirs.place else 2] += 1
        return out

    def rivalries(self, players):
        """[(a, b, [a won, b won, level])] between these players, a the one
        ahead, for those who met ENOUGH times: whoever meets most first."""
        pairs = [(a, b, record) for a in players for b, record in self.against(a).items()
                 if b in players and sum(record) >= ENOUGH and (record[0], a) > (record[1], b)]
        return sorted(pairs, key=lambda p: (sum(p[2]), p[0], p[1]), reverse=True)

    @cached_property
    def close_games(self):
        """{game: (whether it often ends level, how close, first, second)}: the
        closest finish in each game contested ENOUGH times, as the two results.
        How close is a share of the better score, to set one game against
        another."""
        out = {}
        for game in self.games:
            finishes = [podium(d.games.get(game, {})) for d in self.days]
            finishes = [f for f in finishes if len(f) > 1 and None not in map(size, f[:2])]
            if len(finishes) >= ENOUGH:
                a, b, *_ = min(finishes, key=lambda f: (abs(size(f[0]) - size(f[1])), f[0].key))
                played = [podium(d.games.get(game, {})) for d in self.history]
                played = [f for f in played if len(f) > 1]
                level = sum(f[0].key == f[1].key for f in played) / len(played)
                gap = abs(size(a) - size(b)) / max(size(a), size(b), 1)
                out[game] = level > LEVEL_OFTEN, gap, a, b
        return out

    # --- Streaks and reigns, over everything through the end ------------------------

    def runs(self, game=None):
        """Every streak of days with a result that wasn't failed, in one game or
        in any: a failed game keeps nothing alive, as on the board."""
        def kept_alive(day):
            played = day.games.values() if game is None else [day.games.get(game, {})]
            return {r.uid for rows in played for r in rows.values() if not r.poop}
        return spans([(d.day, kept_alive(d)) for d in self.history], game)

    def current(self, runs):
        """The streaks still going at the end of the window, longest first."""
        return sorted((r for r in runs if r.last == self.end), key=lambda r: -r.length)

    @cached_property
    def reigns(self):
        """(every run of boards in a row on top, those still going). A day with
        no board leaves the crown where it was, as the bot's own count does."""
        live, over = {}, []
        for d in self.history:
            if not d.crowned:
                continue
            for uid in [u for u in live if u not in d.crowned]:
                over.append(live.pop(uid))
            for uid in d.crowned:
                run = live.setdefault(uid, Run(0, uid, None, d.day, d.day))
                run.length, run.last = run.length + 1, d.day
        return over + list(live.values()), list(live.values())

    # --- Games ------------------------------------------------------------------

    @cached_property
    def turnout(self):
        """How many have played each game lately and ever, as game_sort_key
        takes it."""
        lately, ever = defaultdict(set), defaultdict(set)
        for d in self.history:
            for game, rows in d.games.items():
                ever[game].update(rows)
                if d.day >= day_before(self.end, RECENT - 1):
                    lately[game].update(rows)
        return {'players_30d': {g: len(uids) for g, uids in lately.items()},
                'players_total': {g: len(uids) for g, uids in ever.items()}}

    def in_order(self, games):
        """These games in the bot's order, on a page that isn't about one day:
        the most players lately first. Such a page shows no game's own streak,
        and what isn't on show doesn't sort (game_sort_key)."""
        return sorted(games, key=lambda g: game_sort_key(SPECS[g], {}, self.turnout))

    @cached_property
    def records(self):
        """{game: (its best result ever, who has had it)}, for every game played
        20 times whose best belongs to three players or fewer."""
        played = defaultdict(list)
        for d in self.history:
            for game, rows in d.games.items():
                played[game] += rows.values()
        out = {}
        for game, rows in played.items():
            best = min(rows, key=lambda r: r.key)
            holders = list(dict.fromkeys(r.uid for r in rows if brief(r) == brief(best)))
            if len(rows) >= 20 and len(holders) <= 3 and not best.poop:
                out[game] = best, holders
        return out

    def average(self, uid, game):
        """A player's average in a game, as it reads."""
        mine = [n for r in self.results if r.uid == uid and r.game == game
                and (n := number(r)) is not None]
        return show_average(game, sum(mine) / len(mine)) if mine else '–'


def podium(rows):
    """One day's results in a game, best first, without the failed ones."""
    return sorted((r for r in rows.values() if not r.poop), key=lambda r: (r.key, r.uid))


def size(r):
    """The number a result shows, to see how far apart two are. None without one."""
    return r.score[0] if SPECS[r.game].metric == 'fermi' else number(r)


def best_rates(won, played, minimum):
    rates = [Rate(uid, won[uid], n) for uid, n in played.items() if n >= minimum]
    return sorted(rates, key=lambda r: (-r.share, -r.played, r.uid))


def longest(runs):
    """{uid: the length of their longest}."""
    out = {}
    for r in runs:
        out[r.uid] = max(out.get(r.uid, 0), r.length)
    return out


def spans(played, game):
    """Runs of consecutive calendar days, from [(day, who played)] in order."""
    live, out, before = {}, [], None
    for day, uids in played:
        kept = uids if before == day_before(day) else set()
        for uid in [u for u in live if u not in kept]:
            out.append(live.pop(uid))
        for uid in sorted(uids):
            run = live.setdefault(uid, Run(0, uid, game, day, day))
            run.length, run.last = run.length + 1, day
        before = day
    return out + list(live.values())
