# Daily Scoreboard Bot — Spec

The bot reads a server's scores channels for daily puzzle results, posts a scoreboard for
yesterday's games as a picture, maintains a live sticky at the bottom of one of them, and
serves slash commands and buttons. A server can also give it a channel that keeps today's
scores up to date and one that keeps a longer-term leaderboard. It persists each day's
parsed results to DynamoDB and derives streaks and per-game stats from them. One
deployment serves any number of servers; all per-server configuration lives in the table.

## Architecture

| Lambda | Module | Trigger | Role |
|---|---|---|---|
| `daily-game-score` | `src/lambda_function.py` | EventBridge rule `time`, `cron(0 * * * ? *)` | Three stages per tick, draw first: draws the rotation at each guild's day start, posts and pins yesterday's scoreboard at its post hour, and announces "Today's games" on either — so a later post hour gets it twice, and `rotation_announce` off gets it never; then, for guilds with it on, the hour's commentary (see Commentary); then the leaderboard channel's picture, once there is a new day for it (see The picture channels); and once every guild is done, whatever is due to be erased (see Erasing); the only writer of day and aggregate items, and one of the two writers of the commentary-state item |
| `daily-game-listener` | `src/listener_lambda.py` | EventBridge rule `daily-game-listener`, `cron(5/10 * * * ? *)`, each run lasting until the next takes over | Stays connected to Discord while people are playing, and has the sticky lambda go over a server whenever something is posted in one of its scores channels, or somebody posts below one of its pictures. Sleeps once nobody has posted a result for two hours (see Listening) |
| `daily-game-sticky` | `src/sticky_lambda.py` | The listener, one server at a time; EventBridge rule `daily-game-sticky`, `cron(* * * * ? *)`, for every server while no listener is on watch | Maintains the one sticky ("Now Playing") at the bottom of its channel, reacts to each fresh result in any scores channel with how it went and where it placed (see Reactions), posts the commentary kinds that react to a result as it lands (see Commentary), keeps the live scores channel's picture on today so far, sticky or no sticky, and puts that picture and the leaderboard's back at the bottom of their channels when somebody has posted below them (see The picture channels) |
| `daily-game-play` | `src/interaction_lambda.py` | Discord Function URL | `/play`, `/stats`, `/leaderboard`, `/settings`, `/help`, `/setup`, `/suggest`, sticky Games/Scores buttons; live ephemeral views, plus the one-time welcome under a player's first one |

Shared modules: `game_parser.py` (game specs, parsing, scoring, the board in words),
`scoreboard.py` (Discord fetch/format helpers), `store.py` (all DynamoDB I/O and the
config schema), `server_day.py` (one server's day, read once per pass for everything the
pass makes of it), and `commentary.py` (the registry of message kinds the commentary can
post: it decides and words them, the daily and sticky lambdas send them, one cadence each,
and the interaction lambda reads it for the Commentary form in `/setup`). `setup_panel.py`,
the `/setup` panel and its forms, and `settings_page.py`, a player's `/settings`, are the
interaction lambda's alone, and `gateway.py`, the connection to Discord, the listener's. The
pictures have modules of their own (see Pictures).

Deployment is zip upload from four GitHub Actions workflows into `us-east-1`; there is
no IaC. Each workflow zips the contents of `src/`, `fonts/` included, so the modules land
at the archive root, which is what `<module>.lambda_handler` requires. A push deploys the
functions it can change: a module only one function runs (its handler, `setup_panel.py`,
`settings_page.py`, `gateway.py`) redeploys that one, and any other redeploys all of them but
the listener, which imports a handful and is redeployed by those alone.

Dependencies are bundled, never inherited. Every workflow installs `requests`, `Pillow`,
`python-dateutil`, `resvg-py` and `fonttools` into the zip (plus `PyNaCl` for the
interaction lambda), then unpacks the finished zip in the image it was built in, imports
the handler and draws a page with it before uploading, so a missing module, font or
dependency fails the build. The listener draws nothing, so its zip has no fonts and only
`requests`, `python-dateutil` and `websockets`. No lambda declares a layer;
`tools/infra_setup.py` reports any layer it finds as drift and removes it under `--prune`.

`tools/infra_setup.py` is the declaration of the stack — table, one IAM role per lambda,
the four functions, log retention, the schedules, the Function URL — and converges live
state to it. `tools/backfill.py` replays channel history into day items and recomputes
aggregates. `tools/register_commands.py` registers the slash commands; the interaction
lambda's workflow runs it after every deploy of that function, with the bot's identity
read off the function's own environment, so a new command or option goes live together
with the code that answers it.

## Database: DynamoDB

One table `daily-game-tracker`, generic string keys `PK`/`SK`, provisioned 5 RCU / 5 WCU,
**no GSIs**. Auth is the Lambda IAM role; boto3 ships in the runtime, so the store adds no
deploy dependency. These item types cover every access pattern:

```
PK                          SK                 Contents
GUILDS                      GUILD#<guild_id>   per-server config: board_channel_id,
                                               sticky_channel_id,
                                               extra_input_channel_ids,
                                               live_channel_id,
                                               leaderboard_channel_id, timezone,
                                               hours_after_midnight, post_hour,
                                               time_window_hours, minimum_players,
                                               daily_enabled, sticky_enabled,
                                               sticky_games, sticky_crown,
                                               delete_wordle_recap,
                                               rotation_enabled, rotation_count,
                                               rotation_mode, rotation_keep_players,
                                               rotation_promote_players,
                                               rotation_off_mode,
                                               game_counted, game_play,
                                               game_rotation, rotation_fixed,
                                               game_reactions,
                                               game_strip_previews (the per-game
                                               settings, each a map key->bool),
                                               keep_first_preview,
                                               last_finalized_day, last_posted_day,
                                               live_message, leaderboard_message (the
                                               message each picture channel keeps),
                                               missing_since (set while the bot is
                                               not in the guild),
                                               opted_out, to_erase, last_call_muted
                                               (string sets of user ids: what players
                                               chose on /settings),
                                               rotation_day + rotation_games (the
                                               drawn rotation and the day it governs)
                                               and rotation_prev_day +
                                               rotation_prev_games (the pair it
                                               displaced, still needed by the board)
GUILD#<guild_id>            DAY#<YYYY-MM-DD>   full parsed results for the day:
                                               {game: {user_id: {score, points}}}, puzzle
                                               numbers, the governing rotation when one
                                               did, and the scoring mode the points were
                                               frozen on. The durable archive + rebuild
                                               source.
GUILD#<guild_id>            COMMENTARY#<day>   the commentary's state for the day:
                                               `announced`, a string set of the event ids
                                               that have gone out (ADDed to); shared by
                                               the daily and sticky lambdas
GUILD#<guild_id>            AGG#SERVER         overall server streak (points scored in ANY
                                               game that day): current_streak, best_streak,
                                               last_played_day
GUILD#<guild_id>            AGG#GAME#<key>     per-game server aggregate: current_streak,
                                               best_streak, last_played_day, total_plays
                                               (= days someone scored), players (string set,
                                               all-time, everyone who posted), players_30d
                                               (number, refreshed at finalize)
GUILD#<guild_id>            AGG#CROWN          the crown as of the last day folded:
                                               holders (map user_id -> boards in a row,
                                               empty when that day crowned nobody),
                                               finalized_through; the sticky's champion
                                               and the run in the board's headline
GUILD#<gid>#PLAYER#<uid>    AGG#SERVER         per-player overall streak (points scored in ANY
                                               game that day): current_streak, best_streak,
                                               last_played_day, total_plays
GUILD#<gid>#PLAYER#<uid>    AGG#GAME#<key>     per-player-per-game: current_streak,
                                               best_streak, last_played_day, total_plays,
                                               best/sum score fields where numeric
GUILD#<gid>#PLAYER#<uid>    PROFILE            welcomed_at (the explainer has been shown,
                                               see /help); dm_opt_in and a display-name
                                               snapshot are planned
SUGGESTIONS                 <gid>#<uid>#<name> one forwarded /suggest: guild_id, user_id,
                                               name, url, text (the paste), suggested_at
                                               (first asked), thanked_at (stamped by
                                               tools/broadcast.py once the game ships)
LISTENER                    LISTENER           the listener on watch (see Listening):
                                               holder, holds_until, the newest one to
                                               start, and the notes left for it at a
                                               hand-over; played_at, when the last
                                               result came in, in any server
```

Access patterns → reads:

- **`/play` and Scores ordering**: one `Query PK=GUILD#<gid>, SK begins_with AGG#` returns every
  game's streaks, all-time player set, and 30-day count in a single call.
- **Leaderboard and `/stats`**: one range Query over every `DAY#` item up to
  `last_finalized_day` (`server_day.archived_days`), kept for the life of the process,
  since a closed day no longer changes. A game the server has stopped counting is left
  out, as if nobody had played it, and so is a player who has opted out, before and after
  their results are erased.
- **Rollups / rebuild**: a month is ≤31 `DAY#` items, one range Query; pivoted in memory
  for every player at once.
- **Multi-guild fan-out**: all configs share the `GUILDS` partition, so a lambda that goes
  over every guild loads them all with one small Query.
- **Distinct players**: string set on the game aggregate; `ADD` is idempotent, and the
  all-time count is the set length. `players_30d` is computed once per day at finalize from
  the trailing 30 `DAY#` items and stored, so interactive reads stay one small Query.
- **Suggestion thank-yous**: every kept suggestion shares the `SUGGESTIONS` partition, so
  `tools/broadcast.py --game` reads them all with one small Query and matches each to the
  game with `match_suggestion()`.

A per-player overall streak is not derivable from that player's per-game items: a player
who alternates games has no per-game streak, so `PLAYER#<uid> / AGG#SERVER` is stored in
its own right.

## Configuration

Global config is env vars per lambda: `TABLE_NAME` and `DISCORD_BOT_TOKEN` on all four,
`DISCORD_BOT_ID` and `MINIMUM_STREAK` on all but the listener, plus `TEST_CHANNEL_ID` on the
daily and sticky lambdas and `DISCORD_PUBLIC_KEY` + `DEV_CHANNEL_ID` on the interaction
lambda. The listener's pace is set by env vars of its own, all optional (see Listening).

**Per-server config lives only in the table; there is no env fallback.** Each setting is
declared once as a `ConfigField` in `store.CONFIG_FIELDS`, from which the default, the
stored-value coercion, the `/setup` form field that edits it, and the reading of that form
back all derive (`setup_panel`), so a field cannot exist on one side only. A field's
`section` says which form it is on; its type, bounds and choices pick the input: on/off
fields share one checkbox group per form, choices are a radio group, a whole number with
few enough values is a menu, anything else a text box.

| Field | `/setup` section | Default | Meaning |
|---|---|---|---|
| `board_channel_id` | Basics | unset | Channel the daily scoreboard and "Today's games" post to, and the one channel a server has to have; the one its first `/setup` is run in, until it picks another. Results posted there count — see The channels below |
| `extra_input_channel_ids` | Basics | `[]` | Up to `MAX_EXTRA_INPUTS` (5) more channels results are read from and reacted to; the bot posts nothing there but replies to results |
| `timezone` | Basics | `UTC` | IANA name |
| `daily_enabled` | Basics | `true` | Whether the daily board posts |
| `sticky_enabled` | Basics | `true` | Whether the sticky is maintained |
| `rotation_enabled` | Basics | `true` | Score only a rotating subset of the rotation's games each day; off, every counted game scores |
| `commentary_enabled` | Basics | `true` | Whether the hourly commentary posts between boards — see Commentary |
| `reactions_enabled` | Basics | `true` | Whether the sticky pass reacts to each fresh result with how it went and where it placed, in the games with `game_reactions` on — the master switch; see Reactions |
| `scoring` | Basics | `placement` | The points scale: `placement` (1st is worth the day's turnout), `per_game` (1 + players beaten, game by game) or `off` (scores only, no points) — see Scoring modes |
| `game_counted` | Games | `{}` (every game on) | Games whose results are read: the board, streaks, reactions and `/stats`. Every other per-game setting acts only on a counted game — see Games and per-server settings |
| `game_play` | Games | `{}` (the default-on games) | Games listed in `/play` and on the sticky's game row |
| `game_rotation` | Games | `{}` (the default-on games) | Games each day's draw picks from; a counted game outside them is shown for no points — see Daily rotation |
| `rotation_fixed` | Games | `{}` (none) | Games kept in every day's rotation ("Always in the rotation"), and so in it whatever `game_rotation` says — see Daily rotation |
| `game_reactions` | Games | `{}` (every game on) | Games whose results get reactions, while `reactions_enabled` is on |
| `game_strip_previews` | Games | `{}` (every game on) | Games whose results have their link previews stripped |
| `keep_first_preview` | Games | `false` | Whether the first result of the day in each of those games keeps its preview; one switch for every game |
| `hours_after_midnight` | Schedule | `0` | Hour the scoring day starts |
| `post_hour` | Schedule | day start hour | Guild-local hour the board posts, repeating "Today's games" under it. The form shows the day start while it is unset, and a form saved without touching it leaves it unset |
| `time_window_hours` | Schedule | `24` | Hours submissions stay open each day |
| `minimum_players` | Board | `1` | Games with fewer players are hidden and score nobody |
| `rotation_off_mode` | Board | `shown` | Board display of off-rotation plays: `shown` below the scored games, or `hidden` |
| `pin_keep_days` | Board | `30` | Days of boards kept pinned (1–`PIN_CAP`); older ones are unpinned |
| `live_channel_id` | Live scores & leaderboard | unset | Channel that keeps one message with today's scoreboard at its bottom, updated as results come in; unset, there is none — see The picture channels |
| `leaderboard_channel_id` | Live scores & leaderboard | unset | Channel that keeps one message with the leaderboard at its bottom, redrawn for each new day on record; unset, there is none — see The picture channels |
| `rotation_count` | Rotation | `5` | Games in the daily rotation, fixed games included; the upper bound is `len(GAME_SPECS)` (currently 33), so adding a game widens it; the form offers a menu while the values fit in one (25 games or fewer) and a text box past that, as now, and reads either shape back |
| `rotation_mode` | Rotation | `swap` | `swap` replaces under-played members, `random` re-draws daily |
| `rotation_keep_players` | Rotation | `5` | Swap threshold to hold a seat: a scored game under it rotates out |
| `rotation_promote_players` | Rotation | `5` | Swap threshold to win a seat: an off-rotation game reaching it rotates in |
| `rotation_announce` | Rotation | `true` | Whether "Today's games" is posted; `false` draws the rotation silently and changes nothing else |
| `sticky_channel_id` | Sticky | unset (the board channel) | Channel the sticky lives in, and the commentary and the board-refused note with it; results posted there count |
| `sticky_games` | Sticky | `0` | Today's games on `/play` as play buttons on the sticky (0–`MAX_BUTTONS_PER_ROW`, one row's worth); 0 skips the ranking pass entirely and hands `/play` the whole list |
| `sticky_crown` | Sticky | `true` | Whether the sticky names the 🏆 champion: whoever took the 👑 on the last board, with how many boards in a row from two on (see Read paths and display) |
| `delete_wordle_recap` | Sticky | `false` | Whether the sticky pass deletes the Wordle app's daily recap of yesterday's results |
| `commentary_overrides` | Commentary | `{}` | Each message kind the guild has explicitly switched on or off, keyed by `Trigger.key`; a kind with no entry follows its default |
| `commentary_midday_hour` | Commentary | `13` | Guild-local hour Top scores posts in, if there is a result to show by then; never later |
| `commentary_top_scores` | Commentary | `scored` | The games Top scores shows: `scored`, the ones that count today, or `all` of them |
| `commentary_last_call_hours` | Commentary | `3` | Hours before the window closes that the streak last call posts; `0` turns it off |
| `commentary_nudge_after_hours` | Commentary | `2` | Hours since a player's last result before the nudge names them |
| `last_finalized_day` | — | — | Written at finalize; how far the archive and the aggregates over it run, board posted or not: what the leaderboard, `/stats` and the streak milestones go by |
| `last_posted_day` | — | — | Written after a real post; the post gate |
| `missing_since` | — | — | Set by the hourly membership reconcile while the bot is not in the guild; a marked guild gets no board and no passes, and 30 days on it is erased — see Membership |
| `opted_out` | — | — | Players who aren't counted here, because they have had their data deleted on `/settings` — see Erasing |
| `to_erase` | — | — | Those of them the hourly run has yet to erase |
| `last_call_muted` | — | — | Players the last call names without pinging, by their own choice on `/settings` |
| `board_refused_since` | — | — | Set when the sticky's channel is told the board channel refuses the bot, cleared once a post goes through there again: one note per refusal — see Scheduling |
| `live_message`, `leaderboard_message` | — | — | The message each picture channel keeps its picture in: its channel, its id, a key for what it shows and who had opted out when it was drawn — see The picture channels |
| `rotation_day` | — | — | The day the stored rotation governs (set_rotation, real runs only) |
| `rotation_games` | — | — | The rotation drawn for that day, as game keys |
| `rotation_prev_day` | — | — | The day the displaced rotation governed — the board scores that day hours after the new draw lands |
| `rotation_prev_games` | — | — | The rotation drawn for *that* day, as game keys |

A guild with no stored item resolves to these defaults with no board channel, which
posts nothing anywhere.

**The channels.** The board channel is the one setting a server has to have, since nothing
posts anywhere without it: a server's first `/setup` saves the channel it was run in, and
opens the Basics form on it (see Commands). The sticky follows the board channel until
the Sticky form gives it one of its own (`store.sticky_channel`), so one channel for
everything stays the default path and a second channel the override; the commentary and
the board-refused note go wherever the sticky does. Results are read from every channel
the bot is pointed at (`store.input_channels`): the board channel, the sticky's, and up to
`MAX_EXTRA_INPUTS` more scores channels from the Basics form, where the bot reacts,
strips link previews and replies to results, and posts nothing else. Each is read by
time, not by count (`scoreboard.fetch_day`): every message from a day before the day being
read opens (`READ_LEAD`) up to now, paging back from the newest until a page passes that
moment, which a message's snowflake id gives away. A day before, because most games match
a result on its puzzle number, and a puzzle comes out at midnight where its player is, up
to a day ahead of the server's clock; up to now, because a result posted late counts too.
So a busy channel and a quiet one are each read exactly as far back as the day needs,
which on most servers' days is one page a channel. `DAY_READ_CAP` (1,000 messages, ten
pages) bounds any one channel, and since the read pages back from the newest, a read that
reaches it loses its oldest messages, never its newest. The reads are merged newest first
by snowflake id and parsed as one (`merged`), so a player's earliest result in a game
counts wherever it was posted. A channel Discord refuses or no longer has (403, 404)
is left out of the read rather than failing it: a scores channel an admin has since
locked or deleted costs only its own results. The live scores and leaderboard channels
are never read: a result posted in one counts only if it is a scores channel too.

A channel is checked before it is saved (`resolve_channel`), a first `/setup`'s included,
against what the bot needs there (`scoreboard.CHANNEL_NEEDS`): View Channel, Send Messages
and Read Message History in every one of them, and Attach Files in the ones it posts
pictures in, which is all but the extra scores channels. What
the bot holds is worked out the way Discord does, from the guild's roles, the bot's, and
the channel's overwrites (`scoreboard.missing_permissions`), and a channel short of
anything is refused with the permissions to grant, rather than going dark later. The
bot's standing in the guild is read once per save, for every channel the save adds
(`scoreboard.bot_standing`), which keeps a form that picks several channels inside
Discord's three-second answer. A channel the bot can't see answers nothing about the
rest, so its refusal names all of them. A failed read of the standing lets each channel
through on sight alone: the check never blocks setup on Discord's account, and a board
channel that refuses a post still gets its note (see Scheduling). A refused extra scores
channel leaves the rest of the list to save. Until a board channel is set, the panel opens
with what is still missing (`setup_panel.go_live_hint`) and highlights the Basics button.

## Games and per-server settings

- Each game is one `GameSpec` in `game_parser.GAME_SPECS`, carrying its key, title, emoji,
  metric, URL, puzzle-number function, match pattern, score parser, the type of drawing its
  results get (`art`, see Pictures), and `disabled` and `off_rotation` flags. Whatever is
  specific to one game goes there, never in a list of games or a check for one elsewhere.
- Each game has six settings per guild (`store.GAME_FIELDS`), each a map holding just the
  games the guild has explicitly chosen for, even a choice that matches today's default,
  so a newly added game, or one a guild never touched, reaches it with its coded default
  (`ConfigField.per_game`) rather than a frozen snapshot of an old submission:
  - `game_counted` (every game on): whether the game is read at all — the parse, the
    board, streaks, reactions, `/stats`. Every other setting acts only on a counted game
    (`store.games_with`); a choice on a game that isn't counted waits, inert, until it is
    counted again.
  - `game_rotation` and `rotation_fixed`: the games the daily draw picks from, and the
    ones seated in every draw — see Daily rotation.
  - `game_play`: listed in `/play` and on the sticky's game row.
  - `game_reactions` (on): reacted to, while `reactions_enabled` is on.
  - `game_strip_previews` (on): link previews stripped as the sticky pass counts a result,
    all but each game's first of the day while `keep_first_preview` is on.

  `GameSpec.disabled` is the default of `game_play` and `game_rotation` only: a game that
  ships off is counted everywhere, but starts out of the rotation and off `/play`.
  `GameSpec.off_rotation` holds a game that isn't disabled out of the rotation alone, so
  it starts on `/play` and counted but scores only where a guild puts it in the rotation
  or runs without one (Anthropeum, Guesstination, Hintercontinental).
- Flipping a *shipped* game's default moves every guild with no explicit choice for it in
  `game_rotation` or `game_play`, which includes guilds that chose for other games but
  never that one. Before such a flip, `tools/hold_game_default.py <key> --write` writes
  each such guild's current state in as an explicit choice, per setting
  (`store.hold_game_choice`, conditioned never to create the map or overwrite a choice),
  so only guilds on pure defaults follow the flip.
- `GameSpec.breakpoints` is `(great, good)`: where a result stops being great and where it
  stops being good, for its reaction (`game_parser.performance_tier`, see Reactions).
  Both are in the metric's own number, the one the board line prints: guesses, connections
  mistakes, `time` and `timed_win` seconds, travle +N, `score`, `golf` and `maptap` the
  points themselves, Fermi the percentile its share reports (`top 66%`) rather than the
  multiple it ranks on, whose scale belongs to the day's puzzle and not to the player, and
  `beat` (Targon Climb, Chainle, Anthropeum) the share of the day's players its share says
  it beat (`Higher than 61% of players today`, `Beat 88% of players`, or Anthropeum's
  `top 81% of players today` read as 19% beaten) rather than the points it ranks on, for
  the same reason. Lower is better, except for the metrics that count upward
  (`HIGHER_IS_BETTER`: `score`, `maptap`, `beat`), which read the same way round as they
  rank. A score game still carries its
  real ceiling in `total` (Anthropeum 100000, Targon Climb 7000, Chronophoto and Chainle
  5000, MapTap 1000, Biscuit 710, Krillion and Eraly 700, Size It Up, Farflung and
  Guesstination 500, Hintercontinental 400, Perceptle 100, Catfishing 10), because
  that is what a result has to reach to be aced — no score game's board line prints it, so
  the ceiling never reads as a fraction, while guesses, connections and cryptic lines keep
  their "/N". Where the ceiling is out of practical reach, `GameSpec.ace` sets a lower bar:
  Perceptle aces at its S grade, 95, since a 100 takes five flawless tests, and keeps 100
  in `total` as the one score nobody can beat, and Biscuit aces at its Hall of Famer band,
  650, the site's own top band short of a perfect game. `golf` is a points tally
  counted the other way, down to a perfect 0 (Seldom), with no ceiling at all since hints
  add to it: its `total` is 0 and its line prints the bare tally. A spec without breakpoints gets no
  great, good or rough: Minute Cryptic is the one game that carries none on purpose, being
  tiered on the day's community par instead.
- Every path reads its setting through `store.game_on` / `store.games_with`
  (`counted_games`, `rotation_pool`, `fixed_games`), and `build_games(pn, keys)` builds
  just the counted games: daily parse, aggregate updates, sticky counts, `/play` list, Scores,
  scoreboard render.
- **Parse order is per server.** Each parse tries a message against the guild's counted
  games most-played first (`scoreboard.by_participation`): the board's own order
  (`game_sort_key`) less its first tier, today's count, which is what the parse is about
  to produce — so the server streak, then players in the last 30 days, then all-time, then
  the title. `match_message` keeps the first game that claims a message, so no two
  patterns may claim the same one, and `GAME_SPECS` order means nothing to the parse; a
  scan of every server's channel history (about 4,800 messages, December 2026) found no
  message two games both parse. The order costs no extra read: it comes from the cached
  aggregate partition (`guild_aggs`) the streak bundle reads just after, and the daily
  fold drops that cache (`forget_aggs`), so the board it posts shows the streaks it folded.
- Historical day and aggregate data for a game that isn't counted is retained, and neither
  displayed nor accrued while it isn't.
- `/setup`'s Games section opens **game pages** in place of a form: every game, most-played
  first (the parse order, off the guild's `gather_streaks` bundle; by title where the
  store can't serve it), shared evenly over pages of at most `GAMES_PER_PAGE` (10) and
  edited in place, with Previous, Next and Back to setup. Each game's line says where it
  stands and carries a **Settings** button opening its own form (`setup_panel.game_form`):
  a radio group for the rotation — out, in, or always in, written to `game_rotation` and
  `rotation_fixed` together — and a checkbox group for Counted, On /play, Reactions and
  Strip link previews. A save records only the settings it changed, as each map with this
  game's choice in it, and redraws the page that game is on. Under the games, three
  buttons open forms that change one pair of settings across every game at once —
  **Counted & /play**, **Rotation**, **Reactions & previews** — each two multi-selects
  over every game on the `setup_panel.Catalog` machinery the commentary kinds use: a save
  records each game whose state it switched and leaves every other stored entry as it
  was, so a choice a server made once — even one that matches today's default — survives
  later saves, and a game it never touched keeps following its coded default. The last of
  the three also carries the `keep_first_preview` checkbox.
- Wordle results posted as **images** by the official Wordle Discord bot are parsed with no
  configuration at all. That bot is one application, so it carries the same ID in every
  server it joins: `game_parser.WORDLE_BOT_ID` is a **constant, not a setting** — there is
  nothing per-server to discover, and no reason a server would want it pointed elsewhere.
  An image counts for the puzzle whose number is over it, as a typed share does for the
  number in it, so one from a player whose clock is ahead of the server's waits for its
  day. The app draws a digit with the same pixels every time, so `_read_number` looks each
  one up; an image whose number can't be read goes by when it was posted.
  Grids are attributed to players by avatar hash (`_match_avatar`). Anybody can join a
  game somebody else posted, so the candidates (`people.build_avatar_pool`) are every
  member the server has a result from and every member the app's own text names, besides
  whoever posted in the messages read, each with their server avatar and their account's,
  or with the initial the app draws for somebody who has neither. Among several, a grid
  nobody's face is clearly the closest to is left out rather than guessed at. Alone in an
  image, it goes to whoever pressed the app's button, who is nearly always its player.
- **It is free where that bot isn't posting.** Both image paths key on the message's author
  being `WORDLE_BOT_ID`, and both are reached only after the text-pattern loop has already
  failed: `match_message` considers attachments only for that author, and
  `build_avatar_pool` returns `{}` from an in-memory scan (`_app_games`) unless the
  messages read hold one of its images — before any member fetch or CDN round trip. A
  server without the Wordle bot does no image work whatsoever.
- Discord's payload caps bound the game surfaces (constants in `scoreboard.py` and
  `setup_panel.py`, noted at the `GAME_SPECS` declaration), and `check_limits` refuses a
  deploy past any of them. A game page is three components per game plus its text and two
  rows of buttons, inside Components V2's 40. The forms that change a pair of settings are
  two menus per setting, 25 options to a menu at most, each splitting by itself into two
  that share the games evenly past 25 specs (14 and 13 at 27), which holds a form inside
  Discord's five fields up to 50 specs. `/play` is a Components V2 message — a line of
  text, the Random row, then the games five to a row — so it lists `MAX_PLAY_GAMES` (30):
  the On /play form holds a server to that (moot below 31 specs), with `read_form`
  re-checking it on every submit since split menus can't see each other's ticks. A
  default-on `GameSpec` shipping into a server already at the cap is the one way past it;
  `build_play_response` drops the tail of that list and says how many it left off rather
  than sending a payload Discord would reject.

## Daily rotation

- On by default: each day only a rotation of `rotation_count` games, any fixed ones among
  them, counts toward the board — its points summary and scores section. A day is governed
  only when `rotation_enabled` is on and one of the two stored slots names it exactly
  with a non-empty list; feature off, state absent, stale, or empty all mean
  **unrestricted** — every surface behaves as if the feature did not exist. The first
  run after a gap (deploy day included) therefore scores unrestricted and starts the
  rotation from that morning.
- **The rotation scale** (`game_parser.rotation_points_base`). A governed day pays out
  on the day's turnout instead of each game's, and on **placement alone**: first place
  in *any* rotation game is worth the number of distinct players who showed up in the
  rotation at all, and each place below earns one fewer. A 4-player day pays 4 for a
  win in its 2-player game exactly as in its 4-player one, so playing the quiet game
  costs nothing. **Ties take the best place in the group** and the next player skips
  the places it consumed — standard competition ranking (1,2,2,2,5). On a 4-pool day a
  winner with three players tied behind them scores 4, and all three score 3; add a
  fifth player behind them on a 5-pool day and it reads 5 / 4,4,4 / 1. This is the one
  place the two scales disagree beyond the top value: the per-game scale pays a tie
  what its LAST place would (credit only for players actually beaten), which is why
  those three would score 1 there. Poops still earn 0 and still hold their places.
  Games below `minimum_players` still score nobody and are out of the pool as well,
  which keeps the pool ≥ any scoring game's field, so no place can drop below 1 point.
  Poops are *in* the pool — a failed result is participation, the same rule swap-mode
  earn-in uses.
- **Scoring modes** (`scoring`, under Basics in `/setup`). The rotation picks *which* games
  score each day; this setting picks *how*, and `game_parser.points_per_game` is the one
  place the scale is applied — the archive, the board, the Scores button and the live
  standings all fold through it. `placement` (the default) is the rotation scale above,
  and on an unrestricted day it pools everyone who played *any* game, so first place in
  each game is worth the day's whole turnout even before the first draw lands. `per_game`
  is the pre-rotation scale on every game: 1 point plus one per player beaten, ties paying
  what the group's last place would. `off` scores nothing — no points summary, no crown,
  scores still listed and ranked. Off-rotation games always freeze on the per-game scale
  whatever the mode, since they earn no board points at all. Streaks are untouched by the
  mode: `scoring_players()` keys on `is_poop()`, not on points, so a server with points
  off still keeps every streak. The change is forward-only — each `DAY#` item freezes its
  points on the scale that scored it (and records which, as `scoring`), and
  `tools/backfill.py` always replays history per game, the only scale a rotation-less
  archive can honestly carry.
- **Two slots** (`rotation_day`/`rotation_games` and `rotation_prev_day`/`rotation_prev_games`).
  Day D's draw lands at D's **start**, while the board scoring D−1 posts later that
  morning at `post_hour`, so the draw shifts the pair it displaces into the previous
  slot and `store.current_rotation` matches either one. Without that the board would
  find only D and score D−1 unrestricted. The board is never more than one day behind
  the draw, so two slots are all it needs; anything older matches neither and reads
  unrestricted, the stale-state fallback above.
- **Lifecycle** (`store.current_rotation` / `game_parser.next_rotation`). The daily
  lambda draws day D's rotation on the first tick at or after D's start
  (`lambda_function.draw_rotation`), independently of the board: it parses D−1 for
  the participation counts when swap mode needs them, and needs no message data at all
  in `random` mode or on a fresh draw. When day start and post hour are the same hour
  — the default, since `post_hour` falls back to `hours_after_midnight` — both stages
  run on the same tick and share one parse; when the post hour is later, the draw still
  lands at day start and the announcement repeats under the board. `swap` mode treats membership
  as earned by participation (distinct posters on the scored day, poops included — the
  same count the archive stores), against two independent thresholds: members that
  drew at least `rotation_keep_players` **stay**, off-rotation games that drew at
  least `rotation_promote_players` **join**.
  `rotation_count` is a hard cap on the drawn seats — more qualifiers than slots keeps the most played,
  with an exact tie favoring the sitting member (stable sort) — and the bot fills any
  remaining slots at random from the rest of the pool, never a key that just fell
  out, unless nothing else is left to keep the board from shrinking. (Earn-in is a
  swap-mode rule.) `random` mode re-draws the whole set. Yesterday's list seeds the
  swap only when it actually governed the scored day.
  The pool is `store.rotation_pool`: the counted games in the rotation (`game_rotation`),
  the ones always in it included. A game taken out of it keeps a seat it already holds
  until the next draw; every consumer intersects the stored rotation with the built
  (counted) game list, so a game no longer counted drops out everywhere at once. With the
  rotation off, every counted game scores.
- **Fixed games** (`rotation_fixed`, **Always in the rotation** on a game's form under
  Games; `store.fixed_games`). The counted games a server sets always in are in the pool
  whatever `game_rotation` says, seated first in every draw, whatever they drew, and take
  their seats out of `rotation_count`; only the seats left are drawn, by the rules above,
  from the rest of the pool, and yesterday's list
  is read against those same games, so a fixed game never holds, wins or blocks a drawn
  seat. As many fixed games as the count or more make the rotation exactly them, with
  nothing drawn. It is the small server's answer to the swap thresholds: below them, the
  one game its few players all play only reaches a seat when the random fill happens to
  pick it, and never two days running. A fixed game that isn't counted is inert and is
  seated again once counted again; an unfixed one goes
  back to the normal rules, so it keeps its seat only by drawing `rotation_keep_players`.
  Like every rotation setting it is read at the draw, so a change applies from the next
  one — nothing redraws mid-day.
- **Off-rotation results.** Every counted game is parsed, archived, and finalized on
  every day, rotation or not — real points are frozen for off-rotation games, so
  per-game, per-player, and overall streaks stay alive off-rotation, and their play
  counts still drive earn-in. The rotation narrows the scoring to its own games: the
  points summary sums rotation games alone, on the rotation scale below.
  `rotation_off_mode` is purely a **display** switch for the day's boards — `shown`
  (default) puts the played off-rotation games below the scored ones, for no points,
  `hidden` leaves them out and changes nothing else (not the archive, not the sticky
  counts, not `/play all`). The `DAY#` item records the governing rotation, which is how
  the leaderboard and any future rollup leave off-rotation points out of a day's totals —
  the per-player `points_sum` aggregate still includes them, and the day record stays the
  rollup source of truth.
- **The announcement.** With the draw, the daily lambda posts "Today's games": a bare
  header over the new rotation as link-button rows — the buttons carry the emoji-title
  labels, the content repeats none of them. It goes to the board channel, whether or
  not the board itself is on, on **two
  triggers**: any tick that draws the rotation, and any tick that posts the board — the
  post that actually notifies the channel. A guild whose post hour is later than its day
  start therefore sees it twice a day, at the draw and again under the board; one posting
  at day start (the default, `post_hour` falling back to `hours_after_midnight`) has both
  on one tick and sees it once, as does one with the board off. `rotation_announce`
  `false` silences **both** triggers and nothing else — the draw still lands, the board
  still scores the drawn set, and the sticky and `/play` still narrow to it; the guild
  simply gets no second message. Each trigger fires once a
  day — the draw is monotonic in the day, `last_posted_day` lets the board through once —
  so a board that never posts (empty scores channels, or a marker healed from a manual post)
  costs that day only its second announcement, never the one at the draw.
  Deliberately a plain message, not Components V2 — `is_scoreboard_message` keys on
  that flag, so a V2 follow-up would hijack the sticky's Yesterday link and the
  posted-today dedup scan — and none of its buttons is the sticky's Games button, so the
  sticky pass never matches it. Silent, embeds suppressed, never pinned, skipped
  entirely when unrestricted.
- **Ordering.** The draw persists **first** — before the board on a tick carrying both,
  so a post that fails cannot cost the day its rotation — and only then is anything
  announced: a crash in between costs one announcement (recoverable, since any later
  tick that posts the board announces the stored list), where the reverse would let the
  next hourly tick draw a *different* set into a day whose games have already been
  listed. A tick that runs both stages orders them `set_rotation` → post board → announce
  → pin → `set_last_posted`, so the announcement still sits directly under the board,
  ahead of Discord's "pinned a message" notice. A tick that only posts the board
  announces `stored_rotation` and writes nothing — with the streak flair and ordering
  recomputed, so that second post reflects the finalize the board just ran. `set_rotation` is the conditional-monotonic
  run-marker idiom carrying the lists, so double fires keep the first draw and cannot
  shift a good previous slot out from under the board; `process_guild`'s `draw_due`
  applies the same monotonic test before drawing, so a stored draw that already names
  today (or a later day, after a timezone or day-start edit moved the boundary) is left
  alone rather than redrawn hourly. Test runs post board + announcement to the test
  channel but never call `set_rotation`; like `last_posted_day`, rotation state
  advances only on a real run, so repeated test runs leave it untouched — over a day
  already drawn they announce that live set, and otherwise draw a throwaway one.
- **Consumers.** The rotation picks the games the sticky's row draws from; bare `/play`
  and the sticky's Games button are that row's **complement** — every game on `/play` *except*
  the ones already on screen as buttons — so the two surfaces partition the roster instead
  of repeating it. `/play all:true` is the one list that carries both, scored games sorted
  above the rest; an exhausted complement points at it. With the row off (`sticky_games` 0)
  there is nothing to subtract and `/play` lists everything, exactly as it did before
  rotations existed — the rotation narrows what the sticky shows, never what `/play` offers.
  The Scores
  button renders exactly like the board, `rotation_off_mode` included. All of them see
  the new set from day start — including the pre-post-hour window that used to read
  unrestricted, and the morning window before the announcement itself goes out — and
  `daily_enabled` off stops only the board: the rotation still draws and announces
  (`rotation_announce` off is the switch for the announcement alone, and stops nothing
  else).

## Commentary

The posts between boards: a nudge to whoever left today's games half-played, the day's top
scores so far, a last call board for streaks about to break, and one-line callouts —
lead changes, beatable ties, a clean sweep, a first-ever result, a streak milestone. On
by default; unticking
Commentary under Basics in `/setup` stops it. The nudge is the one kind that ships **off**
(`Trigger.default`), until its own cadence is settled; every other kind is on.
A post that replies to a result goes out in that result's channel; every other post goes
to the **sticky's** channel (`store.sticky_channel`: the board channel unless the sticky has
one of its own), where the players are (the test channel on a test run). So the extra
scores channels hear only replies.

- **A registry, not a pipeline.** `commentary.TRIGGERS` is a list of `Trigger` entries in
  priority order; each is one message kind with its own `detect(tick) -> events`,
  `render(events, tick)`, `sample(tick)` (for the preview), `cadence`, `notify` level,
  coded `default` and `once` flag. Adding a kind is one entry; the engine supplies dedup,
  the one-post rule, the gates, the notification policy, the menu on `/setup`'s Commentary
  form (built from the registry, so a new kind needs no `register_commands` run) and
  persistence. The
  per-kind switch is `commentary_overrides`, a map of explicit choices resolved by
  `trigger_enabled()` exactly as each per-game setting is by `store.game_on()`.
- **Two cadences.** `HOURLY` kinds run on the daily lambda's tick
  (`lambda_function.commentary_tick`): the scheduled ones — last call, top scores,
  nudge — and the beatable-tie line, a nudge in spirit that waits for the hour and reads
  beneath the nudge when both fire. `STICKY` kinds run on the sticky's pass
  (`sticky_lambda.run_commentary`), which already holds the parse: the ones that answer a
  result the moment it lands — first result, lead change, clean sweep, streak milestone —
  so they post within seconds of the message that caused them, and the sticky reposts
  beneath them in the same pass (the post is put at the head of the working list before
  `update_sticky` runs). What a gate holds back gets its next chance from whatever opens the
  gate: a message, the board going out, or the hour (see Listening). Each pass evaluates
  only its own cadence, and both persist to the same state item.
- **Three kinds.** `BODY` is the message itself (the nudge): at most one body or board per
  pass, the first in registry order wins and the rest re-detect next time. `BOARD` is a
  Components V2 message as the body: the last call's board, the Top scores picture.
  `FLAVOR` lines ride beneath whatever
  body posts in the same pass — under a board as one more Text Display, unless that breaks
  the board's budget, in which case they wait — or post on their own. **One post per guild
  per pass**, whatever fired.
- **Replies.** An event can name the message it answers (`reply_to`), and its post then
  goes out as a Discord reply to that message. The first-result welcome answers the
  newcomer's first result of the day, and a streak milestone the result that reached it.
  A lead line answers nothing (see Lead change). A post is a reply to one message or a
  plain post, and the first event in registry order decides which: only the events that
  answer the same message (or, for a plain post, none) go in it, and the rest are left
  out, to fire on a later pass as a losing body does. So a reply carries nothing but what
  answers its message. A lead line riding in a streak milestone's reply to somebody else
  would read as being about them ("You're on a 7-day streak" under a line naming the
  leader) and would land as loudly as the reply. Instead the lead line, ahead of the
  milestones in registry order, goes out on its own, and the milestone follows on the
  next pass. A reply can't cross channels, so it goes out in the channel of the result it
  answers, whichever scores channel that is (`commentary.answering`, `Post.channel`).
  `send_commentary` sends the reference with `fail_if_not_exists` off, so a
  result deleted in the meantime costs the post its reply, not the post. It also turns
  `replied_user` off, so a reply never pings the author it answers: who hears about a post
  is still decided by its `notify` level alone, and a reply's is never `SILENT` (see How
  loudly a post lands).
- **The tick.** `commentary.make_tick` assembles one `Tick` from what a pass has already
  fetched and parsed: today's results, and every result matched with the message it came
  in (`parse_results(posts=...)`, or the sticky's own loop, which keeps the same list for
  its reactions), the built games, today's
  rotation, the streak bundle, the guild's aggregate partition (`scoreboard.guild_aggs`,
  the cached Query the board already makes — its `players` sets are the roster), a
  memoized per-player aggregate loader (`scoreboard.player_aggs_loader`, built once per
  pass by both lambdas) that the last call and the streak milestones spend, each player
  read at most once and only when a trigger asks, the day's state, and the two gate
  flags below.
  Derived views (`scored`, `scorers`, `pool`, `totals`, and off the matched results each
  player's latest result time and first message) are cached properties, so a trigger
  never repeats a fold.
- **Gates** (`commentary.blocked`, every kind, both cadences): nothing before one hour
  after day start or after the window closes; nothing until the board covering yesterday
  has posted (`last_posted_day`, the same gate the sticky's Yesterday link uses — the
  morning board opens the conversation; a guild with the board off skips this one); and
  a quiet rule, per kind (`Trigger.waits`), over the bot's own messages in the channel the
  post would go to since anyone else last spoke there, the sticky aside
  (`unanswered_posts`: a board, an announcement, a commentary post). The quiet rule is
  applied to each event after detection (`held`), since a reply lands in its result's
  channel; the window and the board (`closed`) still stop a pass before anything is
  detected. By default (`ANY`) a kind waits while there are any, so the bot never stacks two
  messages in a row. The nudge (`OWN`) waits only while one of them is itself a nudge, told
  apart by its openings (`NUDGE_HEADINGS`): a lead-change line, the top scores or the
  morning board never hold a nudge back, but two nudges never stack. The top scores and
  the last call (`NEVER`) wait on nothing, because a scheduled post is not the bot talking
  twice and a one-liner an hour earlier must not push it back for hours (a replay of a busy
  day showed exactly that), or, for the top scores, which have only their hour, cancel it.
  The last call needs it for a second reason: a day nobody has played puts every server
  streak on the line, and on exactly such a day nothing ever clears the morning board out
  of `unanswered`, so `ANY` would hold it back on the day it has the most to say. The
  streak milestones (`NEVER` too) answer one result each, so they must land beside it:
  two players reaching milestones in one pass answer different results, and under `ANY`
  the second would wait behind the first reply until somebody else spoke, hours after
  the result it congratulates. Bodies then gate themselves: the last call fires on the
  first pass within `commentary_last_call_hours` of the close; the top scores only on
  the pass in `commentary_midday_hour` itself, and only with something to show by then: a
  result that wasn't failed, in a game `commentary_top_scores` covers. A pass that cannot
  post them — nothing in yet, the board still to come, a tick that failed — costs the day
  its top scores rather than handing them to a later hour, where a slow day's went out
  whenever somebody first scored, as late as the evening. The
  nudge fires `commentary_nudge_after_hours` after a player's last result and never
  inside the final hour (the last call owns it).
- **What each kind says.** *Nudge* (the kind that ships off): everyone who has a result in
  a scored game, has scored games left, and last posted at least
  `commentary_nudge_after_hours` ago — one line each
  with the games still open and what first place there pays right now (`placement`: the
  day's pool, `per_game`: one more than the players already in it, `off`: no number), plus
  one row of link buttons for the union; pings. *Last call*: the streaks that die at the
  close, as a board in two blocks like the daily one. A gold block opens with a heading
  that is only `### ⏰ Last call!` (`LAST_CALL_HEADING`) — no countdown, since
  `commentary_last_call_hours` decides when it posts, not what it says — and holds the day
  streak line (`📅 Day streak`); a teal block under it holds one line per game with a
  streak on the line, in the app-wide order (`game_sort_key`), so each streak is named
  once. The `🔥N` after a
  game's name is the server's streak, as on the board's game titles, there only while
  nobody has scored that game today (off-rotation included); the day streak line carries
  the server's day streak while nobody has scored anything. A poop never spends a server
  streak, since anyone who hasn't posted can still carry it. After the name come the
  players whose own overall streak (alive through yesterday, nothing scored today, a game
  still left to post) or per-game streak (same, that game not yet posted today,
  off-rotation included — streaks survive off-rotation) dies at the close: a bare name
  when theirs is as long as the server's (they scored on every day of it, so the number
  is already on the line) and their own `🔥N` when it is shorter. A player, like the
  server, is named in the game lines when any of their game streaks are on the line, and
  in the day streak line only when none are (`_stake`): one result in that game saves
  both, so naming the two said the same thing twice. Every number goes through the
  same `shown_streak()` floor (`MINIMUM_STREAK`) every other surface spends, so the post
  never names a streak the board wouldn't print. For a player, POSTING closes a game, where
  SCORING is what keeps a streak alive everywhere else: a poop keeps nothing alive, but it
  spends the puzzle, so that per-game streak is already gone rather than on the line, and
  naming it would ask for a result the player can no longer produce (the overall streak
  survives a poop — another game can still carry it — so it stays at risk until every game
  is posted); at most 10 players, longest streaks first; pings the players it names. A
  server streak or a player's alone is enough to post. *Top scores* (key `midday`): the
  best result in each game so far, as a picture and nothing else (see Pictures);
  `NOTIFY`. `commentary_top_scores` says in which games: the ones that count today, or
  all of them, those that count first. On a server that plays one game it is the three
  best results in it. *First
  result*: a player in today's results who is in no game's all-time `players` set —
  checked only once yesterday is finalized, since the sets fold at post hour. It pings
  the newcomer, as a reply to their first result of the day; two newcomers in one pass
  answer different results, so they are welcomed one post at a time, in the order they
  first posted. *Lead
  change*: someone takes **sole** control of the lead — one player alone on top with
  somebody behind them, who is not the leader the day's latest lead line already named.
  There is no points floor: every change at the top is announced, however small the
  margin. Only the day's first leader has a further check: the lead must be contested,
  meaning everyone else, between them, has played at least as many of today's scoring
  games as the leader (`Tick.games_played`; a leader on 3 is contested by one player on 1
  and another on 2). Points pile up with every game played, so early in the day the
  standings rank who has played most: without that check, a player who posted four
  results before anyone else would lead the moment a second player posted one. Someone
  who passes the early leader on fewer games clears the check at once, since the player
  they passed has already played more, and once the day has a leader, every change is
  said as it happens. The day's first line says who is in front, since
  nothing has changed hands yet: “out to an early lead” before the hour the top scores
  post in (`commentary_midday_hour`; `before_midday`), plain
  “leads” after it, because the games check can hold the first lead back until late in
  the day. Every later line reads “takes the lead”, since it always names someone other
  than the last line did.
  The comparison is with the last announcement, not the previous pass's standings:
  measured pass to pass, a tie at the top resolving in one player's favour read as no
  change (they were already among the leaders), and since a shared lead is never
  announced, taking the lead out of a tie went unsaid. The event id (`lead:<n>:<uid>`)
  names the leader, which is how the trigger knows who it last announced without a second
  state attribute; a leader briefly caught who pulls clear again is not announced twice.
  The line replies to no result and goes out silent: a lead is news about the standings,
  not about one result, and the result that changes it is not always the leader's (on the
  placement scale every newcomer raises what each place pays). *Clean sweep*: one player
  sole first in
  most of the day's scored games — a strict majority of the slate (`tick.scored`, so the
  rotation when there is one) and never fewer than `SWEEP_MIN_GAMES` (3) — who can still
  be sole first in all of them (`can_still_sweep`). That means nothing lost yet: they
  lead every game they have posted outright (one only they have played counts as theirs
  for now), and every game they have not posted can still be won (`still_winnable`:
  nobody has the best score the game allows, by the tie line's `beatable`, which reads a
  score or MapTap game's `total` as its ceiling and a clock or an estimate as having
  none). A loss or a tie for first ends it, since the player's own result is final; the
  old line went on announcing “1st in 3 of 5” after the sweep was already gone. The bar
  is a share of the day, not a count of results, because measuring it against what had
  been played meant announcing whoever was in front of the first two results of the
  morning; a five-game rotation asks for three games, a three-game one for all three.
  Only contested (≥ 2 players) games count toward it. Two lines, each once a day: “a
  clean sweep in the making” with how many games are still open (`sweep:<uid>`), then
  the clean sweep itself once they lead every game on the slate (`sweep:<uid>:all`); a
  slate whose bar is all of it only ever gets the second. How a single result went is no
  line at all: it is that result's own reaction (see Reactions). *Streak milestones*: a
  reply to the result that carries a player's streak to a milestone — 3, 7, 14, 30
  or 50 days, then every 25 (`STREAK_MILESTONES`, `STREAK_MILESTONE_EVERY`), never one
  `shown_streak` would hide. The day streak is reached at the player's first scoring
  result of the day, a game streak at the result that counts in that game. Both advance on
  scoring, as they fold at finalize, so a poop or a game short of `minimum_players`
  reaches nothing, and nothing is said until yesterday is folded
  (`folded_through_yesterday`, the welcome's check too), since until then every streak
  reads a day short. One line per player: “You're on a 3-day streak! Keep it up!”, naming
  the game for a game streak (“a 3-day 📗 **Wordle** streak”), every milestone one result
  reached in one sentence with the day streak first, and opening with “Wow!” from 7 days
  (`STREAK_WOW`). A day streak as long as a game streak the same result reached is left
  out, since the player scored that game on every day of it; on a one-game server it
  always would be. A shared grid holding several players' results names each player
  instead of “You're”, which could be anyone in it. A gray line under it points at
  `/stats`. Event ids are `streak:<uid>:<game key or day>`, one per streak per day.
  *Tie*: a scored
  `guesses`/`connections`/`cryptic`/`travle`/`score`/`golf`/`beat` game whose best non-poop score
  is shared and beatable (anything short of one guess, no mistakes, no hints, a Travle
  Perfect, a score game's ceiling, its `total`: 5 greens in Quizl, 100% in Enclose, or a
  golf tally of 0), with what first outright would pay. A Travle tie reads like its board
  lines, in-order checks included (`+0 (3✓)`), since the checks are what break a tie at
  the same `+N`.
  Every line has two or three phrasings, picked by a hash of the day and the event, so a
  retried pass repeats itself rather than rewording. The last call's heading and the
  streak milestone's sentence are the fixed lines.
  House style: no em dashes in any line except the per-player nudge lines.
- **How loudly a post lands** (`Trigger.notify`, three levels defined in `scoreboard.py`
  beside the flag they map to, spent by `scoreboard.send_commentary`, shared by both
  passes). `SILENT` adds `FLAG_SUPPRESS_NOTIFICATIONS`, so nobody gets a push: the lead
  change and clean sweep one-liners, which reply to nothing. `NOTIFY` drops that flag but names
  nobody, so it reaches whoever has the channel on All Messages and no one else: the
  top scores and the tie line, both once-a-day-ish and worth noticing. `PING` also puts
  the users the render lists as mentions into `allowed_mentions`: the nudge, the last call
  (all it names but those in `last_call_muted`) and the first-result welcome, the one flavor
  line that pings, since it is written to one person who has no reason yet to be watching the
  channel. Discord marks the channel unread either way, so `NOTIFY` differs from `SILENT`
  only for members who opted into All Messages. Every other mention renders as text without
  notifying.
  A composed post takes the loudest level of the parts that are actually IN it
  (`commentary.loudest`) — a losing body waits for a later pass and must not raise the
  level of a message it contributed nothing to. A post that replies to a result is never
  `SILENT`: it answers somebody, so it lands at `NOTIFY` at least. That makes every
  streak milestone `NOTIFY` (the welcome, which also replies, is `PING` anyway). The reply
  still pings nobody, so the player it answers hears it on their own channel setting, like
  everyone else.
- **State** (`COMMENTARY#<day>`, one attribute): `announced`, a string set of every event
  id that has gone out — nothing is said twice, and a body that lost a pass to a
  higher-priority one is simply re-detected next time. A kind that has to remember more
  keeps it in its ids (a lead change's id names the leader). Two writers share it, so
  `store.record_commentary` **updates** rather than overwrites: `ADD` on the set, only
  when a pass has a post to record — **before** the
  post goes out, so a record that fails stops the post rather than letting an unrecorded
  one be said again the next time a human posts. `once` kinds
  (last call, top scores) have their key as their one id and are not even asked again after
  it: that is what keeps the last call from re-reading every player's partition on the
  hours after it fired. Never written on a test run.
- **Only the daily board is a scoreboard.** `is_scoreboard_message` picks out what the
  Yesterday link opens, the posted-today check looks for and the pins rotate over: one of
  the bot's own messages, with a picture called `SCOREBOARD_FILE` in it, or, for a board
  that went out in words, opening with its heading (`board_heading(BOARD_TITLE)`). Every
  other picture has a file name of its own (`pictures.py`) and the last call its own
  heading, so none of them can stand in for the board (a last call lands on the same
  calendar date as the next board wherever the day closes after midnight).
- **Previewing.** `{'test': true, 'commentary': true}` on the daily lambda runs its stage
  alone for every guild, switched on or not, to the test channel — the real hour's
  evaluation against the real channel and state, writing nothing. `{'test': true,
  'commentary': 'samples'}` posts one example of every registered kind (both cadences)
  from fabricated events over the live parse (real players, real games), overrides and
  gates ignored, so a message is on screen before it is switched on. The sticky's cadence
  previews with `python3 src/sticky_lambda.py '{"test": true, "commentary_enabled": true}'`
  (any config field overrides straight from the event, as always). Fixtures:
  `tests/events/daily/commentary_test.json`, `commentary_samples.json`.
- **Replaying history.** `tools/replay_commentary.py` walks one archived day of the input
  channel minute by minute through both cadences — streak state rebuilt from the `DAY#`
  archive as it stood the evening before, the board landing at post hour, every post the
  bot makes fed back into the stream so the quiet gate sees it — and prints the timeline:
  results as they landed, what posted, what was held and why. Read-only. The way to see
  what a trigger change would have done before shipping it.

## Reactions

With `reactions_enabled` on (the default), the sticky pass reacts to every fresh result in
a game with `game_reactions` on (every game, by default) with one to four emoji, in this order: where it placed in its game the moment it was
posted, how it went (drawn at random from that tier's pool), then a flourish or two if it
was great enough to earn one.
`sticky_lambda.react_to_results` does the Discord side; the rules are pure, in `game_parser`.

- **Where it placed** (`place_at_post`): 1 plus every earlier first result in that game
  strictly better by `score_sort_key`, so a tie shares the better place, as on the board.
  🥇 🥈 🥉 (`PLACE_EMOJI`), 👍 below third; nothing for the first result in a game, and
  nothing on a poop. A set of its own rather than the board's `MEDALS`, so a reaction reads
  as the medals it sits beside while the board keeps its 👑 for the day's winner and each
  game's first place; only first place differs between the two.
- **How it went** (`performance_tier`). A poop is `is_poop`, so the reaction and the
  board's medal agree. Aced is the best a game has to offer, which is a different thing in
  each: a `guesses` game in 1, a connections grid solved vertically (the VERT, which ranks
  above a clean grid), a Travle Perfect (`+0` with every square a check — a solve that
  wasted no guess **and** strayed off the path for none of them), a cryptic with no hints at
  all, a `score`, `maptap` or `beat` result at its ceiling (`total`) or at the `ace` its
  spec sets below a ceiling out of reach (Perceptle's S grade, 95; Biscuit's Hall of
  Famer, 650), a `golf` tally of 0 (Seldom's PERFECT, five answers nobody else gave), a
  Fermi in the world's top 1% or a `beat` result past 99% of the day's field (`FIELD_ACE`), a
  clock inside `TIME_ACE_SECONDS` (Pips, two minutes) or, on a win,
  `TIMED_WIN_ACE_SECONDS` (Gerrymandle, one). Minute Cryptic is then tiered on the day's
  **community par**, which its share states in words on the hint line: under it great, level
  good, over it rough. A puzzle that sets its own hint count has no fixed scale of its own,
  and par is the same number for every player that day, so it rides in the score for the
  reaction's sake and never ranks (`score_sort_key`), exactly as Fermi's percentile and a
  `beat` game's share of the field do; a share that reported none goes untiered. Ties are
  grouped by that same ranking rule on the board, in the points and in the commentary, so
  what a score carries beside its rank never splits one. Every other game is great, good or rough against
  its `breakpoints` (see Games and per-server enabling). A Travle that missed the target is
  rough; a Gerrymandle won with the timer hidden has no time to measure, so no tier. Every
  tier carries an emoji, **drawn at random from its own pool** (`TIER_EMOJI`), seeded off
  the message id like the flourish below, so two great days in a row don't read the same:
  💯 aced, then 😎 great, 🙂 good, 😬 rough and 💩 poop and their pool-mates. The ace is the
  one fixed point, a pool of one, because 100 is the only thing a perfect result should say.
  The tiers read as four registers — swagger, warmth, wince, grim — so the middle two can
  never be mistaken for each other: **great** is a standout day, **good** is a day nothing
  went wrong on, and nothing that shrugs, sweats or settles belongs in it. The rough ones
  speak too: the bot noticing a rough day, not scolding it, so the rough and
  poop pools are wry rather than cutting. The first entry of each pool is its
  representative, which is what `/help` prints (`tier_examples`), so that blurb stays in
  step with the pools without reaching into their shape.
- **Never nothing** (`result_reactions`). With every tier speaking, the only result left
  bare is an untiered one that is first in its game (no place, no tier); it gets 👍 on
  its own. It says "counted", not "well played", and it keeps no reaction meaning the one
  thing it should: the bot didn't read the message.
- **A flourish on top** (`FLOURISH`, `FLOURISH_COUNT`): two more emoji on an ace, one on a
  great result, nothing below that, drawn at random from a bank of fourteen so two aces in a
  row don't read the same. The bank holds no game's emoji, no place, no tier and none of
  the app's own signs (🔥 streaks, 🏆 points and the champion, 💔 a broken streak), so a
  flourish can only mean "nice one"; the same rules govern every `TIER_EMOJI` pool, and
  every entry of both is a single code point needing no variation selector, so what Discord
  stores back is exactly what was sent. **Both draws are seeded on the message id**, which
  is what makes them safe: the pass is stateless and re-runs over the same result for as
  long as `REACTION_WINDOW` holds it open, skipping what it already added, so an unseeded
  draw would pile a fresh emoji on every pass. The tier draw takes `seed + tier` and the
  flourish the bare `seed`, keeping the two independent: a result whose tier moves between
  passes (a percentage game whose ceiling shifts) re-draws its tier without disturbing the
  flourishes already on it.
- **Which results.** Matches are walked oldest first. A player's first result in a game is
  the one that counts, as on the board, and a repost gets nothing. The Wordle app's own
  messages count toward places but get no reaction: several players share one, and the app
  keeps editing it. A game with `game_reactions` off gets no reactions; its results still
  count toward places.
- **Stateless and bounded.** An emoji the bot already has on a message (`me`) is skipped,
  so the several full passes that see a result add nothing twice. Only results newer than
  `REACTION_WINDOW` (20 minutes) are touched, and a pass sends at most
  `REACTIONS_PER_PASS` (20), so switching it on never sweeps the backlog. What a pass didn't
  get to, or failed at, the next one adds, a minute after the sticky's repost. It runs after
  `update_sticky`, in its own try/except, so a reaction never delays or costs the sticky.
  A 403 ends that pass's reactions in that scores channel, with a note, and the other
  channels carry on: the bot needs **Add Reactions** there. The
  invite asks for it; older invites didn't, which only matters where a server has taken it
  from `@everyone`.

## Streak semantics

- A "day" is the existing `reference_date`, already timezone- and
  `hours_after_midnight`-aware. Streaks inherit the exact scoring window the scoreboard
  uses.
- **A play is a scoring result, not a posted one.** Poop scores earn 0 points
  (`compute_points`), and 0 points keeps nothing alive. Server streak per game =
  consecutive game-days with ≥1 result that *scored* for that game; a day everyone failed
  breaks it. Player streak = the same per user. Overall streak, server-wide and per player,
  = points scored in any game. `game_parser.scoring_players()` is the one definition, and
  the finalize fold uses the points it archives, so stored and displayed streaks cannot
  disagree. Games below `minimum_players` score nobody and so extend nothing — the same
  games the board omits. All-time player sets and 30-day counts still count everyone who
  posted: participation is a separate question from scoring.
- Streaks update **once per day at finalize** (the daily scoreboard run). Played on day D:
  `last_played_day == D-1` → increment, else reset to 1. Not played on D: archive into
  `best_streak` if higher, reset to 0.
- **Active** (for display and sort) = `last_played_day >= yesterday`; otherwise renders as
  0. Live views (sticky, `/play`, Scores, live scores) display `current_streak + 1` for
  games already
  played today per the live parse, so a 12-day streak reads "🔥 13" the moment someone
  keeps it alive.
- A game disabled for a while and re-enabled resumes from whatever `last_played_day`
  implies — normally a reset streak.
- One display threshold governs every streak on a board, a button or a post, the server's
  and the players' alike: the `MINIMUM_STREAK` env var, default 3. Shorter streaks still
  accrue but neither render nor sort: `game_sort_key` spends the same `shown_streak()`
  threshold the labels do, so a streak nothing on screen shows can't move a game in the
  order either. `/stats` is deliberately outside it: a board shows what is worth
  announcing to a server, a card shows a player their real numbers, and a streak of one is
  a real number. So are the leaderboard's Streaks, which name the longest there is.

## Write path (daily lambda, the only writer)

After parsing yesterday's results:

1. Write the `DAY#` item — plain overwrite, idempotent. Points are computed via
   `points_per_game` and **frozen into the item**, so historical rollups survive future
   scoring-rule changes; the governing rotation is archived alongside them (see Daily
   rotation). The rotation sets the scale its own games freeze on — what the item
   stores for them is what the board printed — while off-rotation games freeze on the
   per-game scale, the yardstick their zero-point board section never put them on.
   `tools/backfill.py` archives no rotation and so replays every day per-game.
2. Update `AGG#SERVER`, each `AGG#GAME#*`, `AGG#CROWN`, and each player's `AGG#SERVER` and
   `AGG#GAME#*` via conditional writes guarded per item on `finalized_through` (the last day
   folded into that item). A double-fire cannot double-increment, and a run that crashes
   halfway resumes cleanly, because the retry updates exactly the items the first attempt
   didn't reach. `last_finalized_day` advances at the end as the run-level marker.
   `AGG#CROWN` holds whoever topped the day's points (`game_parser.crowned`, the first rank
   of the board's summary, over the same scored games via `scored_totals`) with how many
   days in a row each has; a run carries only from the day straight before, so a day that
   crowned nobody ends it. A guild folding the crown for the first time replays it from its
   `DAY#` archive once (`store.replay_crown`, which the rebuild uses too), so a reigning
   champion's first count is their real run.
3. Refresh `players_30d` on each game aggregate from the trailing 30 `DAY#` items.
4. ≈50–100 writes per day per guild, paced under 5 WCU.

`tools/backfill.py` replays channel history day by day through the same parser, writing
`DAY#` items and then computing all aggregates from them, so streaks launch at their true
historical values. Its `--rebuild-only` mode recomputes every aggregate from the archived
days without touching Discord, which is also how a scoring-rule change is applied
retroactively.

## Read paths and display

- **`store.py`** owns all DynamoDB I/O and the config schema. IAM per lambda role:
  Query/GetItem/PutItem/UpdateItem/Scan on the table ARN.
- **Game ordering** (`game_sort_key`, one shared helper): today's live count desc → active
  *visible* server streak desc (`shown_streak()`, so below `MINIMUM_STREAK` it is 0 here
  exactly as it is absent from every label) → distinct players in the last 30 days desc
  (`players_30d` off the game aggregate, via the streak bundle) → all-time distinct players
  desc → title. The 30-day
  tier keeps the tail current: all-time sets only grow, so without it a game the server has
  drifted away from outranks a newer one forever. Used everywhere games are
  listed — `/play`'s buttons, the sticky's game row, every picture, the last call, the
  streak-ended lines, `/setup`'s menus and game pages — so the app presents one consistent
  order. The leaderboard isn't about one day and shows no game's own streak, so there the
  first two tiers fall away (`stats.Window.in_order`). There are two exceptions, which go by
  their numbers, the highest first: Streaks, there and on a player's own card, and that
  card's games won. One helper (`game_link_button`) renders every game link
  button: emoji, title, and a streak suffix — `🔗 Connections 🔥14` — which the ones under a
  board leave to its picture. Today's live count orders the list but is not in the label.
  `sticky_row_games` sits on the same ordering and is the single definition of *what the
  sticky is showing*: the sticky renders it and the `/play` list subtracts it, so the two
  can never drift into showing one game twice or dropping one between them.
- **A day's board is a picture** (see Pictures), from its first result on: the posted
  board, the Scores button and the live scores channel all draw the same page
  (`ServerDay.board`, `boards.drawn`). Under the posted one goes a line of names
  (`pictures.names_line`), since a picture pings nobody: everyone on it, in the order it has
  them. A picture holds no links either, so under the Scores button's go buttons to play the
  games on it (`pictures.play_buttons`), in the order of its rows.
- **Over the posted board is who won the day** (`pictures.headline`):
  `👑 Ana won Monday. 3 in a row!`, or on the day the crown changes hands,
  `👑 Ana won Monday, dethroning Ben!`. The run is the one the sticky's champion has, off
  `AGG#CROWN` (`store.crown_runs`), and whoever lost the crown is read off the `DAY#` item
  of the day before, so after a day that crowned nobody there is nobody to dethrone. A day
  without a winner of its own (nobody scored, or `scoring` is `off`) says only that its
  scores are in. People go by name here rather than by mention, or losing the crown would
  ping somebody who didn't play.
- **The board's pings say something on a phone.** Text can go under a picture only in a
  Components V2 message, and phones show a ping from one of those without any of its text
  ([discord-api-docs#7854](https://github.com/discord/discord-api-docs/issues/7854), open
  since September 2025). So the board goes out as an ordinary message, the headline and the
  names over the picture, and is edited into a Components V2 one right away
  (`pictures.post_pinging`), which keeps the picture it has and pings nobody again. If the
  edit fails, the board stays as it went out. One with more names than an ordinary message
  can hold is Components V2 to begin with, so that everyone on it is still pinged.
- **The board in words** (`ServerDay.text_board`, `format_scoreboard_components`) is what
  goes out for a day with nothing on it, and wherever the picture can't be drawn or
  Discord turns it away, so a server gets its board either way. It has no headline: its
  points start with who won. A post that may have landed
  (a timeout, a 5xx) isn't sent again in words: the next tick looks for it in the channel
  first. Its streaks are the server's alone, so a `🔥` there always means "this server" and
  never "you", because words have no room to say whose each number is:
  a `🔥 **N-day streak**` line under the heading (`_server_streak_line()`, carried on
  the heading's own Text Display so it costs no component), a `🔥N` suffix on each game's
  title line, and a `💔 <Game> streak ended at N` callout on the day it breaks. Score lines
  and the points summary carry no streak markers at all.
- **Where break callouts land**: with a rotation, at the foot of the **Other Games**
  container — a broken streak is a game nobody played, which is what that block is, and the
  container renders for callouts alone when no off-rotation game was played. Without a
  rotation (or under `rotation_off: hidden`, which suppresses that container) they fall back
  to the foot of the scores section. On a no-results day, where there is no scores section
  either, they fall back to the header container.
- **A board with nothing on it** (`empty_board_lines()`) says which kind of empty it is. A
  live view (the Scores button, a `days_back: 0` preview) passes
  `live=True` and reads "no scores **yet**", links a few of the day's games, and closes on
  the server streak today would cost, under a headline drawn from a small pool keyed on
  the date so a run of quiet days doesn't repeat itself. The posted board's day is closed,
  so it says "No results yesterday." and stops there: it is the record of a day that is
  over, and nothing done now changes it. Both render **gray** rather than
  gold, which is the same rule the rest of the board follows: gold means the day was
  scored. A live view reads every scores channel wherever it is opened
  (`interaction_lambda.read_today`), so an empty one means nobody has played.
- **`/stats`** is the personal counterpart: the invoker's own card, drawn (see Pictures) off
  every day on record and today's live parse. Reading the guild's *input* channels rather
  than wherever `/stats` was typed is what makes today count. There is no telling a card in
  words, so where its picture can't be sent the reply asks them to try again.
- **What streaks cost to read.** The server's (`gather_streaks()`) come off the one cached
  partition Query every surface makes anyway. The players' own, which only a day's picture
  shows (`gather_players_streaks()`), take a Query for each player on it, through the
  pass's memoized loader, and on a closed day's board one batched read of everyone else's
  day streak besides, to find who ended theirs by sitting the day out.
- **Sticky**: up to two rows — today's games (`sticky_games` of them, in `sticky_row_games`
  order, drawn from the rotation where one governs the day) sitting *above* the action row
  Games · Scores · Yesterday, because the games are what the sticky is for and the buttons
  are the chrome around them. Above both sits the content: the heading carrying the
  server-wide streak inline — `👾 Now Playing · 🔥17` — over the day's game and play counts.
  The streak rides on the heading rather than the counts because it is the server's, not
  the day's; it survives a rollover the counts reset through. Under the counts, while
  someone holds the crown (`sticky_crown`, on by default), sits the champion —
  `🏆 @name (3 in a row)` — whoever took the 👑 on the last board, read off `AGG#CROWN`
  with one GetItem per full pass rather than the cached aggregate partition, so it changes
  hands with the board. The run shows from two boards in a row, under the `MINIMUM_STREAK`
  floor on purpose: a run of crowns is far rarer than a run of plays. It stands while it
  is the latest word (`store.display_crown`): folded through the last board that went out,
  and no older than the day before yesterday, which the last board covers until
  yesterday's posts. So the old champion holds on between day start and post hour, and a
  guild whose boards have stopped, or that has paused its board, shows none. The champion
  wears a trophy (`CHAMPION_EMOJI`) rather than the board's crown, because the lead
  commentary gives the crown to whoever leads the day in progress: under today's counts,
  a crowned name would read as today's leader.
  `sticky_games` is capped at `MAX_BUTTONS_PER_ROW` — a sixth game wraps to a second row,
  which is the screenful the sticky is trying not to be — and the cap and the config bound
  are the same constant, declared in `store` next to `PIN_CAP`.
  There is no More: Games is already everything the row isn't, so a second list button would
  only ever re-list what is on screen. There is no How it works either: the explainer
  already finds a newcomer as the follow-up under their first live view, so the sticky
  spends its width on the games rather than a door nobody needs twice. Neither custom ID is
  routed any more — the sticky reposts whenever its buttons change, so a stale row is soon
  gone. Yesterday appears only once the board covering the day before the tracked one has
  posted (`last_posted_day`), so a guild whose post hour is later than its day start loses
  the button for that morning window rather than pointing it at a day-older board.
  `sticky_games` is 0 by default, and at 0 the ranking pass is skipped rather than run and
  thrown away. The sticky is identified by its own Games button, so extra rows never confuse
  the match; it reposts when its content *or* any button changes, which covers the counts
  moving, the game row reshuffling as the day's plays land, and an admin resizing or
  removing it.

## Pictures

Every picture is one page design (`draw.py`): the bot's icon opened up, a calendar page with
a colored header and two binder rings, holding abacus trays. It is written as SVG and turned
into a PNG by resvg, one small wheel and no browser.

| Picture | Drawn by | Where |
|---|---|---|
| The scoreboard, or one game's results | `boards.py`, `share_art.py` | The posted board, the live scores channel, the Scores button |
| Top scores | `boards.py`, `share_art.py` | The commentary, once a day |
| The leaderboard | `leaderboard.py` | The leaderboard channel, `/leaderboard` |
| A player's card | `stats_card.py` | `/stats` |

- **What they are drawn from.** `history.build_day` reads a day in the shape it is archived
  in (`store.day_data`), one on record and one still open alike, so a picture of today reads
  as it will tomorrow. Every place, point and crown is the one that day's board froze:
  nothing here scores the past again. `stats.Window` is what the longer-term pages ask of a
  run of days: standings, rates, rivals, records, streaks and reigns.
- **The scoreboard** (`boards.scoreboard`): a column for each player, most points first, and
  a row for each game, the ones that count above a divider, with every game's podium in
  gold, silver and bronze. The numbers of the day's puzzles are a column of their own between
  the names and the scores, small and gray so that they stay out of the way, with `#1228` for
  December 28 where a game's puzzles go by date (`Day.puzzle`). The server's day streak is in
  the header and a game's beside its name; a player's own is on a dark tag, on their points
  for the day streak and on their score for a game's. The board of a closed day also shows
  what it ended, as 💔: a game nobody played takes a row of its own at the foot, and a player
  who sat the day out a faded column. They aren't in the line of names, so nobody is pinged
  for not playing.
- **One game's results** (`boards.results_board`) take the scoreboard's place on a closed day
  with a single game played, whatever the rotation: every result drawn, on a tile each or,
  for a drawing that fits on a line, in a list. The game's name, number and streak stand over
  them, a player's day streak goes by their name, and the games whose streaks ended go under
  it all, beside whoever lost their own. A day still open keeps to the scoreboard, since
  another game can come in at any time.
- **A server that plays one game** (`Board.servers_game`: its rotation holds one, or without
  a rotation nobody has played another in 30 days) sees that game's results from the first
  one in, with its name and number in the header. Its Top scores are the three best, under
  the same number, and its leaderboard trades the trays that compare games for how its
  results spread.
- **Top scores** draws the best result in each game: the first one in where several are
  level, with the others' faces behind. The puzzle's number is in the corner of each, and a
  name too long to go beside it is smaller, or on two lines.
- **A drawn result** comes from the share its player posted, or from the grid read out of the
  Wordle app's image. The types of drawing are in `share_art.py` (a line of squares, a column
  a round, the time itself), and a game's `GameSpec.art` picks one and tells it what to look
  for. A share is whatever somebody typed, so a drawing takes only the marks it was told of,
  and no word of the answer; a share with none of them gets the game's emoji.
- **The leaderboard** is two pages in one. The last 30 days: the standings, with a bead for
  each day played; who wins each game most, the rivals and the closest finishes, which each
  take three meetings to count; and the longest streaks, by how long they are still going
  and then by their best. All time: days won and the longest runs, the record in each game
  and who holds it, and the longest streaks ever, by their best. Both lists of streaks take
  the highest numbers, whoever's and in whatever game, so a game can be in one several
  times; the longest day streak stands above them. Games won are a total, except on a server
  that has only ever played one game: there it would be the days won over again, and a share
  says more. A tray or a column with nothing in it yet is left out and the page closes up
  around it, and there is no leaderboard until somebody has a point in the last 30 days, so
  none at all where `scoring` is `off`.
- **A player's card** has their medals, their longest run of boards on top, games won (a
  total or a share, as on the leaderboard), results and records, then how many times they
  have won each game, the most first, their record against each rival, and every streak, now
  and at its best, with the longest best first.
- **Names and faces** (`people.Roster`) come from the server's member list, one request per
  1,000 members kept for 15 minutes, which takes the Server Members Intent. Without it, and
  for somebody who has left, they are the account's. A letter the bundled fonts don't have
  gives way to its plain form or is left out, and a name with nothing left to draw to the
  username.
- **Size.** A page is as wide as what is on it: the scoreboard grows by a column for each
  player until the page is full, and only then narrows the columns. Discord's desktop client
  fits a lone image to 600 by 350, so tiles go as many to a row as shows them largest in
  that, and a small page has clear space beside it, or it would come out larger than a full
  one.
- **For screen readers** every picture carries its results in words as its description, up
  to Discord's 1,024 characters.
- **The picture channels.** Live scores and the leaderboard each keep **one message** in a
  channel of their own (`pictures.keep_posted`), off until one is picked in `/setup`.
  Editing it notifies nobody. The table remembers the message with a key for what it shows,
  so a pass with nothing new sends nothing: for the live scores the key is the drawing
  itself, faces included, and for the leaderboard the day it runs through. It remembers
  too who had opted out when the picture was drawn, because anybody who has since may be on
  it: that one is drawn again, or deleted when there is nothing to put in its place. The
  message follows its setting: a new channel moves it, clearing the channel deletes it, and
  one somebody has deleted comes back with the next update. The record is swapped with a
  conditional write, so of two runs that both post, the later one takes its own back down
  and leaves the update to the next run. Until a day's first result the live scores show the
  last board posted, copied out of its message, unless somebody on it has opted out since.
  Discord takes three quick edits to a message over an hour old and then about one every six
  seconds (error 30046), which passes ten seconds apart stay under.
- **Back to the bottom** (`pictures.settle`). A message can't move, so once somebody has
  posted below a picture it is posted again, silently, and the old message is deleted, as
  the sticky is in its channel. That waits until nobody has posted there for fifteen
  seconds (see Listening), so a conversation is followed by one move and not broken up by
  several. The channel's `last_message_id` says whether there is anything to move, so what
  people post there is never read, and the picture is copied out of its own message, so
  nothing is drawn again. A result that lands while people talk is in the picture within
  seconds, wherever it is by then. Whatever people have added to the old message, such as a
  reaction or a pin, goes with it. Two pictures in one channel each count the other as part
  of the bottom, or they would take turns for ever. A picture in the sticky's channel stays
  where it was posted: only one message can be at the bottom, and there it is the sticky,
  which `/setup` says when such a channel is picked.

## Commands

- **`/setup`** — admin-only via `default_member_permissions` = Manage Server; the handler
  re-verifies `member.permissions` on the command, the Edit buttons and the form
  submissions alike, since servers can re-map the default. One command, no options: every
  setting lives on the panel it opens (`setup_panel`).
  - **Panel.** An ephemeral Components V2 message: the whole configuration, one section
    per `setup_panel.SECTIONS` entry (Basics, Games, Schedule, Board, Live scores &
    leaderboard, Rotation, Sticky, Commentary), each a summary beside an Edit button —
    Open for Games, which swaps the panel for the game pages in place (see Games and
    per-server settings).
  - **Forms.** Edit answers with that section's modal, filled in with what is stored at
    that moment. Discord caps a modal at five fields and won't open one from another,
    which is why the settings come in sections rather than as one form; on/off fields
    share one checkbox group per form, which is what keeps Basics, Board and Rotation
    inside five. The per-game settings come a game at a time (Settings on a game page)
    or a pair at a time across every game (the forms in `setup_panel.GAME_FORMS`).
    `check_limits()` holds every form, game page and the panel inside Discord's caps,
    and `register_commands.py` refuses to register while one is over.
  - **First run.** In a server with no board channel, `/setup` saves the channel it was
    run in as the board channel, checked like any other, and answers with the Basics form
    open on it instead of the panel. Saving comes first, so the command alone puts a server
    live and a form closed unsubmitted leaves it live on the defaults. Submitting it answers
    with the panel as a new reply, and picking another channel moves everything there, a
    sticky already posted included. A channel the bot can't use isn't saved, but the form
    still opens on it, so submitting it names the permissions to grant. A thread, a forum
    post or a voice channel's chat can't hold the board, so from there the form opens with
    no channel picked. Once a server has a board channel, where `/setup` is run changes
    nothing.
  - **Saving.** A submitted form writes only the fields that differ from what it showed,
    so a setting a server never chose keeps following its default (`post_hour` included:
    the form shows the day start while it is unset). A value that can't be saved — an
    unknown timezone, a non-number, a post hour before the day start, more games on
    `/play` than `MAX_PLAY_GAMES`, a channel the bot lacks a permission in (see
    Configuration) or one in another server —
    is named at the top of the redrawn panel, and the rest of the form saves. Switching
    the sticky off, or moving it (its own channel, or the board channel it follows), also
    deletes the existing one (`retire_sticky`). What the form was opened from — the
    panel, or a game page for the per-game forms — is redrawn in place (`UPDATE_MESSAGE`)
    from the config the handler already holds plus the write, never re-read: `get_item`
    is eventually consistent.
  - **Stale controls.** Every custom_id `/setup` draws starts `setup_`, so a button or
    menu from a panel an earlier deploy drew still reaches the handler, which says to run
    `/setup` again.
- **`/play`** — ephemeral Components V2 list of the games on `/play` (`game_play`) as
  link buttons, in `game_sort_key` order, with streak suffixes, under a line of text and a
  Random row; V2 is what lets it run past five rows, up to `MAX_PLAY_GAMES`. It leaves out
  the games already on the sticky's row; the optional `all:true` lists every one, scored
  games sorted above off-rotation ones (see Daily rotation).
- **`/stats`** — open to everyone, no permission gate: the invoker's own card, as an
  ephemeral reply. Deferred like the other live views, since it reads the scores channels
  for today's results. Somebody who has opted out gets a line saying so instead. See
  Pictures.
- **`/leaderboard`** — open to everyone, no permission gate: the picture the leaderboard
  channel keeps, as an ephemeral reply, whether or not the server has picked a channel. One
  function draws both (`server_day.server_leaderboard`), so both run through the last day on
  record, and today's results are on neither until its board posts. Like a card it can't be
  told in words, so the reply is a line of text where there is no point to show from the
  last 30 days, or no way to send the picture. The server's streak in it is read past the
  five-minute cache of aggregates, which can still hold the one from before the last board.
- **`/settings`** — open to everyone, in a server: a player's own choices there, on an
  ephemeral page (`settings_page`) that each button redraws in place. One is whether the
  last call pings them. The other is **Delete my data**, which asks first, and then opts
  them out in that server or in every one (see Erasing). Links to `PRIVACY.md` and
  `TERMS.md` are under them. The page is always that of whoever pressed: their id is the one
  Discord signed, and no custom_id carries another. The choices are sets of user ids on the
  server's config item rather than items of each player's own, since every pass goes by them
  and has that one in hand already. A choice is an atomic `ADD` to a set or `DELETE` from it
  (`store._change_players`), so two players choosing at once both get their way, and the page
  is redrawn off what the write returns. As with `/setup`, the custom_ids share a prefix
  (`settings_`), so a button an earlier deploy drew still opens the page as it is now.
- **`/suggest`** — open to everyone, no permission gate: a modal (Discord's only multi-line
  input) taking a game name, an optional link, and a pasted result, posted to the
  `DEV_CHANNEL_ID` channel as a candidate `GAME_SPECS` entry. The paste goes in a code
  fence, the link in angle brackets, and `allowed_mentions: {parse: []}` on the post, so
  nothing a stranger typed can ping or unfurl in the dev's server.
  `game_parser.match_suggestion()` short-circuits games already in `GAME_SPECS` — exact
  name or key, or a spec's own host and path among the submitted links — and answers
  whether the game is counted here or merely switched off in this server. Modal submits (interaction
  type 5) answer inline rather than deferring. A suggestion forwarded from a server is also
  kept (`store.record_suggestion`, keyed by server, user and name, so asking twice updates
  one item) before the post goes out — it outlives a failed post and the 30-day log, and
  `tools/broadcast.py --game` reads it back to thank the sender in that server once the
  game ships. Keeping it never fails the reply. Nothing is kept from a server that was never
  set up, or from somebody who has opted out there (see Erasing).
- **`/help`** — open to everyone: the explainer (`interaction_lambda.build_help_text`),
  an ephemeral reply built off the live config every time — how to play, what a result is
  worth under the server's `scoring`, the rotation, the day's clock, streaks, reactions
  where they're on, and the command list — so it never describes a setting the server
  doesn't have: the sticky, the board and the Today's games post are named only where
  they're switched on, and `/leaderboard` only where a board gives out points. The scoring
  line follows the same rule, saying "today's games" only where a rotation narrows them
  and plain "any game" otherwise. Answered inline; nothing in it reads a channel.
- **First interaction.** The first time a player opens any live view (Games, Scores,
  `/stats`, `/leaderboard`), phase two of the deferred reply sends the same explainer as a
  second ephemeral follow-up on the interaction token, after the view they asked for, and
  stamps `PROFILE.welcomed_at` (`store.mark_welcomed`). `/help` stamps it too, so nobody
  is welcomed twice. The check is one GetItem per deferred click. The inline fallback path
  (no self-invoke) skips it, and any store or Discord failure costs a repeat welcome
  later, never the reply. Where the stamp can't be kept, in a server that was never set up
  or for somebody who has opted out (see Erasing), there is no welcome either.
- **Usage log.** Every verified interaction except Discord's endpoint PING prints one
  JSON line before it is routed (`interaction_lambda.log_interaction`):
  `{"event": "interaction", "kind": "command" | "component" | "modal", "name": "play" |
  "sticky_play" | "setup_form:rotation", "args": "all=True", "guild", "channel", "user",
  "username"}`. It is the bot's only usage telemetry — nothing else records a click. One
  line per click, written by the invocation that ACKs it: the self-invoked second phase of
  a deferred reply is the same click, and the keep-warm ping returns before it. Modal
  fields stay out of it; a submitted `/setup` form adds a second line saying what it
  changed and what it refused, as a first `/setup` does for the channel it was run in,
  `{"event": "setup_saved", "guild", "section", "changed": {field: value}, "problems":
  [...]}`, which is what "who set this, and when" is answered from (match it to its click
  by timestamp). JSON rather than prose because Logs Insights discovers a JSON line's keys
  as fields, so on `/aws/lambda/daily-game-play` a query needs no parse step:

  ```
  filter event = "interaction"
  | stats count() as clicks by name, username
  | sort clicks desc
  ```

## Listening

Discord sends commands and clicks to the interactions endpoint, but not messages. Those only
come over its gateway, a websocket somebody has to hold open, so one lambda does for as long
as people are playing (`listener_lambda.py`, over `gateway.py`). When something is posted, it
has the sticky lambda go over that server and no other. So the sticky, the reactions and the
live scores follow a result by seconds, and a server where nothing happens costs next to
nothing.

- **One after another.** A Lambda gets fifteen minutes, so EventBridge starts a new listener
  every ten. It connects first, then puts itself forward (`store.join_watch`). The one on
  watch checks for that every three seconds, finishes the passes it has running, hands over
  with notes on what is still due, and is done. Both were connected in the meantime, so
  nothing posted around a hand-over goes unheard. A listener that finds nobody on watch, or
  only one that hasn't been heard from for 90 seconds, starts afresh, with a pass over every
  server. It holds those back for ten seconds, in case the schedule (below) is in the middle
  of one.
- **Asleep.** Holding the line open costs the same whether anybody plays or not, and it is
  nearly all the bot costs. So once nobody has posted a result in any server for two hours
  (`SLEEP_AFTER`), the listener gives up its watch and hangs up, and the sticky lambda's own
  schedule (below) does the rounds. Every pass puts the time of the last result it has read on
  record (`store.record_played`), whichever of the two started it, and a new listener that
  finds none from the last two hours there ends before it has connected. So the first result
  after a sleep is seen within a minute, and so are the ones behind it until the next listener
  starts, ten minutes later at most. Only results keep it awake. If talk did, one busy chat
  would keep it up all day.
- **Its settings.** The seconds in this section, the two hours and how many passes run at once
  are defaults, each for an env var on the listener's function (`listener_lambda.setting`; the
  README lists them under "Tuning the listener"). Changing one takes no deploy: the listener
  on watch keeps to what it started with, and the next one goes by the new value. Three
  aren't settings, because a server could get two passes at once if they were off: the minute
  kept back for the last passes (`LAST_CALL`), the ten seconds a new watch begins with
  (`REST`), and how long a watch is good for (`WATCH_FOR`). That one follows from how often
  the listener looks, since a pass can start right up to the next look and then take all of
  the sticky lambda's 55 seconds.
- **What starts a pass** (`listener_lambda.Watch`).
  - A message or an edit in one of a server's scores channels, two seconds later, which gives
    Discord time to add the link preview the pass strips.
  - Something the bot or another bot posted, a deletion or a stripped preview, a minute
    later. The bot's own reposted sticky is one, so this is the pass that adds what the last
    one had to leave (a reaction that failed, a line of commentary), finds the channel
    settled, and has none after it.
  - A change to the server's settings, within half a minute, whether from `/setup` or from
    the daily lambda's record of a board posted or a rotation drawn.
  - Each new hour on the server's clock, which is when its day can start and the
    commentary's window opens, and which picks up whatever the others let through.
  - The end of a conversation below one of its pictures: fifteen seconds without another
    message from anybody. Only the pictures are gone over then (see The picture channels).
    What another bot posts there waits for the new hour's pass, or two bots that each keep a
    message at the bottom would take turns for ever.
- **Running one.** The listener invokes the sticky lambda with `{'guild_id': ...}` and waits
  for the answer. With `'pictures': false` in there too the pass leaves the pictures where
  they are, because people are talking below one, and with `'scores': false` it does nothing
  but put them back, because their having stopped is all that has happened. A server gets one
  pass at a time, ten seconds apart at least, and no more than three run at once, since the
  account runs ten lambdas at most, clicks included. A pass that fails, or can't update the
  live scores, gets another after a minute, then after two, four and so on up to an hour.
- **Nobody on watch.** The sticky lambda also has a schedule of its own, every minute. While a
  listener is on watch (`store.someone_listening`), all that does is keep the function warm.
  With the listener asleep, broken, switched off or cut off from Discord, it goes over every
  server itself, and asks again before each one, so that it stops where it is once a listener
  is back. A probe skips the settled ones: it reads one message per scores channel, and stops
  there if that is still the one the last pass left. It doesn't see an edit to an earlier
  message, which is how the Wordle app adds a player, or that somebody has posted below a
  picture. So a server also gets a full pass every ten minutes, which finds the one and puts
  back the other, even in the middle of a conversation.
- **The table out of reach.** A listener carries on through an outage and keeps trying, but
  starts no pass until it has extended its watch and read the settings again. So whatever it
  has running is over by the time the watch runs out. The table itself refuses the watch to
  one listener while another has it (`store.keep_watch`).
- **The connection** (`gateway.Line`). It asks for `GUILD_MESSAGES` alone, an intent that
  needs no switch turned on in the Developer Portal. Without `MESSAGE_CONTENT` the events say
  who posted where but not what, which is enough: the pass reads the channel for itself.
  Every connection starts a new session rather than resuming the last, and its READY is the
  cue to go over every server, since whatever was posted before it went unheard. Discord
  resets the token of a bot that starts more than 1,000 sessions in a day; the listeners
  start 144 at most, and `Line` stops connecting with 100 left. Being connected also shows the
  bot as online, so it shows as offline while the listener sleeps.

## Scheduling

- The daily rule is **hourly**, and carries two independently gated stages so one rule
  covers every guild's own clock. Each tick loads all configs and, per guild, posts the
  board when the local hour has reached its `post_hour` and `last_posted_day` is stale
  (with a scoreboard-already-in-the-board-channel check as belt and braces), and draws the
  rotation when the scoring day has rolled over past `rotation_day`, which lands it on the
  first tick at or after the guild's day start. The day is put on record before its board
  goes out and whether or not it does, so a server whose board channel refuses the bot still
  has its streaks, its leaderboard and `/stats`. The commentary and the leaderboard follow,
  each guarded on its own (`lambda_function.attempt`).
- The sticky's pass over a guild runs when something has happened there (see Listening), at
  any hour. The day it tracks is whichever one `reference_date` says is open, so it rolls
  over to "No scores yet today" at each guild's **day start** rather than waiting for the
  board. It reads every scores channel and settles the sticky in its own. A guild with a
  live scores or leaderboard channel gets the pass with or without a sticky. The Yesterday
  button links the newest board in the board channel, wherever the sticky lives. Between day
  start and a later post hour that board still covers the day before the one being tracked,
  so the button is dropped until `last_posted_day` reaches that day.
- Link-preview suppression rides on that pass: each message the sticky counts, in whichever
  scores channel, also gets its
  embeds flagged away when its game has `game_strip_previews` on (every game, by default).
  It therefore needs Manage Messages, and does nothing in a guild with `sticky_enabled`
  off, whose pass, if it has a live scores channel to keep, only reads. Turning it off
  stops future stripping; it never restores an already-stripped preview. With `keep_first_preview` on (off by default), each game's
  earliest result of the day is left as it was posted (`strip_previews`): the earliest
  across the scores channels, and of every result rather than of those still showing a
  preview, so stripping the rest never makes a later one the first.
- So does Wordle-recap cleanup: with `delete_wordle_recap` on (off by default), every
  fetched message matching `is_wordle_recap` — the Wordle app's once-a-day "here are
  yesterday's results" post, identified by its `summary_launch` button, never the
  live-game message scores are parsed from — is deleted (Manage Messages again) and
  dropped from the working list, so a recap that landed on a settled sticky doesn't force
  a repost. A failed delete leaves the message in the list and the sticky reposts below
  it as usual.
- Reactions ride on it too (`reactions_enabled` and `game_reactions`, on by default; see
  Reactions): after the
  sticky settles, in their own try/except, needing Add Reactions, and nothing at all in a
  guild with the sticky off.
- With `daily_enabled` off the board stops and the sticky drops its Yesterday link; the
  rotation stage keeps running, so today's games are still drawn and announced.
- A board channel that refuses the bot (a 403 on the board or Today's games; one that
  refuses a read is just left out of it) fails the board stage every hour it is due. The
  first refusal also posts a short note in the sticky's channel naming what the bot lacks
  in the board channel
  (`note_board_refused`), worked out as `/setup` works it out, or View Channel and Send
  Messages both when it can't see the channel at all. It goes out once per refusal, not
  once per retry: `board_refused_since` is set with a conditional write before the note is
  sent, so every retry after it and a double-fired tick stay quiet, and removed again if
  the send fails, so the next refusal tries again. The first post that goes through in the
  board channel afterwards, the board or Today's games, clears the mark
  (`end_board_refusal`), so a channel that breaks again gets a new note. Silent and
  mention-free; only for a board channel apart from the sticky's, since one channel
  that refuses the bot leaves nowhere to say it; never on a test run, which posts nothing
  to a server's own channels.
- The commentary's `HOURLY` kinds ride the same hourly rule, after the board and the
  draw, for guilds with `commentary_enabled` on: their own parse of *today's* scores
  channels, their own try/except, their own summary part — a failed board never costs the
  hour its commentary, nor the reverse. Its `STICKY` kinds ride the sticky's pass, on the
  parse it already makes, again in their own try/except so a commentary failure never costs
  the channel its sticky. See Commentary.
- The picture channels each go with what changes them, in their own try/except (see The
  picture channels). The live scores come last on the sticky's pass, off the same parse, so
  they are seconds behind a result. The leaderboard counts closed days only, so no message
  changes it: it comes last on the hourly tick, and reads its guild's config again first,
  because the board's stage may only just have moved `last_finalized_day` on: the new day is
  on it the hour the board goes out.
- Erasing is the hourly tick's last stage, after every guild's others, and guarded like them
  (see Erasing).
- Onboarding is automatic: `/setup` writes the config item, and the listener's next look and
  the next hourly tick pick the guild up, with no deploy or schedule change. Every pass reads
  its guild's config afresh, so one on the old settings can't put the sticky back in a
  channel it was just moved out of.
- **Test mode is event-driven.** `{'test': true}` on the daily posts every guild's board to
  the test channel (`test_channel_id` in the event overrides the `TEST_CHANNEL_ID` env;
  `guild_id` filters); on the sticky it runs the test channel under a default config, by the
  clock of the server it is in, with any config field overridable straight from the event.
  `{'test': true, 'leaderboard': true}` posts every guild's leaderboard instead, whether or
  not it has a channel for one. On the listener it connects to Discord and hangs up again,
  starting no passes; run locally, the listener stays connected and starts the test channel's
  alone, right there, in the sticky's test mode (`listener_lambda.listen_here`).
- **Test mode never writes.** It reads the real table and parses the real scores channels, so
  the board it renders is exactly the live one, but no `DAY#` archive, aggregate, rotation or
  `last_posted_day` is touched. `write_day`'s `put_item` is unconditional, so a test parse
  made later, after results were edited or deleted or past a channel's read cap, would
  otherwise replace a complete archived day with a different one.
- **`days_back` picks the scored day**, counting back from the guild's current day: `1` (the
  default, and the only value the schedule uses) is the closed day. `0` scores today so far —
  a preview, never persisted whether or not it is a test, because an open day must not be
  archived. Fixtures: `tests/events/daily/scoreboard_test.json`, `scoreboard_today.json` and
  `leaderboard_test.json`; each runs locally as
  `dotenv run -- python3 src/lambda_function.py <path>`.

## Membership

A server can remove the bot at any time, and Discord says so once: the removal arrives as a
`GUILD_DELETE` gateway event, for whoever is connected at that moment, and the listener's
line can be down. Left undetected, the guild's config keeps being loaded, and its board and
its sticky's pass each spend a Discord call every hour on a channel the bot can no longer
read, landing in the logs as a `FAILED HTTPError: 403`.

- **Polled once an hour**, at the top of the daily lambda's run (`reconcile_membership`).
  One `GET /users/@me/guilds` lists every guild the bot is in, dormant ones included,
  which is the whole reason it beats reading per-guild errors: a `403 Missing Access` says
  "kicked", "channel deleted" and "permissions changed" in exactly the same words, and
  only the first of those should disarm a server.
- **Absent guilds are marked**, not deleted: `missing_since` is stamped on the config
  (first sighting only, so it stays a stable "gone since when?"), and a marked guild gets
  no board and no passes from then on. The guild's days, streaks and settings are
  left untouched for 30 days, so re-adding the bot by then resumes where it left off instead
  of starting over.
- **Returning guilds are unmarked** on the next hour, and the run they are found in picks
  them straight back up — the reconcile reports absent guilds to the caller, so a cleared
  mark does not cost a guild one more hour of being skipped.
- **Never acts on silence**: an empty guild list is a bad token or a bad response, not
  every server leaving at once, and marking on it would disarm the bot everywhere at the
  first Discord wobble. A raise is caught per-stage and leaves the stored marks standing.
- **Erased after 30 days** (`lambda_function.KEPT_ONCE_GONE`; see Erasing). Its members'
  streaks are the kind of thing that should outlive an accidental kick, but not for good:
  `/settings` leaves with the bot, so nobody there could delete theirs.

## Erasing

Two things leave the table for good, as `PRIVACY.md` promises: a player who asks, and a
server that has gone 30 days without the bot. The hourly tick erases both
(`lambda_function.erase_due`), since it is the only writer of days and aggregates, and so no
fold can put back what has just been taken out. It does it last, because the table can only
write so much an hour and the boards come first, and never on a test run.

- **A player** presses Delete here or Delete everywhere on `/settings`, which adds them to
  `opted_out` and `to_erase` in that server's config, or in every server's (`store.opt_out`).
  From then on every view leaves them out: the parse skips their results, and so does what
  the archive, the aggregates and the crown are read for. The next tick erases what is stored
  (`store.erase_player`): their own partition, their suggestions, their id in the `players`
  sets, the crown's holders and the commentary's event ids, and their results in every
  `DAY#` item. A day nobody else played goes altogether.
- **They stop being counted** because the results they have posted are still in the channel,
  and the next parse would read them straight back in. Their id in `opted_out` is what
  prevents it, and is all that is left of them. Count me again (`store.opt_in`) takes it off,
  and is refused while they are in `to_erase`, or the erasing would take their new results
  too. They start over with the day still open.
- **Everyone else's record stands.** Their points are frozen in each day, and the server's
  streaks are left as they were. Places and crowns are worked out from who is on a day
  (`history.build_day`), so they come out as if the player had never been there. Only
  `tools/backfill.py --rebuild-only` goes further: it works the server's streaks out again
  from the days as they now are, and one that this player alone kept going is cut short.
- **A server** goes whole (`store.erase_guild`), one an hour, the longest gone first. It has
  to be missing from the guild list this very tick was given, not just marked by an earlier
  one, so a server that has just added the bot back can't lose everything. The keys come from
  a scan of the table, since nothing else lists the players with a profile and no result yet.
- **Starting over is safe.** Being in `to_erase`, or the config item itself, is the last thing
  to go, so a run cut short is taken up again an hour later.
- **Nothing is kept that this wouldn't reach.** A server that was never set up has no config
  item to say when the bot left it, so no profile or suggestion is kept from one
  (`interaction_lambda.may_keep`).
- **Deletes are batched** (`store._erase`): the lambdas' roles allow `BatchWriteItem`, not
  `DeleteItem`.
- **Backups** reach back 35 days (point-in-time recovery), which is how long something erased
  could still be brought back. Restoring one brings back everybody erased since, so put
  whoever is in `opted_out` by then in the restored table's `opted_out` and `to_erase`.

## Capacity and cost

- Storage: a `DAY#` item is ≈1–3 KB per day per guild, ≈1 MB per year per guild, against
  25 GB of always-free storage.
- Compute: most of Lambda's always-free 400,000 GB-seconds a month go to the listener. At
  128 MB it takes 450 an hour, or 335,000 in a 31-day month without any sleep, and about 5,000
  more for the seconds two of them overlap at each hand-over. The more servers play, and the
  farther apart their time zones, the less it sleeps. An hour asleep costs about 10 for each
  guild instead, for the schedule's rounds. A guild also costs about 1,000 a month for the
  pass every hour awake gives it, 2 or 3 each time somebody posts, and about 1 each time a
  picture goes back to the bottom of its channel. Past the free tier, 10,000 GB-seconds are
  about $0.17.
- Capacity: 5/5 provisioned covers the daily write burst, the listener's reads, and
  interaction clicks, with burst credits absorbing spikes. The listener reads its own item
  every three seconds and the configs twice a minute, about 0.4 units a second. The one
  large read is a whole archive, for the leaderboard and `/stats`: about 90 units for two
  and a half years of days, once per warm process for each new day. A live scores channel
  adds a small Query for each player on the board to every pass that finds something new.
  Total provisioned capacity across all tables must stay ≤ 25/25 to remain in the free tier.
- Erasing a player reads their server's archive once and writes back every day they played,
  at one to three units a day: a few hundred for a year, inside the burst (five minutes of
  unused capacity, 1,500 units), and what doesn't fit is left to the next hour. Erasing a
  server scans the whole table, about 130 units a megabyte.

## Rollups (planned)

Weekly and monthly mode on the same hourly tick, firing when guild-local time reaches
Sunday evening or the 1st: Query the window's `DAY#` items and pivot per player — plays per
game, points totals from the frozen per-day points, current and best streaks from the
aggregates, participation leaders, most-improved — then post to the board channel. A
per-player DM version is gated on `PROFILE.dm_opt_in` via `/stats dm on|off`, and
`/stats [@user]` (ephemeral, on demand) is one partition Query.
