"""Shared orchestration above game_parser: session, fetch, parse, dedup."""
import time

import requests
from datetime import timedelta
from collections import defaultdict
from urllib3.util.retry import Retry

import store
from game_parser import (
    compute_puzzle_numbers, build_games, scoring_players, board_heading, game_sort_key,
    make_timestamp_checker, match_message, _avatar_ahash, MAX_TOTAL_COMPONENTS,
    WORDLE_BOT_ID,
)

DISCORD_API_BASE = 'https://discord.com/api/v10'

FLAG_SUPPRESS_EMBEDS         = 1 << 2    # 4
FLAG_EPHEMERAL               = 1 << 6    # 64
FLAG_SUPPRESS_NOTIFICATIONS  = 1 << 12   # 4096
FLAG_IS_COMPONENTS_V2        = 1 << 15   # 32768

# How loudly a commentary post arrives, quietest first (commentary.Trigger.notify,
# carried on the Post and spent by send_commentary). They live here, with the flag
# they map to, because commentary.py imports this module and not the other way
# round -- so both ends share one definition instead of send_commentary matching
# on a string literal it can't see the source of.
#   SILENT  adds FLAG_SUPPRESS_NOTIFICATIONS: lands without a push for anyone.
#   NOTIFY  drops that flag but names nobody: notifies whoever has the channel on
#           All Messages, and nobody else. Discord marks the channel unread either
#           way, so this is the only thing that separates it from SILENT.
#   PING    also lists the render's people in allowed_mentions.
SILENT, NOTIFY, PING = 'silent', 'notify', 'ping'
LOUDNESS = {SILENT: 0, NOTIFY: 1, PING: 2}

# Custom IDs for the sticky's interactive buttons, and the sticky's heading.
# Defined here, in the module both lambdas already import, so the producer
# (sticky_lambda) and the consumers (interaction_lambda) share one source of
# truth instead of duplicating the literal strings and silently drifting apart.
# The Games button's ID is named for the /play list it opens, and stays put
# whatever the label says: it is how a sticky already posted is recognised.
GAMES_BUTTON_CUSTOM_ID = 'sticky_play'
SCORES_BUTTON_CUSTOM_ID = 'sticky_scores'
STICKY_HEADING = "\U0001F47E **Now Playing**"
# The commentary's midday board and last call are Components V2 posts like the
# daily board, and their headings are what tell them apart: is_scoreboard_message
# leaves a post opening with either alone (is_commentary_board), so neither can
# become the sticky's Yesterday link or satisfy the posted-today check.
MIDDAY_TITLE = 'Midday Standings'
LAST_CALL_HEADING = '### ⏰ Last call!'

# The "Play now!" button the Wordle app puts on its daily recap message, and
# only there -- its live-game message (the one whose finished grid the parser
# reads) carries live_game_launch instead. That makes it the one stable,
# wording-independent marker of a recap; is_wordle_recap keys on it.
WORDLE_RECAP_CUSTOM_ID = 'summary_launch'

# Channel types the bot can be pointed at, and the permission bits that gate the
# admin commands. Shared by register_commands.py (which declares them to Discord)
# and interaction_lambda.py (which re-verifies them server-side).
TEXT_CHANNEL_TYPES = (0, 5)   # guild text, announcement
PERM_ADMINISTRATOR = 0x8
PERM_MANAGE_GUILD = 0x20

# What the bot has to hold in every channel it is pointed at (store.CHANNEL_FIELDS):
# each is read for results and posted in -- the board, the sticky and the
# commentary, or in an extra scores channel the replies to results posted
# there. /setup refuses a channel short of these, and the daily lambda names
# what the board channel lacks when it refuses a post.
PERM_VIEW_CHANNEL = 0x400
PERM_SEND_MESSAGES = 0x800
PERM_READ_MESSAGE_HISTORY = 0x10000
CHANNEL_NEEDS = PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_READ_MESSAGE_HISTORY
# Each of those by the name Discord's channel settings give it, in their order.
PERMISSION_NAMES = {
    PERM_VIEW_CHANNEL: 'View Channel',
    PERM_SEND_MESSAGES: 'Send Messages',
    PERM_READ_MESSAGE_HISTORY: 'Read Message History',
}

# Discord payload caps the rendered surfaces have to fit inside. The /setup
# forms that change one setting across every game are menus of one option per
# GameSpec, MAX_SELECT_OPTIONS to a menu, split across menus once GAME_SPECS
# outgrows one (setup_panel) rather than truncated -- a game missing from a
# form couldn't be set at all. /play is a Components V2 message: a line of
# text, the Random row, then the games five to a row, inside V2's
# MAX_TOTAL_COMPONENTS (every row and button counts) -- so it lists
# MAX_PLAY_GAMES, and the On /play form holds a server to that.
MAX_ACTION_ROWS = 5          # top-level rows in a message that isn't Components V2
MAX_BUTTONS_PER_ROW = store.MAX_BUTTONS_PER_ROW   # bounds sticky_games, so it lives there
MAX_SELECT_OPTIONS = 25      # options in one string select
MAX_MESSAGE_LENGTH = 2000    # characters in one message's content
# Games one /play lists: the rows of five that fit beside its text and Random row.
MAX_PLAY_GAMES = MAX_BUTTONS_PER_ROW * ((MAX_TOTAL_COMPONENTS - 3) // (1 + MAX_BUTTONS_PER_ROW))


# (connect, read) seconds applied to every Discord call made through
# make_session. requests has no default timeout, and Discord occasionally stalls
# a connection rather than erroring on it, so an uncapped call waits for the
# caller's own ceiling to fire instead: one sticky run has taken 27s against a
# 30s Lambda timeout, and on an interaction the same stall spends a 3-second
# budget that can't be recovered. Read is generous enough for a 100-message page
# on a slow day and still well inside every caller's limit.
DISCORD_TIMEOUT = (3.05, 10)


class _TimeoutSession(requests.Session):
    """Session that applies DISCORD_TIMEOUT to calls that don't set their own.

    requests only supports a per-call timeout, and the alternative -- passing it
    at every get/post/patch/delete across four modules -- is exactly the kind of
    thing the next call site forgets, silently reverting to no cap at all.
    """

    def request(self, *args, **kwargs):
        kwargs.setdefault('timeout', DISCORD_TIMEOUT)
        return super().request(*args, **kwargs)


def make_session(token, pool_connections=4, pool_maxsize=32):
    s = _TimeoutSession()
    s.headers.update({
        'Authorization': f'Bot {token}',
        'Content-Type': 'application/json',
    })
    # Retry 429s only, honouring Retry-After: a rate-limited call was rejected
    # unprocessed, so replaying it is safe for every method, POST included --
    # where before the guild simply lost that tick. Connection/read failures
    # stay non-retried: a timed-out POST may have landed, and replaying it
    # could double-post. raise_on_status=False keeps the old contract of
    # handing an exhausted 429 back as a response rather than introducing a
    # new exception class at every call site.
    retries = Retry(total=2, connect=0, read=0, other=0, status=2,
                    status_forcelist=[429], allowed_methods=None,
                    backoff_factor=0.5, raise_on_status=False,
                    respect_retry_after_header=True)
    s.mount('https://', requests.adapters.HTTPAdapter(
        pool_connections=pool_connections, pool_maxsize=pool_maxsize,
        max_retries=retries,
    ))
    return s


_guild_id_cache = {}


def get_channel_guild_id(session, channel_id):
    """guild_id owning a channel, or None for a DM.

    REST channel-message payloads omit guild_id (it's gateway-only), so resolve
    it with one GET /channels/{id} and cache for the process lifetime.
    """
    if channel_id not in _guild_id_cache:
        r = session.get(f'{DISCORD_API_BASE}/channels/{channel_id}')
        r.raise_for_status()
        _guild_id_cache[channel_id] = r.json().get('guild_id')
    return _guild_id_cache[channel_id]


def safe_guild_id(session, channel_id):
    """get_channel_guild_id that returns None instead of raising.

    Streak decoration is optional on every surface, so guild resolution must
    never break a caller; None simply renders the streak-less view.
    """
    try:
        return get_channel_guild_id(session, channel_id)
    except Exception:
        return None


def missing_permissions(channel, needs, member, roles):
    """The bits of `needs` that `member` lacks in `channel`, worked out the way
    Discord does from the payloads it hands back (GET /channels/{id},
    /guilds/{id}/members/{user} and /guilds/{id}/roles): the guild-wide
    permissions of @everyone and of the member's roles, where Administrator
    lacks nothing; then the channel's overwrites, @everyone's first, the
    member's roles together, the member's own last.

    Discord also takes every other permission from a member without View
    Channel. That rule is left out on purpose: this is what an admin has to
    grant, all of it at once, not just the first thing in the way.
    """
    guild_id = channel['guild_id']
    role_perms = {r['id']: int(r['permissions']) for r in roles}
    held = role_perms.get(guild_id, 0)   # @everyone's role has the guild's id
    for role_id in member['roles']:
        held |= role_perms.get(role_id, 0)
    if held & PERM_ADMINISTRATOR:
        return 0
    overwrites = {o['id']: (int(o['allow']), int(o['deny']))
                  for o in channel.get('permission_overwrites') or ()}
    role_allow = role_deny = 0
    for role_id in member['roles']:
        allow, deny = overwrites.get(role_id, (0, 0))
        role_allow, role_deny = role_allow | allow, role_deny | deny
    for allow, deny in (overwrites.get(guild_id, (0, 0)), (role_allow, role_deny),
                        overwrites.get(member['user']['id'], (0, 0))):
        held = (held & ~deny) | allow
    return needs & ~held


def bot_standing(session, guild_id, bot_id):
    """(member, roles): the bot's membership in the guild and the guild's roles,
    what missing_permissions weighs a channel's overwrites against. The same
    for every channel in the guild, so a caller checking several reads them
    once. Raises when either read fails, so the caller decides what a check
    that couldn't be made means."""
    guild = f'{DISCORD_API_BASE}/guilds/{guild_id}'
    member = session.get(f'{guild}/members/{bot_id}')
    member.raise_for_status()
    roles = session.get(f'{guild}/roles')
    roles.raise_for_status()
    return member.json(), roles.json()


def bot_missing_permissions(session, channel, needs, bot_id):
    """missing_permissions for the bot in `channel` (a GET /channels payload),
    with its standing read for the purpose."""
    return missing_permissions(channel, needs,
                               *bot_standing(session, channel['guild_id'], bot_id))


def listing(items, conjunction='and'):
    """'a', 'a and b', 'a, b and c' -- or 'a, b or c'."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {conjunction} {items[-1]}"


def permission_names(bits):
    """The named permissions in `bits` (PERMISSION_NAMES), in Discord's order."""
    return [name for bit, name in PERMISSION_NAMES.items() if bits & bit]


def permission_list(bits):
    """Those names as a phrase for a message: '**View Channel** and **Send Messages**'."""
    return listing([f'**{name}**' for name in permission_names(bits)])


# Guild aggregates change once a day (store.finalize_day), yet gather_streaks
# runs every minute per sticky guild and on every button click, so the
# partition Query is cached briefly. Safe across the daily finalize because
# store.display_streak folds the "played on ref_date" flag in at render time
# (see the docstring below) -- both sides of the fold display the same
# numbers; the only lag is cosmetic (players_30d), bounded by the TTL.
# One partition Query is now the whole read: the per-player fan-out that used
# to ride along went with the personal streaks, to /stats.
# finalize_day itself reads through store.query_aggs directly and never sees
# this cache.
AGGS_TTL_SECONDS = 300
_aggs_cache = {}   # guild_pk -> (expires, {SK: item})


def guild_aggs(guild_id):
    """The guild's whole AGG# partition as {SK: item}, cached AGGS_TTL_SECONDS.
    The parse's game order, the board's streak bundle and the commentary's
    player roster all read it, so one Query per pass serves them all."""
    gpk = store.guild_pk(guild_id)
    cached = _aggs_cache.get(gpk)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    aggs = store.query_aggs(gpk)
    _aggs_cache[gpk] = (time.monotonic() + AGGS_TTL_SECONDS, aggs)
    return aggs


def forget_aggs(guild_id):
    """Drop the guild's cached partition: the daily fold has just rewritten it,
    and the board it posts next has to show the streaks that fold produced."""
    _aggs_cache.pop(store.guild_pk(guild_id), None)


def player_aggs_loader(guild_id):
    """The per-player reader a commentary Tick takes: callable(uid) -> that
    player's aggregate partition as {SK: item}, or {} when the read fails, so
    a store problem costs a line rather than the pass. Memoized, and built
    once per pass, so each player is read at most once and only when a
    trigger asks (the last call, the streak milestones)."""
    cache = {}

    def load(uid):
        if uid not in cache:
            try:
                cache[uid] = store.query_aggs(store.player_pk(guild_id, uid))
            except Exception as e:
                print(f'commentary: player read failed for {uid} -- {type(e).__name__}: {e}')
                cache[uid] = {}
        return cache[uid]
    return load


def gather_streaks(guild_id, ref_date, results, games, minimum_players=1):
    """Display-ready SERVER streak numbers for one render, or None when the
    store can't serve them (no guild, IAM grant not applied yet, outage) --
    callers render streak-less, so store problems never break a view.

    Server-wide only, on purpose: every number here belongs to the guild, not
    to a player, so the fire emoji means the same thing on every surface that
    spends this bundle. A player's own streaks are a personal view (/stats, via
    gather_player_stats below), which reads that one player's partition rather
    than fanning out across everyone who scored.

    Takes the built `games` (not just their keys) because streak eligibility is
    scoring, not merely posting: game_parser.scoring_players() needs each game's
    metric to tell a scoring result from a poop. That is the same rule
    store.finalize_day() folds, so the two never disagree.

    Works identically on both sides of the daily finalize because
    store.display_streak() folds the "played on ref_date" flag in itself:
    a live view (aggregates through yesterday) and a just-finalized view
    (ref_date already folded) produce the same numbers, so every surface
    (daily post, Scores, /play, sticky) shares this one path.

    Bundle (plain ints/strings, JSON-safe):
      server        server-wide streak to show (points scored in ANY game that
                    day); the board's heading line and the sticky's flair
      games         {game_key: streak to show}
      broken        {game_key: streak that ended on ref_date}
      players_30d   {game_key: rolling 30-day distinct-player count, as of the
                    last finalize (store.refresh_players_30d); 0 for a game
                    whose aggregate predates the field or has never been played}
      players_total {game_key: all-time distinct-player count}
    """
    if not guild_id:
        return None
    try:
        day = store.day_str(ref_date)
        game_keys = [g.key for g in games]
        # Poop scores earn 0 points and keep nothing alive; everything below
        # keys off who scored, never off who merely posted.
        scorers = scoring_players(results, games, minimum_players)
        aggs = guild_aggs(guild_id)
        game_items = {store.game_key_from_sk(sk): item for sk, item in aggs.items()
                      if sk.startswith(store.GAME_AGG_PREFIX)}

        bundle = {'games': {}, 'broken': {}, 'players_30d': {},
                  'players_total': {},
                  'server': store.display_streak(
                      aggs.get(store.SERVER_AGG_SK), day,
                      any(scorers.values()))}
        for key in game_keys:
            item = game_items.get(key)
            bundle['games'][key] = store.display_streak(item, day, bool(scorers.get(key)))
            ended = store.broken_streak_on(item, day)
            if ended:
                bundle['broken'][key] = ended
            # int(): DynamoDB hands numbers back as Decimal, and the bundle is
            # documented (and deferred-invoke serialized) as JSON-safe.
            bundle['players_30d'][key] = int((item or {}).get('players_30d') or 0)
            bundle['players_total'][key] = len((item or {}).get('players') or ())
        return bundle
    except Exception as e:
        print(f'store: streak read failed, rendering without streaks -- '
              f'{type(e).__name__}: {e}')
        return None


def gather_player_stats(guild_id, user_id, ref_date, results, games,
                        minimum_players=1):
    """One player's own aggregates, display-ready, or None when the store
    can't serve them -- /stats then says so rather than showing a blank slate.

    The personal counterpart to gather_streaks: that one is server numbers for
    a board everyone reads, this one is a single player's for a reply only they
    see. One Query on their own partition covers every game they have ever
    played, so the cost is flat in the size of the server.

    `results` is today's live parse, which decides the same "played on
    ref_date" flag gather_streaks folds -- so a streak kept alive an hour ago
    reads as extended here, exactly as it would on the board.

    Unlike the board, nothing here is gated on STREAK_MIN: the board shows what
    is worth announcing to a server, /stats shows a player their real numbers,
    and a streak of one is a real number.

    Bundle (plain ints/strings, JSON-safe):
      overall   {'current','best','plays','played_today'} across all games
      games     {game_key: the same four} -- games with stored history only,
                so a game the player has never touched is simply absent
    """
    if not guild_id or not user_id:
        return None
    try:
        day = store.day_str(ref_date)
        scorers = scoring_players(results, games, minimum_players)
        items = store.query_aggs(store.player_pk(guild_id, user_id))

        def entry(item, played):
            return {'current': store.display_streak(item, day, played),
                    # A best that predates today can be beaten by today: the
                    # stored number is only current through the last finalize.
                    'best': max(int((item or {}).get('best_streak') or 0),
                                store.display_streak(item, day, played)),
                    'plays': int((item or {}).get('total_plays') or 0) + int(played),
                    'played_today': played}

        played_any = any(user_id in s for s in scorers.values())
        bundle = {'overall': entry(items.get(store.SERVER_AGG_SK), played_any),
                  'games': {}}
        for sk, item in items.items():
            if not sk.startswith(store.GAME_AGG_PREFIX):
                continue
            key = store.game_key_from_sk(sk)
            bundle['games'][key] = entry(item, user_id in scorers.get(key, ()))
        # A game played for the first time today has no stored aggregate yet,
        # so the Query above can't see it -- but its streak is 1 and the player
        # would rightly wonder where it went.
        for key, uids in scorers.items():
            if user_id in uids and key not in bundle['games']:
                bundle['games'][key] = entry(None, True)
        return bundle
    except Exception as e:
        print(f'store: player stats read failed -- {type(e).__name__}: {e}')
        return None


# Discord message ids are snowflakes, led by the milliseconds since Discord's
# epoch (shifted left 22 bits), so an id can be compared with a moment.
DISCORD_EPOCH_MS = 1420070400000

# How far before a day opens the read of its results begins. Most games match a
# result on its puzzle number rather than on when it was posted, and a puzzle
# comes out at midnight where its player is, up to a day ahead of the server's
# clock, so a result for the day can be posted before the day opens.
READ_LEAD = timedelta(days=1)

# The most one channel gives a day's read: ten pages, many times what the
# busiest channel the bot reads sees in that span. The read pages back from the
# newest message, so one that reaches the cap loses its oldest, never its newest.
DAY_READ_CAP = 1000


def snowflake_at(moment):
    """The smallest id a message posted at `moment` (aware) can have: every
    message posted later has a greater one."""
    return (int(moment.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22


def fetch_messages(session, channel_id, limit=100, since=None):
    """Up to `limit` messages from a channel, newest first -- and given `since`
    (an aware datetime), only those posted after it.

    One loop covering every page including the first. The first page used to be
    fetched ahead of the loop, so an *empty* channel fell straight into the
    pagination step and died on messages[-1] with an IndexError. That is the
    state every freshly created channel is in, and for the sticky it deadlocks:
    the sticky is the thing that would have put the first message there.

    A short page means the channel is exhausted -- Discord returns fewer
    messages than asked only when there is no more history -- so stop instead
    of spending a round trip per run rediscovering the end of a small channel.
    A page that reaches back past `since` is the last one too: every page
    behind it is older still.
    """
    after = snowflake_at(since) if since else 0
    messages = []
    while len(messages) < limit:
        page_size = min(limit - len(messages), 100)
        url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages?limit={page_size}'
        if messages:
            url += f'&before={messages[-1]["id"]}'
        r = session.get(url)
        r.raise_for_status()
        page = r.json()
        if not isinstance(page, list) or not page:
            break
        newer = [m for m in page if int(m['id']) > after]
        messages += newer
        if len(newer) < page_size:
            break
    return messages


def fetch_channels(session, channel_ids, limit=100, since=None):
    """{channel_id: its fetch_messages} for each of channel_ids
    (store.input_channels).

    A channel Discord refuses or no longer has (403, 404) is left out, with a
    log line, rather than raised: a scores channel an admin has since locked or
    deleted must not cost every other channel its results, the board its post
    or the sticky its pass. Any other failure raises, as fetch_messages does,
    so a transient one fails the run whole and the next tick retries it.
    """
    by_channel = {}
    for channel_id in channel_ids:
        try:
            by_channel[channel_id] = fetch_messages(session, channel_id, limit=limit,
                                                    since=since)
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in (403, 404):
                raise
            print(f'channel {channel_id}: not read, Discord answered {e.response.status_code}')
    return by_channel


def fetch_day(session, channel_ids, ref_date, tz, hours_after_midnight):
    """fetch_channels for ref_date's results: each channel's messages from
    READ_LEAD before the day opens up to now, since a result posted late counts
    too, and at most DAY_READ_CAP of them. Reading back to a moment rather
    than a count is what reads a busy channel and a quiet one each exactly as
    far back as the day needs."""
    opens = ref_date.replace(hour=hours_after_midnight, tzinfo=tz)
    by_channel = fetch_channels(session, channel_ids, limit=DAY_READ_CAP,
                                since=opens - READ_LEAD)
    for channel_id, messages in by_channel.items():
        if len(messages) >= DAY_READ_CAP:
            print(f'channel {channel_id}: read stopped at {DAY_READ_CAP} messages')
    return by_channel


def merged(by_channel):
    """Every channel's messages as one list, newest first: the order a single
    channel's fetch hands back, which the parse relies on to keep a player's
    earliest result in a game wherever they posted it. Message ids are
    snowflakes, ordered by when they were sent whatever the channel."""
    return sorted((m for msgs in by_channel.values() for m in msgs),
                  key=lambda m: int(m['id']), reverse=True)


# Discord's page size for the bot's own guild list. A bot past one page is
# years away, but paging wrong would report every guild after the 200th as
# missing -- and the caller disarms what it cannot find.
BOT_GUILD_PAGE = 200


def fetch_bot_guild_ids(session):
    """Every guild id the bot is currently a member of.

    One call answers for guilds that never post and guilds that post hourly
    alike, which is what makes it the right membership signal: a per-guild
    error cannot tell "the bot was kicked" from "the channel was deleted" or
    "someone changed the permissions", and only the first of those means the
    server is really gone.

    An empty set means Discord said so; a failed request raises, and neither
    is the caller's cue to act on its own (see reconcile_membership).
    """
    ids = set()
    after = None
    while True:
        url = f'{DISCORD_API_BASE}/users/@me/guilds?limit={BOT_GUILD_PAGE}'
        if after:
            url += f'&after={after}'
        r = session.get(url)
        r.raise_for_status()
        page = r.json()
        if not page:
            break
        ids.update(g['id'] for g in page if g.get('id'))
        if len(page) < BOT_GUILD_PAGE:
            break
        after = page[-1]['id']
    return ids


def reference_date(now, tz, hours_after_midnight, days_back=0):
    """TZ-naive midnight-aligned scoreboard date.

    Walks back through the HOURS_AFTER_MIDNIGHT cutoff before applying
    days_back, so a call at 02:00 in TIMEZONE with days_back=0 still reports
    the previous calendar day (the active scoring window hasn't closed).
    """
    aware = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    if aware.hour < hours_after_midnight:
        aware -= timedelta(days=1)
    aware -= timedelta(days=days_back)
    return aware.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)


def by_participation(guild_id, ref_date, games):
    """`games` most-played first: the order a server's parse tries each message
    against them. It is the board's own order (game_sort_key) less its first
    tier, today's count, which is what the parse is about to produce -- so the
    server streak, then the players in the last 30 days, then all-time, then
    the title. A store that can't be read leaves the title to order them.
    """
    standing = gather_streaks(guild_id, ref_date, {}, games)
    return sorted(games, key=lambda g: game_sort_key(g, {}, standing))


def parse_results(messages, ref_date, tz, hours_after_midnight, time_window_hours,
                  *, keys, guild_id=None, avatar_hashes=None, posts=None):
    """Parse one day's results out of `messages`: (results, puzzle_numbers).

    keys are the guild's counted games (store.counted_games), tried against
    each message in the guild's own play order (by_participation).

    posts, when given, is filled with (msg, game_key, user_id, score) for every
    result matched, newest first as fetched: who posted what, where and when,
    which the commentary's tick reads (commentary.make_tick).
    """
    puzzle_numbers = compute_puzzle_numbers(ref_date)
    games = by_participation(guild_id, ref_date, build_games(puzzle_numbers, keys))
    checker = make_timestamp_checker(ref_date, tz, hours_after_midnight, time_window_hours)
    results = defaultdict(dict)
    for msg in messages:
        for game_key, score, metadata, uid_override in match_message(
                msg, games, checker, avatar_hashes=avatar_hashes):
            user_id = (uid_override
                       or msg.get('interaction_metadata', {}).get('user', {}).get('id')
                       or msg['author']['id'])
            results[game_key][user_id] = score
            puzzle_numbers.update(metadata)
            if posts is not None:
                posts.append((msg, game_key, user_id, score))
    return results, puzzle_numbers


def build_avatar_pool(session, messages, checker, guild_id=None):
    """{user_id: (avatar hash, ...)} for attributing multi-player Wordle grids.

    Built only when the window actually holds a multi-player image, since it
    costs a CDN round trip per candidate user (plus a member lookup when
    guild_id is known). That guard is an in-memory scan of messages the caller
    already fetched, so a channel the Wordle bot doesn't post in pays nothing
    for this call. Each user can carry more than one hash -- see
    _user_avatar_hashes for why -- and _match_avatar scores them by their
    closest one.

    guild_id is optional so a caller that can't resolve it still gets the
    global-avatar pool rather than nothing.
    """
    if not _has_multiplayer_wordle(messages, checker):
        return {}
    uid_to_avatar = _extract_user_avatars(messages)
    if not uid_to_avatar:
        return {}
    # Whole-guild server avatars in one read, before the per-user hashing.
    server_avatars = _guild_server_avatars(session, guild_id)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    pool = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        futures = {
            ex.submit(_user_avatar_hashes, session, guild_id, uid, avatar,
                      server_avatars.get(uid)): uid
            for uid, avatar in uid_to_avatar.items()
        }
        for fut in as_completed(futures):
            uid = futures[fut]
            hashes = fut.result()
            if hashes:
                pool[uid] = hashes
    return pool


def is_scoreboard_message(msg, bot_id=None):
    """True for posted scoreboards (v2 components flag set).

    Daily uses this for double-fire dedup. The sticky's posts don't set the
    v2 flag, so they don't get confused with prior scoreboards.

    bot_id narrows the match to this bot's own boards, the same way
    is_sticky_message does. The pin pruner needs that stricter test because it
    unpins what it matches: another app's v2 post in the channel must not
    qualify. The dedup callers pass nothing and keep the flag-only behaviour --
    a board is a board there, whoever posted it.
    """
    flags = msg.get('flags') or 0
    if not flags & FLAG_IS_COMPONENTS_V2:
        return False
    if is_commentary_board(msg):
        return False
    if bot_id:
        return (msg.get('author') or {}).get('id') == str(bot_id)
    return True


def send_commentary(session, channel_id, post):
    """Post one commentary.Post. A board goes out as Components V2, everything
    else as content plus its button rows. How loudly it lands is the post's own
    `notify` (commentary.Trigger.notify), not a guess from its mentions: only
    SILENT adds the suppress-notifications flag, so a NOTIFY kind reaches
    whoever has the channel on All Messages without naming anyone. Only the
    users the post lists as mentions are notified (a PING kind); every other
    mention renders as text. A post that answers a message (reply_to) goes out
    as a reply to it, and the reply alone pings nobody (replied_user is off):
    its author hears it by the post's level like everyone else, a level that
    is never SILENT for a reply (commentary.loudest). Shared by both
    passes that post commentary (the daily lambda's hour, the sticky's
    minute). Returns the message."""
    flags = FLAG_IS_COMPONENTS_V2 if post.board else FLAG_SUPPRESS_EMBEDS
    if post.notify == SILENT:
        flags |= FLAG_SUPPRESS_NOTIFICATIONS
    payload = {'flags': flags,
               'allowed_mentions': {'parse': [], 'replied_user': False,
                                    'users': [str(u) for u in post.mentions][:100]}}
    if post.board:
        payload['components'] = post.components
    else:
        payload['content'] = post.content
        if post.components:
            payload['components'] = post.components
    if post.reply_to:
        # A result deleted before this lands costs the post its reply, not
        # the post: left on, Discord would refuse the whole message.
        payload['message_reference'] = {'message_id': post.reply_to,
                                        'fail_if_not_exists': False}
    response = session.post(f'{DISCORD_API_BASE}/channels/{channel_id}/messages', json=payload)
    response.raise_for_status()
    return response.json()


def _first_text(msg):
    """Content of the first Text Display in a Components V2 message, top level
    or one container deep -- where every board keeps its heading."""
    for comp in msg.get('components') or []:
        for child in [comp] + list(comp.get('components') or []):
            if child.get('type') == 10:
                return child.get('content') or ''
    return ''


def is_commentary_board(msg):
    """True for a Components V2 post of the commentary's own, the midday
    standings or the last call, told from the daily board by its heading
    (game_parser.board_heading with MIDDAY_TITLE, or LAST_CALL_HEADING)."""
    if not (msg.get('flags') or 0) & FLAG_IS_COMPONENTS_V2:
        return False
    return _first_text(msg).startswith((board_heading(MIDDAY_TITLE), LAST_CALL_HEADING))


def is_sticky_message(msg, bot_id=None):
    """True for one of the bot's own sticky posts.

    Matched by the sticky's intrinsic Games button (custom_id), with the
    "Now Playing" heading as a fallback for a sticky somehow posted without its
    buttons. This is deliberately precise: a looser "any non-scoreboard bot
    message" test also matches the daily scoreboard and any unrelated bot post
    (e.g. leftovers from older code versions).

    Every caller deletes what it matches -- sticky_lambda collapsing duplicates
    back to one, /setup switching it off clearing the channel -- so both go through
    this single definition rather than each carrying its own idea of what a
    sticky looks like.
    """
    author = msg.get('author') or {}
    if bot_id:
        if author.get('id') != str(bot_id):
            return False
    elif not author.get('bot'):
        return False
    for row in (msg.get('components') or []):
        for c in row.get('components', []):
            if c.get('custom_id') == GAMES_BUTTON_CUSTOM_ID:
                return True
    return (msg.get('content') or '').startswith(STICKY_HEADING)


def is_wordle_recap(msg):
    """True for the Wordle app's once-a-day recap of the previous day's play.

    Posted when the first member opens the game each day: "**Your group is on
    a N day streak!** Here are yesterday's results ..." with a grid image, or
    the no-winners "Nobody got yesterday's Wordle..." line -- every variant
    pinging the members it names. This bot never reads it: the daily board and
    streak flair already cover yesterday, and parse_wordle_attachment skips
    the recap's "solved games" image by design. Guilds that find it redundant
    can have the sticky pass delete it (the delete_wordle_recap setting).

    Matched by the recap's own launch button, the same way is_sticky_message
    keys on the sticky's Games button: precise across every wording variant,
    and it can never match the live-game message scores are parsed from,
    which carries a different custom_id.
    """
    if (msg.get('author') or {}).get('id') != WORDLE_BOT_ID:
        return False
    return any(c.get('custom_id') == WORDLE_RECAP_CUSTOM_ID
               for row in (msg.get('components') or [])
               for c in row.get('components', []))


def _extract_user_avatars(messages):
    """{user_id: global avatar id or None} for everyone seen in the window.

    Users with no global avatar are kept with a None value rather than dropped:
    they may still have a server-profile avatar, which is the picture the
    Wordle image actually renders. _user_avatar_hashes resolves that, and
    anyone who ends up with no usable picture falls out of the pool there.
    """
    out = {}
    for m in messages:
        candidates = [m.get('author')]
        iu = m.get('interaction_metadata', {})
        if iu:
            candidates.append(iu.get('user'))
        for src in candidates:
            if not src:
                continue
            uid = src.get('id')
            if not uid:
                continue
            # First sighting wins, but a later one carrying an avatar upgrades
            # an entry we first saw without one.
            if out.get(uid) is None:
                out[uid] = src.get('avatar')
    return out


def build_name_map(messages):
    """{user_id: display name} for everyone seen in the window.

    Feeds the scoreboard's podium_only reduction, which swaps a 21-character
    `<@id>` for a plain name once the board is over Discord's text budget.
    Built from messages the caller already fetched, so it adds no API call and
    no latency: a player only has a score because they posted the message that
    produced it, so everyone the reduction can reach is already in here.

    Prefers the guild nickname, then the global display name, then the
    username -- the order Discord itself renders a member in. Messages arrive
    newest-first and the first sighting wins, so a rename shows up immediately.
    """
    names = {}
    for m in messages:
        sources = [(m.get('author'), (m.get('member') or {}).get('nick'))]
        iu = m.get('interaction_metadata', {})
        if iu:
            sources.append((iu.get('user'), None))
        for src, nick in sources:
            if not src or not src.get('id'):
                continue
            name = nick or src.get('global_name') or src.get('username')
            if name:
                names.setdefault(src['id'], name)
    return names


def _has_multiplayer_wordle(messages, checker):
    for m in messages:
        if m.get('author', {}).get('id') != WORDLE_BOT_ID:
            continue
        if not checker(m['timestamp']):
            continue
        for att in (m.get('attachments') or []):
            if 'finished games' in att.get('description', ''):
                return True
    return False


# Keyed by the full avatar URL, which embeds Discord's own content hash for the
# picture. A member who changes their avatar therefore gets a new key and is
# re-hashed on sight, while the old entry simply goes unused -- so this never
# needs to expire and never serves a stale picture. Survives across calls
# within a warm process.
_avatar_hash_cache = {}   # avatar url -> hash


def _download_avatar_hash(session, url):
    if url in _avatar_hash_cache:
        return _avatar_hash_cache[url]
    from PIL import Image
    import io
    try:
        r = session.get(url, timeout=3)
        r.raise_for_status()
        img = Image.open(io.BytesIO(r.content)).convert('RGB')
        h = _avatar_ahash(img)
        _avatar_hash_cache[url] = h
        return h
    except Exception:
        return None


# One request per 1000 members, via the Server Members Intent. This replaced a
# per-user fan-out at GET /guilds/{id}/members/{id}, whose 5-requests-per-second
# bucket 429d most of a pool built flat-out -- and did it silently, since a
# dropped lookup just falls back to the global avatar and looks exactly like
# having no server avatar at all.
GUILD_MEMBER_PAGE = 1000
MAX_MEMBER_PAGES = 10    # 10k members; past that we degrade to global avatars

# Server avatars are re-read rather than pinned to a member, so a player who
# changes their picture is picked up on the next refresh at no extra cost. The
# window bounds how long they can go unattributed while still absorbing the
# ~900 sticky runs a day that all share one image.
_SERVER_AVATAR_TTL = 900   # seconds
_SERVER_AVATAR_RETRY = 60  # after a failed read, retry sooner than a good one
_server_avatar_cache = {}  # guild_id -> (expires_at, {uid: server avatar id})


def _fetch_server_avatars(session, guild_id):
    """{uid: server avatar id} for every member of the guild that has one.

    Members without one are simply absent, and so are all of them if the guild
    is bigger than this will page through -- both leave the caller on the
    global avatar, which is the pre-existing behaviour rather than a failure.
    """
    out = {}
    after = None
    for _ in range(MAX_MEMBER_PAGES):
        url = f'{DISCORD_API_BASE}/guilds/{guild_id}/members?limit={GUILD_MEMBER_PAGE}'
        if after:
            url += f'&after={after}'
        r = session.get(url)
        r.raise_for_status()
        page = r.json()
        if not page:
            break
        for m in page:
            if m.get('avatar') and m.get('user', {}).get('id'):
                out[m['user']['id']] = m['avatar']
        if len(page) < GUILD_MEMBER_PAGE:
            break
        after = page[-1]['user']['id']
    return out


def _guild_server_avatars(session, guild_id):
    """_fetch_server_avatars behind a short per-process TTL.

    A failed read keeps serving the previous answer (or none) and retries on a
    shorter clock, so losing the intent or a transient 5xx costs attribution
    for one window instead of hardening into "nobody has a server avatar".
    """
    if not guild_id:
        return {}
    cached = _server_avatar_cache.get(guild_id)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    try:
        avatars, ttl = _fetch_server_avatars(session, guild_id), _SERVER_AVATAR_TTL
    except Exception as e:
        print(f'avatar pool: server-avatar read failed, using global avatars -- '
              f'{type(e).__name__}: {e}')
        avatars, ttl = (cached[1] if cached else {}), _SERVER_AVATAR_RETRY
    _server_avatar_cache[guild_id] = (time.monotonic() + ttl, avatars)
    return avatars


def _user_avatar_hashes(session, guild_id, uid, global_avatar, server_avatar):
    """Hashes of every picture the Wordle image might render this user with.

    Discord shows a member's *server* avatar everywhere inside that guild, and
    the Wordle bot's preview is no exception -- so for anyone who has set one,
    the global avatar we harvest from the channel is simply the wrong picture
    and their grid goes unattributed (observed at 37 bits against an 18-bit
    ceiling, where the server avatar landed at 3). Both are hashed rather than
    just the server one, because most members have never set a server avatar
    and older images predate whatever they have set since.
    """
    urls = []
    if guild_id and server_avatar:
        urls.append(f'https://cdn.discordapp.com/guilds/{guild_id}/users/{uid}'
                    f'/avatars/{server_avatar}.png?size=64')
    if global_avatar:
        urls.append(f'https://cdn.discordapp.com/avatars/{uid}/{global_avatar}.png?size=64')
    return tuple(h for h in (_download_avatar_hash(session, u) for u in urls)
                 if h is not None)
