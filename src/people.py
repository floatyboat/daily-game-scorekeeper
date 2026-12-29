"""Who a server's people are, as Discord shows them: everyone's name and
avatars, and whose avatar is over which grid in a Wordle app image."""
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import store
from draw import drawable
from game_parser import WORDLE_BOT_ID, _avatar_ahash
from scoreboard import DISCORD_API_BASE, guild_aggs

CDN = 'https://cdn.discordapp.com'
AVATAR_SIZE = 128       # px; about what a face takes in the largest drawing of one
DOWNLOADS = 16          # avatars fetched at once


@dataclass(frozen=True)
class Person:
    name: str
    username: str
    logo: str           # the colored Discord logo that stands in for an avatar
    avatars: tuple      # the URL of each avatar they have set, this server's first

    @property
    def face(self):
        """The image Discord shows for them."""
        return self.avatars[0] if self.avatars else self.logo


def person(user, member=None, guild_id=None):
    """A Person off the payloads Discord sends: a user, and with it their
    membership in guild_id when that is known. Discord shows a member's server
    profile everywhere inside that server, over the account's own."""
    uid, member, avatars = user['id'], member or {}, []
    if member.get('avatar'):
        avatars.append(f'{CDN}/guilds/{guild_id}/users/{uid}/avatars/{member["avatar"]}.png')
    if user.get('avatar'):
        avatars.append(f'{CDN}/avatars/{uid}/{user["avatar"]}.png')
    username = user.get('username') or 'someone'
    return Person(
        name=member.get('nick') or user.get('global_name') or username, username=username,
        logo=f'{CDN}/embed/avatars/{(int(uid) >> 22) % 6}.png',
        avatars=tuple(f'{url}?size={AVATAR_SIZE}' for url in avatars))


def people_in(messages):
    """{uid: Person} for everyone who posted one of these messages, or had an
    app post it, at no further call. The messages carry accounts only: neither
    the nickname nor the avatar somebody has set for the server. The apps
    themselves are left out."""
    found = {}
    for msg in messages:
        for user in (msg.get('author'), (msg.get('interaction_metadata') or {}).get('user')):
            if user and not user.get('bot'):
                found.setdefault(user['id'], person(user))
    return found


# --- A server's members ---------------------------------------------------------
# One request per 1000 members, via the Server Members Intent, rather than one
# per player: GET /guilds/{id}/members/{user} allows five a second.
MEMBER_PAGE = 1000
MAX_MEMBER_PAGES = 10    # 10k members; past that the rest go by their accounts

# Read again after a while, so a new nickname or avatar is picked up, but not
# on every run of a pass that comes round each minute.
MEMBERS_TTL = 900     # seconds
MEMBERS_RETRY = 60    # after a failed read, sooner than after a good one
_members_cache = {}   # guild_id -> (expires, {uid: Person})


def _fetch_members(session, guild_id):
    members, after = {}, None
    for _ in range(MAX_MEMBER_PAGES):
        url = f'{DISCORD_API_BASE}/guilds/{guild_id}/members?limit={MEMBER_PAGE}'
        r = session.get(f'{url}&after={after}' if after else url)
        r.raise_for_status()
        page = r.json()
        members.update({m['user']['id']: person(m['user'], m, guild_id) for m in page})
        if len(page) < MEMBER_PAGE:
            break
        after = page[-1]['user']['id']
    return members


def server_members(session, guild_id):
    """{uid: Person} for every member of the server, behind MEMBERS_TTL.

    A failed read keeps serving the previous answer (or none) and retries on a
    shorter clock, so a lost intent or a passing 5xx costs nicknames and server
    avatars for a while and nothing else."""
    if not guild_id:
        return {}
    expires, members = _members_cache.get(guild_id, (0, {}))
    if expires > time.monotonic():
        return members
    try:
        members, ttl = _fetch_members(session, guild_id), MEMBERS_TTL
    except Exception as e:
        print(f'members of {guild_id} not read, going by accounts -- {type(e).__name__}: {e}')
        ttl = MEMBERS_RETRY
    _members_cache[guild_id] = (time.monotonic() + ttl, members)
    return members


# --- Avatars --------------------------------------------------------------------
# Kept for the life of the process: an avatar's URL carries Discord's own hash
# of it, so a changed one is a new URL and an old one never goes stale.
_avatar_cache = {}   # url -> bytes


def _fetch_avatar(session, url):
    if url not in _avatar_cache:
        try:
            r = session.get(url, timeout=3)
            r.raise_for_status()
        except Exception:
            return None
        _avatar_cache[url] = r.content
    return _avatar_cache[url]


def fetch_avatars(session, urls):
    """{url: its image, or None when it can't be had}, fetched side by side."""
    urls = list(urls)
    with ThreadPoolExecutor(DOWNLOADS) as downloads:
        return dict(zip(urls, downloads.map(lambda url: _fetch_avatar(session, url), urls)))


# --- For the pictures -----------------------------------------------------------

def _account(session, uid):
    """Somebody who has left the server and posted nothing lately, by their
    account, or a stand-in when even that can't be read."""
    try:
        r = session.get(f'{DISCORD_API_BASE}/users/{uid}')
        r.raise_for_status()
        return person(r.json())
    except Exception as e:
        print(f'account {uid} not read -- {type(e).__name__}: {e}')
        return person({'id': uid})


class Roster:
    """What to call the people of one server, and their faces, looked up as they
    are asked for and once each, so built once per pass. `messages`, the ones the
    caller has read, name whoever posted them should the member list not."""

    def __init__(self, session, guild_id, messages=()):
        self._session, self._guild_id, self._messages = session, guild_id, messages
        self._found = {}

    @cached_property
    def _posters(self):
        return people_in(self._messages)

    def person(self, uid):
        if uid not in self._found:
            self._found[uid] = (server_members(self._session, self._guild_id).get(uid)
                                or self._posters.get(uid) or _account(self._session, uid))
        return self._found[uid]

    def name(self, uid):
        """Their name as a picture can draw it, else their username."""
        who = self.person(uid)
        return drawable(who.name).strip() or drawable(who.username)

    def avatars(self, uids):
        """{uid: the image of their face}, without whoever's can't be had."""
        faces = {uid: self.person(uid).face for uid in uids}
        images = fetch_avatars(self._session, set(faces.values()))
        return {uid: images[url] for uid, url in faces.items() if images[url]}


# --- Whose grid is whose --------------------------------------------------------
# The Wordle app draws one image for everyone playing at the time, a face over
# each grid, so the face is what says whose a grid is (game_parser._match_avatar).

INITIAL_FONT = str(Path(__file__).parent / 'fonts' / 'Rubik-700.ttf')


def _group_games(messages, checker):
    """The Wordle app's messages in the window that show several players."""
    return [msg for msg in messages
            if (msg.get('author') or {}).get('id') == WORDLE_BOT_ID and checker(msg['timestamp'])
            and any('finished games' in (att.get('description') or '')
                    for att in msg.get('attachments') or ())]


def _named_in(games, members):
    """The members the app's own words name: 'Ana and Ben were playing', or
    just the first of more: 'Ana and 2 others were playing'."""
    names = {name for msg in games
             for name in re.sub(r' (was|were|is|are) playing$', '', msg['content']).split(' and ')}
    return {uid for uid, who in members.items() if who.name in names}


def _known_players(guild_id):
    try:
        return store.known_players(guild_aggs(guild_id)) if guild_id else set()
    except Exception as e:
        print(f'avatar pool: no roster, going by who posted -- {type(e).__name__}: {e}')
        return set()


def _avatar_hash(data):
    from PIL import Image     # here, so a pass with no image to read never loads it
    try:
        return _avatar_ahash(Image.open(io.BytesIO(data)).convert('RGB'))
    except Exception:
        return None


def _initial_hash(name):
    """The face the app gives someone with no avatar: their initial, white on
    a flat color, its capitals a little over half as tall as the circle."""
    from PIL import Image, ImageDraw, ImageFont
    side, size = 128, 102
    face = Image.new('L', (side, side), 128)
    font = ImageFont.truetype(INITIAL_FONT, size)
    baseline = (side + size * 0.7) / 2     # a Rubik capital stands 0.7 of its size
    ImageDraw.Draw(face).text((side / 2, baseline), name[0].upper(), 255, font=font, anchor='ms')
    return _avatar_ahash(face)


def build_avatar_pool(session, messages, checker, guild_id=None):
    """{uid: (face hash, ...)}: who may be behind a grid in a Wordle app image
    of several players.

    Anybody can join a game someone else posted without posting themselves, so
    the candidates are every member the server has a result from and every
    member the app names, besides whoever posted in the window. Someone with a
    server avatar carries both of theirs, since the app may draw either, and
    someone with none carries their initial.

    Built only when the window holds such an image, since it costs a download
    per picture the first time: a channel the app doesn't post in pays an
    in-memory scan of messages the caller already has.
    """
    games = _group_games(messages, checker)
    if not games:
        return {}
    members, candidates = server_members(session, guild_id), people_in(messages)
    here = _known_players(guild_id) | _named_in(games, members) | candidates.keys()
    candidates.update({uid: members[uid] for uid in here if uid in members})
    found = fetch_avatars(session, {url for who in candidates.values() for url in who.avatars})
    hashes = {url: _avatar_hash(data) for url, data in found.items() if data}
    pool = {}
    for uid, who in candidates.items():
        faces = ([hashes.get(url) for url in who.avatars] if who.avatars
                 else [_initial_hash(who.name)])
        if any(face is not None for face in faces):
            pool[uid] = tuple(face for face in faces if face is not None)
    return pool
