"""'You were a ___', with the number that earned it.

overall  the trait a player stands out on most: each one scored as a z-score
         among the server's regulars, counting only those whose own bar they
         clear, so a label means what it says however the field compares
clock    the time of day they played most of their games
"""
import statistics
from collections import Counter, namedtuple
from datetime import datetime

import paths  # noqa: F401  (puts src/ on the path)
from history import SPECS, as_date

REGULAR_DAYS = 20      # fewer days played than this and a player is a Drop-In
MIN_RESULTS = 20       # what a rate needs under it
MIN_DATED = 10         # results with a known hour that say when someone plays


def share(part, whole):
    return f'**{round(100 * part / whole)}%**'


def top_game(p):
    return next(iter(p.plays.most_common(1)))


def weekend_days(p):
    return sum(as_date(x.day).weekday() >= 5 for x in p.days)


def aces(p):
    return sum(r.aced for r in p.results)


def loyal_days(p):
    return sum(p.uid in x.games.get(top_game(p)[0], {}) for x in p.days)


def seconds(p):
    """Second places, for a player with more of them than wins."""
    k = sum(r.place == 2 and not r.poop for r in p.contested)
    return k if k > p.wins else 0


def among_games(value):
    """A trait about one game among several, which says nothing in a server
    that tracks only one."""
    return lambda p: value(p) if len(p.server.games) > 1 else None


def rate(part, whole):
    """A trait's value as a rate, or None with too little under it."""
    return lambda p: part(p) / whole(p) if whole(p) >= MIN_RESULTS else None


n_results, n_days, n_contested = (lambda p: len(p.results), lambda p: len(p.days),
                                  lambda p: len(p.contested))

# value: Player -> number or None; bar: the least value that earns the label.
Trait = namedtuple('Trait', 'label emoji value bar star')
TRAITS = (
    Trait('Champion', '🏆', rate(lambda p: p.crowns, n_days), .25,
          lambda p: f'You won {share(p.crowns, len(p.days))} of the days you played'),
    Trait('Ironman', '🦾', lambda p: len(p.days) / len(p.server.calendar), .8,
          lambda p: f'You played **{len(p.days)} of {len(p.server.calendar)} days**'),
    Trait('Completionist', '🧩', rate(n_results, n_days), 3,
          lambda p: f'You played **{len(p.results) / len(p.days):.1f} games a day**'),
    Trait('Sharpshooter', '🎯', rate(lambda p: p.wins, n_contested), .4,
          lambda p: f'You won {share(p.wins, len(p.contested))} of your games against someone'),
    Trait('Perfectionist', '💯', rate(aces, n_results), .05,
          lambda p: f'You aced **{aces(p)} games**, one in {round(len(p.results) / aces(p))}'),
    Trait('Explorer', '🧭', lambda p: len(p.plays), 10,
          lambda p: f'You played **{len(p.plays)} different games**'),
    Trait('Specialist', '🔬', among_games(rate(lambda p: top_game(p)[1], n_results)), .5,
          lambda p: f'You played {SPECS[top_game(p)[0]].title} '
                    f'{share(top_game(p)[1], len(p.results))} of the time'),
    Trait('Loyalist', '💙', among_games(rate(loyal_days, n_days)), .85,
          lambda p: f'You played {SPECS[top_game(p)[0]].title} on '
                    f'{share(loyal_days(p), len(p.days))} of your days'),
    Trait('Weekend Warrior', '🏖️', rate(weekend_days, n_days), .35,
          lambda p: f'{share(weekend_days(p), len(p.days))} of the days you played were weekends'),
    Trait('Nine-to-Fiver', '💼', rate(lambda p: len(p.days) - weekend_days(p), n_days), .95,
          lambda p: f'{share(len(p.days) - weekend_days(p), len(p.days))} of the days you '
                    'played were weekdays'),
    Trait('Trailblazer', '🚀', lambda p: len(p.pioneered), 2,
          lambda p: f'You played **{len(p.pioneered)} games** here first'),
    Trait('Bridesmaid', '🥈', rate(seconds, n_contested), .3,
          lambda p: f'You came second in {share(seconds(p), len(p.contested))} of your games'),
)

# The small hours belong to the night before, whatever day a result counts for.
CLOCK = (
    (4, 8, 'Early Bird', '🐦'), (8, 11, 'Morning Person', '☕'),
    (11, 14, 'Lunch-Break Player', '🥪'), (14, 18, 'Afternoon Player', '🌤️'),
    (18, 21, 'Prime-Time Player', '📺'), (21, 28, 'Late-Night Warrior', '🌙'),
)


def standing(p, trait, regulars):
    """How far a player stands out on a trait whose bar they clear: a z-score
    among the server's regulars or, with too few regulars to compare, how far
    past the bar they are. None where it can't set them apart."""
    mine = trait.value(p)
    if mine is None or mine < trait.bar:
        return None
    if len(regulars) < 3:
        return mine / trait.bar - 1
    field = [v for v in map(trait.value, regulars) if v is not None]
    # A trait the whole field shares sets no one apart.
    spread = statistics.pstdev(field) if len(field) >= 3 else 0
    return (mine - statistics.mean(field)) / spread if spread else None


def overall(p):
    """{label, emoji, star, also}: the trait they stand out on most, and up to
    two more they stand out on almost as far (a z-score of 1, or twice the bar)."""
    if len(p.days) < REGULAR_DAYS:
        days, n = len(p.days), len(p.results)
        return {'label': 'Drop-In', 'emoji': '👋', 'also': [],
                'star': f'You played **{days} day{"s" * (days != 1)}**, {n} game{"s" * (n != 1)}'}
    regulars = [q for q in p.server.players.values() if len(q.days) >= REGULAR_DAYS]
    ranked = sorted(((z, t) for t in TRAITS if (z := standing(p, t, regulars)) is not None),
                    key=lambda zt: -zt[0])
    if not ranked:
        return {'label': 'Regular', 'emoji': '🗓️', 'also': [],
                'star': f'You played **{len(p.days)} days**'}
    best = ranked[0][1]
    return {'label': best.label, 'emoji': best.emoji, 'star': best.star(p),
            'also': [(t.emoji, t.label) for z, t in ranked[1:3] if z >= 1]}


def by_clock(p):
    """{label, emoji, star}, or None with too few results dated, or in a
    server that never set its timezone: its clock is UTC, not its players'."""
    if len(p.dated) < MIN_DATED or not p.server.timezone_chosen:
        return None

    def band(hour):
        h = hour if hour >= 4 else hour + 24
        return next(b for b in CLOCK if b[0] <= h < b[1])

    def hour_name(h):
        return datetime(2000, 1, 1, h % 24).strftime('%-I %p').lower()

    hours = Counter(r.posted.hour for r in p.dated)
    best, k = Counter(band(r.posted.hour) for r in p.dated).most_common(1)[0]
    peak = hours.most_common(1)[0][0]
    star = (f'You played {share(k, len(p.dated))} of your games between '
            f'{hour_name(best[0])} and {hour_name(best[1])}')
    if band(peak) == best:
        star += f', peaking at {hour_name(peak)}'
    return {'label': best[2], 'emoji': best[3], 'star': star}
