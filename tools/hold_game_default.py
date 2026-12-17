"""Hold servers that chose their own games where they stand before a game's default flips.

Local-only tooling (never deployed). A game's `disabled` flag is its default
place in the rotation and on /play (`off_rotation` its place in the rotation
alone), and each of those settings stores only the games a server has chosen.
So flipping either flag on a shipped game moves every server that never chose
for that game. That is the point for servers still on the defaults, but it
also reaches servers that picked their own games, which would find one added
to or dropped from a list they chose. Counting is on for every game whatever
the flags say, so a flip never changes what is counted.
Run from the repository root, BEFORE the flip, against the code that still
carries the old default:

    dotenv run -- python3 tools/hold_game_default.py seldom           # preview
    dotenv run -- python3 tools/hold_game_default.py seldom --write

For each of the two settings, every server with at least one choice in it, and
none for this game, gets the game's current default written in as an explicit
choice. That is where the game already stands there, so nothing changes until
the flip deploys, and from then on the flip reaches only servers on the
defaults. A later save keeps the held value, since a save records only the
choices it changes. Run after the flip, it would write the new default
instead: harmless, but it holds nobody. Re-running is safe -- a server already
holding a choice is skipped, and each write is conditioned on that.

PREVIEW IS THE DEFAULT. Nothing is written without --write.
"""
import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# The lambda modules live in src/ and ship flat in the deploy zip; put that
# directory on the path so this tool runs against the same code as production.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))

from game_parser import GAME_SPECS                                   # noqa: E402
import store                                                         # noqa: E402

# The per-game settings whose defaults the `disabled` and `off_rotation` flags decide.
FLAGGED = (store.ROTATION, store.PLAY)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog='Preview is the default; pass --write to store the choices.')
    ap.add_argument('game', help="key of the game whose default is about to flip")
    ap.add_argument('--write', action='store_true',
                    help='store the choices; without it this only previews')
    args = ap.parse_args()

    spec = next((s for s in GAME_SPECS if s.key == args.game), None)
    if not spec:
        ap.error(f'no such game {args.game!r}; have '
                 f'{", ".join(s.key for s in GAME_SPECS)}')
    holds = []
    for name in FLAGGED:
        field = store.GAME_FIELDS[name]
        state = 'on' if field.per_game(spec) else 'off'
        print(f'{spec.emoji} {spec.title}: {field.label} is {state} by default in this code.')
        for cfg in sorted(store.all_configs(), key=lambda c: c['guild_id']):
            gid, choices = cfg['guild_id'], cfg[name]
            gone = ' (bot not in server)' if cfg['missing_since'] else ''
            if not choices:
                print(f'  {gid}{gone}: on the defaults, so the flip reaches it')
            elif spec.key in choices:
                print(f"  {gid}{gone}: already chose {'on' if choices[spec.key] else 'off'}")
            else:
                print(f'  {gid}{gone}: chose for other games -> hold {state}')
                holds.append((gid, name, field.per_game(spec)))
        print()

    if not args.write:
        print(f'preview only -- nothing written. Re-run with --write to hold {len(holds)}.')
        return 0
    for gid, name, default in holds:
        wrote = store.hold_game_choice(gid, name, spec.key, default)
        state = 'on' if default else 'off'
        print(f"  {gid} {name}: {'held ' + state if wrote else 'skipped, it chose meanwhile'}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
