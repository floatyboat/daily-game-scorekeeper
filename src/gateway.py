"""Discord's gateway, the websocket it sends a server's messages down as they are
posted. Its webhooks and the interactions endpoint carry commands and clicks but
no messages, so hearing one takes a connection that is held open (Line).
"""
import json
import random
import ssl
import time

import requests
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from scoreboard import DISCORD_API_BASE, make_session

# What to be told about: messages posted, edited and deleted in the servers the
# bot is in. This intent isn't a privileged one. Without the one that is,
# MESSAGE_CONTENT, an event says who posted where but not what, which is all the
# listener needs: the pass it starts reads the channel for itself.
GUILD_MESSAGES = 1 << 9

DISPATCH, HEARTBEAT, IDENTIFY, RECONNECT, INVALID_SESSION, HELLO, HEARTBEAT_ACK = (
    0, 1, 2, 7, 9, 10, 11)

# Discord resets the token of a bot that starts more sessions in a day than it is
# allowed, a thousand, which would take the whole bot down with the line. So a
# line that keeps dropping stops short of that and waits for the count to reset.
SESSIONS_SPARE = 100

# The certificate authorities requests trusts, so that both ways of reaching Discord
# go by the same ones. Left alone, a websocket goes by the machine's, and a Mac's
# Python can come without any.
_tls = ssl.create_default_context(cafile=requests.certs.where())

NAME = 'daily-game-bot'     # how the connection introduces itself
HELLO_WITHIN = 20       # seconds a new connection has to say hello
STEADY = 60             # seconds a session lasts before its loss counts as a first one
LONGEST_WAIT = 60       # most seconds between two tries


class Dropped(Exception):
    """The connection is no use any more, and why."""


class Line:
    """The bot's connection to the gateway, kept up for as long as next() is
    called: it connects on the first call, and again whenever Discord ends the
    session.

    Every connection starts a new session rather than resuming the last one, so
    what was posted in between isn't heard. A session opens with a READY event,
    and that is the caller's cue to go and look for itself.
    """

    def __init__(self, token):
        self._token = token
        self._http = make_session(token)
        self._socket = None
        self._drops = 0         # in a row, none of the sessions steady
        self._try_at = 0        # when to connect next
        self._ready_at = None
        self.up = False         # whether messages are being heard, from READY on

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._hang_up()

    def next(self, timeout):
        """The next event as (name, data), or None after about `timeout` seconds
        without one."""
        try:
            if self._socket is None:
                wait = self._try_at - time.monotonic()
                if wait > 0:
                    time.sleep(min(wait, timeout))
                    return None
                self._dial()
            return self._listen(timeout)
        except (Dropped, OSError, WebSocketException, requests.RequestException) as e:
            self._redial(e)
            return None

    def _dial(self):
        response = self._http.get(f'{DISCORD_API_BASE}/gateway/bot')
        response.raise_for_status()
        gateway = response.json()
        left = gateway['session_start_limit']['remaining']
        if left < SESSIONS_SPARE:
            raise Dropped(f'only {left} session starts left today')
        # The heartbeat below is the keepalive, so the library's own is off.
        self._socket = connect(f"{gateway['url']}/?v=10&encoding=json", ssl=_tls,
                               ping_interval=None, compression=None, max_size=None,
                               close_timeout=2)
        self._sequence = None
        # The hello is awaited like the answer to a heartbeat already sent.
        self._answered, self._beat_at = False, time.monotonic() + HELLO_WITHIN

    def _redial(self, reason):
        """Hang up, and set when to try again: soon the first time, then twice as
        long after each drop that follows on the last."""
        steady = self._ready_at and time.monotonic() - self._ready_at > STEADY
        self._drops = 1 if steady else self._drops + 1
        wait = min(2 ** self._drops, LONGEST_WAIT) * random.uniform(0.5, 1)
        self._try_at = time.monotonic() + wait
        print(f'gateway: dropped, trying again in {wait:.0f}s -- {type(reason).__name__}: {reason}')
        self._hang_up()

    def _hang_up(self):
        socket, self._socket, self._ready_at, self.up = self._socket, None, None, False
        if socket:
            socket.close()

    def _listen(self, timeout):
        until = time.monotonic() + timeout
        while (now := time.monotonic()) < until:
            if now >= self._beat_at:
                self._beat()
            try:
                frame = json.loads(self._socket.recv(timeout=min(until, self._beat_at) - now))
            except TimeoutError:
                continue
            op, data = frame['op'], frame['d']
            if op == DISPATCH:
                self._sequence = frame['s']
                if frame['t'] == 'READY':
                    self._ready_at, self.up = time.monotonic(), True
                return frame['t'], data
            if op == HELLO:
                self._interval = data['heartbeat_interval'] / 1000
                self._answered = True
                self._beat_at = time.monotonic() + self._interval * random.random()
                self._send(IDENTIFY, {
                    'token': self._token, 'intents': GUILD_MESSAGES,
                    'properties': {'os': 'linux', 'browser': NAME, 'device': NAME}})
            elif op == HEARTBEAT:
                self._send(HEARTBEAT, self._sequence)
            elif op == HEARTBEAT_ACK:
                self._answered = True
            elif op in (RECONNECT, INVALID_SESSION):
                raise Dropped('Discord asked for a new session')
        return None

    def _beat(self):
        """The heartbeat Discord expects every so often. One it hasn't answered by
        the time the next is due means the connection is dead, however open it
        looks."""
        if not self._answered:
            raise Dropped('no answer from Discord')
        self._send(HEARTBEAT, self._sequence)
        self._answered, self._beat_at = False, time.monotonic() + self._interval

    def _send(self, op, data):
        self._socket.send(json.dumps({'op': op, 'd': data}))
