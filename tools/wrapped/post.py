"""Post decks to the dev server's test channel, a message of cards per player.

    dotenv run -- python3 tools/wrapped/post.py "<intro>" <folder>="<caption>" ... [--post]

A folder is one under reports/wrapped/out. @<file> stands for its lines, such as
the captions.txt that `cards.py <guild_id> all` writes there. Silent, no
mentions, TEST_CHANNEL_ID only, and nothing is sent without --post.
"""
import json
import os
import sys
import time

import requests

from paths import OUT

API = 'https://discord.com/api/v10'
SILENT = 1 << 12


def request(method, path, **kwargs):
    """A Discord API call as the bot, waiting out any rate limit; the response."""
    while True:
        r = requests.request(method, f'{API}{path}', timeout=60, **kwargs,
                             headers={'Authorization': f'Bot {os.environ["DISCORD_BOT_TOKEN"]}'})
        if r.status_code != 429:
            return r
        time.sleep(float(r.json().get('retry_after', 1)) + 0.2)


def upload(channel, content, files, flags=SILENT):
    """Sends content to a channel with the files attached, mentioning nobody;
    the response."""
    body = {'content': content, 'flags': flags, 'allowed_mentions': {'parse': []},
            'attachments': [{'id': i, 'filename': os.path.basename(f)} for i, f in enumerate(files)]}
    parts = {'payload_json': (None, json.dumps(body), 'application/json')}
    for i, path in enumerate(files):
        with open(path, 'rb') as f:
            parts[f'files[{i}]'] = (os.path.basename(path), f.read(), 'image/png')
    return request('POST', f'/channels/{channel}/messages', files=parts)


def send(content, files):
    r = upload(os.environ['TEST_CHANNEL_ID'], content, files)
    r.raise_for_status()
    message = r.json()
    arrived = {(a['width'], a['height']) for a in message['attachments']}
    print(f'sent {message["id"]}: {len(message["attachments"])} of {len(files)} cards {arrived or ""}, '
          f'flags {message["flags"]}, {len(message["mentions"])} mentions')


def main():
    args = []
    for arg in sys.argv[1:]:
        if arg.startswith('@'):
            with open(arg[1:]) as f:
                args += [line for line in f.read().splitlines() if line]
        elif arg != '--post':
            args.append(arg)
    messages = [(args[0], [])]
    for arg in args[1:]:
        folder, caption = arg.split('=', 1)
        root = os.path.join(OUT, folder)
        cards = [os.path.join(root, n) for n in sorted(os.listdir(root)) if n.endswith('.png')]
        assert 0 < len(cards) <= 10, folder
        messages.append((f'{caption} · {len(cards)} cards', cards))
    for content, files in messages:
        print(f'{content} [{len(files)} files, {len(content)} characters]')
    if '--post' not in sys.argv:
        print('dry run: nothing sent')
        return
    for content, files in messages:
        send(content, files)


if __name__ == '__main__':
    main()
