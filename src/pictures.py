"""The bot's pictures as posts: what each one is called, what it says to whoever
can't see it, the pings and links it can't hold itself, and the channels that
keep one up to date and at the bottom.
"""
import hashlib
import re
import textwrap
from typing import Callable, NamedTuple

import requests

import store
from boards import drawn, top_scores
from draw import png
from game_parser import BOARD_HEADING_EMOJI, MEDALS, game_link_button, plain_name
from history import SPECS, as_date, printed, short_date
from leaderboard import leaderboard
from scoreboard import (
    DISCORD_API_BASE, FLAG_IS_COMPONENTS_V2, FLAG_SUPPRESS_NOTIFICATIONS, MAX_MESSAGE_LENGTH,
    MAX_PLAY_GAMES, SCOREBOARD_FILE, Picture, button_rows, gallery, listing, posted_picture, send,
)
from stats import Window, place
from stats_card import stats_card

LIVE_FILE, TOP_SCORES_FILE, LEADERBOARD_FILE, STATS_FILE = (
    'live-scores.png', 'top-scores.png', 'leaderboard.png', 'stats.png')
MAX_ALT = 1024      # characters in a picture's description
MAX_NAMED = 3       # people a headline names before it counts the rest


def finished(file, alt, drawing, roster):
    """A draw.Drawing as the Picture to send, with everybody's face in it."""
    return Picture(file, textwrap.shorten(alt, MAX_ALT, placeholder='…'),
                   png(drawing, roster.avatars(drawing.players)))


# --- One day (a boards.Board) ---------------------------------------------------

def scoreboard_picture(board, roster):
    return finished(SCOREBOARD_FILE, _board_alt(board), drawn(board), roster)


def top_scores_picture(board, roster, counted_only=False):
    """boards.top_scores as a Picture, or None while there is nothing to show."""
    drawing = top_scores(board, counted_only)
    if drawing is None:
        return None
    said = [_said(board, level[0].game, level) for level in board.best(counted_only)]
    return finished(TOP_SCORES_FILE, _alt('Top scores', board, said), drawing, roster)


def _alt(title, board, parts):
    return '. '.join(filter(None, [f'{title} for {short_date(board.day.day)}', *parts]))


def _board_alt(board):
    totals = board.day.totals
    points = ', '.join(f'{board.name(uid)} {totals[uid]}'
                       for uid in board.players if totals.get(uid))
    return _alt('Scoreboard', board, [points, *(_said(board, game, board.day.games[game].values())
                                                for game in board.counted + board.others)])


def _said(board, game, results):
    """'Wordle: Ana 2/6, Ben 4/6'."""
    return f'{SPECS[game].title}: ' + ', '.join(
        f'{board.name(r.uid)} {printed(r)}' for r in sorted(results, key=lambda r: r.place))


def headline(board, runs, dethroned):
    """Who won the day, to go over its board and be what a phone shows of the pings
    under it: 'Ana won Monday. 3 in a row!', or on the day the crown changes hands,
    'Ana won Monday, dethroning Ben!'. runs and dethroned come from ServerDay.crown."""
    day = f'{as_date(board.day.day):%A}'
    winners = [uid for uid in board.players if uid in board.day.crowned]
    if not (board.closed and winners):
        return f"{BOARD_HEADING_EMOJI} {day}'s scores {'are in!' if board.closed else 'so far'}"
    won = f'{MEDALS[0]} {_people(board, winners)} won {day}'
    longest = max(runs.get(uid, 1) for uid in winners)
    if longest > 1:
        holders = [uid for uid in winners if runs.get(uid, 1) == longest]
        whose = '' if holders == winners else f' for {_people(board, holders)}'
        return f'{won}. {longest} in a row{whose}!'
    return f'{won}, dethroning {_people(board, dethroned)}!' if dethroned else f'{won}!'


def _people(board, uids):
    """Their names as a phrase: 'Ana, Ben and Cleo', or 'Ana, Ben, Cleo and 4 others'."""
    names = [plain_name(board.name(uid)) for uid in uids]
    others = len(names) - MAX_NAMED
    return listing(names if others < 2 else [*names[:MAX_NAMED], f'{others} others'])


def names_line(board):
    """A mention of everyone on the board, to go under its picture, which can't
    ping anybody: the podium in its medals, then the rest."""
    totals = board.day.totals
    places = {uid: place(totals[uid], totals.values()) for uid in board.players if totals.get(uid)}
    podium = [' '.join([medal, *(f'<@{uid}>' for uid, spot in places.items() if spot == n)])
              for n, medal in enumerate(MEDALS, 1) if n in places.values()]
    rest = [f'<@{uid}>' for uid in board.players if places.get(uid, len(MEDALS) + 1) > len(MEDALS)]
    return '\n'.join(filter(None, ['  '.join(podium), ' '.join(rest)]))


def named(posted):
    """The ids of everyone a posted board's message mentions (names_line)."""
    return set(re.findall(r'<@(\d+)>', f"{posted['content']}{posted['components']}"))


def play_buttons(board):
    """A button to play each game on the board, to go under its picture, which can't
    hold a link: in the order of its rows, and no more of them than /play has."""
    games = (board.counted + board.others)[:MAX_PLAY_GAMES]
    return button_rows([game_link_button(SPECS[game]) for game in games])


# --- The long run ---------------------------------------------------------------

def leaderboard_picture(days, end, roster, streak=0):
    """leaderboard.leaderboard as a Picture, or None while it has nothing to show."""
    drawing = leaderboard(days, end, roster.name, streak)
    if drawing is None:
        return None
    points = ', '.join(f'{roster.name(s.uid)} {s.points}' for s in Window(days, end).standings
                       if s.points)
    return finished(LEADERBOARD_FILE, f'Leaderboard through {short_date(end)}. '
                    f'Points in 30 days: {points}', drawing, roster)


def stats_picture(days, end, today, uid, roster):
    """stats_card.stats_card as a Picture, or None for somebody without a result."""
    drawing = stats_card(days, end, today, uid, roster.name)
    return drawing and finished(STATS_FILE, f"{roster.name(uid)}'s stats", drawing, roster)


# --- The channels that keep a picture up to date --------------------------------

class Showing(NamedTuple):
    """What belongs in a channel's one message."""
    key: str            # changes when the picture would
    draw: Callable      # () -> the Picture, or None while there is none to draw


def live_scores(session, board, roster, last_board, opted_out):
    """The Showing for the live scores channel, or None for leaving it as it is.
    Today's board (a boards.Board) from its first result on, and until then the
    picture of the last one posted: its message, or None for one that isn't
    yesterday's. One with somebody on it who has opted out since won't do."""
    if board.day.games:
        drawing = drawn(board)
        faces = [roster.person(uid).face for uid in sorted(drawing.players)]
        key = hashlib.sha256('\n'.join([drawing.body, *faces]).encode()).hexdigest()[:16]
        return Showing(key, lambda: finished(LIVE_FILE, _board_alt(board), drawing, roster))
    picture = posted_picture(last_board) if last_board else None
    if not picture or named(last_board).intersection(opted_out):
        return None
    return Showing(last_board['id'], lambda: _copied(session, picture, LIVE_FILE))


def _copied(session, picture, file):
    """A posted picture, downloaded to go into another message, as `file`. The
    address comes out of a message, so the bot's token stays behind."""
    response = session.get(picture.url, headers={'Authorization': None})
    response.raise_for_status()
    return Picture(file, picture.alt, response.content)


def keep_posted(session, cfg, field, showing):
    """Keep the one message of a picture channel up to date. It is edited in
    place, so it notifies nobody, follows its channel setting (field, a key of
    store.KEPT_MESSAGES), and is taken down when that is cleared. Somebody who
    opts out may be on the picture that is up, so that one is drawn again, or
    taken down when there is nothing to put in its place. Returns what was
    done, for the log."""
    slot, channel = store.KEPT_MESSAGES[field], cfg[field]
    was = cfg[slot]

    def take_down():
        session.delete(_message_url(was['channel'], was['message']))
        _record(cfg, slot, was, None)

    if was and was['channel'] != channel:
        take_down()
        was = None
    if not channel:
        return 'taken down'
    stale = was and set(cfg['opted_out']).difference(was.get('without', ()))
    if not stale and (showing is None or (was and was['shows'] == showing.key)):
        return 'unchanged'
    picture = showing and showing.draw()
    if picture is None and stale:
        take_down()
        return 'taken down'
    if picture is None:
        return 'nothing to show yet'
    sent = _edit(session, was, picture) if was else None
    did = 'updated' if sent else 'posted'
    if not sent:
        sent = post_silently(session, channel, picture)
    now = {'channel': channel, 'message': sent['id'], 'shows': showing.key,
           'without': cfg['opted_out']}
    if not _record(cfg, slot, was, now) and did == 'posted':
        session.delete(_message_url(channel, sent['id']))
        return 'left to the run that posted first'
    return did


def settle(session, cfg):
    """Keep the pictures at the bottom of their channels (store.picture_channels),
    as the sticky is in its own: each one that something has been posted below goes
    up again under it, silently, and the old message comes down. Returns what was
    done, for the log.

    A channel says itself which message is its last, so nobody's are read to find
    out. Either picture will do for that one, or two that share a channel would
    take turns for ever."""
    kept = {slot: cfg[slot] for slot in store.KEPT_MESSAGES.values()
            if cfg[slot] and cfg[slot]['channel'] in store.picture_channels(cfg)}
    ours = {was['message'] for was in kept.values()}
    buried = [slot for slot, was in kept.items()
              if _last_message_id(session, was['channel']) not in ours]
    moved = [_move_down(session, cfg, slot) for slot in buried]
    return f'{sum(moved)} moved down' if moved else 'at the bottom'


def _last_message_id(session, channel_id):
    channel = _seen(session, f'{DISCORD_API_BASE}/channels/{channel_id}')
    return channel and channel['last_message_id']


def _move_down(session, cfg, slot):
    """Post the picture of a kept message again, below everything in its channel,
    and delete whichever of the two isn't on record after that: the old one, or this
    one when another run has got there first. The picture is the message's own, which
    spares drawing it again. Returns whether it moved."""
    was = cfg[slot]
    message = _seen(session, _message_url(was['channel'], was['message']))
    if message is None:     # somebody deleted it, and the next update posts another
        return False
    picture = posted_picture(message)
    sent = post_silently(session, was['channel'], _copied(session, picture, picture.file))
    now = {**was, 'message': sent['id']}
    moved = _record(cfg, slot, was, now)
    session.delete(_message_url(was['channel'], (was if moved else now)['message']))
    return moved


def _record(cfg, slot, was, now):
    """store.swap_kept_message, with cfg kept in step: settle goes by it right after
    keep_posted."""
    swapped = store.swap_kept_message(cfg['guild_id'], slot, was, now)
    if swapped:
        cfg[slot] = now
    return swapped


def post_silently(session, channel_id, picture):
    return send(session, 'POST', f'{DISCORD_API_BASE}/channels/{channel_id}/messages',
                {'flags': FLAG_IS_COMPONENTS_V2 | FLAG_SUPPRESS_NOTIFICATIONS}, picture)


def post_pinging(session, channel_id, picture, title, names):
    """Post a picture under a title and over a line of names, and ping everyone in
    that line; returns the message.

    Text can only go under a picture in a Components V2 message, and phones show a
    ping from one of those without any of its text
    (https://github.com/discord/discord-api-docs/issues/7854). So it goes out as an
    ordinary message and is edited into a Components V2 one right away, which pings
    nobody again. When the edit fails it stays as it went out: the same things, with
    the picture last. More names than an ordinary message can hold are posted as
    Components V2 to begin with, since a ping without text beats none."""
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages'
    pings = {'allowed_mentions': {'parse': ['users']}}
    laid_out = {'flags': FLAG_IS_COMPONENTS_V2, **pings, 'components': [
        {'type': 10, 'content': f'### {title}'}, gallery(picture), {'type': 10, 'content': names}]}
    text = f'{title}\n{names}'
    if len(text) > MAX_MESSAGE_LENGTH:
        return send(session, 'POST', url, laid_out, picture)
    posted = send(session, 'POST', url, {'content': text, **pings}, picture)
    try:
        # The picture that is already there: by its id, and by the name gallery() asks for.
        kept = [{'id': posted['attachments'][0]['id'], 'filename': picture.file}]
        return send(session, 'PATCH', _message_url(channel_id, posted['id']),
                    {**laid_out, 'content': None, 'attachments': kept})
    except Exception as e:   # whatever it was, the post is out and mustn't go out again
        print(f'{picture.file}: left with its picture last -- {type(e).__name__}: {e}')
        return posted


def _message_url(channel_id, message_id):
    return f'{DISCORD_API_BASE}/channels/{channel_id}/messages/{message_id}'


def _seen(session, url):
    """What Discord has at an address, or None when it is gone or the bot isn't let
    in to see it."""
    response = session.get(url)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    return response.json()


def _edit(session, was, picture):
    """The kept message with a new picture in it, or None when it is gone."""
    try:
        return send(session, 'PATCH', _message_url(was['channel'], was['message']),
                    {'flags': FLAG_IS_COMPONENTS_V2}, picture)
    except requests.HTTPError as e:
        if e.response.status_code != 404:
            raise
        return None
