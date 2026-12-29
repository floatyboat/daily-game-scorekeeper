import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo
from collections import defaultdict

from game_parser import (
    top_game_buttons, shown_streak, performance_tier, place_at_post, result_reactions,
    CHAMPION_EMOJI, WORDLE_BOT_ID,
)
from scoreboard import (
    DISCORD_API_BASE, FLAG_SUPPRESS_EMBEDS, FLAG_SUPPRESS_NOTIFICATIONS,
    make_session, fetch_messages, fetch_day, merged, reference_date,
    is_scoreboard_message, is_sticky_message, is_wordle_recap, safe_guild_id,
    guild_aggs, send_commentary,
    GAMES_BUTTON_CUSTOM_ID, SCORES_BUTTON_CUSTOM_ID, STICKY_HEADING,
)
import commentary
from pictures import keep_posted, live_scores, post_silently, settle
from server_day import read_day
import store

# Global bot identity only -- per-server settings come from each guild's
# config item (see store.CONFIG_DEFAULTS), managed by /setup.
DISCORD_BOT_ID = os.getenv('DISCORD_BOT_ID') or 0
DISCORD_BOT_TOKEN = os.getenv('DISCORD_BOT_TOKEN')

_session = make_session(DISCORD_BOT_TOKEN)


def build_sticky_components(yesterday_url=None, game_buttons=()):
    """The sticky's rows: today's games, then the action row.

    game_buttons are the games the sticky advertises (sticky_row_games) -- the
    day's rotation, or the most-played of the roster where none narrows it --
    and they sit ABOVE the action row, directly under the heading, because they
    are what the sticky is for; Games and Scores are the chrome around them.
    Empty -- sticky_games is 0 (the default), or the guild has no games enabled
    -- just drops the row; Discord rejects an action row with no components.

    There is no More button: these games plus the list behind Games are the
    whole roster, so a second list button could only re-list what is on screen.
    There is no How it works button either: the explainer reaches a newcomer on
    its own, as the follow-up under their first live view, so the sticky spends
    its width on the games instead of a door nobody needs twice. Neither custom
    ID is routed any more: the sticky reposts whenever its buttons change, so
    a stale row is soon gone.
    """
    buttons = [
        {'type': 2, 'style': 1, 'label': 'Games', 'custom_id': GAMES_BUTTON_CUSTOM_ID},
        {'type': 2, 'style': 2, 'label': 'Scores', 'custom_id': SCORES_BUTTON_CUSTOM_ID},
    ]
    if yesterday_url:
        buttons.append({'type': 2, 'style': 5, 'label': 'Yesterday', 'url': yesterday_url})
    rows = []
    if game_buttons:
        rows.append({'type': 1, 'components': list(game_buttons)})
    rows.append({'type': 1, 'components': buttons})
    return rows


def send_sticky(channel_id, content, components):
    payload = {
        'content': content,
        'components': components,
        'flags': FLAG_SUPPRESS_NOTIFICATIONS,
        'allowed_mentions': {'parse': []},
    }
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages'
    r = _session.post(url, json=payload)
    r.raise_for_status()
    return r.json()


def delete_message(channel_id, message_id):
    """Delete one message, reporting whether it is actually gone.

    A 404 counts as gone -- a concurrent run got there first -- while a
    failure (most likely missing MANAGE_MESSAGES on a message the bot didn't
    author) reports False so callers can keep treating the message as live.
    """
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages/{message_id}'
    r = _session.delete(url)
    return r.ok or r.status_code == 404


def suppress_embeds(message):
    """Strip URL previews on a matched game-score message, in whichever scores
    channel it was posted.

    Which results to strip is strip_previews' call; this is the mechanism.
    No-op when the message has no embeds or already has the flag set. Requires
    MANAGE_MESSAGES for messages the bot didn't author; failures are swallowed
    so a missing perm or since-deleted message doesn't kill the run.
    """
    if not message.get('embeds'):
        return False
    flags = message.get('flags') or 0
    if flags & FLAG_SUPPRESS_EMBEDS:
        return False
    url = f'{DISCORD_API_BASE}/channels/{message["channel_id"]}/messages/{message["id"]}'
    r = _session.patch(url, json={'flags': flags | FLAG_SUPPRESS_EMBEDS})
    return r.ok


def strip_previews(posts, games, keep_first):
    """Strip the link previews off the day's results in `games`, the ones the
    server has Strip link previews on for. Returns how many went.

    posts is every scoreboard.Posted the pass matched, newest first as fetched.
    With keep_first (the server's Keep the day's first preview), each game's
    earliest result, in whichever scores channel, is left as it was posted.
    That is the earliest of them all, not of those still showing a preview, so
    stripping the rest never makes a later one the first.
    """
    # Once a message: a Wordle app grid lists several players.
    posts = {post.msg['id']: post for post in posts}.values()
    # Newest first, so the last id a game is given is its earliest result's.
    kept = {post.game: post.msg['id'] for post in posts} if keep_first else {}
    return sum(suppress_embeds(post.msg) for post in posts
               if post.game in games and post.msg['id'] != kept.get(post.game))


# Reactions only go on results this fresh, which bounds what switching them on
# can touch, so the day's backlog is never swept. Long enough that one that
# failed is tried again while the result is still new: by the pass that follows
# the sticky's own repost, or while no listener is on watch, by the one the probe
# lets through once it expires (PROBE_MAX_AGE).
REACTION_WINDOW = timedelta(minutes=20)
# Discord rate limits reactions tightly per channel, and the session sleeps
# out a 429 inside the pass, so one pass sends at most this many; the rest wait.
REACTIONS_PER_PASS = 20


def react_to_results(posts, games, now, react_keys=None):
    """React to fresh results with how they went and where they placed, each in
    the scores channel it was posted in.

    posts is every scoreboard.Posted the pass matched, newest first as fetched,
    and games the day's games with this parse's totals. They
    are walked oldest first, so a result's place counts only what was already
    in when it was posted, wherever it was posted, and only a player's first
    result in a game counts -- the one the board keeps -- so a repost gets
    nothing. The Wordle app's own messages count toward places but get no
    reaction: several players share one, and the app keeps editing it.
    react_keys, when given, limits the reactions (never the places) to those
    games: the ones the server has Reactions on for.

    Stateless, like suppress_embeds: an emoji the bot already has on a message
    is skipped, so the passes that see a result again add nothing. A channel
    that turns a reaction away (no Add Reactions there) gets no more this
    pass, and the rest carry on. Returns a note for the pass summary.
    """
    by_key = {g.key: g for g in games}
    seen = defaultdict(dict)    # game_key -> {uid: score}, first results so far
    refused = set()             # channels that answered a reaction with a 403
    added = sent = 0

    def summary(stop=None):
        parts = [f'reactions: {added} added']
        if refused:
            parts.append(f'missing Add Reactions in {len(refused)} channel(s)')
        return ', '.join(parts + [stop] if stop else parts)

    for msg, game_key, uid, score, _ in reversed(posts):
        game = by_key.get(game_key)
        earlier = seen[game_key]
        if game is None or uid in earlier:
            continue
        place = place_at_post(game.metric, score, list(earlier.values()))
        earlier[uid] = score
        channel_id = msg['channel_id']
        if (msg['author']['id'] == WORDLE_BOT_ID or channel_id in refused
                or (react_keys is not None and game_key not in react_keys)
                or now - datetime.fromisoformat(msg['timestamp']) > REACTION_WINDOW):
            continue
        mine = {(r.get('emoji') or {}).get('name')
                for r in msg.get('reactions') or () if r.get('me')}
        # The message id seeds the flourish draw: stable per result, so the
        # passes that see it again re-draw the same emoji and add nothing.
        for emoji in result_reactions(performance_tier(game, score), place,
                                      seed=msg['id']):
            if emoji in mine:
                continue
            if sent == REACTIONS_PER_PASS:
                return summary('capped')
            sent += 1
            r = _session.put(f'{DISCORD_API_BASE}/channels/{channel_id}/messages/'
                             f'{msg["id"]}/reactions/{quote(emoji)}/@me')
            if r.status_code == 403:
                refused.add(channel_id)
                break
            if not r.ok:
                return summary(f'stopped on {r.status_code}')
            added += 1
    return summary()


def find_stickies(messages):
    """Every bot sticky in the channel, newest first (normally exactly one).

    Returning *all* matches rather than just the newest is what lets
    update_sticky collapse back to a single sticky. A scheduled run that
    double-fires can briefly post two stickies; a single-match scan would then
    delete only the newer one on each later run and orphan the older "No scores
    yet today" post indefinitely. /play replies are ephemeral and never appear
    in fetch_messages.
    """
    return [m for m in messages if is_sticky_message(m, DISCORD_BOT_ID)]


def yesterdays_board(cfg, by_channel, today_day, force=False):
    """The message with yesterday's board, or None until it has posted: between
    day start and post hour the newest is still the board for the day before
    THAT, and with the board paused it would only ever be a stale day. force
    (test runs) skips the timing check like every other timing gate."""
    posted = (cfg['last_posted_day'] or '') >= store.prev_day_str(today_day)
    if not (cfg['daily_enabled'] and (posted or force)):
        return None
    return next((m for m in by_channel.get(cfg[store.BOARD_CHANNEL], ())
                 if is_scoreboard_message(m, DISCORD_BOT_ID)), None)


def board_link(channel_id, board):
    """A link to a board's message in channel_id, or None without one."""
    # Discord's client routes by channel_id/message_id; the guild slot accepts
    # @me even for guild messages.
    return f'https://discord.com/channels/@me/{channel_id}/{board["id"]}' if board else None


def _button_identity(rows):
    """Every button in row order, reduced to what we actually render.

    Discord echoes components back with extra server-set fields (component ids
    and the like), so compare this projection rather than the raw dicts.
    """
    return [(c.get('custom_id'), c.get('label'), c.get('url'))
            for row in (rows or []) for c in row.get('components', [])]


def _sticky_is_current(sticky, content, components):
    """True when the live sticky already renders exactly what we'd post now.

    Content plus every button, so a game row today's draw has redrawn, a stale
    Yesterday link, a reshuffled or restreaked game row, a row an admin has
    just resized or switched off, and a sticky posted before any of these
    buttons existed all force a repost.
    """
    if sticky.get('content', '') != content:
        return False
    return _button_identity(sticky.get('components')) == _button_identity(components)


# A champion's run shows from two boards in a row: one win is the name alone,
# and a second is already a title defended. Lower than the MINIMUM_STREAK floor
# the flames keep (shown_streak) on purpose: a run of crowns is far rarer than a
# run of plays.
CROWN_RUN_SHOWN = 2


def crown_line(holders):
    """The champion under the counts: '🏆 @A (3 in a row)'. holders is
    store.display_crown's [(uid, boards in a row)], and a shared crown names
    everyone on it. A trophy, not the board's crown (see CHAMPION_EMOJI), and
    the mentions notify nobody (send_sticky allows no mentions)."""
    return f'{CHAMPION_EMOJI} ' + ' & '.join(
        f'<@{uid}>' + (f' ({run} in a row)' if run >= CROWN_RUN_SHOWN else '')
        for uid, run in holders)


def current_crown(cfg, today_day):
    """[(uid, boards in a row)] for the champion line, or [] for no line: the
    setting is off, the board is paused so nobody is being crowned (the rule
    that drops the Yesterday link too), whoever has it has opted out since, or
    the store can't say -- fail-open, like the streak flair."""
    if not (cfg['sticky_crown'] and cfg['daily_enabled'] and cfg['guild_id']):
        return []
    try:
        item = store.get_crown(cfg['guild_id'])
    except Exception as e:
        print(f'store: crown read failed, rendering without it -- {type(e).__name__}: {e}')
        return []
    holders = store.display_crown(item, cfg['last_posted_day'], today_day)
    return [(uid, run) for uid, run in holders if uid not in cfg['opted_out']]


def build_sticky_content(results, server_streak=0, crown=()):
    """The heading, carrying the server-wide streak inline, over the day's
    counts -- how much the server has played, under what to play it on -- and
    the champion under those, while someone holds the crown (crown_line).

    The streak rides on the heading rather than the counts line because it is a
    property of the server, not of today: it survives a day the counts reset,
    and reading `Now Playing · \U0001F525 17` as one line is the nudge. The
    champion outlasts the day too, but names a player, so it takes a line of
    its own rather than crowding the heading.
    """
    flair = f' · \U0001F525{server_streak}' if shown_streak(server_streak) else ''

    # Distinct games that have at least one score, then every play logged
    # against them (each player x game result counts once).
    game_count = sum(1 for scores in results.values() if scores)
    play_count = sum(len(scores) for scores in results.values())
    if play_count == 0:
        counts = 'No scores yet today'
    else:
        g = 'game' if game_count == 1 else 'games'
        p = 'play' if play_count == 1 else 'plays'
        counts = f'{game_count} {g} · {play_count} {p} today'
    content = f'{STICKY_HEADING}{flair}\n{counts}'
    return f'{content}\n{crown_line(crown)}' if crown else content


def update_sticky(channel_id, channel_messages, results, server_streak=0,
                  yesterday_url=None, game_buttons=(), crown=()):
    """Maintain exactly one sticky at the bottom of channel_id, the sticky's
    channel, whose newest messages channel_messages are.

    No-op only when a single sticky is already the most recent message AND both
    its content and its buttons match what we'd render now — content comparison
    catches the day-transition case where the sticky is still at the bottom but
    shows yesterday's stats, or a champion a board posted elsewhere has since
    replaced, and button comparison catches a Yesterday link gone
    stale behind a freshly posted scoreboard, or a shortcut row the day's plays
    have since reordered (or an admin has resized in /setup).

    yesterday_url is the board the Yesterday button opens, or None for no
    button (see yesterdays_board for when there is one).

    Otherwise delete *every* existing sticky before posting a fresh one. The
    morning scoreboard de-positions the sticky and staleness forces a repost; a
    double-fire of that run leaves two stickies, and deleting only the newest
    (the old behavior) orphaned the older "No scores yet today" post forever.
    Deleting all matches, plus the post-write sweep below, collapses any such
    duplicates back to one.
    """
    stickies = find_stickies(channel_messages)
    content = build_sticky_content(results, server_streak, crown)
    components = build_sticky_components(yesterday_url, game_buttons)

    if (len(stickies) == 1 and channel_messages
            and channel_messages[0]['id'] == stickies[0]['id']
            and _sticky_is_current(stickies[0], content, components)):
        return 'unchanged'

    for old in stickies:
        delete_message(channel_id, old['id'])

    send_sticky(channel_id, content, components)

    # Close the double-fire window: a concurrent run can post a second sticky in
    # parallel with ours. Re-read the tail and drop everything but the newest so
    # the channel converges to one — both runs agree on "keep newest", and
    # delete_message swallows the 404 when the other already removed it.
    extra = find_stickies(fetch_messages(_session, channel_id, limit=10))
    for dup in extra[1:]:
        delete_message(channel_id, dup['id'])

    if not stickies:
        return 'created'
    return 'collapsed' if len(stickies) > 1 else 'reposted'


def run_commentary(so_far, now_local, force):
    """One STICKY-cadence commentary pass over what run_guild has already
    read (commentary.py decides; this is the I/O around it), posting where
    the post says: a reply beside the result it answers, anything else in the
    sticky's channel. Test runs (force) read the real state but record
    nothing. Returns a note, and the message it posted or None."""
    gid, day = so_far.cfg['guild_id'], so_far.day
    tick = commentary.make_tick(so_far, now_local, guild_aggs(gid),
                                store.get_commentary(gid, day), DISCORD_BOT_ID)
    post = commentary.evaluate(tick, commentary.STICKY)
    if not post:
        return f"commentary: {commentary.blocked(tick) or 'quiet'}", None
    # Record BEFORE posting: two passes share this state, and a post whose
    # record failed would be re-detected and said again the next time a human
    # posts, whereas a recorded post that failed to send is merely lost. A
    # record that raises here therefore also stops the post.
    if not force:
        store.record_commentary(gid, day, post.event_ids)
    sent = send_commentary(_session, post.channel, post)
    return f'commentary: posted {post.kind}', sent


# One entry per guild whose last pass ended settled; run_guild's probe uses it
# to skip the full pass while nothing has moved. Process-lifetime state: the
# every-minute schedule keeps this container warm, so entries usually survive
# from one tick to the next and the common case collapses to one tiny fetch
# per scores channel.
_probe_state = {}   # guild_id -> {'fingerprint', 'newest', 'expires'}
PROBE_MAX_AGE = 600
PROBE_UNCHANGED = 'unchanged (probe)'

# Don't start another guild with less than this left on the clock; a typical
# pass is well under it, so the margin only ever trims the pathological runs.
DEADLINE_MARGIN_MS = 8000


def newest_ids(by_channel):
    """{channel_id: id of its newest message, or None for an empty channel}."""
    return {cid: msgs[0]['id'] if msgs else None for cid, msgs in by_channel.items()}


def delete_recaps(by_channel):
    """The opt-in cleanup: delete the Wordle app's daily recap from every scores
    channel it landed in, and from the lists in hand. Returns how many went.

    The recap restates yesterday's results and streak, which this bot's own
    board and flair already cover, and pings the players it names -- so a
    guild can have this pass delete it on sight (needs MANAGE_MESSAGES, like
    suppress_embeds). Deleted recaps leave the working lists too: the recap
    typically lands right on top of a settled sticky, and once it is gone the
    sticky really is the newest message again, so update_sticky can settle
    without a repost. A failed delete stays in the list and the sticky reposts
    below it, exactly as with any other message.
    """
    deleted = 0
    for channel_id, messages in by_channel.items():
        kept = []
        for msg in messages:
            if is_wordle_recap(msg) and delete_message(channel_id, msg['id']):
                deleted += 1
            else:
                kept.append(msg)
        by_channel[channel_id] = kept
    return deleted


def run_sticky(so_far, by_channel, board, now_local, force):
    """The sticky's part of a pass: react to each of the day's results and strip
    its link preview where it was posted, say what the commentary has to say
    about it, and settle the sticky in the one channel of them it lives in.
    board is yesterdays_board. Returns (what became of the sticky, notes)."""
    cfg, results, posts = so_far.cfg, so_far.results, so_far.parse.posts
    sticky = store.sticky_channel(cfg)
    strip = set(store.games_with(cfg, store.STRIP_PREVIEWS))
    suppressed = strip_previews(posts, strip, cfg['keep_first_preview'])

    # What the sticky advertises: the games that actually score today and are
    # on /play, in the app-wide order, with the same labels /play uses.
    rotation = so_far.rotation
    play = set(store.games_with(cfg, store.PLAY))
    playable = [g for g in so_far.games
                if g.key in play and (rotation is None or g.key in rotation)]

    # The game row: today's games as buttons, playable without opening
    # anything. sticky_games is 0 by default, and then the ordering pass never
    # runs -- a guild that doesn't want the row pays nothing to rank games for
    # it. Whatever lands here is exactly what the /play list leaves out
    # (sticky_row_games is the shared definition), so the sticky and /play
    # partition the roster between them instead of repeating it.
    game_buttons = top_game_buttons(playable, results, so_far.streaks, cfg['sticky_games'])

    # Commentary at the sticky cadence: the kinds that answer a result as it
    # lands (a first result, a lead change, a clean sweep) post from here,
    # within seconds of the message that caused them. Its own try/except: a
    # commentary failure must never cost the channel its sticky.
    notes = []
    if cfg['commentary_enabled'] and commentary.enabled_triggers(cfg, commentary.STICKY):
        try:
            said, sent = run_commentary(so_far, now_local, force)
            notes.append(said)
            if sent:
                # At the head of its channel's messages, so the passes below see
                # the channels as they now are: the sticky settles beneath a post
                # in its own, and the probe takes a reply elsewhere as the newest.
                by_channel.setdefault(sent['channel_id'], []).insert(0, sent)
        except Exception as e:
            traceback.print_exc()
            notes.append(f'commentary FAILED {type(e).__name__}: {e}')

    # The server-wide streak flair, bare fire+number at the end of the content
    # line, is kept alive today (live +1) or still extendable from yesterday.
    # Fail-open: no store, no flair.
    action = update_sticky(sticky, by_channel.get(sticky, []), results,
                           (so_far.streaks or {}).get('server', 0),
                           yesterday_url=board_link(cfg[store.BOARD_CHANNEL], board),
                           game_buttons=game_buttons,
                           crown=current_crown(cfg, so_far.day))

    # Reactions once the sticky has settled: they move no message, so they
    # can't unsettle it, and a slow or rate-limited one can't hold it up. Own
    # try/except, like the commentary's.
    if cfg['reactions_enabled']:
        try:
            notes.append(react_to_results(posts, so_far.games, now_local,
                                          set(store.games_with(cfg, store.REACTIONS))))
        except Exception as e:
            traceback.print_exc()
            notes.append(f'reactions FAILED {type(e).__name__}: {e}')
    if strip:
        notes.append(f'embeds suppressed: {suppressed}')
    return action, notes


def run_live_scores(so_far, board, force):
    """The live scores channel's part of a pass: its picture kept on today so
    far, or taken down once the channel is cleared. board is yesterdays_board.
    Test runs post the picture and record nothing. Returns a note."""
    cfg = so_far.cfg
    channel = cfg[store.LIVE_CHANNEL]
    showing = live_scores(_session, so_far.board(), so_far.roster, board,
                          cfg['opted_out']) if channel else None
    if not force:
        return f'live scores: {keep_posted(_session, cfg, store.LIVE_CHANNEL, showing)}'
    if showing is None:
        return 'live scores: nothing to show yet'
    post_silently(_session, channel, showing.draw())
    return 'live scores: posted'


def note_played(posts):
    """Put on record when the last of a day's results came in, which is what the
    listener sleeps and wakes by. posts is every scoreboard.Posted the pass matched.
    An edit counts too: the Wordle app adds players to a message already there."""
    if posts:
        store.record_played(max(
            datetime.fromisoformat(post.msg.get('edited_timestamp') or post.msg['timestamp'])
            for post in posts).timestamp())


def run_guild(cfg, force=False, changed=False):
    """One guild's pass: read today so far across its scores channels, once, for
    whichever it has of the sticky, with all that rides on its pass, and the
    live scores channel. changed says something is known to have changed there,
    so there is no need to probe for it.

    Runs around the clock. The day it tracks is whichever one reference_date
    says is open, so the sticky rolls over at the guild's DAY START -- back to
    "No scores yet today", then counting the new day live -- rather than
    waiting for the board hours later at post hour. A guild whose post hour is
    later therefore has a window each morning where the day has rolled but
    yesterday's board has not posted yet, and what shows that board waits for
    it (yesterdays_board).
    """
    channels = store.input_channels(cfg)
    tz = ZoneInfo(cfg['timezone'])
    now_local = datetime.now(tz)

    today = reference_date(now_local, tz, cfg['hours_after_midnight'])

    # Probe short-circuit: when the last full pass left the sticky settled and
    # neither the date nor the config has moved, a single-message fetch per
    # scores channel proving "the newest message is still the one the pass
    # left there" -- the settled sticky, in the sticky's own -- also proves the
    # parse could not have changed: no new plays, same window, same games. So
    # the full fetches, the regex pass, and the streak read are all skipped.
    # It looks back exactly as far as the pass did (fetch_day), or a channel
    # nobody has posted in for days would look new to it every minute.
    # Bounded by PROBE_MAX_AGE so what a head probe can't see (an edit or
    # deletion of an older message, a changed avatar, a post below a picture)
    # still heals within minutes rather than waiting on the next new message.
    gid = cfg['guild_id']
    today_day = store.day_str(today)
    fingerprint = f'{today_day} {store.settings_text(cfg)}'
    state = None if force or changed else _probe_state.get(gid)
    if state and state['fingerprint'] == fingerprint \
            and state['expires'] > time.monotonic() \
            and state['newest'] == newest_ids(fetch_day(
                _session, channels, today, tz, cfg['hours_after_midnight'], limit=1)):
        return PROBE_UNCHANGED
    _probe_state.pop(gid, None)

    by_channel = fetch_day(_session, channels, today, tz, cfg['hours_after_midnight'])
    has_sticky, notes = cfg['sticky_enabled'], []
    if has_sticky and cfg['delete_wordle_recap']:
        notes.append(f'recaps deleted: {delete_recaps(by_channel)}')
    so_far = read_day(_session, cfg, today, merged(by_channel))
    board = yesterdays_board(cfg, by_channel, today_day, force)

    action, failed = 'no sticky', False
    if has_sticky:
        action, said = run_sticky(so_far, by_channel, board, now_local, force)
        notes = said + notes
    if cfg[store.LIVE_CHANNEL] or cfg['live_message']:
        # Its own try/except: it must never cost the channel its sticky, nor
        # keep the pass from settling.
        try:
            notes.append(run_live_scores(so_far, board, force))
        except Exception as e:
            traceback.print_exc()
            notes.append(f'live scores FAILED {type(e).__name__}: {e}')
            failed = True
    if not force:
        note_played(so_far.parse.posts)
    if not force and action in ('unchanged', 'no sticky'):
        # 'unchanged' guarantees the sticky's channel ends on the single,
        # settled sticky.
        _probe_state[gid] = {'fingerprint': fingerprint,
                             'newest': newest_ids(by_channel),
                             'expires': time.monotonic() + PROBE_MAX_AGE}
    note = f' ({", ".join(notes)})' if notes else ''
    if failed:
        # The rest of the pass is done. Raising has the listener start another.
        raise RuntimeError(f'{action}{note}')
    return f'{action}{note}'


def log_pass(guild_id, result, started):
    """One log line for a pass that did work, with what it cost: an invocation's
    return value is never logged, so without this the channel is the only record
    of what a pass did. The probe short-circuit is left out, or it would be
    nearly every line; a guild missing from a round's log held settled."""
    if result != PROBE_UNCHANGED:
        print(f'guild {guild_id}: {result} ({time.monotonic() - started:.1f}s)')


def test_config(event):
    """What a test event runs on: the test channel, or the event's channel_id,
    under a default config with any fields in the event on top.

    The channel is in a real server all the same, whose streaks a pass reads by
    guild_id. If that server is set up, the day goes by its clock as well, and
    whoever has opted out there isn't counted: by the default clock, UTC, an
    American evening's results are for a day already over.
    """
    channel = (event.get('channel_id') or event.get(store.BOARD_CHANNEL)
               or os.getenv('TEST_CHANNEL_ID'))
    guild_id = channel and safe_guild_id(_session, channel)
    cfg = store.default_config(guild_id)
    try:
        home = guild_id and store.get_config(guild_id)
    except Exception as e:
        print(f'store: config read failed, going by UTC -- {type(e).__name__}: {e}')
        home = None
    if home:
        cfg.update({name: home[name] for name in ('timezone', 'hours_after_midnight', 'opted_out')})
    cfg.update({k: v for k, v in event.items() if k in store.CONFIG_DEFAULTS})
    cfg[store.BOARD_CHANNEL] = channel
    return cfg


def lambda_handler(event, context):
    """Settle the sticky and update the live scores: for one guild, when the
    listener (listener_lambda) has heard something there, or for every guild
    with either, on the schedule.

    {'guild_id': ...} is the listener's call. 'scores' and 'pictures' say whether to
    go over what has been posted and whether to move the pictures back below it,
    both unless told otherwise. A pass that fails is the listener's to run again, so
    it raises.

    The schedule does the rounds only while no listener is on watch, and stops
    where it is once one comes on, or a guild could get two passes at once. The
    rest of the time it keeps this function warm for the next message. The guild
    list comes from the table each round, so onboarding a server (/setup) needs no
    deploy or schedule change.

    Test events operate on the test channel with a default config so local runs
    never touch real user messages: {'test': true} plus optional 'channel_id'
    (the board channel, and so the sticky's) and any config-field overrides
    (e.g. 'daily_enabled': false to preview the linkless sticky, or
    'live_channel_id' for the live scores).
    """
    event = event if isinstance(event, dict) else {}

    if 'test' in event:
        cfg = test_config(event)
        if not cfg[store.BOARD_CHANNEL]:
            return {'statusCode': 400,
                    'body': json.dumps('test mode needs channel_id in the event '
                                       'or TEST_CHANNEL_ID in the env')}
        result = run_guild(cfg, force=True)
        return {'statusCode': 200, 'body': json.dumps(f'Sticky (test): {result}')}

    if event.get('guild_id'):
        cfg = store.get_config(event['guild_id'])
        if not (cfg and store.keeps_live(cfg)):
            return {'statusCode': 200, 'body': json.dumps('nothing to keep live there')}
        started, did = time.monotonic(), []
        if event.get('scores', True):
            did.append(run_guild(cfg, changed=True))
        if event.get('pictures', True):
            did.append(f'pictures: {settle(_session, cfg)}')
        result = ', '.join(did)
        log_pass(cfg['guild_id'], result, started)
        return {'statusCode': 200, 'body': json.dumps(result)}

    if store.someone_listening():
        return {'statusCode': 200, 'body': json.dumps('a listener is on watch')}

    configs = [cfg for cfg in store.all_configs() if store.keeps_live(cfg)]
    # A different starting guild each minute: if a run ever runs out of time,
    # the deferral below lands on different guilds each tick instead of
    # deterministically starving the tail of the partition order.
    if len(configs) > 1:
        offset = int(time.time() // 60) % len(configs)
        configs = configs[offset:] + configs[:offset]

    summary = {}
    for i, cfg in enumerate(configs):
        gid = cfg['guild_id']
        reason = None
        if context is not None \
                and context.get_remaining_time_in_millis() < DEADLINE_MARGIN_MS:
            # Stop cleanly rather than letting Lambda kill the run mid-guild;
            # the start-offset rotation above spreads the deferral around.
            reason = 'out of time'
        elif i and store.someone_listening():
            # It goes over every guild itself, once this has had time to finish
            # the one before.
            reason = 'a listener came on watch'
        if reason:
            print(f'sticky: {reason}, deferring {len(configs) - i} guild(s)')
            for later in configs[i:]:
                summary[later['guild_id']] = f'deferred: {reason}'
            break
        started = time.monotonic()
        try:
            summary[gid] = run_guild(cfg)
            if summary[gid] != PROBE_UNCHANGED:
                summary[gid] += f', pictures: {settle(_session, cfg)}'
        except Exception as e:
            traceback.print_exc()
            summary[gid] = f'FAILED {type(e).__name__}: {e}'
        log_pass(gid, summary[gid], started)

    if not summary:
        summary = 'no guilds with a sticky or live scores to run'
    return {'statusCode': 200, 'body': json.dumps(summary)}


if __name__ == '__main__':
    # No argument runs the plain test event. Pass inline JSON (or a fixture
    # path) to override config fields for the run, e.g. to preview the
    # sticky-cadence commentary on the test channel:
    #   dotenv run -- python3 src/sticky_lambda.py '{"test": true, "commentary_enabled": true}'
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg:
        event = json.loads(arg if arg.lstrip().startswith('{') else open(arg).read())
    else:
        event = {'test': True}
    print(lambda_handler(event, None))
