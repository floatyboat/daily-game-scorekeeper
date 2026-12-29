"""A closed or running day as numbers: every result with its place in the field,
and what the day's board added up to. Built from the item a day is archived as
(store.day_data), so a day still open reads exactly as it will once it closes.

The points a day froze decide its places and its crown, as they did on the
board that posted them, so nothing here re-scores the past.
"""
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace

from game_parser import (ACED, GAME_SPECS, SCORING_OFF, _mmss, crowned, format_travle_score,
                         is_poop, performance_tier, puzzle_label, score_sort_key, scored_totals)

SPECS = {spec.key: spec for spec in GAME_SPECS}


def as_date(day):
    return datetime.strptime(day, '%Y-%m-%d').date()


def short_date(day):
    """'Mar 4'."""
    date = as_date(day)
    return f'{date:%b} {date.day}'


def normalize(game, score):
    """An archived score in the shape today's parser emits. Older shares froze
    less for a few games: Chainle and Fermi no share of the field, Minute
    Cryptic the bare hint count and then, for some weeks, no par."""
    metric = SPECS[game].metric
    if isinstance(score, (list, tuple)):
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
    place: int = 0            # 1 is the day's best in the game; ties share it
    field: int = 0            # how many played the game that day
    posted: datetime = None   # when it came in, where that is known
    share: str = None         # the text it came in, where that is known

    @property
    def key(self):
        """Lower is better."""
        return score_sort_key(SPECS[self.game].metric, self.score)

    @property
    def won(self):
        """First, or level with it, against at least one other player."""
        return self.place == 1 and self.field >= 2 and not self.poop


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

    @property
    def players(self):
        """Everyone with a result, in an order that never changes, so that a
        tie between two of them always goes the same way."""
        return sorted({u for rows in self.games.values() for u in rows})

    def puzzle(self, game):
        """Which of a game's puzzles the day had, as its board says it: '#1234'."""
        date = datetime.fromisoformat(self.day)
        return puzzle_label(SPECS[game].puzzle(date), date)


def build_day(item):
    """The Day an archived item holds (store.fetch_days, or store.day_data for
    one not archived yet, with its 'day')."""
    games, puzzles, scoring = {}, item.get('puzzles') or {}, item.get('scoring')
    for game, scores in item['games'].items():
        spec = SPECS.get(game)
        if not spec:
            continue
        total = int(puzzles.get(spec.total_key, spec.total)) if spec.total_key else spec.total
        scale = SimpleNamespace(metric=spec.metric, total=total, ace=spec.ace,
                                breakpoints=spec.breakpoints)
        rows = {}
        for uid, rec in scores.items():
            score = normalize(game, rec['score'])
            rows[uid] = Result(
                day=item['day'], game=game, uid=uid, score=score, total=total,
                points=int(rec.get('points') or 0), poop=is_poop(spec.metric, score, total),
                aced=performance_tier(scale, score) == ACED)
        _place(rows.values(), by_score=scoring == SCORING_OFF)
        games[game] = rows
    totals = scored_totals({g: {u: r.points for u, r in rows.items()}
                            for g, rows in games.items()}, item.get('rotation'))
    return Day(item['day'], games, totals, crowned(totals), item.get('rotation'), scoring)


def _place(rows, by_score):
    """Set each result's place in one game: by the points it earned, or by the
    score itself on a server that gives no points."""
    rank = (lambda r: r.key) if by_score else (lambda r: -r.points)
    for r in rows:
        r.place = 1 + sum(rank(o) < rank(r) for o in rows)
        r.field = len(rows)


# --- How a result reads -------------------------------------------------------

def show(r):
    """A result as the board prints it."""
    spec, s, total = SPECS[r.game], r.score, r.total
    metric = spec.metric
    if metric == 'guesses':
        shown = 'X' if total and s > total else s
        return f'{shown}/{total}' if total else f'{shown}'
    if metric == 'connections':
        return 'VERT 🧗' if s[0] < 0 else 'perfect' if not s[0] else f'{s[0]} mistakes'
    if metric == 'time':
        return _mmss(s)
    if metric == 'timed_win':
        return ('won' if s[2] else _mmss(s[3]), 'tied', 'lost')[s[0]]
    if metric == 'travle':
        return 'perfect' if s[0] < 0 else format_travle_score(s).split(' (')[0]
    if metric == 'cryptic':
        return f'{s[1]} hint{"" if s[1] == 1 else "s"}'
    if metric == 'fermi':
        return f'{s[0]:g}×'
    if metric in ('maptap', 'beat'):
        return f'{s[0]:,}'
    if spec.unit:
        return f'{s}{spec.unit}'
    if total and total <= 10:
        return f'{s:g}/{total}'
    return f'{s:g}' if isinstance(s, float) else f'{s:,}'


def printed(r):
    """The same, kept to what fits a cell."""
    if SPECS[r.game].metric == 'connections':
        return f'{r.score[0]}/{r.total}' if r.score[0] >= 0 else 'VERT'
    return show(r)


def brief(r):
    """The same again without a word in it, short enough to share a line with a
    name."""
    return {'perfect': '+0'}.get(printed(r), printed(r))


def detail(r, rows):
    """What ranks a result among the day's others in its game (rows) that its
    score alone doesn't show, '' when nothing does: the help it took, or the
    tiebreak against one that prints alike."""
    def count(n, what):
        return f'{n} {what}{"" if n == 1 else "s"}' if n else ''

    metric, s = SPECS[r.game].metric, r.score
    split = any(printed(o) == printed(r) and o.place != r.place for o in rows)
    if metric in ('timed_win', 'travle'):
        hints = count(s[1 if metric == 'timed_win' else 2], 'hint')
        return hints or (f'{-s[3]} in order' if metric == 'travle' and split else '')
    if metric == 'cryptic':
        return count(s[2], 'letter')
    if metric == 'connections' and s[0] == r.total:
        return f'{s[1]} solved'
    return f'{s[1]} raw' if metric == 'maptap' and split else ''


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


def show_average(game, value):
    metric, unit = SPECS[game].metric, SPECS[game].unit
    if metric in ('time', 'timed_win'):
        return _mmss(round(value))
    if metric == 'travle':
        return f'+{value:.1f}'
    if metric == 'fermi':
        return f'top {round(value)}%'
    if unit:
        return f'{value:.1f}{unit}'
    if metric in ('guesses', 'connections', 'cryptic') or value < 10:
        return f'{value:.2f}'
    return f'{value:.1f}' if value < 100 else f'{round(value):,}'
