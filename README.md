### ➕ [Add the bot to your Discord server](https://discord.com/oauth2/authorize?client_id=1425892168471548006&scope=bot+applications.commands&permissions=2251799813794880)

Then run `/setup` in the channel you want the daily board in, where people post their
results too — that's the whole setup.

---

# Daily Scoreboard Bot

Reads a Discord channel, or a few, for daily puzzle results — Wordle, Connections, Pips and
a more than a dozen more — and posts a scoreboard for yesterday's games, with streaks,
per-game stats, and a live "Now Playing" sticky at the bottom of the channel.

By default, the app picks a rotation of games for the day for users to compete in for the top prize, adding variety to your daily game playing! This bot is designed for servers that play multiple daily games or games other than Wordle, adding to the experience of playing daily games with your friends.

## What members see

| Surface | What it is |
|---|---|
| **Daily scoreboard** | A picture, posted and pinned to the board channel once a day at the server's chosen hour: a row for each game (with its puzzle number) and a column for each player, with gold, silver and bronze in every game, the day's points, the server's streaks and each player's own. Over it is who won the day, with how many in a row that makes or who they dethroned, and a line under it pings everyone who's on it. With only one game played, every result in it is drawn instead. |
| **Live scores** | The same picture for today so far, in one message that's updated within seconds of each result and kept at the bottom of its channel. Off until an admin picks a channel for it. |
| **Leaderboard** | One picture with the last 30 days beside all time: standings, champions, rivals, closest finishes, records and streaks, updated with each day's board and kept at the bottom of its channel. Off until an admin picks a channel for it. |
| **Today's games** | Posted at the server's day start while rotation is on (the default): the rotating subset of games that scores today, as play links. Lands right under the board when the board posts at that same hour. Servers that would rather not have a second daily message can switch just this post off. |
| **Now Playing sticky** | One message kept at the bottom of its channel (the board channel, unless it has one of its own): how much the server has played today, the 🏆 champion (whoever took the 👑 on the last board, with how many in a row), today's games as play buttons, the server streak in its heading, and **Games**, **Scores** and **Yesterday** underneath. **Scores** is a private copy of today's board so far, with a button to play each game on it. |
| **Reactions** | Within seconds of a result being posted, in any of the server's scores channels, the bot reacts to it with how it went (💯 aced, 😎 great, 🙂 good, 😬 rough, 💩 poop) and where it placed in that game at that moment (🥇 🥈 🥉, 👍 below third, nothing for the first to post). Great, good and rough are set per game; switch reactions off for one game on its **Settings** under Games in `/setup`, or for every game under Basics. |
| **`/play`** | A private list of games as buttons, linking straight to each puzzle, ordered by what the server is actually playing: every game the server has **On /play** *except* the ones already on the sticky, so the two don't repeat; **`/play all:true`** puts them all in one list. |
| **`/stats`** | A private card of your own, everything you've done in the server: medals, records, how often you win each game, how you do against the players you meet most, and every streak, now and at its best. |
| **`/leaderboard`** | A private copy of the leaderboard for whoever asks, whether or not the server keeps one in a channel. |
| **`/settings`** | A private page of your own: whether the last call pings you, and a button that [deletes your data](#deleting-your-data). It links to the [privacy policy](PRIVACY.md) and the [terms](TERMS.md) too. |
| **`/suggest`** | Anyone can propose a game the bot doesn't support yet. |
| **`/setup`** | Where admins configure the server (needs **Manage Server**). |

Players do nothing special — they paste their result into a scores channel as usual
and the bot picks it up.

## Games supported

| Game | Link | On `/play` by default | In the rotation by default |
|---|---|---|---|
| Anthropeum | https://anthropeum.com | yes | no |
| Bandle | https://bandle.app/daily | yes | yes |
| Biscuit | https://biscuit.puckdoku.com | no | no |
| Catfishing | https://catfishing.net | yes | yes |
| Chainle | https://chainle.io | yes | yes |
| Chronophoto | https://www.chronophoto.app/?mode=daily | yes | yes |
| Color | https://dialed.gg/color?d=1 | yes | yes |
| Color-Toon | https://dialed.gg/color2?d=1 | yes | yes |
| Connections | https://www.nytimes.com/games/connections | yes | yes |
| Costcodle | https://costcodle.com | no | no |
| Enclose | https://enclose.horse | yes | yes |
| Eraly | https://eraly.io | yes | yes |
| Farflung | https://farflung.game | yes | yes |
| Fermi | https://fermi.gg | yes | yes |
| Flagle | https://flagle.org | no | no |
| Gerrymandle | https://gerrymandle.com | yes | yes |
| Globle | https://globle.org | no | no |
| Guesstination | https://geographido.com/oracle-guesser | yes | no |
| Hintercontinental | https://geographido.com/oracle-master | yes | no |
| Krillion | https://krillion.io | yes | yes |
| MapTap | https://maptap.gg | yes | yes |
| Minute Cryptic | https://www.minutecryptic.com | yes | yes |
| Perceptle | https://perceptle.com | yes | yes |
| Pips | https://www.nytimes.com/games/pips | yes | yes |
| Quizl | https://quizl.io | yes | yes |
| Seldom | https://www.playseldom.com | no | no |
| Size It Up | https://magnitudle.com/size-it-up | no | no |
| Sound | https://dialed.gg/sound?d=1 | no | no |
| Sports Connections | https://www.nytimes.com/athletic/connections-sports-edition | yes | yes |
| Targon Climb | https://targonclimb.com | no | no |
| Travle | https://travle.earth | yes | yes |
| Wordle | https://www.nytimes.com/games/wordle | yes | yes |
| Worldle | https://worldlegame.io | no | no |

Every server counts every game from the start: a result for any of them lands on the
board, builds streaks and gets its reactions. The last two columns are only where a game
starts out on `/play` and in the rotation, and each of a game's settings can be changed
per server under **Games** in `/setup`.

Wordle counts pasted share text everywhere. Results the official Wordle Discord bot posts
as *images* are included — see
[Wordle image results](#wordle-image-results).

---

# Adding the bot to your Discord server

## 1. Invite it

Open the [invite link](https://discord.com/oauth2/authorize?client_id=1425892168471548006&scope=bot+applications.commands&permissions=2251799813794880),
choose your server (you need **Manage Server** there) and authorize. It asks for seven
permissions and nothing else:

| Permission | What it's for |
|---|---|
| View Channel | Seeing the channels it's set up in |
| Read Message History | Parsing results posted while it wasn't looking, and fetching its own pictures to put them back at the bottom |
| Send Messages | Posting the scoreboard and the sticky |
| Attach Files | The scoreboard and every other picture |
| Manage Messages | Stripping link previews off the sticky, collapsing duplicate stickies, deleting the Wordle app's daily recap (opt-in) |
| Pin Messages | Pinning the daily board, and unpinning it once it ages out |
| Add Reactions | Reacting to each result with how it went and where it placed |

Pin Messages is its own permission, not part of Manage Messages: Discord split it out
with the current pins API, so a server invited on the older four-permission integer
(`76800`) posts its board fine and then fails the pin with `403 / 50013`.

Add Reactions and Attach Files came later still. A server invited before them usually
allows both anyway, since Discord gives them to `@everyone` by default. Where they're
restricted, grant them to the bot's role: without Add Reactions results go unreacted, and
without Attach Files the board goes out in words.

Running your own instance? Build the link from your own application on the **OAuth2**
tab of the [Developer Portal](https://discord.com/developers/applications) — scopes
`bot` and `applications.commands`, the seven permissions above, which is the integer
`2251799813794880`:

```
https://discord.com/oauth2/authorize?client_id=<APPLICATION_ID>&scope=bot+applications.commands&permissions=2251799813794880
```

The bot has to be running somewhere before its slash commands do anything — see
[Self-hosting on AWS](#self-hosting-on-aws) below.

## 2. Run `/setup`

Run **`/setup`** in the channel you want the scoreboard in. The first time, that alone
puts the bot live there: the board, the sticky and the posts between boards all go to that
channel, and results pasted in it count. It also opens one short form, with the channel
already picked, for anything you'd rather change:

- **Board channel** — where the daily scoreboard posts, and where people paste their
  results: the channel you ran `/setup` in, unless you pick another. The sticky lives here
  too, unless you give it a channel of its own under **Sticky**.
- **More scores channels** — up to five more channels people post results in. Results
  there count and get reactions, and the welcome and streak replies to them land there
  too; nothing else posts there.
- **Timezone** — an IANA name like `America/New_York` (`UTC` until you set one).
- **Features** — the daily board, the Now Playing sticky, the daily rotation, commentary
  and reactions, each ticked on or off.
- **Scoring** — which points scale the board uses.

Submit it and the reply is the panel below, where every other setting is one click away;
close it and the defaults stand. Every channel is checked before it's saved, the one you
run `/setup` in included: the bot has to be able to see, read and post in every one of
them, and attach files where its pictures go. When it can't, the reply to the form names
the permission to give its role there (a private channel needs the bot's role added to it).
If a board channel stops letting the bot post later on, the bot says so once in the
sticky's channel (when that's another channel), naming the permission it's missing, and
again only if the channel breaks again after it's been fixed.

## 3. Tune it (optional)

Once there's a board channel, `/setup` shows the whole configuration instead, whichever
channel you run it in: a section at a time, each with an **Edit** button that opens that
section's form already filled in with what the server has now. Submitting a form saves
only what you changed and redraws the summary. A value that can't be saved (an unknown
timezone, a channel the bot can't see) is named at the top, and the rest of the form saves
anyway.

Discord fits at most five fields in a form, so the settings come in sections rather than
one long form. Defaults in parentheses.

- **Basics** — the first form again: channels, timezone, which features run, scoring.
  Unticking a feature switches it off without forgetting how its section was set.
  Pausing the daily board stops the daily post, and the sticky drops its Yesterday link
  while it's paused, since whatever board is still in the channel is stale. Today's games
  keep being drawn and announced — pausing the board doesn't pause the rotation.
- **Games** — every game, most-played first, ten or so to a page, each with a **Settings**
  button for that game's own form:
  - **Rotation** — *out of the rotation* (counted and shown, never worth points), *in the
    rotation* (one of the games each day's draw picks from), or *always in the rotation*:
    kept in every day's rotation however many people play it, the fix for a small server
    whose players all stick to one game, which the swap draw would otherwise only score
    on days a random pick lands on it. Each always-in game takes one of the **Games scored
    each day**; set that many or more and the rotation is just those games. A change takes
    effect at the next day start. With the rotation off, every counted game scores.
  - **Counted** (on) — read from the scores channels, onto the board and into streaks. Off
    ignores the game completely, and its other settings wait until it's counted again.
  - **On /play** (the games marked above) — listed in `/play` and on the sticky.
  - **Reactions** (on) — whether its results get reactions, while Reactions is on under
    Basics.
  - **Strip link previews** (on) — takes the preview card off each posted result;
    switching it off doesn't restore previews already stripped. Needs **Manage Messages**.

  Three buttons under each page change one pair of those across every game at once:
  **Counted & /play**, **Rotation**, and **Reactions & previews**. The last also has
  **Keep the day's first preview** (off): each game's first result of the day, in any
  scores channel, keeps its card, and only the ones after it are stripped.
- **Schedule** — **Day starts at** (`00:00`) is when a scoring day rolls over, **Board
  posts at** (the day start) is the local hour the board posts, and **Results count for**
  (`24 hours`) is how long submissions stay open each day. Example: `America/New_York`,
  day start 03:00, post 09:00, results counting for 21 hours keeps submissions open
  3AM–midnight local and posts the board at 9AM. A board can't post before its day closes,
  so the form refuses a post hour earlier than the day start.
- **Board** — **Players a game needs** (`1`) hides, and stops scoring, games with fewer
  players than that. **Off-rotation games** (`shown`) decides whether the board lists
  plays outside the day's rotation below the scored games for zero points, or leaves them
  off — either way they're archived, keep streaks alive, and still count toward rotating
  in. **Days of boards kept pinned** (`30`, up to 250) shares the channel's pin limit with
  everything else pinned there.
- **Live scores & leaderboard** — a channel for each of two pictures, both off until you
  pick one. Each is a single message the bot updates in place, so it notifies nobody. When
  somebody posts below it, it goes back to the bottom as soon as nobody has posted for 15
  seconds, just as quietly. **Live scores channel** shows the day's board as results come
  in, and the last board until the first of them. **Leaderboard channel** shows the last 30
  days and all time, and moves on when the day's board posts. Clear a channel and its
  picture is taken down. Give them channels of their own: in the sticky's, only the sticky
  stays at the bottom.
- **Rotation** — scores only a rotating subset of games each day (on by default).
  **Games scored each day** (`5`) is a hard cap, games always in the rotation (under
  Games) included: when more games qualify than fit, the most-played keep the seats. In the `swap` draw (the default) a seat is earned by play,
  against two separate thresholds: a game in the set holds its seat by drawing **Players
  to keep a seat** (`5`), a game outside it earns one by drawing **Players to win a seat**
  (`5`), and random picks fill the rest. Splitting the two is how a server sets seats
  that are easy to win and hard to hold, or the reverse. `random` re-draws the whole set
  daily and consults neither threshold. The day's set is what the sticky puts up as
  buttons, so `/play` and the sticky's Games button list everything else — `/play all:true`
  puts both halves in one list. It is drawn and announced at the server's **day start**,
  so a server that posts its board later still gets today's games first thing; when the
  two hours match (the default) the announcement lands right under the board. Unticking
  **Announce today's games** silences that post without touching the rotation itself —
  the day's set is still drawn, still scores the board, and still shapes the sticky and
  `/play`; the server just gets one message a day instead of two.
- **Sticky** — **Sticky channel** (the board channel) is where the sticky lives, and the
  commentary with it, except replies, which go beside the result they answer; results
  posted there count too. Moving it, or the board channel
  it follows, takes the old sticky down. **Game buttons on the sticky** (`0`, up to 5)
  puts that many of today's games on it as play buttons: one row's worth is the cap, and
  whatever lands there is what `/play` leaves out. **Show the champion** (on) names whoever took the 👑 on the last
  board under the day's counts, with how many boards in a row once they've won two —
  `🏆 @name (3 in a row)` — until the next board crowns someone; it shows nothing while the
  board is paused. **Delete the Wordle recap** (off) removes the Wordle app's daily "here
  are yesterday's results" recap, which the bot's own board and streaks already cover,
  and which pings the players it names; the finished-grid message scores are read from is
  never touched. It needs **Manage Messages**. Reactions (on by default: off for every
  game under Basics, or for one game under Games) react to each result as it's counted:
  how it went, against per-game great/good/rough lines, and where it placed in that game
  when it was posted. They need **Add Reactions**. Link stripping (per game, under Games),
  the recap cleanup and reactions all happen as the sticky's pass counts each result, in
  every scores channel, so none of them runs while the sticky is off — and switching the
  sticky off deletes the one in its channel.
- **Commentary** — which kinds of message post between the boards, in the sticky's
  channel (a reply to a result goes in the result's own channel), and when: **Top scores
  at** (`13:00`; a day with nothing in by then gets none), a picture of the best result so
  far in each of the games **Top scores shows** (the day's scoring games, or every game),
  **Last call** (`3` hours before the day closes, `0` for none) and **Nudge after** (`2`
  hours after a player's last result). The nudge ships off. The last call pings the players
  whose streaks are about to end, except those who have switched that off for themselves in
  `/settings`.

## Suggesting a game

`/suggest` is open to everyone: a form taking a game name, an optional link, and a
pasted result from a game the bot doesn't support yet. The bot forwards it — paste kept
verbatim, mentions defused, link un-embedded — to the operator's dev channel, where it
becomes a candidate for a new game. One from a server that's set up is also kept, so if the
game is added the operator can thank whoever suggested it, in the server they suggested it
from.

Suggestions naming a game that is already supported are answered on the spot instead of
forwarded, including the case worth acting on: *supported, but not counted in this
server — an admin can count it again under Games in `/setup`*. If the operator hasn't
configured a dev channel, the command still answers, saying it has nowhere to send them.

## Deleting your data

**Delete my data** in `/settings` takes a player off the record in that server, or in every
server that has the bot, the ones they've left included. Whatever the bot shows from then on
leaves them out, and the next hourly run erases what's stored: their results, their streaks,
what they've suggested, and their place in what they share with everyone else.

It also stops counting them, since the results they've posted are still in the channel and
would be read straight back in. **Count me again**, on the same page, starts them from zero.
Everyone else keeps the points they were given, and boards already posted stay as they are.

A server that removes the bot has 30 days to add it back and pick up where it left off. Then
everything about it is erased too. [`PRIVACY.md`](PRIVACY.md) says what is kept, why, and for
how long.

## Wordle image results

<img src="img/wordle_result.png" alt="A Wordle result image posted by the official Wordle Discord bot" width="380">

**Always on, nothing to configure.** The official
[Wordle Discord bot](https://support.nytimes.com/s/article/wordle-discord-bot) posts
results as images rather than text, and this bot reads them — matching each image to its
day by the puzzle number on it, and each grid to a player by their avatar. In an image of
several players, a grid it can't match for certain is left out rather than given to the
wrong one; pasting the share text always counts.

---

# Self-hosting on AWS

Everything below is the one-time job of standing up an instance. It's independent of
the Discord steps above — once it's running, each new server just needs the invite link
and `/setup`.

## What gets built

| Function | Module | Trigger | Role |
|---|---|---|---|
| `daily-game-score` | `src/lambda_function.py` | EventBridge rule `time`, `cron(0 * * * ? *)` | Posts + pins yesterday's scoreboard, folds streaks, updates the leaderboard |
| `daily-game-listener` | `src/listener_lambda.py` | EventBridge rule `daily-game-listener`, `cron(5/10 * * * ? *)`, each run lasting until the next | Stays connected to Discord while people are playing, and starts the sticky lambda when somebody posts |
| `daily-game-sticky` | `src/sticky_lambda.py` | The listener; EventBridge rule `daily-game-sticky`, `cron(* * * * ? *)`, for when there is none | Keeps the "Now Playing" sticky at the channel bottom and the live scores up to date |
| `daily-game-play` | `src/interaction_lambda.py` | Public Function URL | Slash commands and buttons |

Plus one DynamoDB table (`daily-game-tracker`, provisioned 5/5), an IAM role and policy
per function, 30-day log retention, and the interaction lambda's Function URL. All in
`us-east-1`, all inside the AWS always-free tier. Most of that goes to the listener, which
takes 335,000 of the 400,000 free GB-seconds a month if it never stops. It sleeps once nobody
has posted a result for two hours, but the more servers play the less it does, so a second
bot in the same account, or dozens of busy servers, could start to cost. Full design:
[`docs/SPEC.md`](docs/SPEC.md).

The daily rule is **hourly**, not daily — the handler decides who is due on each tick, so
each server draws today's games when its own day start comes around and posts its board
when its own `post_hour` does.

## 0. Prerequisites

- Python 3 and `pip install -r requirements.txt` (run everything from the repo root).
- AWS credentials in the usual boto3 chain, with access to Lambda, DynamoDB,
  EventBridge, CloudWatch Logs and IAM. Steps your identity can't perform are printed
  as commands to re-run with an admin identity rather than failing the run.

## 1. Create the Discord application

In the [Developer Portal](https://discord.com/developers/applications):

- **Bot** page — reset and copy the token. Turn on **Public Bot** if anyone other than
  you should be able to add the bot to a server. Enable **Server Members Intent**: the
  pictures use it for everyone's nickname and avatar in the server, and
  [Wordle image results](#wordle-image-results) to match a grid to someone who hasn't
  posted that day. Without it the bot goes by account names and avatars, and only by
  whoever has posted.
- **General Information** page — copy the Application ID and Public Key, and fill in the
  **Terms of Service URL** and **Privacy Policy URL**. [`TERMS.md`](TERMS.md) and
  [`PRIVACY.md`](PRIVACY.md) speak for this instance, so change them to speak for yours,
  and point `POLICIES` in `src/settings_page.py` at your copies.

Then write a `.env` in the repo root:

```bash
DISCORD_BOT_TOKEN=...        # Bot page
DISCORD_BOT_ID=...           # Application ID
DISCORD_APPLICATION_ID=...   # same value; register_commands falls back to DISCORD_BOT_ID
DISCORD_PUBLIC_KEY=...       # General Information page; verifies interaction signatures
TEST_CHANNEL_ID=...          # where local/test-mode runs post
TEST_GUILD_ID=...            # server the interaction fixtures pretend to come from
TEST_USER_ID=...             # whose stats the /stats fixture asks for
DEV_CHANNEL_ID=...           # optional: where /suggest submissions land
MINIMUM_STREAK=3             # optional: shortest streak that renders, and sorts (default 3)
```

That is the complete list — these are global identity only. **Per-server settings live
only in the table; there is no environment fallback for them.** The listener has a few more
variables, all optional: see [Tuning the listener](#tuning-the-listener-optional).

## 2. Build the stack with `infra_setup`

```bash
dotenv run -- python3 tools/infra_setup.py --plan   # diff only, changes nothing
dotenv run -- python3 tools/infra_setup.py          # converge to the declared state
dotenv run -- python3 tools/infra_setup.py --prune  # also remove what isn't declared
```

`tools/infra_setup.py` reads live state first and writes only the difference, so a run
against an empty account builds the whole stack and a run against a healthy one prints
all-ok and touches nothing. `--plan` exits non-zero when it finds drift, which makes it
usable as a check.

It is deliberately conservative in two places: env values that **differ** from your
local environment are reported, never overwritten (a rotated secret must not be
reverted by a stale `.env`), and **undeclared** env vars and layers are only removed
under `--prune`. It never writes table items — data is not infrastructure.

The run ends with a `config` section listing every configured server, and a checklist
of what it cannot do itself. That checklist is steps 3 and 4.

## 3. Ship the code

Functions are created with placeholder code that raises, so deploy before expecting
anything to work. The workflows in `.github/workflows/` own that:

| Workflow | Function |
|---|---|
| `deploy.yml` | `daily-game-score` |
| `deploy-listener.yml` | `daily-game-listener` |
| `deploy-sticky.yml` | `daily-game-sticky` |
| `deploy-interaction.yml` | `daily-game-play` |

They need `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the repository's
`production` environment. Each runs on pushes touching a module its function uses and can
be run by hand (`workflow_dispatch`) — which is how a freshly created function gets filled.

Dependencies are bundled, never inherited: every workflow installs `requests`, `Pillow`,
`python-dateutil`, `resvg-py` and `fonttools` into the zip (plus `PyNaCl` for the
interaction lambda) in a Lambda-matched SAM container, then imports the handler and draws a
page from the finished zip before uploading, so a missing dependency fails the build
instead of the next cold start. The listener draws nothing and needs only `requests`,
`python-dateutil` and `websockets`.

## 4. Wire up Discord

1. Paste the Function URL `infra_setup` reports into **Interactions Endpoint URL** on
   the application's General Information page. Discord verifies it with a signed PING,
   so the interaction lambda must already have real code deployed.
2. Register the slash commands:
   ```bash
   dotenv run -- python3 tools/register_commands.py
   ```
   Bulk overwrite, safe to re-run. After this first time, `deploy-interaction.yml` does
   it for you: it re-registers after every deploy of the interaction lambda, reading the
   bot's token and ID off that function's own environment.
3. Invite the bot and run `/setup` — see
   [Adding the bot to your Discord server](#adding-the-bot-to-your-discord-server).

## 5. Verify

```bash
dotenv run -- python3 src/lambda_function.py       # test-mode scoreboard
dotenv run -- python3 src/lambda_function.py tests/events/daily/leaderboard_test.json
dotenv run -- python3 src/interaction_lambda.py    # replay an interaction fixture
dotenv run -- python3 src/listener_lambda.py       # keep the test channel live, until Ctrl-C
dotenv run -- python3 tools/infra_setup.py --plan  # should report no drift
```

A local run of `lambda_function.py` is always test mode: it posts to `TEST_CHANNEL_ID`,
never pins, and never advances the "already posted today" marker. One of
`listener_lambda.py` listens for real, but only goes over the test channel: post a result
there, and the sticky and the reactions follow within seconds. `interaction_lambda.py`
replays `tests/events/interaction/interaction_sticky_scores.json` by default; pass
another fixture path as an argument. In the server, `/setup` should show the
configuration you just wrote.

Every click and command the bot serves prints one JSON line to the interaction lambda's
log group (`/aws/lambda/daily-game-play`), so CloudWatch Logs Insights can show who uses
what — `filter event = "interaction" | stats count() by name, username`. That is the
bot's only usage record; the scheduled lambdas keep none.

## Tuning the listener (optional)

When the listener sleeps, how soon it acts and how often it checks on things are environment
variables, so changing them takes no deploy. Set them on `daily-game-listener` in the Lambda
console, under **Configuration**, **Environment variables**. The next listener to start goes
by them, ten minutes later at most, and deploys leave them as they are. A pass, below, is one
run of the sticky lambda over one server.

| Variable | Default | What it sets |
|---|---|---|
| `LISTENER_SLEEP_AFTER_HOURS` | 2 | Hours without a result in any server before it sleeps. Fewer cost less, but leave more results waiting for the sticky lambda's next round, up to a minute. At 0 it never wakes up, and at a few thousand it never sleeps |
| `LISTENER_QUICK` | 2 | Seconds from somebody's post to the pass over their server |
| `LISTENER_SLOW` | 60 | Seconds from a bot's post, mostly this bot's own, to the same |
| `LISTENER_APART` | 10 | Fewest seconds from one pass over a server to the next |
| `LISTENER_LULL` | 15 | Seconds of quiet below a picture before it goes back to the bottom of its channel |
| `LISTENER_PASSES` | 3 | Most passes at once. A new AWS account runs ten lambdas at a time, and clicks need some of those |
| `LISTENER_LOOK_EVERY` | 30 | Seconds between looks at the servers' settings, so how long a change in `/setup` can take to show |
| `LISTENER_GLANCE_EVERY` | 3 | Seconds between checks for the next listener, so how long the two can overlap |
| `LISTENER_RETRY` | 60 | Seconds until a pass that failed gets another, doubling each time it fails again |
| `LISTENER_LONGEST_RETRY` | 3600 | The most seconds that doubles to |

The hours can have decimals, and the rest are whole numbers. Anything else keeps the listener
from starting, and the sticky lambda's own schedule does the rounds once a minute until it's
put right.

## Seeding streak history (optional)

Streaks otherwise start from the first day the store sees. Replay channel history so
they launch at their true values:

```bash
dotenv run -- python3 tools/backfill.py --all           # or --days N
dotenv run -- python3 tools/backfill.py --rebuild-only  # recompute aggregates, no Discord
```

Re-running is safe. `--rebuild-only` recomputes every aggregate from the archived days
and is also what you run after a scoring-rule change.

## Talking to servers as the bot

The bot has no other outbound voice — the scheduled lambdas post scoreboards and stickies,
and interaction replies only answer whoever clicked. `tools/broadcast.py` sends a message
as the bot, and its main job is closing the loop on `/suggest`: when a suggested game
ships, it thanks whoever asked, in the server they asked from — and nowhere else.

```bash
dotenv run -- python3 tools/broadcast.py --game fermi           # preview, sends nothing
dotenv run -- python3 tools/broadcast.py --game fermi --send
dotenv run -- python3 tools/broadcast.py -m "back in an hour" --guild 818... --send
```

**Preview is the default**; nothing is posted without `--send`. `--game` finds its
recipients among the suggestions the bot keeps, matched to the game the same way `/suggest`
recognises a game it already supports. The note mentions the people who asked, carries a
play button, and reads off that server's own setting — *an admin can count it under Games
in `/setup`*, or that it's already counted. Thanked suggestions are stamped, so a re-run skips
them (`--again` resends). A game nobody suggested has nobody to thank; `-m`/`--file` send
free text to every server, or only `--guild`. Messages land in each server's board channel
(`--channel sticky` for the sticky's), with embeds suppressed and nobody pinged but the
people being thanked.

## Changing a game's default

A game's `disabled` flag is where it starts out in the rotation and on `/play`, and
`off_rotation` keeps a game that is on `/play` out of the rotation all the same (every game
is counted regardless). Each of those settings stores only the games a server has chosen
for, so flipping either flag reaches every server that never chose for that game —
including servers that picked their own games. To leave those where they stand, hold them
first, while the code still carries the old default:

```bash
dotenv run -- python3 tools/hold_game_default.py seldom           # preview, writes nothing
dotenv run -- python3 tools/hold_game_default.py seldom --write
```

For each of the two settings, each server with any choice in it, and none for this game,
gets where the game already stands written in as an explicit choice, so nothing changes
until the flip deploys — and then the flip reaches only servers on the defaults. A later
save keeps the held value, since a save records only the choices it changes.

## Year-end Wrapped

`tools/wrapped/` turns the archive into a recap of the year for every regular player: a
deck of PNG cards covering their year, their rivals and their best games, reviewed in the
test channel and then sent to each player by DM. Its
[README](tools/wrapped/README.md) walks through the yearly run. Everything it pulls and
draws stays in the git-ignored `reports/`, and like the other tools it previews until told
to post or send.

---

# Repository layout

```
src/      the modules that ship to Lambda, and the fonts their pictures are drawn with
tools/    local-only CLIs (never deployed)
tests/    event fixtures for local runs
docs/     SPEC.md, the design doc
img/      README assets
```

The contents of `src/` go at the root of each deploy zip, because the handlers are
configured as `<module>.lambda_handler` and so the modules must sit there.
`tools/` scripts put `src/` on `sys.path` at startup, so they run against exactly the
code that deploys.

Run every command from the repository root.
