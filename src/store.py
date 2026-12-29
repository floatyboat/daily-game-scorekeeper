"""DynamoDB persistence for streaks, per-game player stats, and daily archives.

One table, generic PK/SK string keys, no GSIs. Item catalog (see SPEC.md):

    PK                        SK                contents
    GUILDS                    GUILD#<gid>       per-server config + run markers
    GUILD#<gid>               DAY#<YYYY-MM-DD>  the day's parsed results, JSON-frozen
    GUILD#<gid>               AGG#SERVER        overall server streak (any game played)
    GUILD#<gid>               AGG#GAME#<key>    per-game server streak + player sets
    GUILD#<gid>               AGG#CROWN         who holds the crown + boards in a row
    GUILD#<gid>#PLAYER#<uid>  AGG#SERVER        per-player overall streak (any game)
    GUILD#<gid>#PLAYER#<uid>  AGG#GAME#<key>    per-player-per-game streak + totals
    SUGGESTIONS               <gid>#<uid>#<name> a forwarded /suggest, kept to thank its sender
    LISTENER                  LISTENER          which listener is on watch, and until when,
                                                and when anybody last posted a result

All configs share one partition (GUILDS) so the lambdas that go over every guild
can load them with a single small Query -- a Scan would read the whole table
(every DAY/AGG item) twice a minute, which the 5-RCU budget cannot absorb.
Onboarding is automatic: /setup writes the item, the next look picks it up.

This module also owns the per-server config *schema* (CONFIG_FIELDS below): one
declaration per setting, from which the defaults, the stored-value coercion, the
/setup form that edits it, and the reading of that form back all derive.

DAY# items are plain overwrites (same parse -> same item) and are the source of
truth: rebuild_aggregates() recomputes every aggregate from them from scratch.

Aggregates carry `finalized_through` (last day folded in) and every incremental
aggregate write is conditioned on it being older than the day being folded, so
a double-fired or crashed-and-retried daily run can never double-increment a
streak: re-processing a day is a per-item no-op. This per-item guard (rather
than one run-level claim) also means a run that dies halfway resumes cleanly --
the retry updates exactly the items the first attempt didn't reach.
"""
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

# game_parser imports nothing local, so this stays a leaf-ward dependency --
# scoreboard already pulls in both. The game table is needed here to bound the
# rotation size against the games that actually exist, and to resolve each
# server's per-game settings (games_with); the points fold, to crown each day
# exactly as its board did.
from game_parser import (CHAMPION_EMOJI, GAME_SPECS, SCORING_PLACEMENT, SCORING_PER_GAME,
                         SCORING_OFF, crowned, scored_totals)

TABLE_NAME = os.getenv('TABLE_NAME') or 'daily-game-tracker'
AWS_REGION = os.getenv('AWS_REGION') or 'us-east-1'

DAY_FMT = '%Y-%m-%d'
GUILDS_PK = 'GUILDS'
SERVER_AGG_SK = 'AGG#SERVER'
GAME_AGG_PREFIX = 'AGG#GAME#'
CROWN_AGG_SK = 'AGG#CROWN'

# --- Per-server configuration schema -------------------------------------------
# The table is the ONLY source of per-server config -- env vars configure
# nothing per-server.

# Discord's per-channel pin ceiling, and the page the pins endpoint hands back.
# A pin past the ceiling is refused with 400 / code 30003. Declared here, the
# root module, so the daily lambda's cap arithmetic and the pin_keep_days bound
# below cannot drift apart.
#
# Keep the two distinct: the legacy GET /channels/{id}/pins truncates its
# response at PIN_PAGE and sends no has_more, so it reports a channel of any
# size as holding exactly 50 pins.
PIN_CAP = 250
PIN_PAGE = 50

# Buttons Discord fits in one action row. Declared here for the same reason as
# PIN_CAP: sticky_games is bounded by it below, and a bound that drifted from
# the real row width would silently buy a second row. scoreboard re-exports it
# to the render side.
MAX_BUTTONS_PER_ROW = 5

# The channels a server points the bot at, by the attribute each is stored
# under: where the daily board posts, where the sticky lives when that is not
# the board channel, and the extra channels results are read from. Results
# count in every one of those (input_channels). The last two hold one picture
# each, kept up to date and at the bottom (picture_channels), and nobody's
# messages are read from them.
BOARD_CHANNEL, STICKY_CHANNEL, EXTRA_INPUTS, LIVE_CHANNEL, LEADERBOARD_CHANNEL = (
    'board_channel_id', 'sticky_channel_id', 'extra_input_channel_ids',
    'live_channel_id', 'leaderboard_channel_id')
CHANNEL_FIELDS = (BOARD_CHANNEL, STICKY_CHANNEL, EXTRA_INPUTS, LIVE_CHANNEL,
                  LEADERBOARD_CHANNEL)
# Where the message that holds each of those pictures is recorded.
KEPT_MESSAGES = {LIVE_CHANNEL: 'live_message', LEADERBOARD_CHANNEL: 'leaderboard_message'}

# Every pass over a server reads each of its scores channels, so an extra one is
# another Discord read each time somebody posts in any of them. Small enough to
# keep a pass to a handful of reads.
MAX_EXTRA_INPUTS = 5


@dataclass(frozen=True)
class ConfigField:
    """One per-server setting, declared once and derived from everywhere.

        name      config item attribute, and the key callers read off a cfg dict
        default   value for a guild that never set it
        coerce    stored/incoming value -> the type callers expect. DynamoDB
                  hands numbers back as Decimal, and Discord hands form values
                  back as strings; this is the one place that is fixed.
        section   the /setup panel section whose form edits this field (one of
                  setup_panel.SECTIONS), or None for state only the lambdas
                  write: the run markers and the rotation draw
        label     the field's name on that form, and an on/off field's name in
                  the panel's summary (Discord caps a form label at 45 chars)
        describe  the hint the form shows with it (100 chars)
        unit      what a number counts, for the form's menu and the summary:
                  'clock' for an hour of the day, else a singular noun
        minimum   value bounds: enforced by apply() below, and a field bounded
        maximum   narrowly enough is offered as a menu rather than a text box
        choices   (value, label, describe) triples: the field's fixed options
        per_game  for a map of each game's explicit choice -- the settings on
                  the /setup game pages -- the game's setting before the
                  server chooses: GameSpec -> bool. None for every other field.

    Same bargain as GameSpec in game_parser.py: adding a setting is one entry
    here, not coordinated edits across files that silently no-op when they
    drift. setup_panel builds each section's form straight off this table and
    reads the submission back through it, so a field cannot exist on one side
    only.
    """
    name: str
    default: object = None
    coerce: object = None
    section: str = None
    label: str = ''
    describe: str = ''
    unit: str = None
    minimum: int = None
    maximum: int = None
    choices: tuple = None
    per_game: object = None

    def apply(self, value):
        """Incoming value -> what callers get: coerced, then held inside any
        declared bounds.

        A form's menu only offers values inside the bounds, but a text box
        takes anything, a panel opened before a bound was tightened submits
        the old menu, and a value can be written straight to the table -- so
        the bound is enforced where it is declared rather than trusted to
        whatever produced the value. Both the /setup write path and the config
        read path go through here, which also repairs an out-of-range value
        already sitting in the table.
        """
        if value is None:
            return None
        if self.coerce:
            value = self.coerce(value)
        if self.minimum is not None and value < self.minimum:
            return self.minimum
        if self.maximum is not None and value > self.maximum:
            return self.maximum
        return value

    def chosen(self, spec, choices):
        """A per-game setting for one game: the server's choice in `choices`
        (this field's stored map) when it has made one, else per_game's."""
        return bool(choices[spec.key]) if spec.key in choices else self.per_game(spec)


def _overrides(value):
    """A map of explicit choices -- a per-game setting, the commentary kinds --
    holds only the entries a server has chosen, so an entry added later, or
    one it never touched, reaches every guild with its coded default rather
    than a frozen snapshot of an old form submission."""
    return {k: bool(v) for k, v in (value or {}).items()}


def _on_play_by_default(spec):
    """Where a game stands on /play before a server chooses: on, unless
    GameSpec.disabled. Counting, reactions and link stripping ignore it, since
    they are on for every game."""
    return not spec.disabled


def _in_rotation_by_default(spec):
    """Where a game stands in the rotation before a server chooses: wherever it
    stands on /play, unless GameSpec.off_rotation holds it out -- a game listed
    to play that scores only once a server picks it."""
    return _on_play_by_default(spec) and not spec.off_rotation


# The per-game settings by name, for the code that reads them (games_with).
COUNTED, PLAY, ROTATION, FIXED, REACTIONS, STRIP_PREVIEWS = (
    'game_counted', 'game_play', 'game_rotation', 'rotation_fixed', 'game_reactions',
    'game_strip_previews')


# How the next day's rotation is picked, and whether the daily board shows
# games outside it. (value, label, describe) triples: the form offers each as
# one option, and the panel names the chosen one by its label.
ROTATION_MODES = (
    ('swap', 'Swap', 'Replace the under-played games, keep the rest'),
    ('random', 'Random', 'A fresh draw every day'),
)
OFF_ROTATION_MODES = (
    ('shown', 'Shown', 'Listed under the scored games, for zero points'),
    ('hidden', 'Hidden', 'Left off the board entirely'),
)
# Which games the day's Top scores are picked from.
TOP_SCORES_MODES = (
    ('scored', "The day's scoring games", 'Its rotation, or every game while that is off'),
    ('all', 'Every game', 'Those outside the rotation too'),
)
# The points scale. The values are game_parser's: the semantics live with
# points_per_game, this is only the menu.
SCORING_MODES = (
    (SCORING_PLACEMENT, 'Placement', "1st is worth the day's turnout, one fewer per place"),
    (SCORING_PER_GAME, 'Per game', '1 point plus one per player you beat, game by game'),
    (SCORING_OFF, 'Off', 'Scores only, no points and no crown'),
)


def _choice(choices, default):
    """Enum coercion: anything outside the declared values snaps to the
    default, so a bad manual write can't leak an unknown mode into callers."""
    values = {v for v, _, _ in choices}

    def coerce(value):
        v = str(value)
        return v if v in values else default
    return coerce


def _strings(value):
    """A stored list -> a fresh list of str (never aliased): rotation_games'
    game keys, extra_input_channel_ids' channel ids."""
    return [str(v) for v in (value or ())]


def _players(value):
    """A stored set of user ids -> a sorted list of them. The table hands a set
    back in any order, and two reads of the same settings have to come out alike:
    a sticky pass goes by whether they have changed."""
    return sorted(str(v) for v in (value or ()))


CONFIG_FIELDS = [
    # Basics: where the bot posts and reads, its clock, which features run,
    # and the points scale. A server's first /setup saves the channel it was run
    # in as the board channel and opens this form on it, since nothing else it
    # could set would post without one.
    ConfigField(BOARD_CHANNEL, section='basics', label='Board channel',
                describe='Where the daily board posts. Results posted here count too.'),
    # Read like the board channel and the sticky's, and reacted in, but posted
    # in only to answer a result there: the board, the sticky and the rest of
    # the commentary stay in the channels picked for them.
    ConfigField(EXTRA_INPUTS, default=(), coerce=_strings, section='basics',
                label='More scores channels',
                describe='Other channels results count from. The bot reacts and replies to '
                         f'results there. Up to {MAX_EXTRA_INPUTS}'),
    ConfigField('timezone', default='UTC', section='basics', label='Timezone',
                describe='IANA name, e.g. America/New_York'),
    # The feature switches. Each feature's tuning has a section of its own, so
    # switching one off here keeps how it was set up.
    ConfigField('daily_enabled', default=True, coerce=bool, section='basics',
                label='Daily board',
                describe="Post and pin each day's results once it closes"),
    ConfigField('sticky_enabled', default=True, coerce=bool, section='basics',
                label='Now Playing sticky',
                describe="Games and Scores buttons kept at the bottom of its channel (under Sticky)"),
    ConfigField('rotation_enabled', default=True, coerce=bool, section='basics',
                label='Daily rotation',
                describe='Score a few of the games each day rather than all of them'),
    # The hourly posts between boards (commentary.py). On by default; a server
    # that doesn't want them stores False like any other choice.
    ConfigField('commentary_enabled', default=True, coerce=bool, section='basics',
                label='Commentary',
                describe='Posts between the boards: standings, last call, lead changes'),
    # The sticky pass reacts to each fresh result with how it went and where it
    # placed (sticky_lambda.react_to_results). On by default, since the invite
    # asks for Add Reactions; where the bot lacks it (an older invite, in a
    # server that restricts reactions), each pass stops reacting in a channel at
    # its first 403 there and the sticky is unaffected. The master switch over the per-game Reactions
    # setting: off here, no game is reacted to, and each game's choice keeps.
    ConfigField('reactions_enabled', default=True, coerce=bool, section='basics',
                label='Reactions',
                describe='React to results with how they went and where they placed; '
                         'which games is under Games'),
    # How much a result is worth. The rotation picks WHICH games score each
    # day; this picks HOW. Placement is the rotation's own scale and the
    # default, so a server that never touches it sees no change on any
    # rotation day.
    ConfigField('scoring', default=SCORING_PLACEMENT,
                coerce=_choice(SCORING_MODES, SCORING_PLACEMENT), section='basics',
                label='Scoring', choices=SCORING_MODES,
                describe='How a result turns into points on the board'),

    # The per-game settings: one map per setting, each holding only the games a
    # server has chosen, over a default per game (per_game). The game pages in
    # /setup edit them a game at a time (setup_panel.game_form), and a pair at a
    # time across every game from the forms those pages open -- one per section
    # below. Counting comes first because the rest act only on a counted game:
    # one that isn't is never read, so there is nothing to score, list, react
    # to or strip, and its other choices wait until it is counted again.
    ConfigField(COUNTED, default={}, coerce=_overrides, section='games_play',
                label='Counted', per_game=lambda spec: True,
                describe='Read from the scores channels, onto the board and into streaks. '
                         'Off ignores it'),
    ConfigField(PLAY, default={}, coerce=_overrides, section='games_play',
                label='On /play', per_game=_on_play_by_default,
                describe='Listed as a link to play, in /play and on the sticky'),
    # The games the daily draw picks from. A counted game outside them still
    # shows on the board, for no points. Unused while the rotation is off,
    # when every counted game scores.
    ConfigField(ROTATION, default={}, coerce=_overrides, section='games_rotation',
                label='In the rotation', per_game=_in_rotation_by_default,
                describe="The games each day's draw picks from. Outside it a game is "
                         'counted for no points'),
    # Seated in every draw, and so in the rotation whatever the setting above
    # says. No game is fixed by default, so only a True entry acts.
    ConfigField(FIXED, default={}, coerce=_overrides, section='games_rotation',
                label='Always in the rotation', per_game=lambda spec: False,
                describe='Kept in however many play them. Each takes one of the daily seats; '
                         'the draw fills the rest.'),
    # Both happen on the sticky's pass as it counts each result, so with the
    # sticky off neither runs.
    ConfigField(REACTIONS, default={}, coerce=_overrides, section='games_reactions',
                label='Reactions', per_game=lambda spec: True,
                describe='How each result went and where it placed, while Reactions is on '
                         'under Basics'),
    ConfigField(STRIP_PREVIEWS, default={}, coerce=_overrides, section='games_reactions',
                label='Strip link previews', per_game=lambda spec: True,
                describe='Remove the preview card from results as they are counted'),
    # The exception to it, one switch for every game: a day's first card shows
    # what the game is, and the ones after it only repeat it.
    ConfigField('keep_first_preview', default=False, coerce=bool, section='games_reactions',
                label="Keep the day's first preview",
                describe="Leave the card on each game's first result of the day, and strip "
                         'the rest'),

    ConfigField('hours_after_midnight', default=0, coerce=int, section='schedule',
                label='Day starts at', unit='clock', minimum=0, maximum=23,
                describe='When one scoring day rolls over to the next'),
    # Unset means "when the day starts" (see post_hour below). The form shows
    # that hour, and a form saved without touching it leaves it unset.
    ConfigField('post_hour', coerce=int, section='schedule', label='Board posts at',
                unit='clock', minimum=0, maximum=23,
                describe='Not before the day starts: the day has to close first'),
    ConfigField('time_window_hours', default=24, coerce=int, section='schedule',
                label='Results count for', unit='hour', minimum=1, maximum=24,
                describe='Hours after the day starts that a result still counts'),

    ConfigField('minimum_players', default=1, coerce=int, section='board',
                label='Players a game needs', unit='player', minimum=1,
                describe='Games with fewer players are hidden and score nobody'),
    ConfigField('rotation_off_mode', default='shown',
                coerce=_choice(OFF_ROTATION_MODES, 'shown'), section='board',
                label='Off-rotation games', choices=OFF_ROTATION_MODES,
                describe="Games played outside the day's rotation, while it is on"),
    # The channel's pin ceiling is shared with every other pin in it, so the
    # daily board needs a window rather than an ever-growing stack. Bounded by
    # PIN_CAP because a window wider than the channel can hold is meaningless.
    ConfigField('pin_keep_days', default=30, coerce=int, section='board',
                label='Days of boards kept pinned', unit='day', minimum=1,
                maximum=PIN_CAP,
                describe=f'1-{PIN_CAP}. Pins are shared with everything else pinned in the channel.'),

    # Channels of their own for the two pictures that stay up: off until one is
    # picked, and left empty again they are taken down.
    ConfigField(LIVE_CHANNEL, section='channels', label='Live scores channel',
                describe='The scoreboard, updated as results come in and kept at the bottom. '
                         'Leave empty for none.'),
    ConfigField(LEADERBOARD_CHANNEL, section='channels', label='Leaderboard channel',
                describe='The last 30 days and all time, updated daily and kept at the bottom. '
                         'Leave empty for none.'),

    # Score only a rotating subset of the rotation's games each day. The two swap
    # thresholds are separate from the minimum_players display gate, and from
    # each other -- how hard a seat is to hold is a different question from
    # how hard one is to win.
    # Bounded by the game table itself rather than a fixed number: adding a
    # GameSpec widens the menu with it, and a rotation wider than the roster
    # is unaskable (next_rotation would only min() it back down anyway).
    ConfigField('rotation_count', default=5, coerce=int, section='rotation',
                label='Games scored each day', unit='game', minimum=1,
                maximum=len(GAME_SPECS),
                describe='Games always in (under Games) count toward it. When more qualify, '
                         'the most-played keep the seats'),
    ConfigField('rotation_mode', default='swap', coerce=_choice(ROTATION_MODES, 'swap'),
                section='rotation', label="Picking the next day's games",
                choices=ROTATION_MODES,
                describe='Swap goes by the two player counts below; random ignores them'),
    ConfigField('rotation_keep_players', default=5, coerce=int, section='rotation',
                label='Players to keep a seat', unit='player', minimum=1,
                describe='A scored game drawing fewer players rotates out'),
    ConfigField('rotation_promote_players', default=5, coerce=int, section='rotation',
                label='Players to win a seat', unit='player', minimum=1,
                describe='An off-rotation game drawing this many players rotates in'),
    # Only the "Today's games" POST -- the rotation itself still draws, and
    # every other consumer (board scoring, sticky row, /play) still narrows to
    # it. For a server that wants the rotation without a second daily message.
    ConfigField('rotation_announce', default=True, coerce=bool, section='rotation',
                label="Announce today's games",
                describe="Post the day's games when they are drawn"),

    # Unset follows the board channel: one channel for everything is the
    # default path, a channel of its own the override. The commentary posts
    # here too, since the sticky settles beneath each post in the same pass.
    ConfigField(STICKY_CHANNEL, section='sticky', label='Sticky channel',
                describe='Where the sticky and commentary post, and results count. '
                         'Leave empty for the board channel.'),
    # Capped at the width of one action row: a sixth button wraps to a second
    # row, which is the screenful the sticky is trying not to be.
    ConfigField('sticky_games', default=0, coerce=int, section='sticky',
                label='Game buttons on the sticky', unit='button', minimum=0,
                maximum=MAX_BUTTONS_PER_ROW,
                describe="Today's top games, a button each; the Games button lists the rest"),
    # Whoever took the crown on the last board, and how many boards running,
    # under the sticky's counts (display_crown). On by default like the rest of
    # what the sticky shows; it needs a board to crown anyone, so pausing the
    # board, or scoring nothing, leaves it with nobody to name.
    ConfigField('sticky_crown', default=True, coerce=bool, section='sticky',
                label='Show the champion',
                describe=f"{CHAMPION_EMOJI} the last board's winner, and how many boards in a row"),
    # The recap cleanup happens on the sticky pass as it reads the channel, so
    # it shares its section: with the sticky off, it doesn't run.
    ConfigField('delete_wordle_recap', default=False, coerce=bool, section='sticky',
                label='Delete the Wordle recap',
                describe="Remove the Wordle app's daily recap of yesterday's results"),

    # The per-kind overrides are a map like the per-game settings, so a Trigger
    # added in code reaches every server with its coded default; the numbers
    # below are what the triggers are tuned by.
    ConfigField('commentary_overrides', default={}, coerce=_overrides,
                section='commentary', label='Messages',
                describe='Which kinds of commentary post'),
    ConfigField('commentary_midday_hour', default=13, coerce=int, section='commentary',
                label='Top scores at', unit='clock', minimum=0, maximum=23,
                describe="When the day's best results so far post, if there are any by then"),
    ConfigField('commentary_top_scores', default='scored',
                coerce=_choice(TOP_SCORES_MODES, 'scored'), section='commentary',
                label='Top scores shows', choices=TOP_SCORES_MODES),
    ConfigField('commentary_last_call_hours', default=3, coerce=int, section='commentary',
                label='Last call', unit='hour', minimum=0, maximum=12,
                describe='Hours before the day closes that streaks about to break are named; 0 is off'),
    ConfigField('commentary_nudge_after_hours', default=2, coerce=int, section='commentary',
                label='Nudge after', unit='hour', minimum=1, maximum=12,
                describe="Hours since a player's last result before the nudge names them"),

    # Run markers, written by the daily lambda. last_posted_day is the post
    # gate; last_finalized_day is how far the days on record and the aggregates
    # over them run (see set_last_finalized), board posted or not: what the
    # leaderboard, /stats and the streak milestones go by.
    ConfigField('last_finalized_day'),
    ConfigField('last_posted_day'),

    # Set when the hourly membership check finds the bot is no longer in the
    # guild (lambda_function.reconcile_membership), cleared when it is back.
    # A marked guild gets no board and no passes, so a server that kicked the
    # bot stops costing Discord calls every hour. The guild's days, streaks and
    # settings stay exactly as they were for a while (KEPT_ONCE_GONE in the daily
    # lambda), so a re-add resumes rather than starts over, and are erased once it
    # is up. An ISO timestamp, not a day like the markers above -- it records an
    # observation about the bot, not a game day.
    ConfigField('missing_since'),

    # Set when the sticky's channel is told that the board channel refuses the
    # bot (lambda_function.note_board_refused), cleared once a post goes
    # through there again: one note per refusal, however many hourly retries
    # it outlasts, and the next refusal is news. An ISO timestamp, like
    # missing_since, so it also answers "refused since when?".
    ConfigField('board_refused_since'),

    # The message each picture channel keeps its picture in: the channel it is
    # in, its id, a key for what it shows, and who had opted out when it was
    # drawn (pictures.keep_posted). Written by the pass that keeps it up to date,
    # the sticky lambda's for the live scores and the daily lambda's for the
    # leaderboard, and by the sticky lambda's when it moves either one back to the
    # bottom (pictures.settle).
    ConfigField('live_message'),
    ConfigField('leaderboard_message'),

    # What players have chosen for themselves on /settings, each a set of user
    # ids: who isn't counted here, who of them still has data to erase
    # (erase_player), and who the last call names without pinging. On the
    # server's item rather than each player's own, since every pass goes by them
    # and has this one in hand already.
    ConfigField('opted_out', default=(), coerce=_players),
    ConfigField('to_erase', default=(), coerce=_players),
    ConfigField('last_call_muted', default=(), coerce=_players),

    # Rotation state, written only by the daily lambda (set_rotation), like
    # the run markers: rotation_games is the key list scored on rotation_day.
    # Two slots, because the draw for a new day lands at that day's START while
    # the board scoring the day before it posts LATER (post_hour): the outgoing
    # pair shifts into rotation_prev_* so the board can still look up the
    # rotation that governed the day it is scoring. See current_rotation.
    ConfigField('rotation_day'),
    ConfigField('rotation_games', default=(), coerce=_strings),
    ConfigField('rotation_prev_day'),
    ConfigField('rotation_prev_games', default=(), coerce=_strings),
]

CONFIG_DEFAULTS = {f.name: f.default for f in CONFIG_FIELDS}
GAME_FIELDS = {f.name: f for f in CONFIG_FIELDS if f.per_game}


def section_fields(section):
    """The fields one /setup section's form edits, in declaration order."""
    return [f for f in CONFIG_FIELDS if f.section == section]


def channel_ids(value):
    """A channel field's value as a list: one channel, several, or none."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def sticky_channel(cfg):
    """Where the sticky lives, and the commentary and the bot's notes with it:
    the server's own pick, else the board channel."""
    return cfg[STICKY_CHANNEL] or cfg[BOARD_CHANNEL]


def input_channels(cfg):
    """Every channel results are read from, each once: the board channel, the
    sticky's, then the extra ones. Empty until a board channel is picked, as
    a server is not live before then."""
    if not cfg[BOARD_CHANNEL]:
        return []
    return list(dict.fromkeys([cfg[BOARD_CHANNEL], sticky_channel(cfg), *cfg[EXTRA_INPUTS]]))


def picture_channels(cfg):
    """The channels whose picture is kept at the bottom, each once: the live scores
    one and the leaderboard one. Not the one the sticky lives in, which has the
    bottom to itself: a picture there stays where it was posted."""
    sticky = sticky_channel(cfg) if cfg['sticky_enabled'] else None
    return [channel for channel in dict.fromkeys(cfg[field] for field in KEPT_MESSAGES)
            if channel and channel != sticky]


def post_hour(cfg):
    """Guild-local hour the daily board posts, and with it "Today's games".

    Unset means "as soon as the scoring day has rolled over", i.e. the day-start
    hour -- written down here once instead of in each of the callers that used
    to spell out the fallback.
    """
    return cfg['hours_after_midnight'] if cfg['post_hour'] is None else cfg['post_hour']


def current_rotation(cfg, day):
    """The rotation governing `day` (list of game keys), or None when the day
    is unrestricted: feature off, state absent or empty, or no stored slot drawn
    for that day. None means every surface behaves exactly as if the feature did
    not exist -- the stale-state fallback SPEC.md documents.

    Both slots are checked, newest first: today's draw lands at day start, hours
    before the board that scores yesterday posts, so yesterday's rotation is
    only still reachable in the previous slot. A day older than that (the bot
    was down, a manual backfill) matches neither and reads unrestricted.
    """
    if not cfg['rotation_enabled']:
        return None
    for day_field, games_field in (('rotation_day', 'rotation_games'),
                                   ('rotation_prev_day', 'rotation_prev_games')):
        if cfg[day_field] == day and cfg[games_field]:
            return cfg[games_field]
    return None


def game_on(cfg, name, spec):
    """Whether per-game setting `name` (a GAME_FIELDS key) is on for one game in
    this server: its explicit choice, else the setting's default for the game."""
    return GAME_FIELDS[name].chosen(spec, cfg[name])


def games_with(cfg, name):
    """The games per-game setting `name` is on for, in GAME_SPECS order -- and
    counted, since a game that isn't is never read: there is nothing for any
    other setting to act on, and its choices wait, inert, until it is counted
    again."""
    return [s.key for s in GAME_SPECS if game_on(cfg, COUNTED, s) and game_on(cfg, name, s)]


def counted_games(cfg):
    """The games this server reads results for, in GAME_SPECS order: what every
    parse matches against, and so all the board, the streaks and /stats see."""
    return games_with(cfg, COUNTED)


def fixed_games(cfg):
    """The games every draw seats first (rotation_fixed), in GAME_SPECS order."""
    return games_with(cfg, FIXED)


def rotation_pool(cfg):
    """The games the daily draw picks from, in GAME_SPECS order: the ones in
    the rotation, the ones always in it included."""
    pool = set(games_with(cfg, ROTATION)) | set(fixed_games(cfg))
    return [s.key for s in GAME_SPECS if s.key in pool]


_resource = None
_table = None


def _now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def _dynamodb():
    # Lazy so importing this module never requires AWS credentials. Tight
    # timeouts: interactive callers live inside Discord's 3-second deadline,
    # and the daily lambda must never hang on a store outage.
    global _resource
    if _resource is None:
        _resource = boto3.resource('dynamodb', region_name=AWS_REGION, config=Config(
            connect_timeout=2, read_timeout=3,
            retries={'max_attempts': 2, 'mode': 'standard'}))
    return _resource


def table():
    global _table
    if _table is None:
        _table = _dynamodb().Table(TABLE_NAME)
    return _table


# On Lambda, pre-build the resource during INIT, which runs at boosted CPU, so
# a cold container's first call doesn't pay client construction at invoke-phase
# speed. Guarded and best-effort: importing this module locally still requires
# no AWS credentials, and any failure here falls back to the lazy path above.
if os.getenv('AWS_LAMBDA_FUNCTION_NAME'):
    try:
        table()
    except Exception:
        pass


# --- Keys and day arithmetic ---------------------------------------------------

def guild_pk(guild_id):
    return f'GUILD#{guild_id}'


def config_sk(guild_id):
    return f'GUILD#{guild_id}'


def player_pk(guild_id, user_id):
    return f'GUILD#{guild_id}#PLAYER#{user_id}'


def game_agg_sk(game_key):
    return f'{GAME_AGG_PREFIX}{game_key}'


def game_key_from_sk(sk):
    return sk[len(GAME_AGG_PREFIX):]


def day_sk(day):
    return f'DAY#{day}'


def day_str(dt):
    return dt.strftime(DAY_FMT)


def prev_day_str(day):
    return day_str(datetime.strptime(day, DAY_FMT) - timedelta(days=1))


def next_day_str(day):
    return day_str(datetime.strptime(day, DAY_FMT) + timedelta(days=1))


# --- Streak core ----------------------------------------------------------------
# One pure function drives both the daily incremental update and the full
# rebuild, so the two paths cannot drift apart.

def blank_agg():
    return {'current_streak': 0, 'best_streak': 0, 'last_played_day': None,
            'broken_streak': 0, 'broken_day': None, 'total_plays': 0}


def advance_streak(agg, day, prev_day, played):
    """Fold one day into a streak aggregate, in place.

    Continuation keys on last_played_day == prev_day, so gap days never need
    explicit replay -- the next played day resets to 1 on its own. Re-folding
    an already-recorded played day is a no-op.
    """
    if played:
        if agg['last_played_day'] == day:
            return
        streak_alive = agg['last_played_day'] == prev_day
        agg['current_streak'] = agg['current_streak'] + 1 if streak_alive else 1
        agg['best_streak'] = max(agg['best_streak'], agg['current_streak'])
        agg['last_played_day'] = day
        agg['total_plays'] += 1
    elif agg['current_streak'] and agg['last_played_day'] == prev_day:
        # A streak alive through yesterday died today: remember what it was so
        # the scoreboard can announce the break (Phase 2's streak-ended line).
        agg['broken_streak'] = agg['current_streak']
        agg['broken_day'] = day
        agg['current_streak'] = 0


def display_streak(item, day, played):
    """Streak to display for reference day `day`, given whether the subject
    played on that day (per the parse feeding the view).

    Returns the same number on both sides of the daily finalize:
      - finalized view (`day` already folded in): last_played_day == day and
        the stored current_streak already counts `day`.
      - live view (folded through an earlier day): a play on `day` extends a
        streak alive through the day before by one, or starts a new one at 1.
      - not played: the streak shows only while it can still be extended
        (alive through the day before `day`); anything staler renders 0 even
        before the break is finalized (SPEC.md "active" rule).
    """
    if not item:
        return 1 if played else 0
    last = item.get('last_played_day')
    current = int(item.get('current_streak') or 0)
    if played:
        if last == day:
            return current
        if last == prev_day_str(day):
            return current + 1
        return 1
    return current if last == prev_day_str(day) else 0


def broken_streak_on(item, day):
    """Length of a streak recorded as ending on `day`, else 0.

    Drives the scoreboard's "streak ended" callout, which appears only on the
    day the break was finalized and disappears on its own the next day.
    """
    if item and item.get('broken_day') == day:
        return int(item.get('broken_streak') or 0)
    return 0


def close_out_streak(agg, through_day):
    """After a replay, settle a streak that isn't alive through through_day.

    Mirrors what the daily not-played updates would have recorded: the streak
    broke the day after its last play.
    """
    if agg['current_streak'] and agg['last_played_day'] and agg['last_played_day'] < through_day:
        agg['broken_streak'] = agg['current_streak']
        agg['broken_day'] = next_day_str(agg['last_played_day'])
        agg['current_streak'] = 0


# --- Crown core -----------------------------------------------------------------
# Who took the crown on each board (game_parser.crowned) and how many boards in
# a row they have held it. Like the streaks, one pure fold drives both the daily
# finalize and the rebuild.

def advance_crown(holders, folded_day, day, crowned_uids):
    """The crown once `day` is folded in: {uid: boards in a row} for everyone
    the day crowned. holders is that map as it stood after folded_day, and a
    run carries over only from the day straight before -- so a day that
    crowned nobody (no plays, no points, no board) ends every run by itself.
    """
    carried = holders if folded_day == prev_day_str(day) else {}
    return {uid: carried.get(uid, 0) + 1 for uid in crowned_uids}


def day_crowned(day_item):
    """game_parser.crowned for one decoded DAY# item (see fetch_days): the
    points it froze, totalled over the day's scored games as its board did."""
    points = {game_key: {uid: int(rec.get('points') or 0) for uid, rec in scores.items()}
              for game_key, scores in day_item['games'].items()}
    return crowned(scored_totals(points, day_item.get('rotation')))


def crown_runs(item, day, crowned_uids):
    """{uid: boards in a row} for everyone `day` crowned, off the guild's crown
    item (get_crown), whether or not the day has been folded into it yet."""
    holders, folded = _crown_holders(item), (item or {}).get('finalized_through')
    return holders if folded == day else advance_crown(holders, folded, day, crowned_uids)


def replay_crown(days, through_day):
    """The crown as it stood once through_day was folded, replayed from
    decoded DAY# items oldest first; any after through_day are ignored. A day
    with no plays has no item, so a crown not won on through_day itself has
    lapsed -- the same empty crown the daily fold records on such a day."""
    holders, folded = {}, None
    for d in days:
        if d['day'] > through_day:
            break
        holders, folded = advance_crown(holders, folded, d['day'], day_crowned(d)), d['day']
    return holders if folded == through_day else {}


def display_crown(item, last_posted_day, today):
    """[(uid, boards in a row)] for whoever holds the crown, longest run first,
    or [] for nobody. `today` is the day still open, last_posted_day the
    guild's marker of its last board.

    The crown changes hands when a board posts, so the stored one stands only
    while it is the latest word: folded through the last board that went out
    (a fold behind that board is one that failed), and no older than the day
    before yesterday, which the last board covers until yesterday's posts.
    Older still, the boards have stopped coming, and a champion of a board
    nobody has seen in days is not news.
    """
    folded = (item or {}).get('finalized_through') or ''
    if not folded or folded < max(last_posted_day or '', prev_day_str(prev_day_str(today))):
        return []
    return sorted(_crown_holders(item).items(), key=lambda kv: (-kv[1], kv[0]))


# --- Item marshalling -----------------------------------------------------------

def _agg_to_item(pk, sk, agg, finalized_through, players=None, extra=None):
    item = {
        'PK': pk, 'SK': sk,
        'current_streak': agg['current_streak'],
        'best_streak': agg['best_streak'],
        'total_plays': agg['total_plays'],
        'finalized_through': finalized_through,
    }
    if agg['last_played_day']:
        item['last_played_day'] = agg['last_played_day']
    if agg['broken_day']:
        item['broken_streak'] = agg['broken_streak']
        item['broken_day'] = agg['broken_day']
    if players:
        item['players'] = set(players)   # -> DynamoDB string set
    if extra:
        item.update(extra)
    return item


def _agg_from_item(item):
    """(agg, players) from a stored item; blank when item is None."""
    agg = blank_agg()
    players = set()
    if item:
        agg['current_streak'] = int(item.get('current_streak', 0))
        agg['best_streak'] = int(item.get('best_streak', 0))
        agg['last_played_day'] = item.get('last_played_day')
        agg['broken_streak'] = int(item.get('broken_streak', 0))
        agg['broken_day'] = item.get('broken_day')
        agg['total_plays'] = int(item.get('total_plays', 0))
        players = set(item.get('players') or [])
    return agg, players


def _crown_to_item(pk, holders, finalized_through):
    return {'PK': pk, 'SK': CROWN_AGG_SK, 'holders': holders,
            'finalized_through': finalized_through}


def _crown_holders(item):
    """{uid: boards in a row} off a stored crown item; DynamoDB hands the
    counts back as Decimal."""
    return {uid: int(run) for uid, run in ((item or {}).get('holders') or {}).items()}


# --- Reads ----------------------------------------------------------------------

def _read_all(read, **kwargs):
    """Every item a query or a scan of the table finds, a page at a time."""
    resp = read(**kwargs)
    items = resp['Items']
    while 'LastEvaluatedKey' in resp:
        resp = read(ExclusiveStartKey=resp['LastEvaluatedKey'], **kwargs)
        items += resp['Items']
    return items


def _query_all(**kwargs):
    return _read_all(table().query, **kwargs)


def query_aggs(pk):
    """All AGG# items in one partition, as {SK: item}."""
    items = _query_all(KeyConditionExpression=Key('PK').eq(pk) & Key('SK').begins_with('AGG#'))
    return {it['SK']: it for it in items}


def known_players(aggs):
    """Everyone who has had a result on a board, off a guild's aggregates
    ({SK: item}, see query_aggs)."""
    return {uid for sk, item in aggs.items() if sk.startswith(GAME_AGG_PREFIX)
            for uid in item.get('players') or ()}


def batch_get(keys, strict=False):
    """Items for explicit {'PK','SK'} key dicts (caller must dedupe).

    Chunked to BatchGetItem's 100-key limit. Unprocessed keys are retried a
    few times, then dropped: display callers treat a missing item as a blank
    aggregate, so a throttled read degrades the view instead of erroring.
    strict=True raises instead of dropping -- for read-modify-write callers
    (finalize_day), where a key silently treated as blank would overwrite a
    real aggregate with a reset one.
    """
    items = []
    for i in range(0, len(keys), 100):
        request = {TABLE_NAME: {'Keys': keys[i:i + 100]}}
        for _ in range(4):
            resp = _dynamodb().batch_get_item(RequestItems=request)
            items += resp.get('Responses', {}).get(TABLE_NAME, [])
            request = resp.get('UnprocessedKeys') or {}
            if not request.get(TABLE_NAME, {}).get('Keys'):
                break
        else:
            if strict:
                raise RuntimeError('batch_get: unprocessed keys after retries')
    return items


def fetch_days(guild_id, start_day, end_day):
    """Decoded DAY# items for start..end inclusive, ascending.

    A day with no plays is never written, so absence means "no plays".
    Each entry is a day_data.
    """
    items = _query_all(KeyConditionExpression=Key('PK').eq(guild_pk(guild_id)) &
                       Key('SK').between(day_sk(start_day), day_sk(end_day)))
    return [{'day': it['day'], **json.loads(it['data'])} for it in items]


def get_crown(guild_id):
    """The guild's crown item, or None before its first fold. One small
    GetItem rather than the cached aggregate partition (scoreboard.guild_aggs),
    so the sticky hands the crown on as soon as the board has."""
    return table().get_item(Key={'PK': guild_pk(guild_id), 'SK': CROWN_AGG_SK}).get('Item')


def get_server_agg(guild_id):
    """The server's own streak and totals, or None before its first fold. Read
    past the cache as get_crown is, for the leaderboard, and consistently: its
    channel keeps for a day what is drawn moments after the fold."""
    return table().get_item(Key={'PK': guild_pk(guild_id), 'SK': SERVER_AGG_SK},
                            ConsistentRead=True).get('Item')


def effective_config(item):
    """Stored config item -> plain dict with defaults filled and every value run
    through its field's coercion, so callers never see DynamoDB types (numbers
    come back as Decimal) or missing keys. Each field's `coerce` also hands back
    a fresh container, so the shared CONFIG_FIELDS defaults are never aliased
    into a caller's config."""
    cfg = {}
    for f in CONFIG_FIELDS:
        value = item.get(f.name)
        if value is None:
            value = f.default
        cfg[f.name] = f.apply(value)
    cfg['guild_id'] = str(item.get('guild_id') or '') or None
    return cfg


def default_config(guild_id=None):
    """Effective config for a guild with no stored item (e.g. an interaction
    from a server that never ran /setup) -- all defaults, nothing enabled to
    post anywhere because no board channel is set."""
    return effective_config({'guild_id': guild_id} if guild_id else {})


def get_config(guild_id):
    """Effective config for one guild, or None when it has never been set up."""
    resp = table().get_item(Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)})
    item = resp.get('Item')
    return effective_config(item) if item else None


def all_configs():
    """Effective configs for every set-up guild -- one small Query. This is
    the fan-out source for every lambda that goes over them all.

    Never cached, and nor is get_config: a sticky pass still holding the
    settings from before a /setup save would put the sticky back in the channel
    the save just moved it out of, where nothing would ever take it down again.
    """
    return [effective_config(it) for it in config_items()]


def keeps_live(cfg):
    """Whether a server has anything for the sticky lambda to keep up to date:
    the sticky, or a live scores channel, or the picture in one since cleared,
    which still has to come down, or a leaderboard to keep at the bottom.

    missing_since: the bot is not in that server any more (the daily lambda's
    hourly reconcile decides this), so there is nothing there to post into.
    """
    return bool((cfg['sticky_enabled'] or cfg[LIVE_CHANNEL] or cfg['live_message']
                 or cfg[LEADERBOARD_CHANNEL])
                and cfg[BOARD_CHANNEL] and not cfg['missing_since'])


def settings_text(cfg):
    """A server's settings as one string, to tell whether they have changed. The
    record of a picture's message isn't one: the pass that writes it is the one
    that would be started again."""
    return json.dumps({k: v for k, v in cfg.items() if k not in KEPT_MESSAGES.values()},
                      sort_keys=True, default=str)


def config_items():
    """Every guild's config item as stored: no defaults filled, nothing
    coerced, retired attributes included. For a one-off migration, which has to
    read the fields CONFIG_FIELDS no longer declares."""
    return _query_all(KeyConditionExpression=Key('PK').eq(GUILDS_PK))


# --- Writes ---------------------------------------------------------------------

def update_config(guild_id, updates):
    """Set config fields for a guild, creating the item on first use (/setup
    in a fresh server is the onboarding write). Unknown keys are rejected so a
    typo can't plant dead config."""
    bad = set(updates) - set(CONFIG_DEFAULTS)
    if bad:
        raise ValueError(f'unknown config fields: {sorted(bad)}')
    names = {f'#f{i}': k for i, k in enumerate(updates)}
    values = {f':v{i}': v for i, v in enumerate(updates.values())}
    sets = ', '.join(f'#f{i} = :v{i}' for i in range(len(updates)))
    table().update_item(
        Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
        UpdateExpression=f'SET guild_id = :gid, {sets}',
        ExpressionAttributeNames=names,
        ExpressionAttributeValues={':gid': str(guild_id), **values},
    )


def _change_players(guild_id, user_id, change, *fields, **condition):
    """ADD a player to the config item's sets named by `fields`, or DELETE them from
    those, and return the config as that leaves it. It changes their own entry and
    not the set as a whole, so two players choosing at once both get their way."""
    changes = ', '.join(f'{field} :u' for field in fields)
    resp = table().update_item(
        Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
        UpdateExpression=f'SET guild_id = :gid {change} {changes}',
        ExpressionAttributeValues={':gid': str(guild_id), ':u': {str(user_id)}},
        ReturnValues='ALL_NEW', **condition)
    return effective_config(resp['Attributes'])


def set_last_call_pings(guild_id, user_id, on):
    """Have the last call ping a player whose streak it names, or name them only."""
    return _change_players(guild_id, user_id, 'DELETE' if on else 'ADD', 'last_call_muted')


def opt_out(guild_id, user_id):
    """Stop counting a player, and have the daily lambda erase what is on record
    about them (erase_player). The two go together: the results they have posted are
    still in the channel, and would be read straight back in."""
    return _change_players(guild_id, user_id, 'ADD', 'opted_out', 'to_erase')


def opt_in(guild_id, user_id):
    """Count a player again, from the day now open. While something of theirs is
    still to be erased this changes nothing, or it would take the new results too."""
    try:
        return _change_players(guild_id, user_id, 'DELETE', 'opted_out',
                               ConditionExpression=~Attr('to_erase').contains(str(user_id)))
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return get_config(guild_id)


def hold_game_choice(guild_id, name, game_key, enabled):
    """Write one game into a guild's per-game setting `name` as an explicit
    choice -- tools/hold_game_default.py's write, ahead of flipping that game's
    default. Conditioned both ways: a guild with no map for the setting follows
    the defaults and must keep following them, and a choice already there (a
    save landing first) is never overwritten. Returns whether it wrote."""
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='SET #m.#k = :v',
            ConditionExpression='attribute_exists(#m) AND attribute_not_exists(#m.#k)',
            ExpressionAttributeNames={'#m': name, '#k': game_key},
            ExpressionAttributeValues={':v': bool(enabled)},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False
    return True


def day_data(day, results, points_by_game, puzzle_numbers, rotation=None, scoring=None):
    """One day's parsed results in the shape fetch_days hands a day back in,
    which is how history.build_day reads one, archived or still open.

    Points are kept per player per game so historical rollups survive future
    scoring-rule changes. rotation is the key list that governed the day, so
    rollups can tell scored results from off-rotation ones; None (feature off,
    stale state, backfilled history) makes it an unrestricted day. scoring is
    the scale the points were given on (a game_parser.SCORING_* value), for the
    same reason; None leaves it unrecorded.
    """
    games = {}
    for game_key, scores in results.items():
        if scores:
            pts = points_by_game.get(game_key, {})
            games[game_key] = {uid: {'score': score, 'points': pts.get(uid, 0)}
                               for uid, score in scores.items()}
    data = {'day': day, 'games': games, 'puzzles': puzzle_numbers}
    if rotation is not None:
        data['rotation'] = sorted(rotation)
    if scoring is not None:
        data['scoring'] = scoring
    return data


def write_day(guild_id, data):
    """Freeze one day (its day_data) as the durable archive item. Returns False,
    and writes nothing, on a no-play day."""
    if not data['games']:
        return False
    players = {uid for scores in data['games'].values() for uid in scores}
    table().put_item(Item={
        'PK': guild_pk(guild_id), 'SK': day_sk(data['day']), 'day': data['day'],
        'player_count': len(players),
        'data': json.dumps({k: v for k, v in data.items() if k != 'day'}, default=str),
    })
    return True


def without_players(data, user_ids):
    """A day (its day_data) as if these players had never played it, so a game
    nobody else played goes too."""
    games = {}
    for game_key, scores in data['games'].items():
        left = {uid: result for uid, result in scores.items() if uid not in user_ids}
        if left:
            games[game_key] = left
    return {**data, 'games': games}


def _put_guarded(item, day, stats):
    """Write an aggregate unless this day is already folded into it."""
    try:
        table().put_item(
            Item=item,
            ConditionExpression='attribute_not_exists(finalized_through) OR finalized_through < :d',
            ExpressionAttributeValues={':d': day},
        )
        stats['updated'] += 1
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        stats['skipped'] += 1


def finalize_day(guild_id, day, results, points_by_game, game_keys, rotation=None):
    """Fold one finalized day into every aggregate. Safe to re-run.

    game_keys is the guild's counted games: games in it with no results get
    their streak-break bookkeeping; games outside it (not counted) are left
    untouched.

    Streaks advance on SCORING, not on posting: a player earns points unless
    their result was a poop, so points_by_game (already passed for the archive)
    is the play signal. A game everybody failed keeps no streak alive -- neither
    its own nor any of its players'. All-time player sets still count everyone
    who posted; participation is a different question from scoring.

    rotation is the day's, as archived: it picks the games whose points count
    toward the day's crown, exactly as they did on the board.
    """
    prev_day = prev_day_str(day)
    stats = {'updated': 0, 'skipped': 0}
    gpk = guild_pk(guild_id)
    existing = query_aggs(gpk)
    scorers = {key: {uid for uid, pts in (points_by_game.get(key) or {}).items()
                     if int(pts) > 0}
               for key in game_keys}

    # Overall server streak: someone scoring in any game keeps it alive.
    agg, _ = _agg_from_item(existing.get(SERVER_AGG_SK))
    advance_streak(agg, day, prev_day, any(scorers.values()))
    if agg['total_plays'] or existing.get(SERVER_AGG_SK):
        _put_guarded(_agg_to_item(gpk, SERVER_AGG_SK, agg, day), day, stats)

    # Per-game server streaks + all-time player sets.
    for game_key in game_keys:
        uids = set(results.get(game_key) or {})
        sk = game_agg_sk(game_key)
        agg, players = _agg_from_item(existing.get(sk))
        if not uids and not existing.get(sk):
            continue   # never played: nothing to record yet
        advance_streak(agg, day, prev_day, bool(scorers[game_key]))
        players |= uids
        extra = {}
        if existing.get(sk) and 'players_30d' in existing[sk]:
            extra['players_30d'] = int(existing[sk]['players_30d'])   # refreshed below
        _put_guarded(_agg_to_item(gpk, sk, agg, day, players=players, extra=extra), day, stats)

    # Per-player-per-game streaks and points. Players who didn't score are left
    # alone on purpose -- the same handling as players who didn't show up at
    # all: best_streak is maintained on the way up and the display layer treats
    # a stale last_played_day as a broken streak, so their next scoring day
    # resets correctly without us touching every known player daily. (A pooped
    # game adds 0 points, so skipping it also costs points_sum nothing.)
    # One batched read for the whole scoring cohort replaces a Query round trip
    # per player: every needed key is exact (the overall aggregate plus one per
    # game the player scored). strict -- a dropped key must fail the run (the
    # next tick retries under the finalized_through guard) rather than be
    # treated as a blank aggregate and reset a real streak.
    scoring_uids = sorted({u for s in scorers.values() for u in s})
    player_keys = []
    for uid in scoring_uids:
        ppk = player_pk(guild_id, uid)
        player_keys.append({'PK': ppk, 'SK': SERVER_AGG_SK})
        player_keys += [{'PK': ppk, 'SK': game_agg_sk(key)}
                        for key in game_keys if uid in scorers[key]]
    theirs_by_key = {(it['PK'], it['SK']): it
                     for it in batch_get(player_keys, strict=True)}

    for uid in scoring_uids:
        ppk = player_pk(guild_id, uid)

        # Overall per-player streak: scoring in any game today keeps it alive.
        # This is the number the scoreboard's points summary shows, so it has to
        # be its own aggregate -- it is not derivable from the per-game ones (a
        # player alternating games has no per-game streak but a long overall one).
        agg, _ = _agg_from_item(theirs_by_key.get((ppk, SERVER_AGG_SK)))
        advance_streak(agg, day, prev_day, True)
        _put_guarded(_agg_to_item(ppk, SERVER_AGG_SK, agg, day), day, stats)

        for game_key in game_keys:
            if uid not in scorers[game_key]:
                continue
            sk = game_agg_sk(game_key)
            item = theirs_by_key.get((ppk, sk))
            agg, _ = _agg_from_item(item)
            advance_streak(agg, day, prev_day, True)
            points = int(points_by_game.get(game_key, {}).get(uid, 0))
            points_sum = int(item.get('points_sum', 0)) if item else 0
            _put_guarded(_agg_to_item(ppk, sk, agg, day,
                                      extra={'points_sum': points_sum + points}), day, stats)

    # The crown: who topped the day's points, and for how many boards running.
    # A guild without the item yet (its aggregates predate it) replays the
    # crown from the archive once, so a reigning champion's first count is
    # their real run rather than 1. Written every day, crowned or not, so the
    # replay never repeats.
    crown_item = existing.get(CROWN_AGG_SK)
    if crown_item:
        holders, folded = _crown_holders(crown_item), crown_item.get('finalized_through')
    else:
        holders = replay_crown(fetch_days(guild_id, '0000-00-00', prev_day), prev_day)
        folded = prev_day
    crown = advance_crown(holders, folded, day,
                          crowned(scored_totals(points_by_game, rotation)))
    _put_guarded(_crown_to_item(gpk, crown, day), day, stats)

    refresh_players_30d(guild_id, day, game_keys)
    set_last_finalized(guild_id, day)
    return stats


def refresh_players_30d(guild_id, day, game_keys):
    """Recompute each game's rolling 30-day distinct-player count.

    Runs daily at finalize for every game with an aggregate item (not just
    today's played games -- the trailing window loses old days for everyone).
    Interactive reads then get the count from the aggregate for free.
    """
    start = day_str(datetime.strptime(day, DAY_FMT) - timedelta(days=29))
    counts = {}
    for d in fetch_days(guild_id, start, day):
        for game_key, scores in d['games'].items():
            counts.setdefault(game_key, set()).update(scores)
    for game_key in game_keys:
        n = len(counts.get(game_key, ()))
        try:
            table().update_item(
                Key={'PK': guild_pk(guild_id), 'SK': game_agg_sk(game_key)},
                UpdateExpression='SET players_30d = :n',
                ConditionExpression='attribute_exists(PK)',   # never create orphans
                ExpressionAttributeValues={':n': n},
            )
        except ClientError as e:
            if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
                raise


def _advance_marker(guild_id, field, day):
    """Monotonically advance a day marker on the guild's config item; a no-op
    for a guild whose config was deleted mid-run."""
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression=f'SET {field} = :d',
            ConditionExpression=f'attribute_exists(SK) AND '
                                f'(attribute_not_exists({field}) OR {field} < :d)',
            ExpressionAttributeValues={':d': day},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def set_last_finalized(guild_id, day):
    """Advance the finalize marker (last day folded into aggregates).

    Diagnostic only: nothing gates on this. Folding is made safe by the
    per-item `finalized_through` guard in _put_guarded(), and the daily post
    gates on last_posted_day -- this is here to answer "how far along is this
    guild?" without reading every aggregate.
    """
    _advance_marker(guild_id, 'last_finalized_day', day)


def set_last_posted(guild_id, day):
    """Advance the post marker (last day whose scoreboard went out for real).
    The hourly daily lambda gates on this, so test posts never touch it."""
    _advance_marker(guild_id, 'last_posted_day', day)


def mark_missing(guild_id):
    """Record the first moment the bot was found to be out of this guild.

    Keeps the earliest sighting, so the mark is a stable answer to "gone since
    when?" rather than a timestamp pushed forward every hour. Never creates an
    item: a guild whose config has already been cleaned up must not come back
    as a config that is nothing but a tombstone.
    """
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='SET missing_since = if_not_exists(missing_since, :t)',
            ConditionExpression='attribute_exists(SK)',
            ExpressionAttributeValues={':t': _now_iso()},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def clear_missing(guild_id):
    """Drop the mark: the bot is in the guild again. Conditioned on the mark
    being there so re-adding a guild costs one write, not one per tick."""
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='REMOVE missing_since',
            ConditionExpression='attribute_exists(missing_since)',
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def mark_board_refused(guild_id):
    """Record that the sticky's channel has been told the board channel
    refuses the bot. True only for the run that set the mark, which is the run that
    posts the note: a double-fired tick can't post it twice. Never creates an
    item, like mark_missing."""
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='SET board_refused_since = :t',
            ConditionExpression=('attribute_exists(SK) AND '
                                 'attribute_not_exists(board_refused_since)'),
            ExpressionAttributeValues={':t': _now_iso()},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False
    return True


def clear_board_refused(guild_id):
    """Drop the mark: a post went through in the board channel again, or the
    note about it never went out, so the next refusal gets a note of its own.
    Conditioned on the mark being there, like clear_missing."""
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='REMOVE board_refused_since',
            ConditionExpression='attribute_exists(board_refused_since)',
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def swap_kept_message(guild_id, field, was, now):
    """Record `now` as the message a picture channel's picture is in (None for
    none any more), in place of `was`, what the caller's config said. False when
    another run has recorded one since, so a double-fired tick that posted a
    second message knows to take it back down. field is one of KEPT_MESSAGES'."""
    values = {name: message for name, message in ((':was', was), (':now', now)) if message}
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression=f'SET {field} = :now' if now else f'REMOVE {field}',
            ConditionExpression=(f'{field} = :was' if was else
                                 f'attribute_exists(SK) AND attribute_not_exists({field})'),
            ExpressionAttributeValues=values,
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise
        return False
    return True


def set_rotation(guild_id, day, game_keys, prev_day=None, prev_games=()):
    """Persist the rotation drawn for `day` (the day it will govern), shifting
    the outgoing pair into the previous slot.

    The caller passes the outgoing day and list straight off the config it
    already read -- DynamoDB update expressions cannot copy one attribute onto
    another. That is safe because this lambda is the only writer and the
    condition below rejects a stale day outright.

    The _advance_marker idiom, extended to carry the lists: monotonic on
    rotation_day, so a double-fired run keeps the first draw and cannot shift a
    good previous slot out from under the board. Test runs never call this --
    rotation state, like last_posted_day, only advances on a real run.
    """
    try:
        table().update_item(
            Key={'PK': GUILDS_PK, 'SK': config_sk(guild_id)},
            UpdateExpression='SET rotation_day = :d, rotation_games = :g, '
                             'rotation_prev_day = :pd, rotation_prev_games = :pg',
            ConditionExpression='attribute_exists(SK) AND '
                                '(attribute_not_exists(rotation_day) OR rotation_day < :d)',
            ExpressionAttributeValues={
                ':d': day, ':g': [str(k) for k in game_keys],
                # No outgoing draw (first ever, or a gap) stores NULL, which
                # reads back as the field default and matches no day.
                ':pd': prev_day or None,
                ':pg': [str(k) for k in prev_games or ()],
            },
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def rebuild_aggregates(guild_id, through_day):
    """Recompute every aggregate from DAY# items (the source of truth).

    Replays played days in order; gaps need no explicit replay because streak
    continuation keys on last_played_day == prev_day. Streaks not alive through
    through_day are then closed out to match what daily updates would have
    recorded. Writes are unconditional overwrites -- don't run concurrently
    with a daily finalize. Returns a summary for display.
    """
    days = fetch_days(guild_id, '0000-00-00', through_day)

    server = blank_agg()
    game_aggs, game_players = {}, {}
    player_aggs, player_points = {}, {}
    player_server = {}

    for d in days:
        day, games = d['day'], d['games']
        prev = prev_day_str(day)
        # Same rule as finalize_day: only a scoring result is a play. The
        # archive froze each player's points, so a replay reaches the identical
        # numbers without re-scoring (and without needing the old game specs).
        scored = {game_key: {uid for uid, rec in scores.items()
                             if int(rec.get('points') or 0) > 0}
                  for game_key, scores in games.items()}
        advance_streak(server, day, prev, any(scored.values()))
        for uid in {u for uids in scored.values() for u in uids}:
            advance_streak(player_server.setdefault(uid, blank_agg()), day, prev, True)
        for game_key, scores in games.items():
            agg = game_aggs.setdefault(game_key, blank_agg())
            advance_streak(agg, day, prev, bool(scored[game_key]))
            game_players.setdefault(game_key, set()).update(scores)
            for uid, rec in scores.items():
                points = int(rec.get('points') or 0)
                if points > 0:
                    pagg = player_aggs.setdefault((uid, game_key), blank_agg())
                    advance_streak(pagg, day, prev, True)
                player_points[(uid, game_key)] = (player_points.get((uid, game_key), 0)
                                                  + points)

    close_out_streak(server, through_day)
    for agg in game_aggs.values():
        close_out_streak(agg, through_day)
    for agg in player_aggs.values():
        close_out_streak(agg, through_day)
    for agg in player_server.values():
        close_out_streak(agg, through_day)
    crown = replay_crown(days, through_day)

    window_start = day_str(datetime.strptime(through_day, DAY_FMT) - timedelta(days=29))
    players_30d = {}
    for d in days:
        if d['day'] >= window_start:
            for game_key, scores in d['games'].items():
                players_30d.setdefault(game_key, set()).update(scores)

    gpk = guild_pk(guild_id)
    with table().batch_writer() as batch:
        batch.put_item(Item=_agg_to_item(gpk, SERVER_AGG_SK, server, through_day))
        batch.put_item(Item=_crown_to_item(gpk, crown, through_day))
        for game_key, agg in game_aggs.items():
            batch.put_item(Item=_agg_to_item(
                gpk, game_agg_sk(game_key), agg, through_day,
                players=game_players[game_key],
                extra={'players_30d': len(players_30d.get(game_key, ()))}))
        for (uid, game_key), agg in player_aggs.items():
            batch.put_item(Item=_agg_to_item(
                player_pk(guild_id, uid), game_agg_sk(game_key), agg, through_day,
                extra={'points_sum': player_points[(uid, game_key)]}))
        for uid, agg in player_server.items():
            batch.put_item(Item=_agg_to_item(
                player_pk(guild_id, uid), SERVER_AGG_SK, agg, through_day))

    return {
        'days': len(days),
        'server': server,
        'crown': crown,
        'games': {k: {'agg': game_aggs[k], 'players': len(game_players[k]),
                      'players_30d': len(players_30d.get(k, ()))}
                  for k in game_aggs},
        'player_aggs': len(player_aggs),
        'players': len(player_server),
    }


# --- The listener's watch -------------------------------------------------------
# One item for the whole bot: the listener on watch (listener_lambda), whose
# passes run, and the newest one to start, which it hands over to. `holds_until`
# is a few looks ahead and keeps being pushed back, so a listener that dies, or
# can't reach Discord, is off watch soon after whether it says so or not.
# `played_at` is what the listener sleeps by.

LISTENER_KEY = {'PK': 'LISTENER', 'SK': 'LISTENER'}


def get_watch():
    """{newest, holder, holds_until, notes, played_at}, or {} before the first
    listener. notes are what the last holder left the one that has it now. Read
    consistently: a listener that has just put itself forward would take an old
    `newest` for one newer than itself."""
    return table().get_item(Key=LISTENER_KEY, ConsistentRead=True).get('Item') or {}


def someone_listening():
    """Whether a listener is on watch, so that messages start the passes."""
    return get_watch().get('holds_until', 0) > time.time()


def join_watch(listener):
    """Put a listener forward as the newest, for the one on watch to see."""
    table().update_item(Key=LISTENER_KEY, UpdateExpression='SET newest = :l',
                        ExpressionAttributeValues={':l': listener})


def keep_watch(listener, seconds):
    """Take the watch, or stay on it, for this much longer. Returns whether nobody
    had it until now, and raises if another listener does."""
    now = int(time.time())
    before = table().update_item(
        Key=LISTENER_KEY,
        UpdateExpression='SET holder = :l, holds_until = :until REMOVE notes',
        ConditionExpression=('attribute_not_exists(holder) OR holder = :l '
                             'OR holds_until <= :now'),
        ExpressionAttributeValues={':l': listener, ':until': now + seconds, ':now': now},
        ReturnValues='ALL_OLD')
    return before.get('Attributes', {}).get('holds_until', 0) <= now


def hand_over_watch(listener, to, notes):
    """Make `to` the holder, with notes to go by. A no-op for a listener that
    fell silent for so long that another has already taken over."""
    try:
        table().update_item(
            Key=LISTENER_KEY,
            UpdateExpression='SET holder = :to, notes = :n',
            ConditionExpression='holder = :l',
            ExpressionAttributeValues={':l': listener, ':to': to, ':n': notes})
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


def record_played(at):
    """Put on record that somebody posted a result at `at`, in seconds since the
    epoch. A no-op when a later one is on record already, whichever server it was
    in."""
    try:
        table().update_item(
            Key=LISTENER_KEY,
            UpdateExpression='SET played_at = :at',
            ConditionExpression='attribute_not_exists(played_at) OR played_at < :at',
            ExpressionAttributeValues={':at': int(at)})
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


# --- Commentary state -----------------------------------------------------------
# One item per guild per day for the commentary (commentary.py), written by BOTH
# passes that post it -- the daily lambda's and the sticky's -- so it is updated,
# never overwritten: the announced ids are a string set the writers ADD to (a
# union, so whoever writes second loses nothing).

COMMENTARY_PREFIX = 'COMMENTARY#'


def commentary_sk(day):
    return f'{COMMENTARY_PREFIX}{day}'


def get_commentary(guild_id, day):
    """{'announced': [ids]} for the day, empty before the first pass -- the
    shape commentary.Tick.state carries."""
    resp = table().get_item(Key={'PK': guild_pk(guild_id), 'SK': commentary_sk(day)})
    item = resp.get('Item') or {}
    return {'announced': sorted(item.get('announced') or ())}


def record_commentary(guild_id, day, announced):
    """Fold one pass's post in: ADD the ids it announced. Nothing to fold is
    a no-op."""
    if not announced:
        return
    table().update_item(Key={'PK': guild_pk(guild_id), 'SK': commentary_sk(day)},
                        UpdateExpression='ADD announced :ids',
                        ExpressionAttributeValues={':ids': {str(i) for i in announced}})


# --- Player profiles --------------------------------------------------------------
# One small item per player per server for facts that are neither a streak nor a
# day: so far, whether the one-time explainer has gone out. Read once per
# deferred live view (a GetItem), written once per player ever.

PROFILE_SK = 'PROFILE'


def get_profile(guild_id, user_id):
    """The player's PROFILE item, or {} for a player who has none yet."""
    resp = table().get_item(Key={'PK': player_pk(guild_id, user_id), 'SK': PROFILE_SK})
    return resp.get('Item') or {}


def mark_welcomed(guild_id, user_id):
    """Record that the explainer has been shown to this player in this server.
    Keeps the first timestamp: /help and the automatic first-click follow-up
    both call this, and only the earliest matters."""
    table().update_item(
        Key={'PK': player_pk(guild_id, user_id), 'SK': PROFILE_SK},
        UpdateExpression='SET welcomed_at = if_not_exists(welcomed_at, :now)',
        ExpressionAttributeValues={':now': _now_iso()},
    )


# --- Suggestions ------------------------------------------------------------------
# A forwarded /suggest is a promise: if the game ships, whoever asked should hear
# about it, in the server they asked from. The dev-channel post can't keep it --
# it is prose for a human, truncated, and names the server rather than always
# carrying its id -- and the interaction log line ages out after 30 days. So the
# submission is kept here too, one small partition like GUILDS, read whole by
# tools/broadcast.py when a game lands.

SUGGESTIONS_PK = 'SUGGESTIONS'


def suggestion_sk(guild_id, user_id, name):
    """One item per person per server per suggested name: asking twice, or a
    test fixture replayed, lands on the item already there rather than stacking
    duplicates. Case and spacing don't make a different suggestion."""
    return f"{guild_id}#{user_id}#{' '.join(str(name).lower().split())}"


def record_suggestion(guild_id, user_id, name, url='', text='', suggested_at=None):
    """Keep one forwarded /suggest. Asking again refreshes the link and the paste
    but keeps the first suggested_at, and leaves thanked_at alone. suggested_at
    is for seeding a suggestion made before suggestions were kept."""
    table().update_item(
        Key={'PK': SUGGESTIONS_PK, 'SK': suggestion_sk(guild_id, user_id, name)},
        UpdateExpression='SET guild_id = :g, user_id = :u, #name = :n, #url = :l, '
                         '#text = :t, suggested_at = if_not_exists(suggested_at, :at)',
        ExpressionAttributeNames={'#name': 'name', '#url': 'url', '#text': 'text'},
        ExpressionAttributeValues={
            ':g': str(guild_id), ':u': str(user_id), ':n': str(name),
            ':l': url or '', ':t': text or '', ':at': suggested_at or _now_iso(),
        },
    )


def suggestions():
    """Every kept suggestion, oldest first -- one small Query, like all_configs."""
    items = _query_all(KeyConditionExpression=Key('PK').eq(SUGGESTIONS_PK))
    return sorted(items, key=lambda it: it.get('suggested_at') or '')


def mark_thanked(sk):
    """Stamp a suggestion as answered, so thanking for the same game again skips
    it. A no-op for an item deleted in the meantime, like _advance_marker."""
    try:
        table().update_item(
            Key={'PK': SUGGESTIONS_PK, 'SK': sk},
            UpdateExpression='SET thanked_at = :t',
            ConditionExpression='attribute_exists(SK)',
            ExpressionAttributeValues={':t': _now_iso()},
        )
    except ClientError as e:
        if e.response['Error']['Code'] != 'ConditionalCheckFailedException':
            raise


# --- Erasing ----------------------------------------------------------------------
# What leaves the table: a player who asks (opt_out), and a server the bot has left
# for good. Both are the daily lambda's to run, being the only writer of days and
# aggregates, so that no fold puts back what has just been taken out. Either can be
# run again after being cut short: what marks it as due is the last thing to go.

def _erase(items):
    """Delete these items. Batched, which is the one way the lambdas' roles let them
    delete anything."""
    with table().batch_writer() as batch:
        for item in items:
            batch.delete_item(Key={'PK': item['PK'], 'SK': item['SK']})


def erase_player(guild_id, user_id):
    """Take a player off one server's record: their own streaks and profile, what they
    suggested from it, and their place in everything they share with others. Only
    their opted_out mark stays, since it is what keeps them off.

    The points everyone else was given stand, as do the server's own streaks. Where
    they came is worked out from who is on the day (history.build_day), so it reads
    as if this player had never been there.
    """
    pk = guild_pk(guild_id)

    def update(sk, expression, **parts):
        table().update_item(Key={'PK': pk, 'SK': sk}, UpdateExpression=expression, **parts)

    _erase(_query_all(KeyConditionExpression=Key('PK').eq(player_pk(guild_id, user_id))))
    _erase(_query_all(KeyConditionExpression=Key('PK').eq(SUGGESTIONS_PK)
                      & Key('SK').begins_with(f'{guild_id}#{user_id}#')))
    for sk, item in query_aggs(pk).items():
        if user_id in (item.get('players') or ()):
            update(sk, 'DELETE players :u', ExpressionAttributeValues={':u': {user_id}})
        if user_id in (item.get('holders') or ()):
            update(sk, 'REMOVE holders.#u', ExpressionAttributeNames={'#u': user_id})
    for item in _query_all(KeyConditionExpression=Key('PK').eq(pk)
                           & Key('SK').begins_with(COMMENTARY_PREFIX)):
        theirs = {event for event in item.get('announced') or () if user_id in event.split(':')}
        if theirs:
            update(item['SK'], 'DELETE announced :ids', ExpressionAttributeValues={':ids': theirs})
    for data in fetch_days(guild_id, '0000-00-00', '9999-12-31'):
        left = without_players(data, {user_id})
        if left != data and not write_day(guild_id, left):
            _erase([{'PK': pk, 'SK': day_sk(data['day'])}])    # nobody else played that day
    _change_players(guild_id, user_id, 'DELETE', 'to_erase', 'last_call_muted')


def erase_guild(guild_id):
    """Delete everything the table holds for one server, its config item last.

    The keys come from a read of the whole table: somebody who has a profile there but
    no result yet is on no list of the server's players. Too dear for a tick, but this
    happens once to a server that has left.
    """
    pk = guild_pk(guild_id)
    _erase(key for key in _read_all(table().scan, ProjectionExpression='PK, SK')
           if key['PK'] == pk or key['PK'].startswith(f'{pk}#')
           or key['PK'] == SUGGESTIONS_PK and key['SK'].startswith(f'{guild_id}#'))
    _erase([{'PK': GUILDS_PK, 'SK': config_sk(guild_id)}])
