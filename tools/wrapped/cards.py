"""One player's year as a deck of 4:5 cards, up to the ten images Discord takes
in a message: HTML drawn from a Profile, turned into PNGs by snap (snap/build.sh).

    python3 tools/wrapped/cards.py <guild_id> <user_id>=<folder> ...
    python3 tools/wrapped/cards.py <guild_id> all

Decks go to reports/wrapped/out: <folder>/ for each user named, or for `all`,
everyone who gets one, the most days played first, in <guild_id>/NN/, with the
captions post.py takes in <guild_id>/captions.txt and the list dm.py sends from
in <guild_id>/decks.json.

No card explains itself under or beside a title. The words are about "you",
never about what results did, and gold is for wins: days won and good win rates.
Nothing fades: every fill is a flat color.

Each card checks its own fit as it loads; one whose content runs into the
footer or out of its box is named in what this prints.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from html import escape

import charts as C
from labels import MIN_DATED
from profile_data import TOP_GAMES, Profile, average_text
from paths import OUT, SNAP
from history import SPECS, as_date, short_date, show
from server_year import YEAR, Server, higher_is_better

MORE_THAN_DAYS = 20           # who gets a deck: players with more days than this

WIDTH, HEIGHT = 540, 675      # CSS px; the PNG is twice that
WIDE = WIDTH - 44 - 26        # a chart across the card, inside its panel
HALF = (WIDTH - 44 - 10) // 2 - 26
MAX_CARDS = 10
TABLE_ROWS = 22
GRID_GAMES = 6
RENDERS = 4                   # cards drawn at once
RACE_PLACES = 4               # only the top of the points sees the points race
GAP_DAYS = 14                 # a break this long in a game breaks its line
NAME_LENGTH = 22              # the longest name an award or a close call shows


CSS = f'''
* {{ box-sizing: border-box; }}
body {{ margin: 0; width: {WIDTH}px; background: {C.PLANE}; color: {C.INK};
       font-family: {C.FONT}; -webkit-font-smoothing: antialiased; }}
.card {{ width: {WIDTH}px; height: {HEIGHT}px; padding: 22px 22px 0; position: relative;
        overflow: hidden; }}
.accent {{ position: absolute; inset: 0 0 auto 0; height: 4px;
          background: {C.YOU}; }}
.kicker {{ font-size: 10.5px; letter-spacing: .16em; text-transform: uppercase;
          color: {C.INK_2}; font-weight: 650; }}
h1 {{ font-size: 30px; font-weight: 800; letter-spacing: -.02em; margin: 3px 0 2px;
     line-height: 1.1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.panel {{ background: {C.SURFACE}; border-radius: 14px; padding: 11px 13px 10px;
         margin-top: 10px; }}
.panel svg, .split svg {{ display: block; }}
h3 {{ font-size: 11.5px; font-weight: 600; color: {C.INK_2}; margin: 0 0 7px;
     white-space: nowrap; }}
.row {{ display: flex; gap: 10px; }}
.row > .panel {{ flex: 1; min-width: 0; }}
.tiles {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-top: 12px; }}
.across {{ display: grid; grid-template-columns: none; grid-auto-flow: column;
           grid-auto-columns: 1fr; gap: 8px; }}
.across + .across {{ margin-top: 8px; }}
.tile {{ background: {C.SURFACE}; border-radius: 12px; padding: 9px 10px 8px; min-width: 0; }}
.value {{ font-size: 21px; font-weight: 750; letter-spacing: -.01em; white-space: nowrap; }}
.under {{ font-size: 10.5px; color: {C.INK_2}; margin-top: 2px; line-height: 1.3; }}
.rank {{ font-size: 10px; color: {C.INK}; background: #2b2b2b; border-radius: 99px;
        padding: 1px 6px; font-weight: 600; }}
.value .rank {{ margin-left: 4px; vertical-align: 3px; }}
.good {{ background: {C.CROWN_FILL}; box-shadow: inset 0 0 0 1px {C.CROWN}; }}
.dot {{ display: inline-block; width: 5px; height: 5px; border-radius: 50%;
       background: {C.CROWN}; margin-right: 4px; vertical-align: 2px; }}
td .good {{ border-radius: 99px; padding: 1px 6px; margin-right: -6px; font-weight: 700; }}
.two {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 12px; }}
.two > :last-child:nth-child(odd) {{ grid-column: 1 / -1; }}
.label {{ background: {C.blend(C.SURFACE, C.YOU, .08)}; border-radius: 14px;
         padding: 10px 12px; font-size: 11px; color: {C.INK_2}; line-height: 1.3; }}
.label .kicker, .award .kicker {{ font-size: 10px; letter-spacing: .11em; }}
.label .name {{ font-size: 18px; font-weight: 750; color: {C.INK}; margin: 3px 0; }}
.also {{ font-size: 11px; color: {C.INK_2}; margin-top: 5px; }}
b {{ color: {C.INK}; font-weight: 650; }}
.award {{ background: {C.SURFACE}; border-radius: 14px; padding: 8px 12px; font-size: 11px;
         color: {C.INK_2}; }}
.award .name {{ font-size: 15px; font-weight: 750; color: {C.INK}; margin: 2px 0 1px; }}
.section {{ font-size: 11.5px; font-weight: 600; color: {C.INK_2}; margin: 14px 2px 8px; }}
.list {{ font-size: 11.5px; line-height: 1.6; }}
.list div {{ display: flex; justify-content: space-between; gap: 8px; white-space: nowrap; }}
.list span {{ overflow: hidden; text-overflow: ellipsis; }}
.list b {{ font-variant-numeric: tabular-nums; }}
.rival {{ display: grid; grid-template-columns: 1fr 112px; gap: 12px; align-items: center;
         padding: 9px 0; border-top: 1px solid {C.GRID}; font-size: 10.5px; color: {C.INK_2}; }}
.rival:first-child {{ border-top: none; }}
.who {{ display: flex; justify-content: space-between; align-items: baseline; font-size: 12px;
       margin-bottom: 6px; }}
.who b {{ font-size: 15px; font-weight: 720; }}
.split {{ margin-bottom: 5px; }}
.meeting {{ display: grid; grid-template-columns: 110px 230px 1fr; align-items: center;
           padding: 4px 0; border-top: 1px solid {C.GRID}; font-size: 12px; color: {C.INK_2}; }}
.meeting:first-of-type {{ border-top: none; }}
.meeting b:first-child {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.meeting span:last-child {{ text-align: right; font-variant-numeric: tabular-nums; }}
.series {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; font-size: 11.5px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
th {{ text-align: right; font-weight: 500; color: {C.INK_2}; font-size: 10px; padding: 0 4px 5px; }}
td {{ padding: 3px 4px; border-top: 1px solid {C.GRID}; text-align: right; white-space: nowrap;
     font-variant-numeric: tabular-nums; }}
th:first-child, td:first-child {{ text-align: left; font-weight: 600; }}
td.dim, .more {{ color: {C.INK_2}; }}
.panel td svg {{ display: inline-block; vertical-align: middle; }}
.more {{ font-size: 11px; padding: 7px 4px 0; border-top: 1px solid {C.GRID}; }}
.foot {{ position: absolute; inset: auto 22px 12px; display: flex; font-size: 10px;
        justify-content: space-between; color: #6b6b6b; }}
'''


# Shrinks a tile's number until it fits the tile, then puts "fits", or what
# still doesn't, in the page's title, which snap prints.
FIT_CHECK = '''<script>addEventListener('load', () => {
  for (const value of document.querySelectorAll('.value')) {
    let size = parseFloat(getComputedStyle(value).fontSize);
    while (value.scrollWidth > value.clientWidth && size > 12) value.style.fontSize = `${--size}px`;
  }
  const card = document.querySelector('.card'), foot = card.querySelector('.foot');
  const low = Math.max(...[...card.children].filter(e => e !== foot)
                         .map(e => e.getBoundingClientRect().bottom));
  const tall = low > foot.getBoundingClientRect().top - 4;
  const wide = [...card.querySelectorAll('.panel, .tile, .award, .label')]
                 .filter(e => e.scrollWidth > e.clientWidth + 1).length;
  const faults = [tall && 'runs into the footer', wide && `${wide} box(es) too wide`];
  document.title = faults.filter(Boolean).join(', ') || 'fits';
});</script>'''


def esc(s):
    return escape(str(s))


def bold(s):
    """A label's **marked** number as HTML."""
    return ''.join(f'<b>{esc(part)}</b>' if i % 2 else esc(part)
                   for i, part in enumerate(s.split('**')))


def pct(part, whole):
    if not whole:
        return '–'
    share = 100 * part / whole
    return '<1%' if 0 < share < .5 else f'{round(share)}%'


def count(n, noun):
    """'1 game', '1,234 games'."""
    return f'{n:,} {noun}{"s" * (n != 1)}'


def span(first, last):
    """'Jun 6', 'Sep 13–18' or 'Nov 11–Dec 19'."""
    if first == last:
        return short_date(first)
    same_month = as_date(first).month == as_date(last).month
    return f'{short_date(first)}–{as_date(last).day if same_month else short_date(last)}'


def ordinal(n):
    suffix = 'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')
    return f'{n}{suffix}'


def clip(name, length):
    return name if len(name) <= length else name[:length - 1].rstrip() + '…'


def panel(title, body):
    head = f'<h3>{title}</h3>' if title else ''
    return f'<div class="panel">{head}{body}</div>'


def tile(value, *under, good=False):
    """A number and the lines under it, in gold when it's a good win rate."""
    return (f'<div class="tile{" good" * good}"><div class="value">{value}</div>'
            f'<div class="under">{"<br>".join(filter(None, under))}</div></div>')


def game_row(g, *cells):
    """A game's row in a table: played, wins and win rate, any more cells, and
    its results by month."""
    rate = pct(g['wins'], g['contested'])
    rate = f'<td><span class="good">{rate}</span></td>' if g['good'] else f'<td class="dim">{rate}</td>'
    return (f'<tr><td>{g["emoji"]} {esc(g["title"])}</td><td>{g["plays"]}</td><td>{g["wins"]}</td>'
            f'{rate}{"".join(f"<td>{esc(cell)}</td>" for cell in cells)}'
            f'<td>{C.month_bars(g["months"], 96, 13)}</td></tr>')


def rank_badge(rank):
    return f'<span class="rank">#{rank}</span>' if rank else ''


def value_format(game):
    """How a game's axis and averages write a value."""
    metric = SPECS[game].metric
    if metric in ('time', 'timed_win'):
        return lambda v: f'{int(v) // 60}:{int(v) % 60:02d}'
    if metric == 'travle':
        return lambda v: f'+{v:.1f}' if v % 1 else f'+{v:.0f}'
    if metric == 'fermi':
        return lambda v: f'top {v:.0f}%'
    return lambda v: f'{v:,.0f}' if v >= 100 or not v % 1 else f'{v:.1f}'


class Deck:
    def __init__(self, server, uid):
        self.server, self.p = server, Profile(server, uid)
        self.kicker = f'{YEAR} Wrapped · {server.title}'

    def who(self, uid, length=15):
        return 'You' if uid == self.p.uid else clip(self.server.name(uid), length)

    @staticmethod
    def head(kicker, title):
        return (f'<div class="accent"></div><div class="kicker">{esc(kicker)}</div>'
                f'<h1>{title}</h1>')

    # --- the whole year ---------------------------------------------------------

    def overview(self):
        o, (label, clock) = self.p.overview(), self.p.labels
        also = ' · '.join(f'{e} <b>{n}</b>' for e, n in label['also'])
        says = [('Overall, you were', f'{label["emoji"]} The {label["label"]}', bold(label['star'])
                 + (f'<div class="also">Also: {also}</div>' if also else ''))]
        if clock:
            says.append(('By the clock', f'{clock["emoji"]} {clock["label"]}', bold(clock['star'])))
        labels = ''.join(f'<div class="label"><div class="kicker">{k}</div><div class="name">{n}</div>'
                         f'{body}</div>' for k, n, body in says)
        run, start, end = o['streak']
        rate = pct(o['wins'], o['contested'])
        if o['good']:
            wins = tile(rate, f'win rate, {o["wins"]:,} of {o["contested"]:,} games', good=True)
        elif o['wins'] or not o['best_place']:
            wins = tile(f'{o["wins"]:,}', f'game wins of {o["contested"]:,} ({rate})')
        else:
            wins = tile(ordinal(o['best_place']), 'best finish')
        tiles = [
            tile(f'{o["days"]}{rank_badge(o["days_rank"])}', f'days played of {o["of_days"]}'),
            tile(f'{o["results"]:,}',
                 f'games played, {pct(o["results"], o["server_results"])} of the server'),
            # The dot is the calendar's, below: a day won.
            tile(f'🏆 {o["crowns"]}{rank_badge(o["crowns_rank"])}', '<i class="dot"></i>days won'
                 + (f', {pct(o["crowns"], o["days"])} of yours' if o['crowns'] else '')),
            wins,
            tile(f'{o["points"]:,}{rank_badge(o["points_rank"])}', 'board points'),
            tile(f'🔥 {run}', 'longest streak' + (f', {span(start, end)}' if run else '')),
            tile(f'💯 {o["aces"]}', f'aces · 💩 {o["fails"]} fail{"s" * (o["fails"] != 1)}'),
            tile('{:,}–{:,}'.format(*o['h2h']), 'head to head vs everyone')]
        rows = ''.join(map(game_row, self.p.top_games()))
        return (self.head(self.kicker, esc(self.p.name)) + f'<div class="two">{labels}</div>'
                + f'<div class="tiles">{"".join(tiles)}</div>'
                + panel('Your year, day by day', C.calendar(self.p.calendar(), WIDE))
                + panel('', '<table><tr><th>Top games</th><th>Played</th><th>Wins</th><th>Win %</th>'
                            f'<th>By month</th></tr>{rows}</table>'))

    def over_time(self):
        """The points race for the top of the table; for everyone else, when
        and how much they played."""
        months, week = self.p.by_month(), self.p.by_weekday()
        initials = [C.MONTHS[m['month'] - 1] for m in months]
        # A server that never set its timezone is on UTC, which isn't its players' clock.
        hours = panel('Hours you played' + ' (UTC)' * (not self.server.timezone_chosen), C.columns(
            [{0: '12a', 6: '6a', 12: '12p', 18: '6p'}.get(h, '') for h in range(24)],
            self.p.by_hour(), WIDE, 92)) if len(self.p.p.dated) >= MIN_DATED else ''

        def percent(v):
            return f'{v:g}%'
        if self.p.overview()['points_rank'] <= RACE_PLACES:
            race = self.p.points_race()
            # The leaders are the field here, so gray: only the player's line has a color.
            lines = [(f'{self.who(uid)} {line[-1]:,}', line,
                      C.YOU if uid == self.p.uid else C.CONTEXT) for uid, line in race.items()]
            title, first = 'The points race', panel('', C.year_lines(
                self.server.calendar, lines, WIDE, 168, pad_right=112))
            left = panel('🏆 Days won by month',
                         C.columns(initials, [m['crowns'] for m in months], HALF, 110))
            right = panel('Day-win rate by weekday', C.columns(
                'MTWTFSS', [round(100 * d['crown_rate']) for d in week], HALF, 110, percent,
                empty_top=100))
        else:
            title, first = 'When you played', panel('Games you played by month', C.columns(
                initials, [m['results'] for m in months], WIDE, 130))
            # Without a win there is no rate to draw, and the weekdays get its half.
            left = panel('Win rate by month', C.columns(
                initials, [round(100 * m['win_rate']) for m in months], HALF, 110, percent)
            ) if self.p.p.wins else ''
            right = panel('Games you played by weekday', C.columns(
                'MTWTFSS', [d['results'] for d in week], HALF if left else WIDE, 110))
        return (self.head('Your year over time', title) + first
                + f'<div class="row">{left}{right}</div>{hours}')

    # --- rivals -----------------------------------------------------------------

    def rivals(self):
        rows = []
        for r in self.p.rivals:
            won, lost, tied = r['record']
            games = ''.join(
                f' · {g["emoji"]} <b>{r["by_game"][g["key"]][0]}–{r["by_game"][g["key"]][1]}</b>'
                for g in [g for g in self.p.games if g['key'] in r['by_game']][:3]
            ) if len(r['by_game']) > 1 else ''
            rows.append(
                f'<div class="rival"><div><div class="who"><span><b>{esc(clip(r["name"], 16))}</b> · '
                f'{count(r["meetings"], "game")}</span><span><b>{won}–{lost}</b>'
                f'{f" · {tied} tied" if tied else ""}</span></div>'
                f'<div class="split">{C.record_bar(won, lost, tied, WIDE - 124)}</div>'
                f'days outscored <b>{r["days"][0]}–{r["days"][1]}</b>{games}</div>'
                f'{C.lead_line(r["lead"], 112, 44)}</div>')
        return (self.head('Rivals', 'Your top five rivals' if len(rows) == 5 else 'Your rivals')
                + f'<div class="panel" style="padding-top:4px">{"".join(rows)}</div>'
                + self.close_calls())

    def superlatives(self):
        s, m = self.p.superlatives(), self.p.matchups()
        tiles = []

        def award(emoji, title, uid, line):
            tiles.append(f'<div class="award"><div class="kicker">{emoji} {title}</div>'
                         f'<div class="name">{esc(clip(self.server.name(uid), NAME_LENGTH))}</div>'
                         f'{line}</div>')
        if 'nemesis' in s:
            uid, won, lost = s['nemesis']
            took = pct(lost, won + lost)
            if lost > won:
                award('😈', 'Nemesis', uid, f'beat you {took} · {lost}–{won}')
            else:
                award('🧗', 'Toughest opponent', uid, f'took {took} off you · {lost}–{won}')
        if 'victim' in s:
            uid, won, lost = s['victim']
            award('🎯', 'Favorite victim', uid, f'you won {pct(won, won + lost)} · {won}–{lost}')
        if 'closest' in s:
            award('🤝', 'Closest rivalry', s['closest'][0], '{}–{} all year'.format(*s['closest'][1:]))
        if 'twin' in s:
            award('👯', 'Your twin', s['twin'][0],
                  f'same result {s["twin"][1]}×'
                  + f' · mostly {SPECS[s["twin"][2]].emoji}' * (len(self.server.games) > 1))
        if 'thief' in s:
            award('🦹', 'Crown thief', s['thief'][0], f'took the day from you {s["thief"][1]}×')
        if 'buddy' in s:
            award('🫂', 'Daily buddy', s['buddy'][0],
                  f'{s["buddy"][1]} day{"s" * (s["buddy"][1] != 1)} together')

        def listing(title, rows):
            body = ''.join(f'<div><span>{what}</span><b>{value}</b></div>' for what, value in rows)
            return panel(title, f'<div class="list">{body}</div>') if rows else ''

        def versus(rows):
            return [(f'{SPECS[g].emoji} {SPECS[g].title} vs {esc(self.who(uid))}', f'{w}–{lost}')
                    for uid, g, w, lost in rows]
        return (self.head('Rivals', 'Superlatives') + f'<div class="two">{"".join(tiles)}</div>'
                + listing('🔥 Fiercest matchups', versus(m['fierce']))
                + '<div class="row">' + listing('💪 You own them', versus(m['owned']))
                + listing('😵 They own you', versus(m['owns_you'])) + '</div>')

    def close_calls(self):
        """A tile for each kind of day settled by a point, with who was most
        often on the other end; for the days playing the one game left out
        would have won, with the game most often left out; and for the
        closest games won and lost. More than three take two rows."""
        c, calls = self.p.close_calls(), []
        for key, emoji, what, linked in (
                ('won_by_one', '🤏', 'won by one point', 'vs'),
                ('lost_by_one', '💔', 'lost by one point', 'to'),
                ('shared', '🤝', 'sharing the crown', 'with'),
                ('one_short', '🫥', "you'd have won playing every game", 'skipping')):
            n, (most, k) = c[key][0], c[key][1] or (None, 0)
            if n:
                often = 'all' if k == n > 1 else f'{k}' if n > 1 else ''
                name = (f'{SPECS[most].emoji} {SPECS[most].title}' if key == 'one_short'
                        else self.who(most, NAME_LENGTH))
                calls.append(tile(n, f'{emoji} day{"s" * (n != 1)} {what}',
                                  f'{often} {linked} {esc(name)}'.strip()))
        for key, emoji, what in (('photo', '📸', 'closest win'), ('heartbreak', '😩', 'closest loss')):
            if c[key]:
                mine, theirs = c[key]
                spec = SPECS[mine.game]
                calls.append(tile(f'{show(mine)} – {show(theirs)}', f'{emoji} {what}',
                                  f'{spec.emoji} {spec.title} vs '
                                  f'{esc(self.who(theirs.uid, NAME_LENGTH))}, {short_date(mine.day)}'))
        if not calls:
            return ''
        first = len(calls) if len(calls) <= 3 else -(-len(calls) // 2)
        return ('<div class="section">😬 Close calls</div>'
                + ''.join(f'<div class="across">{"".join(row)}</div>'
                          for row in (calls[:first], calls[first:]) if row))

    def game_grid(self):
        """Each rival in each of the player's top games and the next most
        played, where two meet at least three times in two games or more; ''
        otherwise."""
        shared = [g for g in self.p.games
                  if any(sum(r['by_game'].get(g['key'], ())) >= 3 for r in self.p.rivals)]
        top = self.p.top_games()
        seated = sorted(shared, key=lambda g: g not in top)[:GRID_GAMES]
        games = [g for g in shared if g in seated]
        if len(games) < 2:
            return ''
        records = [[rec if sum(rec := r['by_game'].get(g['key'], ())) >= 3 else None for g in games]
                   for r in self.p.rivals]
        series = ''.join(f'<div><b>{esc(clip(r["name"], 18))}</b>{C.lead_line(r["lead"], 136, 50)}</div>'
                         for r in self.p.rivals)
        return (self.head('Rivals', 'Who you beat, game by game')
                + panel('', C.grid([clip(r['name'], 14) for r in self.p.rivals],
                                   [(g['emoji'], g['title']) for g in games], records, WIDE))
                + panel('The season series', f'<div class="series">{series}</div>'))

    # --- games ------------------------------------------------------------------

    def trend(self, g):
        """Every result over the year, the running average of the last ten
        through them once there are ten, and the server's average across."""
        if not g['trend']:
            return ''
        days, fmt = self.server.calendar, value_format(g['key'])
        at = {day: i for i, day in enumerate(days)}
        dots = [(at[day], v) for day, v in g['trend']]
        series = []
        if len(dots) >= 10:
            rolled = {i: v for (i, _), v in zip(dots, g['rolling'])}
            run, last, seen = [None] * len(days), None, None
            for i in range(dots[-1][0] + 1):
                if i in rolled:
                    last, seen = rolled[i], i
                if seen is not None and i - seen <= GAP_DAYS:
                    run[i] = last
            series = [(f'you {fmt(last)}', run, C.YOU)]
        chart = C.year_lines(days, series, WIDE, 124, fmt, dots=dots,
                             low_is_best=not higher_is_better(g['key']),
                             ref=(g['server_average'],
                                  f'server {average_text(g["key"], g["server_average"])}'),
                             clock=SPECS[g['key']].metric in ('time', 'timed_win'),
                             solo_dots=not series)
        return panel(f'Your year in {esc(g["title"])}', chart)

    def game(self, g, why):
        rate, wins_rank = pct(g['wins'], g['contested']), rank_badge(g['wins_rank'])
        if g['good']:
            result = tile(rate, f'{g["wins"]} wins {wins_rank}',
                          f'{g["win_run"]} in a row' if g['win_run'] > 1 else '', good=True)
        elif g['wins'] or not g['best_place']:
            result = tile(g['wins'], f'win{"s" * (g["wins"] != 1)} {wins_rank}', f'{rate} won')
        else:
            result = tile(ordinal(g['best_place']), 'best', 'finish')
        tiles = [tile(g['plays'], 'played', f'{round(100 * g["share"])}% of all'), result,
                 tile(average_text(g['key'], g['average']), f'avg {rank_badge(g["average_rank"])}',
                      f'server {average_text(g["key"], g["server_average"])}'),
                 tile(esc(g['best']), 'best', short_date(g['best_day'])),
                 tile(f'🔥 {g["streak"]}', 'day streak', ' · '.join(
                     f'{e} {g[k]}' for e, k in (('💯', 'aces'), ('💩', 'fails')) if g[k]))]
        spread = g['distribution']
        label_w = max([44, *(10 + 6 * len(label) for label, _ in spread)])
        did = panel('How you did', C.bars(
            [(label, n, C.YOU) for label, n in spread], HALF,
            min(17, 119 // max(len(spread), 1)), label_w))
        leaders = panel('Most wins in the server', C.bars(
            [(self.who(uid, 14), n, C.YOU if uid == self.p.uid else C.CONTEXT)
             for uid, n in g['leaders']], HALF, 17, 88))
        met = ''.join(
            f'<div class="meeting"><b>{esc(self.server.name(uid))}</b>'
            f'<span class="split" style="margin:0">{C.record_bar(won, lost, tied, 230)}</span>'
            f'<span><b>{won}–{lost}</b>{f" · {tied} tied" if tied else ""}</span></div>'
            for uid, won, lost, tied in g['rivals'])
        place = self.p.games.index(g) + 1
        kicker = ('Where you win' if why == 'wins' else 'Your game' if len(self.p.games) == 1
                  else f'Most played · {place} of {len(self.p.games)}')
        return (self.head(kicker, f'{g["emoji"]} {esc(g["title"])}')
                + f'<div class="tiles across">{"".join(tiles)}</div>' + self.trend(g)
                + f'<div class="row">{did}{leaders}</div>'
                + (panel(f'Head to head in {esc(g["title"])}', f'<div>{met}</div>') if met else ''))

    def all_games(self):
        rows = ''.join(game_row(g, average_text(g['key'], g['average']), g['best'])
                       for g in self.p.games[:TABLE_ROWS])
        rest = self.p.games[TABLE_ROWS:]
        more = (f'<div class="more">and {count(len(rest), "more game")} · '
                f'{count(sum(g["plays"] for g in rest), "play")}</div>' if rest else '')
        return (self.head('Game by game', 'All your games') + panel('', (
            '<table><tr><th>Game</th><th>Played</th><th>Wins</th><th>Win %</th><th>Avg</th>'
            f'<th>Best</th><th>By month</th></tr>{rows}</table>{more}')))

    def cards(self):
        """The deck this player's year fills: rivals and games first, and the
        year over time where that leaves a seat."""
        out = [self.overview()]
        if self.p.rivals:
            out += [self.rivals(), self.game_grid(), self.superlatives()]
        out += [self.game(g, why) for g, why in self.p.picks]
        if len(self.p.games) > TOP_GAMES:
            out.append(self.all_games())
        out = [card for card in out if card]
        if len(out) < MAX_CARDS:
            out.insert(1, self.over_time())
        foot = f'{esc(clip(self.p.name, 30))} · {YEAR} Wrapped · {esc(self.server.title)}'
        return [f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>'
                f'<div class="card">{card}<div class="foot"><span>{foot}</span>'
                f'<span>{i} / {len(out)}</span></div></div>{FIT_CHECK}</body></html>'
                for i, card in enumerate(out, 1)]


def jobs(deck, folder):
    """[(path without extension, page)] for one deck, its folder emptied."""
    out = os.path.join(OUT, folder)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    return [(os.path.join(out, f'card{i:02d}'), page) for i, page in enumerate(deck.cards(), 1)]


def render(work):
    """Each page to a PNG at its path, RENDERS at once: {path: what didn't fit}."""
    def draw(path, page):
        with open(f'{path}.html', 'w') as f:
            f.write(page)
        said = subprocess.run([SNAP, f'{path}.html', f'{path}.png', str(WIDTH)],
                              check=True, capture_output=True, text=True).stdout
        os.remove(f'{path}.html')
        return path, said.strip().partition(' fit: ')[2] or 'no fit check'
    with ThreadPoolExecutor(RENDERS) as pool:
        return {path: fit for path, fit in pool.map(lambda job: draw(*job), work) if fit != 'fits'}


def summary(deck, pages, misfits):
    picks = ', '.join(f'{g["title"]} ({why})' for g, why in deck.p.picks)
    return '\n'.join([f'{deck.p.name}: {len(pages)} cards · {picks}']
                     + [f'  {os.path.basename(path)}: {misfits[path]}'
                        for path, _ in pages if path in misfits])


def markdown_safe(name):
    return re.sub(r'([\\*_~`|])', r'\\\1', name)


def everyone(server, guild_id):
    """The deck of everyone who gets one, the most days played first, all
    drawn in one batch; the captions to post them with; and who each is for."""
    out = os.path.join(OUT, guild_id)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    players = sorted((p for p in server.players.values() if len(p.days) > MORE_THAN_DAYS),
                     key=lambda p: (-len(p.days), -len(p.results)))
    decks = [(f'{guild_id}/{i:02d}', Deck(server, p.uid)) for i, p in enumerate(players, 1)]
    pages = {folder: jobs(deck, folder) for folder, deck in decks}
    misfits = render([job for folder, _ in decks for job in pages[folder]])
    captions, owners = [], []
    for folder, deck in decks:
        print(summary(deck, pages[folder], misfits))
        captions.append(f'{folder}=**{markdown_safe(deck.p.name)}** · {len(deck.p.p.days)} days')
        owners.append({'folder': folder, 'guild': guild_id, 'server': server.title,
                       'uid': deck.p.uid, 'name': deck.p.name})
    with open(os.path.join(out, 'captions.txt'), 'w') as f:
        f.writelines(f'{line}\n' for line in captions)
    with open(os.path.join(out, 'decks.json'), 'w') as f:
        json.dump(owners, f, ensure_ascii=False, indent=1)


def main():
    server = Server(sys.argv[1])
    if sys.argv[2:] == ['all']:
        return everyone(server, sys.argv[1])
    for arg in sys.argv[2:]:
        uid, folder = arg.split('=', 1)
        deck = Deck(server, uid)
        pages = jobs(deck, folder)
        print(summary(deck, pages, render(pages)))


if __name__ == '__main__':
    main()
