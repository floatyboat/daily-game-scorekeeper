"""Move each server from its scores and board channels to the split channel settings.

Local-only tooling (never deployed), run once around the deploy that splits the
channels. A server used to point the bot at two: a scores channel
(`input_channel_id`), read for results and home to the sticky and the
commentary, and a board channel (`output_channel_id`), which /setup filled in
with the scores channel when it was left blank. Now the board channel is the
one a server has to pick (store.BOARD_CHANNEL), the sticky follows it unless it
has a channel of its own (store.STICKY_CHANNEL), and results are read from both
and from any extra scores channels (store.EXTRA_INPUTS). This writes:

  board channel   the old board channel, or the scores channel where none was set
  sticky channel  the old scores channel, where that was not the board channel,
                  so the sticky, the commentary and the board-refused note stay
                  where they were; nothing where it was, so the sticky follows
                  the board channel
  more scores     nothing: the old scores channel is the sticky's, so it is read

Every server keeps posting everything where it did and keeps reading the channel
it read. One thing is new, for a server whose board had a channel of its own:
that channel is read for results too, as every board channel now is. The
preview names those servers.

Run from the repository root:

    dotenv run -- python3 tools/migrate_channels.py              # preview
    dotenv run -- python3 tools/migrate_channels.py --write
    dotenv run -- python3 tools/migrate_channels.py --remove-old --write

Write BEFORE the deploy: the running code ignores attributes it doesn't
declare, so the new settings sit unread until the code that reads them lands.
Each write is conditioned on the server having no board channel of the new
kind yet, so a re-run skips a server that has since saved its own. A server
that changes its channels through the old form between the write and the deploy
changes only the old attributes; re-copy it with `--guild <id> --overwrite
--write`.

--remove-old drops the retired attributes once the deploy has settled. Until
then they are the rollback: the previous code reads nothing else.

PREVIEW IS THE DEFAULT. Nothing is written without --write.
"""
import argparse
import sys
from pathlib import Path

from botocore.exceptions import ClientError
from dotenv import load_dotenv

load_dotenv()

# The lambda modules live in src/ and ship flat in the deploy zip; put that
# directory on the path so this tool runs against the same code as production.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))

import store                                                         # noqa: E402

SCORES, BOARD = 'input_channel_id', 'output_channel_id'
RETIRED = (SCORES, BOARD)


def migration(item):
    """{field: value} for one stored config item's channels in the new terms,
    the sticky's None where it follows the board channel, or {} for a server
    that never picked a channel. Pure, so a test run can apply it in memory as
    well."""
    scores = item.get(SCORES)
    board = item.get(BOARD) or scores
    if not board:
        return {}
    return {store.BOARD_CHANNEL: str(board),
            store.STICKY_CHANNEL: str(scores) if scores and scores != board else None}


def _write(gid, channels, overwrite):
    """One server's channels onto its config item; False when it already has
    a board channel of the new kind and overwrite is off."""
    sticky = channels[store.STICKY_CHANNEL]
    expression = 'SET #b = :b' + (', #s = :s' if sticky else ' REMOVE #s')
    values = {':b': channels[store.BOARD_CHANNEL], **({':s': sticky} if sticky else {})}
    try:
        store.table().update_item(
            Key={'PK': store.GUILDS_PK, 'SK': store.config_sk(gid)},
            UpdateExpression=expression,
            ConditionExpression=('attribute_exists(SK)' if overwrite
                                 else 'attribute_exists(SK) AND attribute_not_exists(#b)'),
            ExpressionAttributeNames={'#b': store.BOARD_CHANNEL, '#s': store.STICKY_CHANNEL},
            ExpressionAttributeValues=values,
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False
    return True


def _describe(gid, item, channels):
    gone = ' (bot not in server)' if item.get('missing_since') else ''
    print(f'{gid}{gone}')
    if not channels:
        print('  no channel picked yet: nothing to write')
        return
    sticky = channels[store.STICKY_CHANNEL]
    print(f"  board {channels[store.BOARD_CHANNEL]} · sticky "
          f"{sticky or 'follows the board channel'}")
    cfg = store.effective_config({**item, **channels})
    print(f"  then reads {', '.join(store.input_channels(cfg))}")
    if sticky:
        print(f"  !! newly read for results: its board channel {channels[store.BOARD_CHANNEL]}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog='Preview is the default; pass --write to store the settings.')
    ap.add_argument('--write', action='store_true',
                    help='store the settings; without it this only previews')
    ap.add_argument('--guild', action='append', default=[],
                    help='only this server (repeatable)')
    ap.add_argument('--overwrite', action='store_true',
                    help='write even where the server already has a board channel of the new kind')
    ap.add_argument('--remove-old', action='store_true',
                    help=f"drop the retired attributes ({', '.join(RETIRED)}) instead")
    args = ap.parse_args()

    items = [it for it in store.config_items()
             if not args.guild or it.get('guild_id') in args.guild]
    for item in sorted(items, key=lambda it: it['SK']):
        gid = item['SK'].split('#', 1)[1]
        if args.remove_old:
            held = [name for name in RETIRED if name in item]
            print(f"{gid}: {'drop ' + ', '.join(held) if held else 'nothing retired left'}")
            if args.write and held:
                store.table().update_item(
                    Key={'PK': store.GUILDS_PK, 'SK': item['SK']},
                    UpdateExpression='REMOVE ' + ', '.join(f'#r{i}' for i in range(len(held))),
                    ExpressionAttributeNames={f'#r{i}': name for i, name in enumerate(held)})
            continue
        channels = migration(item)
        _describe(gid, item, channels)
        if args.write and channels:
            wrote = _write(gid, channels, args.overwrite)
            print(f"  {'written' if wrote else 'skipped, it has its own'}")
    if not args.write:
        print('\npreview only -- nothing written. Re-run with --write to store it.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
