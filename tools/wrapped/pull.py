"""Pull what one server's decks are drawn from into reports/wrapped/data/<guild_id>.json.

    dotenv run -- python3 tools/wrapped/pull.py <guild_id> [<channel>=<since ISO> ...]

The daily archive and config come from DynamoDB (Query and GetItem only: any
other call raises), names and post times from Discord (GET only). The archive
keeps no times, so the year's channel history is matched back onto it with the
real parser; only each result's timestamp is kept, never a message.
<channel>=<since> skips a channel's history before that moment, for an extra
scores channel that was added partway through the year.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from paths import DATA, SRC

sys.path.insert(0, SRC)

import store  # noqa: E402
from game_parser import (WORDLE_BOT_ID, build_games, compute_puzzle_numbers,  # noqa: E402
                         make_timestamp_checker, match_message)
from scoreboard import (DISCORD_API_BASE, make_session, reference_date,  # noqa: E402
                        snowflake_at)
from server_year import YEAR  # noqa: E402


class ReadOnly:
    """The table with everything but its two reads refused."""

    def __init__(self, table):
        self.query, self.get_item = table.query, table.get_item

    def __getattr__(self, name):
        raise RuntimeError(f'read-only pull: {name} refused')


def read_archive(guild_id):
    """(effective config, whether the server set its own timezone, every day)."""
    store._table = ReadOnly(store.table())
    store._dynamodb = None
    item = store.table().get_item(Key={'PK': store.GUILDS_PK, 'SK': store.config_sk(guild_id)})['Item']
    return (store.effective_config(item), 'timezone' in item,
            store.fetch_days(guild_id, '0000-00-00', '9999-12-31'))


def get(session, path):
    """One GET at the pace Discord sets: it waits as its rate limit empties,
    and waits out a 429 when a parallel read emptied it first."""
    while True:
        r = session.get(f'{DISCORD_API_BASE}{path}')
        if r.status_code == 429:
            time.sleep(float(r.json().get('retry_after', 1)) + 0.1)
            continue
        if r.headers.get('X-RateLimit-Remaining') == '0':
            time.sleep(float(r.headers.get('X-RateLimit-Reset-After', 0)))
        return r


def server_name(session, guild_id, uid):
    """The name the server shows: nickname, else display name, else username."""
    r = get(session, f'/guilds/{guild_id}/members/{uid}')
    member = r.json() if r.status_code == 200 else {}
    user = member.get('user') or {}
    if not user:
        r = get(session, f'/users/{uid}')
        user = r.json() if r.status_code == 200 else {}
    return member.get('nick') or user.get('global_name') or user.get('username') or uid


def history(session, channel_id, since):
    """The channel's messages after `since`, oldest first; none when the bot
    can't read it."""
    after, out = snowflake_at(since), []
    while True:
        r = get(session, f'/channels/{channel_id}/messages?limit=100&after={after}')
        if r.status_code in (403, 404):
            print(f'channel {channel_id}: not readable ({r.status_code})')
            return out
        r.raise_for_status()
        page = sorted(r.json(), key=lambda m: int(m['id']))
        out += page
        if len(page) < 100:
            return out
        after = page[-1]['id']


def post_times(messages, days, cfg):
    """{day: {game: {uid: ISO time}}}: each archived result dated by the
    player's earliest message that the parser reads as that result."""
    tz, start = ZoneInfo(cfg['timezone']), cfg['hours_after_midnight']
    archive = {d['day']: d['games'] for d in days}
    tools, times = {}, {}

    def games_on(day):
        if day not in tools:
            ref = datetime.strptime(day, '%Y-%m-%d')
            tools[day] = (build_games(compute_puzzle_numbers(ref)),
                          make_timestamp_checker(ref, tz, start, cfg['time_window_hours']))
        return tools[day]

    for m in sorted(messages, key=lambda m: int(m['id'])):
        author = m['author']
        home = reference_date(datetime.fromisoformat(m['timestamp']), tz, start)
        hit = None
        if author['id'] == WORDLE_BOT_ID:
            uid = ((m.get('interaction_metadata') or {}).get('user') or {}).get('id')
            hit = (home.strftime('%Y-%m-%d'), 'wordle', uid) if uid else None
        elif not author.get('bot'):
            # Text only: an attachment would send the parser off to download it.
            plain = {'content': m.get('content') or '', 'timestamp': m['timestamp'],
                     'author': {'id': author['id']}, 'attachments': []}
            for shift in (0, 1, -1):
                day = (home + timedelta(days=shift)).strftime('%Y-%m-%d')
                found = match_message(plain, *games_on(day)) if day in archive else None
                if found:
                    hit = (day, found[0][0], author['id'])
                    break
        if hit and hit[2] in archive.get(hit[0], {}).get(hit[1], {}):
            times.setdefault(hit[0], {}).setdefault(hit[1], {}).setdefault(hit[2], m['timestamp'])
    return times


def main():
    guild_id = sys.argv[1]
    since = dict(a.split('=', 1) for a in sys.argv[2:])
    cfg, timezone_chosen, days = read_archive(guild_id)
    year = [d for d in days if d['day'].startswith(str(YEAR))]
    uids = sorted({u for d in year for rows in d['games'].values() for u in rows})
    session = make_session(os.environ['DISCORD_BOT_TOKEN'])
    title = get(session, f'/guilds/{guild_id}').json().get('name') or 'your server'
    opened = (datetime.strptime(year[0]['day'], '%Y-%m-%d') - timedelta(days=2)).replace(
        tzinfo=ZoneInfo(cfg['timezone']))

    def read(channel):
        floor = datetime.fromisoformat(since[channel]) if channel in since else opened
        return history(session, channel, max(floor, opened))
    with ThreadPoolExecutor(3) as pool:
        reads = [pool.submit(read, channel) for channel in store.input_channels(cfg)]
        names = dict(zip(uids, pool.map(lambda uid: server_name(session, guild_id, uid), uids)))
        messages = [m for r in reads for m in r.result()]
    times = post_times(messages, days, cfg)
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, f'{guild_id}.json'), 'w') as f:
        json.dump({'title': title, 'timezone': cfg['timezone'], 'timezone_chosen': timezone_chosen,
                   'day_start': cfg['hours_after_midnight'],
                   'window': cfg['time_window_hours'], 'names': names, 'days': days,
                   'times': times}, f)
    total = sum(len(rows) for d in year for rows in d['games'].values())
    dated = sum(len(rows) for day, games in times.items() if day.startswith(str(YEAR))
                for rows in games.values())
    print(f'{len(year)} days {year[0]["day"]}..{year[-1]["day"]}, {len(uids)} players, '
          f'{total} results, {dated} dated from {len(messages)} messages')


if __name__ == '__main__':
    main()
