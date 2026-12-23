"""DM each player their deck: one message with every card attached.

    dotenv run -- python3 tools/wrapped/dm.py [--check] [--only <user id>]
    dotenv run -- python3 tools/wrapped/dm.py --send (--only <user id> | --all)

Without --send nothing is sent: it lists who would get which deck. --check
also asks Discord, read-only, whether each player is still in their server; a
bot can DM only people it shares a server with. --send takes --only, to try it
on one person first, or --all.

Every send is logged in reports/wrapped/dm_log_<year>.json, and anyone logged
as sent is skipped, so a run cut short can simply be run again. Someone whose
DMs are closed is logged as that and left alone. The decks are whatever
`cards.py <guild_id> all` last drew; fake_data.py's made-up server is never sent.
"""
import glob
import json
import os
import sys
from datetime import datetime, timezone

from paths import OUT, WORK
from post import request, upload
from server_year import YEAR

MESSAGE = ('🎉 Your {year} Wrapped for **{server}** is here: your year of daily games '
           'in {count} cards. Thanks for playing!')
DMS_CLOSED = 50007            # Discord: "Cannot send messages to this user"
LOG = os.path.join(WORK, f'dm_log_{YEAR}.json')


def decks():
    """Every drawn deck, with who it is for, from each server's decks.json; a
    real server's only, as fake_data.py's has no id."""
    out = []
    for path in sorted(glob.glob(os.path.join(OUT, '*', 'decks.json'))):
        with open(path) as f:
            out += [deck for deck in json.load(f) if deck['guild'].isdigit()]
    return out


def cards(deck):
    root = os.path.join(OUT, deck['folder'])
    return [os.path.join(root, n) for n in sorted(os.listdir(root)) if n.endswith('.png')]


def membership(deck):
    """Whether the player is still in the deck's server, read-only."""
    r = request('GET', f'/guilds/{deck["guild"]}/members/{deck["uid"]}')
    return {200: 'in the server', 404: 'NOT in the server'}.get(r.status_code,
                                                                 f'unknown ({r.status_code})')


def deliver(deck, files):
    """(status, detail): ('sent', message id), ('dms closed', None) or
    ('failed', what Discord said)."""
    r = request('POST', '/users/@me/channels', json={'recipient_id': deck['uid']})
    if r.ok:
        text = MESSAGE.format(year=YEAR, server=deck['server'], count=len(files))
        r = upload(r.json()['id'], text, files, flags=0)    # a DM worth a notification
    if r.ok:
        return 'sent', r.json()['id']
    code = r.json().get('code') if 'json' in r.headers.get('content-type', '') else None
    return ('dms closed', None) if code == DMS_CLOSED else ('failed', f'{r.status_code} {r.text[:200]}')


def main():
    args = sys.argv[1:]
    send, check = '--send' in args, '--check' in args
    only = args[args.index('--only') + 1] if '--only' in args else None
    if send and not only and '--all' not in args:
        sys.exit('--send needs --only <user id> or --all')
    log = json.load(open(LOG)) if os.path.exists(LOG) else {}
    todo = [d for d in decks() if only in (None, d['uid'])]
    if not todo:
        sys.exit('no deck for that user id')
    pending = 0
    for deck in todo:
        key, files = f'{deck["guild"]}:{deck["uid"]}', cards(deck)
        line = f'{deck["server"]} · {deck["name"]} · {len(files)} cards'
        if log.get(key, {}).get('status') == 'sent':
            print(f'{line}: already sent ({log[key]["detail"]})')
            continue
        pending += 1
        if check:
            line += f' · {membership(deck)}'
        if not send:
            print(line)
            continue
        status, detail = deliver(deck, files)
        log[key] = {'status': status, 'detail': detail,
                    'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        with open(f'{LOG}.tmp', 'w') as f:
            json.dump(log, f, indent=1)
        os.replace(f'{LOG}.tmp', LOG)
        print(f'{line}: {status}{f" ({detail})" if detail else ""}')
    if not send:
        print(f'dry run: nothing sent; {pending} DMs would go out')


if __name__ == '__main__':
    main()
