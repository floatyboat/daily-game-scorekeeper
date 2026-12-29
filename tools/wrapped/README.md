# Year-end Wrapped

A recap of the year for every regular player: a deck of up to ten 4:5 PNG cards (their
year at a glance, when they played, their rivals and superlatives, their best games),
reviewed in the dev server's test channel and then sent to each player by DM.

Everything it pulls, draws and logs goes to `reports/wrapped/`, which git ignores because
all of it carries real names. Run every command from the repository root.

## Once a year

1. **Pull** each server's year. It's read-only: DynamoDB `Query` and `GetItem`, Discord `GET`.

   ```bash
   dotenv run -- python3 tools/wrapped/pull.py <guild_id>
   ```

   The archive keeps no post times, so this re-reads the year's channel history and
   matches it back onto the archived results; a busy channel takes a few minutes. A scores
   channel added partway through the year can be read from a later point with
   `<channel_id>=<ISO time>`.

2. **Draw** the decks: everyone with more than 20 days played (`MORE_THAN_DAYS` in
   `cards.py`).

   ```bash
   sh tools/wrapped/snap/build.sh                 # once: the HTML-to-PNG tool (macOS, Swift)
   python3 tools/wrapped/cards.py <guild_id> all
   python3 tools/wrapped/sheet.py reports/wrapped/sheet.png <guild_id>/01 <guild_id>/02
   ```

   Each card checks that it fits as it's drawn, and the run names any that doesn't.
   `sheet.py` lays decks side by side to look over.

3. **Review** them in the test channel. The post is silent and mentions nobody.

   ```bash
   dotenv run -- python3 tools/wrapped/post.py "<intro>" @reports/wrapped/out/<guild_id>/captions.txt --post
   ```

4. **Send** each player their deck by DM, starting with yourself.

   ```bash
   dotenv run -- python3 tools/wrapped/dm.py --check                  # who gets what; sends nothing
   dotenv run -- python3 tools/wrapped/dm.py --send --only <your user id>
   dotenv run -- python3 tools/wrapped/dm.py --send --all
   ```

5. **Delete** `reports/wrapped/` once everybody has their deck, as
   [`PRIVACY.md`](../../PRIVACY.md) promises. It holds a copy of the year, which a player who
   deletes their data in `/settings` can't reach.

Nothing posts without `--post`, and nothing is sent without `--send`. Each DM is logged in
`reports/wrapped/dm_log_<year>.json`, so a run cut short can be run again without anyone
getting two. A player whose DMs are closed is logged and skipped.

The year is the current one, or in January the one just ended; `WRAPPED_YEAR=<year>` picks
another. `python3 tools/wrapped/fake_data.py` makes up a server (`test`) for trying layouts
without real data; `dm.py` never sends its decks.

## What's in it

| File | What it does |
|---|---|
| `pull.py` | the archive, names and post times, into `reports/wrapped/data/` |
| `server_year.py` | a server's year: each result's place, each day's crown, each player's share |
| `profile_data.py` | one player's numbers: overview, rivals, superlatives, close calls, games |
| `labels.py` | "Overall, you were…" and "By the clock" |
| `charts.py` | the SVG charts |
| `cards.py` | the deck: HTML cards, drawn to PNG by `snap` |
| `post.py`, `dm.py` | the test-channel post and the DMs |
| `sheet.py`, `fake_data.py` | a contact sheet for review, and made-up data |
| `paths.py` | where all of the above is kept |
| `snap/` | a small WebKit tool that renders each card's HTML to a PNG |
