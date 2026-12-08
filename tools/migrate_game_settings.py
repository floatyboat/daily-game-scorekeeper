"""Move each server from the one games list to per-game settings, as it stands.

Local-only tooling (never deployed), run once around the deploy that brings in
per-game settings. The old `game_overrides` was one list doing four jobs: the
games read, scored, drawn for the rotation and listed in /play. Each is its own
setting now (store.GAME_FIELDS), and this writes every server's starting point:

  counted   nothing written: on for every game by default, so every server
            counts every game from the deploy on
  rotation  a copy of `game_overrides`, so the games each server's draw picks
            from are exactly the ones it picked from before
  /play     on by default for every default-on game, so they all come back;
            a default-off game a server switched on is written in, so it stays
  previews  a server that switched link stripping off has it off for every
            game (the switch is per game now)

Reactions keep their master switch under Basics, so nothing moves for them.
The retired "react to rotation games only" has no per-game equivalent: a
server that had it on is named in the preview, to be set by hand.

Run from the repository root:

    dotenv run -- python3 tools/migrate_game_settings.py              # preview
    dotenv run -- python3 tools/migrate_game_settings.py --write
    dotenv run -- python3 tools/migrate_game_settings.py --remove-old --write

Write BEFORE the deploy: the running code ignores attributes it doesn't
declare, so the new settings sit unread until the code that reads them lands.
Each write is conditioned on that setting being absent, so a re-run skips a
server that has since saved its own. A server that saves its games through
the old form between the write and the deploy changes only `game_overrides`;
re-copy its rotation with `--guild <id> --overwrite --write`.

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

from game_parser import GAME_SPECS                                   # noqa: E402
import store                                                         # noqa: E402

RETIRED = ('game_overrides', 'suppress_embeds', 'reactions_rotation_only')


def migration(item):
    """{setting: choices} to write for one stored config item: what its old
    attributes said, in the new settings' terms. Pure, so a test run can apply
    it in memory as well."""
    by_key = {s.key: s for s in GAME_SPECS}
    chosen = {k: bool(v) for k, v in (item.get('game_overrides') or {}).items()
              if k in by_key}
    updates = {}
    if chosen:
        updates[store.ROTATION] = chosen
        kept = {k: True for k, on in chosen.items() if on and by_key[k].disabled}
        if kept:
            updates[store.PLAY] = kept
    if item.get('suppress_embeds') is False:
        updates[store.STRIP_PREVIEWS] = {k: False for k in by_key}
    return updates


def _write(gid, name, choices, overwrite):
    """One setting onto one server's config item; False when it already has
    one of its own and overwrite is off."""
    try:
        store.table().update_item(
            Key={'PK': store.GUILDS_PK, 'SK': store.config_sk(gid)},
            UpdateExpression='SET #m = :v',
            ConditionExpression=('attribute_exists(SK)' if overwrite
                                 else 'attribute_exists(SK) AND attribute_not_exists(#m)'),
            ExpressionAttributeNames={'#m': name},
            ExpressionAttributeValues={':v': choices},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False
    return True


def _describe(gid, item, updates):
    gone = ' (bot not in server)' if item.get('missing_since') else ''
    print(f'{gid}{gone}')
    if not updates:
        print('  on the defaults: nothing to write')
    for name, choices in updates.items():
        on = sorted(k for k, v in choices.items() if v)
        off = sorted(k for k, v in choices.items() if not v)
        print(f"  {name}: on {', '.join(on) or '-'} | off {', '.join(off) or '-'}")
    cfg = store.effective_config({**item, **updates})
    print(f'  then: counts {len(store.counted_games(cfg))}, rotation draws from '
          f'{len(store.rotation_pool(cfg))}, /play lists '
          f'{len(store.games_with(cfg, store.PLAY))}')
    if item.get('reactions_rotation_only'):
        print('  !! had "react to rotation games only" on: set its reactions per game by hand')


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog='Preview is the default; pass --write to store the settings.')
    ap.add_argument('--write', action='store_true',
                    help='store the settings; without it this only previews')
    ap.add_argument('--guild', action='append', default=[],
                    help='only this server (repeatable)')
    ap.add_argument('--overwrite', action='store_true',
                    help='write even where the server already has the setting')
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
        updates = migration(item)
        _describe(gid, item, updates)
        if args.write:
            for name, choices in updates.items():
                wrote = _write(gid, name, choices, args.overwrite)
                print(f"  {name}: {'written' if wrote else 'skipped, it has its own'}")
    if not args.write:
        print('\npreview only -- nothing written. Re-run with --write to store it.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
