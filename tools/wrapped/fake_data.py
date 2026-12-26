"""Made-up results for a made-up server, to try the cards without real data:

    python3 tools/wrapped/fake_data.py && python3 tools/wrapped/cards.py test all
"""
import json
import os
import random
import sys
from datetime import datetime, timedelta

from paths import DATA, SRC

sys.path.insert(0, SRC)
from game_parser import build_games, compute_points, compute_puzzle_numbers  # noqa: E402
from server_year import YEAR  # noqa: E402

R = random.Random(4)
SCORES = {
    'wordle': lambda k: min(7, max(1, round(R.gauss(4.4 - k, 1.1)))),
    'maptap': lambda k: ((w := min(999, max(300, round(R.gauss(800 + 90 * k, 60))))), w // 2),
    'connections': lambda k: R.choice([(0, 4), (0, 4), (1, 4), (2, 4), (4, 1)]),
    'quizl': lambda k: R.randint(0, 5),
    'pips': lambda k: R.randint(60, 900),
    'minutecryptic': lambda k: ((h := R.randint(0, 5)), h, 0, 0, None),
    'gerrymandle': lambda k: (R.choice([0, 0, 0, 2]), 0, 0, R.randint(25, 400)),
    'travle': lambda k: (0, R.randint(0, 4), 0, -6),
    'fermi': lambda k: (round(R.uniform(1, 90), 2), R.randint(1, 99)),
    'dialed_sound': lambda k: round(R.uniform(30, 49), 2),
}
SKILL = {'1': .9, '2': .5, '3': .1, '4': -.2, '5': -.6, '6': 0}
KEEN = {'1': .9, '2': .6, '3': .5, '4': .3, '5': .45, '6': .02}
HABIT = {'4': ('maptap',), '5': ('wordle', 'maptap', 'connections')}
days, times = [], {}
for i in range(353):
    ref = datetime(YEAR, 1, 1) + timedelta(days=i)
    day = ref.strftime('%Y-%m-%d')
    games = {}
    for game, roll in SCORES.items():
        rows = {u: roll(SKILL[u]) for u in SKILL
                if R.random() < KEEN[u] * (1 if game in HABIT.get(u, SCORES) else .03)}
        if rows:
            built = [g for g in build_games(compute_puzzle_numbers(ref)) if g.key == game]
            points = compute_points({game: rows}, built)
            games[game] = {u: {'score': s, 'points': points.get(u, 0)} for u, s in rows.items()}
            for u in rows:
                at = ref + timedelta(hours=R.triangular(8, 23, 13), minutes=R.random() * 60)
                times.setdefault(day, {}).setdefault(game, {})[u] = at.isoformat() + '-05:00'
    if games:
        days.append({'day': day, 'games': games, 'puzzles': {}})
os.makedirs(DATA, exist_ok=True)
with open(os.path.join(DATA, 'test.json'), 'w') as f:
    json.dump({'title': 'Test server', 'timezone': 'America/New_York', 'day_start': 3, 'window': 21,
               'names': {'1': 'Ada', '2': 'Grace', '3': 'A very long display name here', '4': 'Linus',
                         '5': 'Margaret', '6': 'Dennis'}, 'days': days, 'times': times}, f)
