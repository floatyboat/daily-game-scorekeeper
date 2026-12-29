import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from game_parser import (build_games, compute_puzzle_numbers, next_rotation,
                         game_sort_key, game_link_button, scoring_players)
from scoreboard import (
    DISCORD_API_BASE, make_session, fetch_day, merged, fetch_bot_guild_ids,
    reference_date, is_scoreboard_message, guild_aggs, forget_aggs, send,
    send_commentary, bot_missing_permissions, permission_list, permission_names,
    FLAG_SUPPRESS_EMBEDS, FLAG_SUPPRESS_NOTIFICATIONS, FLAG_IS_COMPONENTS_V2,
    MAX_BUTTONS_PER_ROW, MAX_ACTION_ROWS, CHANNEL_NEEDS,
)
import commentary
from pictures import (Showing, headline, keep_posted, names_line, post_silently,
                      scoreboard_picture)
from server_day import read_day, server_leaderboard
import store

# Global bot identity only -- every per-server setting (channels, timezone,
# schedule, games) lives in the guild's config item and is managed by /setup.
DISCORD_BOT_TOKEN = os.getenv('DISCORD_BOT_TOKEN')
DISCORD_BOT_ID = os.getenv('DISCORD_BOT_ID') or 0

_session = make_session(DISCORD_BOT_TOKEN)


def refused(error):
    """True when Discord turned the request behind `error` down, so nothing
    came of it. After any other failure it may have gone through all the same."""
    response = getattr(error, 'response', None)
    return response is not None and 400 <= response.status_code < 500


def post_board(channel_id, covered, live=False):
    """Post the board of a day (a ServerDay) and return the message: who won over
    its picture, and under it a line naming everyone on it, since a picture pings
    nobody. A day with nothing to draw goes out in words, and so does one whose
    picture can't be drawn or is turned away, so a server gets its board either
    way. live says the day is still open."""
    def post(components, picture=None, over=()):
        return send(_session, 'POST', f'{DISCORD_API_BASE}/channels/{channel_id}/messages',
                    {'components': components, 'flags': FLAG_IS_COMPONENTS_V2,
                     'allowed_mentions': {'parse': ['users']}}, picture, over)
    try:
        board = covered.board(closed=not live)
        if board.day.games:
            title = f'### {headline(board, *covered.crown)}'
            return post([{'type': 10, 'content': names_line(board)}],
                        scoreboard_picture(board, covered.roster), [{'type': 10, 'content': title}])
    except Exception as e:
        # A board that may have landed isn't posted again here: the next tick
        # looks for it first (scoreboard_posted_today).
        if isinstance(e, requests.RequestException) and not refused(e):
            raise
        traceback.print_exc()
        print('board: no picture of it, posting it in words')
    return post(covered.text_board(live=live))


def list_pins(channel_id):
    """Every pinned message in the channel, newest first.

    Follows has_more: the endpoint pages at PIN_PAGE, a fifth of what a full
    channel holds, so stopping at the first page reports 50 pins for a channel
    of any size -- and the cap arithmetic in rotate_pin is only as good as this
    count. Paged on pinned_at, which is what `before` takes here; it is not a
    message snowflake.

    Bounded rather than while-True: a has_more that never clears would
    otherwise spin against the API for the whole invocation.
    """
    pins, before = [], None
    for _ in range(store.PIN_CAP // store.PIN_PAGE + 2):
        params = {'limit': store.PIN_PAGE}
        if before:
            params['before'] = before
        response = _session.get(
            f'{DISCORD_API_BASE}/channels/{channel_id}/messages/pins',
            params=params)
        response.raise_for_status()
        page = response.json()
        items = page.get('items', [])
        pins += [item['message'] for item in items]
        if not items or not page.get('has_more'):
            break
        before = items[-1]['pinned_at']
    return pins


def pin_message(channel_id, message_id):
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages/pins/{message_id}'
    _session.put(url).raise_for_status()


def unpin_message(channel_id, message_id):
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages/pins/{message_id}'
    _session.delete(url).raise_for_status()


def _pin_error(e):
    """Discord puts the useful part (e.g. 30003 max pins, 50013 missing
    Pin Messages) in the body, not the status line."""
    body = getattr(getattr(e, 'response', None), 'text', '') or ''
    return f'{type(e).__name__}: {e} {body[:160]}'.strip()


def rotate_pin(channel_id, message_id, keep, bot_id=None):
    """Pin the new board, keeping at most `keep` of the bot's boards pinned.

    An unmanaged daily pin works until the channel reaches PIN_CAP and then
    fails for good, so the stale end is pruned BEFORE the pin -- the slot has
    to be free already, since Discord refuses the pin rather than evicting
    anything. Note the channel's ceiling is shared with every other pin in it,
    so the bot's own boards are never the whole story.

    Only this bot's own scoreboards are ever unpinned. Anyone else's pin is
    left alone and merely counted against the cap, so a channel carrying
    foreign pins gives up window rather than having them deleted; if they fill
    it outright there is no slot to free and the pin below fails loudly.

    Never raises, like persist_results: a pin is cosmetic, and letting it
    propagate would skip the set_last_posted marker the caller writes next --
    turning a missing pin into a re-posted board on the following tick.
    """
    pruned = 0
    try:
        pins = list_pins(channel_id)
        ours = [m for m in pins if is_scoreboard_message(m, bot_id or DISCORD_BOT_ID)]
        # Room for the incoming pin under both limits: the guild's window, and
        # what the hard cap leaves once foreign pins have taken their share.
        room = min(keep - 1, store.PIN_CAP - 1 - (len(pins) - len(ours)))
        for msg in (ours[room:] if room >= 0 else []):
            unpin_message(channel_id, msg['id'])
            pruned += 1
        prune = f'{pruned} unpinned, {min(len(ours), max(room, 0)) + 1}/{keep} kept'
    except Exception as e:
        # Pruning is maintenance; the pin below is the point. Report the
        # failure but still make the attempt -- it succeeds whenever the
        # channel had room anyway, and next run retries the prune.
        prune = f'prune FAILED after {pruned}: {_pin_error(e)}'
    try:
        pin_message(channel_id, message_id)
        return f'pinned ({prune})'
    except Exception as e:
        return f'pin: FAILED {_pin_error(e)} ({prune})'


def persist_results(covered, write=True):
    """SPEC.md write path: freeze the day (a ServerDay) and fold streak aggregates.

    Runs BEFORE the scoreboard renders (the board displays the exact streaks
    this fold produces, including break callouts) and never raises --
    persistence problems must not break the user-facing post, which simply
    goes out streak-less.

    Every counted game is scored and frozen, off-rotation ones included -- the
    rotation narrows the board, not the archive. It does set the scale its own
    games freeze on, so what the item stores for them is what the board shows.
    The points double as the streak-eligibility signal: finalize_day counts a
    play only where points landed.

    write=False does everything except touch the table. A throwaway parse must
    never land on real history: write_day's put_item is unconditional, and a
    parse made later can see a different day than the run that first wrote it
    -- results edited or deleted since, or a channel past its read cap --
    overwriting a complete archive with a partial one. (The aggregates were always safe;
    _put_guarded's finalized_through condition rejects a replay.) The scoring
    fold still runs either way, so the parse -> points path stays covered by
    the routine post-change test event.
    """
    gid, day = covered.cfg['guild_id'], covered.day
    try:
        if not write:
            n_scored = sum(1 for pts in covered.points.values() if pts)
            return f'store: dry run, would write day={day} ({n_scored} scored games)'
        archived = store.write_day(gid, covered.item)
        try:
            stats = store.finalize_day(gid, day, covered.results, covered.points,
                                       [g.key for g in covered.games], covered.rotation)
        finally:
            # The parse read the aggregates to order the games, and cached
            # them; the fold has just rewritten them, folded or failed halfway.
            forget_aggs(gid)
        return (f'store: day={day} archived={archived} '
                f'aggs updated={stats["updated"]} skipped={stats["skipped"]}')
    except Exception as e:
        return f'store: FAILED {type(e).__name__}: {e}'


def announce_rotation(channel_id, rotation, games, streaks):
    """Post "Today's games": a bare header over the new rotation as link buttons
    in the app-wide order. The buttons carry the emoji-title labels themselves,
    so the content repeats none of them.

    Goes out on any tick that draws the rotation, and on any tick that posts
    the board -- the post that notifies the channel, so the list stands next to
    it rather than being hours stale by the time anyone is looking. A guild
    whose post hour is later than its day start therefore gets it twice a day;
    one posting at day start (the default, post_hour falling back to
    hours_after_midnight) has both on one tick and gets it once. A guild with
    rotation_announce off gets neither -- see the caller's announce_due.

    A plain message is all a line of text over link buttons needs, and none of
    them is custom_id 'sticky_play', so the sticky pass never mistakes it for a
    sticky. Silent and un-embedded -- the pinned board sits directly above --
    and never pinned.
    """
    rot = set(rotation)
    todays = sorted((g for g in games if g.key in rot),
                    key=lambda g: game_sort_key(g, {}, streaks))
    if not todays:
        return
    game_streaks = (streaks or {}).get('games', {})
    buttons = [game_link_button(g, game_streaks.get(g.key, 0)) for g in todays]
    rows = [{'type': 1, 'components': buttons[i:i + MAX_BUTTONS_PER_ROW]}
            for i in range(0, len(buttons), MAX_BUTTONS_PER_ROW)][:MAX_ACTION_ROWS]
    response = _session.post(f'{DISCORD_API_BASE}/channels/{channel_id}/messages', json={
        'content': "\U0001F3AE **Today's games:**",
        'components': rows,
        'flags': FLAG_SUPPRESS_EMBEDS | FLAG_SUPPRESS_NOTIFICATIONS,
        'allowed_mentions': {'parse': []},
    })
    response.raise_for_status()


def scoreboard_posted_today(board_messages, tz, now_local):
    """True when today's board is already in the board channel.

    Belt and braces under the hourly schedule: last_posted_day is the primary
    gate, this catches a marker lost to a partial failure (or a manual post)
    by looking for a components-v2 scoreboard posted today, guild-local, among
    the board channel's newest messages -- already read, since results posted
    there count too.
    """
    for msg in board_messages[:10]:
        if not is_scoreboard_message(msg):
            continue
        if datetime.fromisoformat(msg['timestamp']).astimezone(tz).date() == now_local.date():
            return True
    return False


def post_blocked(cfg, is_test, now_local, day):
    """Why the daily board is not posting this tick, or None when it is due.

    Real runs gate on the guild's local post hour and last_posted_day, so the
    hourly schedule fires the board at each guild's own morning exactly once.
    Test runs skip those two but still respect the daily_enabled switch, so a
    paused guild stays out of the test post the same way it stays out of the
    real one. Only the board is gated here -- the rotation stage runs whatever
    this returns.
    """
    if not cfg['daily_enabled']:
        return 'daily scoreboard disabled'
    if is_test:
        return None
    post_hour = store.post_hour(cfg)
    if now_local.hour < post_hour:
        return f'waiting for {post_hour:02d}:00 local'
    if cfg['last_posted_day'] and cfg['last_posted_day'] >= day:
        return f'already posted {day}'
    return None


def draw_rotation(cfg, is_test, day, today_day, results):
    """Draw and persist today's rotation. The list, or None with nothing to
    draw from.

    The day-start stage, deliberately independent of the board: it is due as
    soon as the scoring day has rolled over past the stored draw, so the hourly
    tick lands it at each guild's own day start -- hours before the board for a
    guild whose post hour is later, and at all for a guild that has the board
    switched off. On a tick carrying both stages it runs FIRST, so the day's
    games are settled whatever then happens to the post.

    `day` (the closed day) seeds swap mode: its participation is the earn-in
    signal, and its list seeds the swap only when that list actually governed
    it.

    Persists here; the announcement follows in process_guild, after the board.
    A crash between the two costs that announcement -- recoverable, since any
    later tick that posts the board announces the stored list -- where the
    reverse order would let the next tick draw a DIFFERENT set an hour into a
    day whose games have already been listed. Test runs never persist, so
    repeated test runs leave real rotation state alone (like last_posted_day,
    it only advances on a real run).
    """
    prev = cfg['rotation_games'] if cfg['rotation_day'] == day else None
    rotation = next_rotation(store.rotation_pool(cfg), cfg['rotation_count'],
                             cfg['rotation_mode'],
                             cfg['rotation_keep_players'],
                             cfg['rotation_promote_players'], prev, results or {},
                             fixed=store.fixed_games(cfg))
    if not rotation:
        return None
    if not is_test:
        store.set_rotation(cfg['guild_id'], today_day, rotation,
                           cfg['rotation_day'], cfg['rotation_games'])
    return rotation


def stored_rotation(cfg, today_day):
    """Today's already-drawn list, filtered to the games still counted, or None
    when the stored draw is not today's (or has nothing left in it).

    What a tick that did not draw announces: the board's tick at a later post
    hour, and a test run over a day already drawn for real -- the live set
    rather than an invented one. A game taken out of the rotation since keeps
    its seat until the next draw; one no longer counted can't score, so it goes.
    """
    if cfg['rotation_day'] != today_day:
        return None
    counted = set(store.counted_games(cfg))
    return [k for k in cfg['rotation_games'] if k in counted] or None


def reconcile_membership():
    """Mark the guilds the bot has been removed from; unmark the ones it is
    back in. Returns every absent guild id, marked here or already marked.

    Discord announces a removal over the gateway (GUILD_DELETE), but only to
    whoever is connected at that moment, and the listener's line can be down.
    So membership is polled: one call an hour, against the bot's own guild list
    rather than per-guild errors, which cannot tell a kick from a deleted
    channel.

    Nothing is deleted here. A marked guild is simply skipped by every lambda that
    goes over them all, which is what stops a departed server costing Discord
    calls every hour; its days, streaks and settings stay put for KEPT_ONCE_GONE,
    so a re-add within that time resumes instead of starting over, and clears the
    mark on the next hour.
    """
    present = fetch_bot_guild_ids(_session)
    if not present:
        # Nothing came back. That is a bad token or a bad response, not every
        # server leaving at once -- and acting on it would disarm the bot
        # everywhere at the first Discord wobble.
        print('membership: guild list came back empty, leaving marks alone')
        return set()

    absent = set()
    for cfg in store.all_configs():
        gid = cfg['guild_id']
        if not gid:
            continue
        if gid in present:
            if cfg['missing_since']:
                store.clear_missing(gid)
                print(f'membership: guild {gid} has the bot again, mark cleared')
        else:
            absent.add(gid)
            if not cfg['missing_since']:
                store.mark_missing(gid)
                print(f'membership: guild {gid} no longer has the bot, marked '
                      f'(data kept; it will be skipped until the bot is re-added)')
    return absent


def process_guild(cfg, is_test, test_channel_id, days_back=1):
    """Post one guild's daily scoreboard if it is due, then settle its rotation.

    Two stages on one hourly tick, sharing a single parse of the closed day:
    the rotation draw (draw_rotation: day start, independent of the board) and
    the board (post_blocked: post hour, last_posted_day). The draw goes first,
    and "Today's games" is announced after both -- on any tick that drew, and
    on any tick that posted the board, so a guild whose post hour is later gets
    it at day start and again under the scoreboard, unless rotation_announce
    switches that post off and leaves the draw alone. Test runs skip the
    board's timing gates, post to the test channel, never pin, and write
    nothing at all: not last_posted_day, not the rotation, not the day archive.
    They read the real table and parse the real scores channels, so what they
    render is exactly what a live run would -- they just leave no trace.

    days_back selects the day the board scores, counting back from the guild's
    current day: 1 (the default, and the only value the schedule ever uses) is
    the closed day. 0 scores today, which is a preview only -- the day is still
    open, so it is rendered but never persisted; see the guard below.
    """
    gid = cfg['guild_id']
    t0 = time.time()

    def note(msg):
        print(f'[guild {gid} t+{time.time() - t0:.2f}s] {msg}')

    board = cfg[store.BOARD_CHANNEL]
    if not board:
        return 'board channel not configured (run /setup)'

    tz = ZoneInfo(cfg['timezone'])
    now_local = datetime.now(tz)
    today = reference_date(now_local, tz, cfg['hours_after_midnight'])
    scored = reference_date(now_local, tz, cfg['hours_after_midnight'],
                            days_back=days_back)
    day = store.day_str(scored)
    today_day = store.day_str(today)
    blocked = post_blocked(cfg, is_test, now_local, day)
    board_due = blocked is None
    # Monotonic in the day, exactly like set_rotation's condition: a stored draw
    # that already names today (or, after a timezone or day-start edit moved the
    # boundary, a later day) is left alone rather than redrawn hourly.
    draw_due = cfg['rotation_enabled'] and today_day > (cfg['rotation_day'] or '')
    # Test runs settle the rotation whatever the clock says: a throwaway draw on
    # a fresh day, the live set otherwise, and neither is ever written.
    rotation_due = draw_due or (cfg['rotation_enabled'] and is_test)
    if not board_due and not rotation_due:
        return blocked

    # One fetch and one parse of the closed day, shared by both stages: every
    # scores channel, read as one.
    by_channel = fetch_day(_session, store.input_channels(cfg), scored, tz,
                           cfg['hours_after_midnight'])
    messages = merged(by_channel)
    note(f'fetched {len(messages)} messages from {len(by_channel)} channel(s)')

    if board_due:
        if not messages:
            board_due, blocked = False, 'no messages in the scores channels'
        elif not is_test and scoreboard_posted_today(by_channel.get(board, ()), tz, now_local):
            # Heal a marker lost to a partial failure (or a manual post) so
            # later ticks skip cheaply. The rotation draw is not part of the
            # post any more, so it needs no healing of its own -- it lands
            # below on its own schedule. Checked before the avatar pool and the
            # parse, so a healed tick pays for neither.
            store.set_last_posted(gid, day)
            board_due = False
            blocked = f'scoreboard already in channel; marked {day} posted'

    # The rotation stage wants the same parse the board does, for two reasons.
    # Swap mode earns membership from the closed day's participation -- but only
    # when a rotation it can seed from actually governed that day. Every mode
    # needs it for the announcement's streak ordering: the aggregates are not
    # folded through the closed day until the board runs at post hour, which is
    # hours after this tick, so the parse is the only record of that day here.
    covered = None
    if board_due or rotation_due:
        covered = read_day(_session, cfg, scored, messages)
        note(f'parsed {sum(len(v) for v in covered.results.values())} game results')

    parts, response = [], None

    # Day start first: the draw lands and persists before the board goes out,
    # so a post that fails can never cost the day its rotation. Announcing is a
    # separate step below -- it has to sit UNDER the board in the channel.
    rotation_today = None
    if draw_due:
        rotation_today = draw_rotation(cfg, is_test, day, today_day, covered.results)
        drew = (f'rotation {today_day}: {", ".join(rotation_today)}' if rotation_today
                else 'rotation: no games to draw from')
        note(drew)
        parts.append(drew)

    if board_due:
        # Two independent reasons to hold the write back: a test run must leave
        # the table exactly as it found it, and an open day has no business
        # being archived at all. Reads are unaffected: the board still shows
        # real streaks either way.
        note(persist_results(covered, write=not is_test and days_back >= 1))
        post_to = test_channel_id if is_test else board
        response = post_board(post_to, covered, live=days_back == 0)
        note('posted scoreboard')
        parts.append(f'TEST: posted {day} scoreboard to {post_to}' if is_test
                     else f'posted {day}')
    else:
        parts.append(blocked)

    # Two triggers, one per thing worth standing next to: the draw itself, and
    # the board -- the post that actually notifies the channel. A default config
    # puts both on one tick and so gets one post; a later post hour gets the
    # list at day start and again under the board. A board that never posts
    # (empty scores channels, a marker healed from a manual post) costs only the
    # second, never the day-start one.
    #
    # rotation_announce silences both triggers without touching the draw above:
    # the day still gets its rotation, and every other consumer still narrows to
    # it -- the server just does not get the extra message.
    announce_due = (cfg['rotation_enabled'] and cfg['rotation_announce']
                    and (draw_due or response is not None or is_test))
    todays_rotation = (rotation_today or stored_rotation(cfg, today_day)) \
        if announce_due else None

    if todays_rotation:
        # Today's games, built for today: only the emoji, title and (static)
        # URL reach the buttons, but the day the header is about is this one.
        # The board channel's either way, so a guild with the board off still
        # gets the announcement where the board would be.
        channel = test_channel_id if is_test else board
        todays_games = build_games(compute_puzzle_numbers(today), store.counted_games(cfg))
        # The CLOSED day's streaks, not today's. On a tick without a board the
        # fold is still hours off, so the aggregates stop at the day before the
        # closed one -- gathering for today would ask display_streak "alive
        # through yesterday?" of a table that has never seen yesterday and get
        # 0 for every game, collapsing the streak tier of the ordering below.
        streaks = covered.streaks
        if streaks:
            # ...then re-based from the closed day onto today. A streak alive
            # through the day BEFORE it still reads live there (it was still
            # extendable then), but nothing that went unscored on the closed day
            # carries a streak into this one.
            scorers = scoring_players(covered.results, covered.games, cfg['minimum_players'])
            streaks = {**streaks, 'games': {key: n if scorers.get(key) else 0
                                            for key, n in streaks['games'].items()}}
        announce_rotation(channel, todays_rotation, todays_games, streaks)
        # The draw line above already lists the games on a tick that drew them.
        announced = f'announced {today_day}'
        if not draw_due:
            announced += f': {", ".join(todays_rotation)}'
        note(announced)
        parts.append(announced)

    # Pinning last keeps Discord's "pinned a message" notice below the
    # announcement, so the board and today's games stay adjacent.
    if response and not is_test:
        note(rotate_pin(board, response['id'], cfg['pin_keep_days']))
        store.set_last_posted(gid, day)
    # A post that went through in the board channel -- the board, or Today's
    # games beside it -- ends a refusal the sticky's channel was told about.
    took_post = response is not None or bool(todays_rotation)
    if took_post and cfg['board_refused_since'] and not is_test:
        note(end_board_refusal(cfg))
    return '; '.join(parts)


# --- A board channel that refuses the bot -----------------------------------------
# A refused post fails the board stage every hour it is due, and only the logs
# would know. The sticky's channel is the one place left to say so -- as long
# as it is not the board channel itself; the extra scores channels hear only
# replies to their own results. It is said once per refusal: board_refused_since marks it
# said, and the first post to go through in the board channel again clears it
# (process_guild).

REFUSED_NOTE = ("⚠️ I can't post in the board channel, <#{board}>. An admin can give my "
                "role {permissions} in that channel's permissions, or pick another board "
                "channel with `/setup`.")


def board_refused(cfg, error):
    """True when `error` is Discord refusing the bot in the guild's board
    channel -- the board or Today's games, whichever met it first -- and that
    channel is not the sticky's, where the note about it goes."""
    response = getattr(error, 'response', None)
    board = cfg[store.BOARD_CHANNEL]
    return (response is not None and response.status_code == 403
            and bool(board) and board != store.sticky_channel(cfg)
            and f'/channels/{board}/' in response.url)


def board_missing_permissions(channel_id):
    """What the board needs in channel_id that the bot doesn't hold. A channel
    the bot can't see answers nothing about the rest, so that is all of it."""
    needs = CHANNEL_NEEDS[store.BOARD_CHANNEL]
    r = _session.get(f'{DISCORD_API_BASE}/channels/{channel_id}')
    if r.status_code == 403:
        return needs
    r.raise_for_status()
    return bot_missing_permissions(_session, r.json(), needs, DISCORD_BOT_ID)


def note_board_refused(cfg):
    """Tell the sticky's channel what the board channel is refusing the bot, once
    for as long as the refusal lasts: a guild already marked is quiet without
    a call. Returns a note for the summary and never raises, since it runs in
    the board stage's failure path.

    Silent and mention-free like Today's games: it is there for whoever reads
    the channel next, not a push to everyone in it. Marked before it is sent,
    so a double-fired tick posts it once, and unmarked if the send fails, so
    the next refusal tries again rather than the server never hearing of it.
    """
    if cfg['board_refused_since']:
        return f"refusal noted already, at {cfg['board_refused_since']}"
    gid, board = cfg['guild_id'], cfg[store.BOARD_CHANNEL]
    try:
        missing = board_missing_permissions(board)
        if not missing:
            return 'refused, though the board channel grants what the board needs'
        if not store.mark_board_refused(gid):
            return 'refusal noted already'
        try:
            _session.post(f'{DISCORD_API_BASE}/channels/{store.sticky_channel(cfg)}/messages', json={
                'content': REFUSED_NOTE.format(board=board, permissions=permission_list(missing)),
                'flags': FLAG_SUPPRESS_NOTIFICATIONS,
                'allowed_mentions': {'parse': []},
            }).raise_for_status()
        except Exception:
            store.clear_board_refused(gid)
            raise
        named = ', '.join(permission_names(missing))
        return f"noted the refusal in the sticky's channel: needs {named}"
    except Exception as e:
        return f'refusal note FAILED {type(e).__name__}: {e}'


def end_board_refusal(cfg):
    """The board channel just took a post: clear the refusal mark, so the next
    refusal gets a note of its own. Returns a note; never raises, since the
    post it follows has already gone out."""
    try:
        store.clear_board_refused(cfg['guild_id'])
        return 'board channel takes posts again: refusal mark cleared'
    except Exception as e:
        return f'refusal mark not cleared, the next post retries -- {type(e).__name__}: {e}'


# --- Commentary: the hourly posts between boards ----------------------------------
# The third stage on the tick, at commentary's HOURLY cadence (the sticky pass
# runs the STICKY one). commentary.py decides what to say (pure); this side
# gathers the tick's inputs from the live channel and the store, sends the
# post, and records the outcome. See the module docstring there for the shape.

def build_tick(cfg, now_local):
    """Everything commentary.evaluate needs about this guild's day: one read
    of the scores channels, the aggregate partition, the day's state."""
    gid, tz = cfg['guild_id'], now_local.tzinfo
    today = reference_date(now_local, tz, cfg['hours_after_midnight'])
    so_far = read_day(_session, cfg, today, merged(
        fetch_day(_session, store.input_channels(cfg), today, tz, cfg['hours_after_midnight'])))
    try:
        aggs = guild_aggs(gid)
    except Exception as e:
        print(f'commentary: aggregate read failed, no roster -- {type(e).__name__}: {e}')
        aggs = {}
    try:
        state = store.get_commentary(gid, so_far.day)
    except Exception as e:
        print(f'commentary: state read failed, starting blank -- {type(e).__name__}: {e}')
        state = {}
    return commentary.make_tick(so_far, now_local, aggs, state, DISCORD_BOT_ID)


def commentary_tick(cfg, is_test, test_channel_id, samples=False):
    """Post this hour's commentary for one guild, if any is due.

    Posts go where each one says (commentary.Post.channel): the sticky's
    channel, where the players are, or beside the result a reply answers; on
    a test run, to the test channel, which reads the real channels and the
    real state but writes nothing back. samples renders one post per registered message
    kind from fabricated events instead of evaluating the hour: the preview.
    """
    if not cfg[store.BOARD_CHANNEL]:
        return 'commentary: board channel not configured (run /setup)'
    now_local = datetime.now(ZoneInfo(cfg['timezone']))
    tick = build_tick(cfg, now_local)

    def channel(post):
        return test_channel_id if is_test else post.channel

    if samples:
        posts = commentary.samples(tick)
        for post in posts:
            send_commentary(_session, channel(post), post)
        return f'commentary samples: {len(posts)} posted'
    post = commentary.evaluate(tick, commentary.HOURLY)
    if not post:
        return f"commentary: {commentary.blocked(tick) or 'nothing to say'}"
    # Record before posting, for the reason sticky_lambda.run_commentary gives:
    # a lost post beats a repeated one.
    if not is_test:
        store.record_commentary(cfg['guild_id'], tick.day, post.event_ids)
    send_commentary(_session, channel(post), post)
    return f'commentary: posted {post.kind}'


# --- The leaderboard channel ------------------------------------------------------

def leaderboard_tick(cfg, is_test, test_channel_id):
    """Keep the leaderboard channel's picture through the last day on record. It
    is drawn once for each, so on most ticks there is nothing to do.

    The config is read again, because the board stage may only just have moved
    last_finalized_day on; a read too soon to see that leaves it to the next
    hour. A test run posts the picture to the test channel and records nothing.
    """
    cfg = store.get_config(cfg['guild_id'])
    end = cfg['last_finalized_day']
    if not end:
        return 'leaderboard: waiting for a first day'
    if not is_test:
        did = keep_posted(_session, cfg, store.LEADERBOARD_CHANNEL,
                          Showing(end, lambda: server_leaderboard(_session, cfg)))
        return f'leaderboard: {did}'
    picture = server_leaderboard(_session, cfg)
    if picture is None:
        return 'leaderboard: nothing to show yet'
    post_silently(_session, test_channel_id, picture)
    return f'TEST: posted the leaderboard through {end} to {test_channel_id}'


# --- Erasing ----------------------------------------------------------------------
# What a player asks for on /settings, and what PRIVACY.md promises everyone in a
# server that has removed the bot. It is the tick's last stage because the table can
# only write so much an hour: an archive is a write for every day in it, and the boards
# come first. A run that is cut short leaves the rest to the next hour's.

# How long a server's data waits for the bot to be added back, as PRIVACY.md says.
KEPT_ONCE_GONE = timedelta(days=30)


def erase_players(cfg):
    """Erase everyone in a server who has asked to be (store.opt_out)."""
    for user_id in cfg['to_erase']:
        store.erase_player(cfg['guild_id'], user_id)
    return f"erased {len(cfg['to_erase'])} player(s) who asked"


def erase_server(cfg):
    """Erase everything about a server that has been without the bot for too long."""
    store.erase_guild(cfg['guild_id'])
    return f"erased: the bot has been gone since {cfg['missing_since']}"


def erase_due(configs, gone):
    """Erase what is due in any of `configs`, the servers without the bot included. gone
    holds the ids of those the bot is known to be out of as of this tick, not from an
    older mark: one that has just been added back must not lose everything. One server
    an hour, the longest gone first, so that several falling due together don't use up
    what the table can write."""
    for cfg in configs:
        if cfg['to_erase']:
            did, _ = attempt('erasing players', erase_players, cfg)
            print(f"guild {cfg['guild_id']}: {did}")
    cutoff = datetime.now(timezone.utc) - KEPT_ONCE_GONE
    overdue = [cfg for cfg in configs if cfg['guild_id'] in gone and cfg['missing_since']
               and datetime.fromisoformat(cfg['missing_since']) < cutoff]
    for cfg in sorted(overdue, key=lambda c: c['missing_since'])[:1]:
        did, _ = attempt('erasing server', erase_server, cfg)
        print(f"guild {cfg['guild_id']}: {did}")


def attempt(name, stage, *args):
    """(what one stage of a guild's tick did, what stopped it or None). Each
    stands in its own right: a failed board must not cost the hour its
    commentary, nor the reverse."""
    try:
        return stage(*args), None
    except Exception as e:
        traceback.print_exc()
        return f'{name} FAILED {type(e).__name__}: {e}', e


def lambda_handler(event, context):
    """Hourly tick: for every guild, post the daily scoreboard if it is due,
    draw today's rotation if the day has rolled over, post what the commentary
    has to say this hour, and bring the leaderboard up to date. Then erase whatever
    is due to be.

    One rule per stage rather than one schedule per guild: the tick fires every
    hour and each guild's own timezone, day-start hour and post hour decide what
    happens on it. The guild list comes from the table each invocation, so a
    server onboarded via /setup is picked up with no deploy or schedule change.
    Event keys:
      test             any value: post to the test channel, skip gates, no
                       writes of any kind
      test_channel_id  overrides the TEST_CHANNEL_ID env for this run
      guild_id         only process this guild
      days_back        which day the board scores, counting back from the
                       guild's current day (default 1, the closed day). 0
                       scores today so far -- a preview, never persisted.
      commentary       test mode only. true runs the commentary stage alone,
                       for every guild whether or not it has it switched on
                       (the real hour's evaluation, to the test channel);
                       'samples' posts one example of every message kind
                       instead. Absent, a test run does what a real one
                       does: the stage runs for guilds that have it on.
      leaderboard      the same for the leaderboard: test mode only, and true
                       posts every guild's, channel or no channel.
    """
    event = event if isinstance(event, dict) else {}
    is_test = 'test' in event
    test_channel_id = event.get('test_channel_id') or os.getenv('TEST_CHANNEL_ID')
    if is_test and not test_channel_id:
        return {'statusCode': 400,
                'body': json.dumps('test mode needs test_channel_id in the event '
                                   'or TEST_CHANNEL_ID in the env')}
    try:
        days_back = int(event.get('days_back', 1))
    except (TypeError, ValueError):
        return {'statusCode': 400,
                'body': json.dumps(f'days_back must be an integer, '
                                   f'got {event["days_back"]!r}')}
    if days_back < 0:
        return {'statusCode': 400,
                'body': json.dumps('days_back must be 0 or more')}

    configs = store.all_configs()
    if event.get('guild_id'):
        configs = [c for c in configs if c['guild_id'] == str(event['guild_id'])]

    # Guilds the bot is no longer in are dropped before any work is done. The
    # reconcile gets its own guard, like the stages below: a Discord
    # hiccup here must not cost the hour its boards. When it cannot run -- a
    # test run, or a failed call -- the stored marks stand in for it.
    absent = {c['guild_id'] for c in configs if c['missing_since']}
    known_gone = set()
    if not is_test:
        try:
            absent = known_gone = reconcile_membership()
        except Exception as e:
            traceback.print_exc()
            print(f'membership reconcile FAILED {type(e).__name__}: {e}')
    every_config = configs
    configs = [c for c in configs if c['guild_id'] not in absent]

    commentary_mode = event.get('commentary') if is_test else None
    leaderboard_mode = event.get('leaderboard') if is_test else None
    every_stage = not (commentary_mode or leaderboard_mode)

    summary = {}
    for cfg in configs:
        gid = cfg['guild_id']
        parts = []
        if every_stage:
            did, error = attempt('board', process_guild, cfg, is_test, test_channel_id, days_back)
            parts.append(did)
            if error and not is_test and board_refused(cfg, error):
                parts.append(note_board_refused(cfg))
        if commentary_mode or (every_stage and cfg['commentary_enabled']
                               and cfg[store.BOARD_CHANNEL]):
            did, _ = attempt('commentary', commentary_tick, cfg, is_test, test_channel_id,
                             commentary_mode == 'samples')
            parts.append(did)
        if leaderboard_mode or (every_stage and (cfg[store.LEADERBOARD_CHANNEL]
                                                 or cfg['leaderboard_message'])):
            did, _ = attempt('leaderboard', leaderboard_tick, cfg, is_test, test_channel_id)
            parts.append(did)
        summary[gid] = '; '.join(parts)
        print(f'guild {gid}: {summary[gid]}')

    if not is_test:
        erase_due(every_config, known_gone)

    if not summary:
        summary = 'no guilds configured'
    return {'statusCode': 200, 'body': json.dumps(summary)}


if __name__ == '__main__':
    # No argument runs the plain test event, so the documented post-change
    # check stays `python3 src/lambda_function.py`. Pass a fixture path (or
    # inline JSON) to run any other one:
    #   dotenv run -- python3 src/lambda_function.py tests/events/daily/scoreboard_today.json
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg:
        event = json.loads(arg if arg.lstrip().startswith('{') else open(arg).read())
    else:
        event = {'test': True}
    print(lambda_handler(event, None))
