"""A player's year as the numbers and series the cards draw."""
import statistics
from collections import Counter, defaultdict

from charts import nice_step
from labels import by_clock, overall
from history import SPECS, as_date, number, show, show_average
from server_year import higher_is_better, margin, one_game_short, record, runners_up

TOP_RIVALS = 5
ROLLING_PLAYS = 10
MIN_AVERAGE_PLAYS = 20      # results behind an average that is ranked

# Which games get a card: some the player plays most, some they win at.
PLAYED_CARDS, WIN_CARDS = 3, 2
TOP_GAMES = PLAYED_CARDS + WIN_CARDS
MIN_PLAYS = 10              # results that make a game one they play a lot
MIN_CONTESTED, MIN_WINS = 5, 3
PRIOR_GAMES = 5             # how many games at the player's usual rate each
                            # win rate is blended with, so that 3 from 3 can't
                            # outrank 24 from 35
GOOD_RATE = .5              # a win rate the cards highlight
EVEN = .1                   # how far from half a record can be and still be close


def buckets(labels, counts):
    return [(label, counts[label]) for label in labels]


def distribution(game, rows):
    """[(label, count)] on the game's own scale, best or lowest first. The
    labels say what they count; the card doesn't."""
    metric, total = SPECS[game].metric, rows[0].total
    if metric == 'guesses' and total:
        counts = Counter('X' if r.score > total else str(r.score) for r in rows)
        return buckets([str(n) for n in range(1, total + 1)] + ['X'], counts)
    if metric == 'connections':
        misses = ['perfect', '1 mistake', '2 mistakes', '3 mistakes']
        counts = Counter('VERT' if r.score[0] < 0 else 'lost' if r.score[0] >= r.total
                         else misses[r.score[0]] for r in rows)
        return buckets(['VERT'] * ('VERT' in counts) + misses + ['lost'], counts)
    if metric == 'travle':
        counts = Counter('perfect' if r.score[0] < 0 else 'missed' if r.score[0] > 0
                         else f'+{number(r)}' if number(r) < 3 else '+3 up' for r in rows)
        return buckets(['perfect', '+0', '+1', '+2', '+3 up', 'missed'], counts)
    if metric == 'cryptic':
        hints = ['0 hints', '1 hint', '2 hints', '3 hints', '4+ hints']
        return buckets(hints, Counter(hints[min(number(r), 4)] for r in rows))
    if metric == 'fermi':
        counts = Counter('top 10%' if v <= 10 else 'top 25%' if v <= 25 else 'top 50%' if v <= 50
                         else 'lower half' for v in map(number, rows) if v is not None)
        return buckets(['top 10%', 'top 25%', 'top 50%', 'lower half'], counts)

    values = sorted(v for v in map(number, rows) if v is not None)
    missed = len(rows) - len(values)
    out = []
    if values:
        whole = all(float(v).is_integer() for v in values)
        clock = metric in ('time', 'timed_win')
        if whole and not clock and values[-1] - values[0] <= 8:
            counts = Counter(int(v) for v in values)
            return [(str(n), counts[n]) for n in range(int(values[0]), int(values[-1]) + 1)]
        # Bins cover the middle 90%, with a bucket at each end for the rest, so
        # one 36-minute Pips can't stretch the chart.
        edge = len(values) - 1 if len(values) >= 20 else 0
        lo, hi = values[int(.05 * edge)], values[int(.95 * edge) if edge else -1]
        step = nice_step(hi - lo, 6, clock)
        step = max(1, round(step)) if whole else step
        first = lo // step * step
        bins = int((hi - first) // step) + 1
        counts = Counter(min(max(int((v - first) // step), -1), bins) for v in values)

        def mark(i):
            v = first + i * step
            if clock:
                return f'{int(v) // 60}m' if v % 60 == 0 else f'{int(v) // 60}:{int(v) % 60:02d}'
            return f'{v:g}' if v < 1000 else f'{v / 1000:g}k'
        out = [(f'<{mark(0)}', counts[-1])] if counts[-1] else []
        out += [(f'<{mark(i + 1)}' if clock else mark(i), counts[i]) for i in range(bins)]
        out += [(f'{mark(bins)}+', counts[bins])] if counts[bins] else []
    return out + ([('not won', missed)] if missed else [])


class Profile:
    def __init__(self, server, uid):
        self.server, self.p, self.uid = server, server.players[uid], uid
        self.name = server.name(uid)
        self.games = [self.game(g) for g, _ in self.p.plays.most_common()]
        self.picks = self.card_games()
        self.labels = overall(self.p), by_clock(self.p)
        self.rivals = self.rival_list()

    # --- the whole year ---------------------------------------------------------

    def overview(self):
        p, s = self.p, self.server
        won, lost, _ = record([pair for pairs in p.meetings.values() for pair in pairs])
        return {
            'days': len(p.days), 'of_days': len(s.calendar),
            'days_rank': s.rank(p, lambda q: len(q.days)),
            'results': len(p.results),
            'server_results': sum(len(q.results) for q in s.players.values()),
            'crowns': p.crowns, 'crowns_rank': s.rank(p, lambda q: q.crowns),
            'points': p.points, 'points_rank': s.rank(p, lambda q: q.points),
            'wins': p.wins, 'contested': len(p.contested), 'h2h': (won, lost),
            'best_place': min((r.place for r in p.contested if not r.poop), default=None),
            'good': self.wins_often([r for q in s.players.values() for r in q.contested]),
            'streak': p.streak(), 'aces': sum(r.aced for r in p.results),
            'fails': sum(r.poop for r in p.results)}

    def calendar(self):
        """(day, results, won the day) for every day of the server's year."""
        out = []
        for day in self.server.calendar:
            x = self.server.by_day.get(day)
            out.append((day, sum(self.uid in rows for rows in x.games.values()) if x else 0,
                        bool(x) and self.uid in x.crowned))
        return out

    def by_month(self):
        out = []
        for m in self.server.months:
            rows = [r for r in self.p.contested if as_date(r.day).month == m]
            out.append({'month': m,
                        'results': sum(as_date(r.day).month == m for r in self.p.results),
                        'crowns': sum(self.uid in x.crowned for x in self.p.days
                                      if as_date(x.day).month == m),
                        'win_rate': sum(r.won for r in rows) / len(rows) if rows else 0})
        return out

    def by_weekday(self):
        out = []
        for wd in range(7):
            days = [x for x in self.p.days if as_date(x.day).weekday() == wd]
            crowns = sum(self.uid in x.crowned for x in days)
            out.append({'results': sum(as_date(r.day).weekday() == wd for r in self.p.results),
                        'crown_rate': crowns / len(days) if days else 0})
        return out

    def by_hour(self):
        counts = Counter(r.posted.hour for r in self.p.dated)
        return [counts[h] for h in range(24)]

    def points_race(self, others=3):
        """{uid: running board points by day}, this player and the biggest
        other earners."""
        field = sorted((q for q in self.server.players.values() if q is not self.p),
                       key=lambda q: -q.points)[:others]
        out = {}
        for q in [self.p, *field]:
            run, line = 0, []
            for day in self.server.calendar:
                x = self.server.by_day.get(day)
                run += x.totals.get(q.uid, 0) if x else 0
                line.append(run)
            out[q.uid] = line
        return out

    # --- one game ---------------------------------------------------------------

    def game(self, key):
        mine = sorted((r for r in self.p.results if r.game == key), key=lambda r: r.day)
        field = self.server.results(key)
        contested = [r for r in mine if r.field >= 2]
        trend = [(r.day, number(r)) for r in mine if number(r) is not None]
        server = [v for v in map(number, field) if v is not None]
        winners = Counter(r.uid for r in field if r.won)
        run = best_run = 0
        for r in contested:
            run = run + 1 if r.won else 0
            best_run = max(best_run, run)
        placed = [r.place for r in contested if not r.poop]
        opponents = {uid: [(a, b) for a, b in pairs if a.game == key]
                     for uid, pairs in self.p.meetings.items()}
        closest = sorted((o for o in opponents.items() if o[1]), key=lambda o: -len(o[1]))[:3]
        best = min(mine, key=lambda r: (r.key, r.day))
        months = Counter(as_date(r.day).month for r in mine)
        wins = sum(r.won for r in contested)
        average = statistics.mean(v for _, v in trend) if trend else None
        return {
            'key': key, 'title': SPECS[key].title, 'emoji': SPECS[key].emoji,
            'plays': len(mine), 'share': len(mine) / len(field),
            'wins': wins, 'contested': len(contested),
            'good': self.wins_often([r for r in field if r.field >= 2]),
            'wins_rank': 1 + sum(k > wins for k in winners.values()),
            'win_run': best_run, 'leaders': winners.most_common(5),
            'best_place': min(placed, default=None),
            'podiums': sum(place <= 3 for place in placed),
            'average': average, 'average_rank': self.average_rank(key, field),
            'server_average': statistics.mean(server) if server else None,
            'best': show(best), 'best_day': best.day, 'streak': self.p.streak(key)[0],
            'aces': sum(r.aced for r in mine), 'fails': sum(r.poop for r in mine),
            'trend': trend,
            'rolling': [statistics.mean(v for _, v in trend[max(0, i - ROLLING_PLAYS + 1):i + 1])
                        for i in range(len(trend))],
            'distribution': distribution(key, mine),
            'rivals': [(uid, *record(pairs)) for uid, pairs in closest],
            'months': [months[m] for m in self.server.months]}

    def average_rank(self, key, field):
        """Where this player's average stands among everyone with enough
        results in the game for one, or None without enough of their own."""
        values = defaultdict(list)
        for r in field:
            if number(r) is not None:
                values[r.uid].append(number(r))
        means = {u: statistics.mean(v) for u, v in values.items() if len(v) >= MIN_AVERAGE_PLAYS}
        if self.uid not in means:
            return None
        mine = means[self.uid]
        return 1 + sum(m > mine if higher_is_better(key) else m < mine for m in means.values())

    def wins_often(self, results):
        """Whether this player's win rate in everyone's contested results, of
        one game or of all, is a good one: at least half or, where a big field
        keeps that out of reach, twice the rate of everyone else there."""
        mine = [r.won for r in results if r.uid == self.uid]
        rest = [r.won for r in results if r.uid != self.uid]
        if sum(mine) < MIN_WINS:
            return False
        rate = sum(mine) / len(mine)
        return rate >= GOOD_RATE or rate >= 2 * sum(rest) / len(rest)

    def card_games(self):
        """[(game, 'played' | 'wins')]: the games that get a card. The most
        played first, then the ones they win at most often that aren't
        already there, each better than their usual win rate. Either kind
        takes the seats the other can't fill."""
        usual = self.p.wins / len(self.p.contested) if self.p.contested else 0

        def strength(g):
            return (g['wins'] + PRIOR_GAMES * usual) / (g['contested'] + PRIOR_GAMES)
        played = [g for g in self.games if g['plays'] >= MIN_PLAYS] or self.games[:1]
        strong = sorted((g for g in self.games
                         if g['contested'] >= MIN_CONTESTED and g['wins'] >= MIN_WINS
                         and g['wins'] / g['contested'] > usual), key=strength, reverse=True)
        often = played[:PLAYED_CARDS]
        best = [g for g in strong if g not in often][:WIN_CARDS]
        for pool, seats in ((strong, best), (played, often)):
            for g in pool:
                if len(often) + len(best) < PLAYED_CARDS + WIN_CARDS and g not in often + best:
                    seats.append(g)
        return [(g, 'played') for g in often] + [(g, 'wins') for g in best]

    def top_games(self):
        """The games with a card of their own, and the next most played in any
        seats those leave: most played first."""
        picked = [g for g, _ in self.picks]
        spare = [g for g in self.games if g not in picked][:TOP_GAMES - len(picked)]
        return [g for g in self.games if g in picked + spare]

    # --- rivals -----------------------------------------------------------------

    def rival_list(self):
        out = []
        for uid, pairs in sorted(self.p.meetings.items(), key=lambda m: -len(m[1]))[:TOP_RIVALS]:
            by_game, by_day = defaultdict(list), Counter()
            for a, b in pairs:
                by_game[a.game].append((a, b))
                by_day[a.day] += (a.points > b.points) - (a.points < b.points)
            both = [x for x in self.p.days if uid in x.players]
            ahead = [x.totals.get(self.uid, 0) - x.totals.get(uid, 0) for x in both]
            run, lead = 0, []
            for day in self.server.calendar:
                run += by_day[day]
                lead.append(run)
            out.append({'uid': uid, 'name': self.server.name(uid), 'meetings': len(pairs),
                        'record': record(pairs), 'lead': lead,
                        'by_game': {g: record(rows) for g, rows in by_game.items()},
                        'days': (sum(d > 0 for d in ahead), sum(d < 0 for d in ahead))})
        return out

    def superlatives(self):
        """{award: (uid, *numbers)}, each only where the year supports it."""
        records = {uid: record(pairs) for uid, pairs in self.p.meetings.items()}
        regular = {u: r for u, r in records.items() if r[0] + r[1] >= 30}
        close = {u: r for u, r in records.items() if r[0] + r[1] >= 60}
        out = {}
        if regular:
            worst = min(regular, key=lambda u: regular[u][0] / sum(regular[u][:2]))
            best = max(regular, key=lambda u: regular[u][0] / sum(regular[u][:2]))
            if regular[best][0] > regular[best][1]:
                out['victim'] = (best, *regular[best][:2])
            if worst != best or 'victim' not in out:
                out['nemesis'] = (worst, *regular[worst][:2])
        if close:
            even = min(close, key=lambda u: abs(close[u][0] - close[u][1]) / sum(close[u][:2]))
            out['closest'] = (even, *close[even][:2])
        ties = {u: Counter(a.game for a, b in pairs if a.points == b.points and a.key == b.key)
                for u, pairs in self.p.meetings.items()}
        twin = max(ties, key=lambda u: ties[u].total(), default=None)
        if twin and ties[twin]:
            out['twin'] = (twin, ties[twin].total(), ties[twin].most_common(1)[0][0])
        thieves = Counter(u for x in self.p.days if self.uid in runners_up(x) for u in x.crowned)
        if thieves:
            out['thief'] = thieves.most_common(1)[0]
        buddies = Counter(u for x in self.p.days for u in x.players if u != self.uid)
        if buddies:
            out['buddy'] = buddies.most_common(1)[0]
        return out

    def matchups(self):
        """Single-game rivalries of 20 decided games or more, as (uid, game,
        won, lost): the close ones, closest first, and past a 60-40 record the
        ones they own and the ones that own them."""
        rows = []
        for uid, pairs in self.p.meetings.items():
            for game in sorted({a.game for a, _ in pairs}):
                won, lost, _ = record([(a, b) for a, b in pairs if a.game == game])
                if won + lost >= 20:
                    rows.append((uid, game, won, lost))

        def share(r):
            return r[2] / (r[2] + r[3])

        def tilt(r):
            return abs(share(r) - .5)
        return {'fierce': sorted((r for r in rows if tilt(r) <= EVEN),
                                 key=lambda r: (tilt(r), -r[2] - r[3]))[:3],
                'owned': sorted((r for r in rows if share(r) > .5 + EVEN),
                                key=share, reverse=True)[:2],
                'owns_you': sorted((r for r in rows if share(r) < .5 - EVEN), key=share)[:2]}

    def close_calls(self):
        """Days won and lost by one point and days the crown was shared, each
        as (how many, (who was most often on the other end, how often)); days
        the one game left out would have won with any result short of a fail,
        as (how many, (the game most often left out, how often)); and the
        closest single
        game won and lost, as (theirs, mine) results."""
        days = self.p.days

        def tally(picked, others):
            who = Counter(u for x in picked for u in others(x) if u != self.uid)
            return len(picked), (who.most_common(1)[0] if who else None)
        finishes = {1: [], 2: []}
        for r in self.p.contested:
            if SPECS[r.game].metric not in ('maptap', 'score', 'beat', 'time') or r.poop:
                continue
            rows = self.server.by_day[r.day].games[r.game].values()
            top = [o for o in rows if o.place == 1]
            second = [o for o in rows if o.place == 2]
            if r.place in finishes and len(top) == 1 and len(second) == 1:
                other = (second if r.place == 1 else top)[0]
                gap = abs(number(r) - number(other)) / (r.total or 600)
                finishes[r.place].append((gap, r.day, r, other))
        nearest = {k: min(v, key=lambda f: f[:2])[2:] if v else None for k, v in finishes.items()}
        left_out = Counter(g for g in (one_game_short(x, self.uid) for x in days) if g)
        return {
            'won_by_one': tally([x for x in days if x.crowned == [self.uid] and runners_up(x)
                                 and margin(x, runners_up(x)[0]) == 1], runners_up),
            'lost_by_one': tally([x for x in days if x.crowned and margin(x, self.uid) == 1],
                                 lambda x: x.crowned),
            'shared': tally([x for x in days if self.uid in x.crowned and len(x.crowned) > 1],
                            lambda x: x.crowned),
            'one_short': (left_out.total(), left_out.most_common(1)[0] if left_out else None),
            'photo': nearest[1], 'heartbreak': nearest[2]}


def average_text(game, value):
    return '–' if value is None else show_average(game, value)
