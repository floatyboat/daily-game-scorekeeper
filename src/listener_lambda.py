"""The listener: hears each message as it is posted, and has the sticky lambda go
over the server it was posted in, so the sticky, the reactions and the live scores
keep up with the channel instead of with a clock.

A Lambda gets fifteen minutes. So a new listener starts every ten, and once it is on
the line itself it takes over from the one before, which runs until then. The table
says who is on watch (store.get_watch): only that one starts passes, so that no server
gets two at once, and while there is none, the sticky lambda's own schedule does the
rounds.

Being on the line costs the same whether anybody plays or not. So when nobody has for
a while (SLEEP_AFTER), the listener leaves the servers to those rounds, and the ones
after it don't start listening until a round has come across another result.

What starts a pass (Watch):

- a message, or an edit, in a channel the server's results are read from;
- a change to its settings, whether from /setup or the daily lambda's own record of
  a board posted or a rotation drawn;
- each new hour on its clock, which is when its day can start, and which also picks
  up anything the others let through;
- the end of the talk below one of its pictures, which can then go back to the bottom
  of its channel.
"""
import hashlib
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import store
from game_parser import WORDLE_BOT_ID
from gateway import Line
from scoreboard import FLAG_SUPPRESS_EMBEDS

DISCORD_BOT_TOKEN = os.getenv('DISCORD_BOT_TOKEN')
STICKY_FUNCTION = 'daily-game-sticky'


def setting(name, default, kind=int):
    """A number that can be changed on the function itself, as an environment variable:
    the next listener to start goes by it, and no deploy is needed."""
    return kind(os.getenv(name) or default)


# When a server's pass starts, in seconds: how long after somebody posts, which
# gives Discord time to add the link preview the pass strips; how long after the
# bot does; and how long after the pass before it, however busy the channel is.
QUICK = setting('LISTENER_QUICK', 2)
SLOW = setting('LISTENER_SLOW', 60)
APART = setting('LISTENER_APART', 10)

# How long the talk below a picture has to have stopped before the picture goes back
# to the bottom of its channel, so that it doesn't jump about in the middle of it.
LULL = setting('LISTENER_LULL', 15)

# How long after a pass that failed the server gets another, doubling each time
# it fails again, up to an hour: the new hour starts one anyway.
RETRY = setting('LISTENER_RETRY', 60)
LONGEST_RETRY = setting('LISTENER_LONGEST_RETRY', 3600)

# Passes at once. The account runs ten lambdas at most, clicks included.
PASSES = setting('LISTENER_PASSES', 3)

# Seconds between looks at the servers' settings, and between glances at who the
# newest listener is.
LOOK_EVERY = setting('LISTENER_LOOK_EVERY', 30)
GLANCE_EVERY = setting('LISTENER_GLANCE_EVERY', 3)

# How long nobody has to have posted a result, in any server, before it sleeps.
SLEEP_AFTER = setting('LISTENER_SLEEP_AFTER_HOURS', 2, float) * 3600

# Not settings, because a server could get two passes at once if these were off. A pass
# takes up to 55 seconds, which is the sticky lambda's own time limit, and can start
# right up to the next look. The watch has to outlast that one.
LAST_CALL = 60                      # seconds kept back for the last passes
WATCH_FOR = LOOK_EVERY + LAST_CALL  # seconds on watch a look is good for
REST = 10                           # seconds the schedule gets to finish its last pass

# The sticky lambda's own time limit is the timeout here. A call is never repeated:
# one that went unanswered may still be running.
_lambda = boto3.client('lambda', region_name=store.AWS_REGION, config=Config(
    connect_timeout=3, read_timeout=60, retries={'total_max_attempts': 1}))


def by_someone(name, message):
    """Whether an event is somebody playing or talking, and so worth a quick
    pass, rather than what the bot's own passes leave behind them: its posts, the
    old sticky's deletion, the previews it strips. Those get a slow one, which
    finds the channel settled and so is the last. Other bots' posts do too, or one
    with a sticky of its own would have the two of them take turns all day.

    The Wordle app's posts are results, and so are the ones people have other
    apps post for them.
    """
    author = message.get('author')
    if not author:      # a deletion, which says only which message went
        return False
    if (name == 'MESSAGE_UPDATE' and not message.get('edited_timestamp')
            and message.get('flags', 0) & FLAG_SUPPRESS_EMBEDS):
        return False
    return (not author.get('bot') or author['id'] == WORDLE_BOT_ID
            or 'interaction_metadata' in message)


def state_of(cfg):
    """What a server's pass goes by besides its messages, as a short text: its
    settings, and the hour on its clock."""
    try:
        clock = ZoneInfo(cfg['timezone'])
    except Exception:       # its passes fail on it, but nobody else's should
        clock = timezone.utc
    text = f'{datetime.now(clock):%Y-%m-%dT%H} {store.settings_text(cfg)}'
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Watch:
    """Which servers are owed a pass, and from when."""

    def __init__(self):
        self.channels = None    # channel id -> the server whose results it holds
        self.pictures = {}      # channel id -> the server whose picture is at its bottom
        self.early = []         # what was heard before the first look said that
        self.seen = {}          # guild id -> its state_of at the last look
        self.due = {}           # guild id -> when its next pass can start
        self.quiet = {}         # guild id -> when its pictures can go back down
        self.started = {}       # guild id -> when its last one over the scores did
        self.failed = {}        # guild id -> how many have failed in a row

    def want(self, guild_id, after):
        at = max(time.time() + after, self.started.get(guild_id, 0) + APART)
        self.due[guild_id] = min(at, self.due.get(guild_id, at))

    def hear(self, name, message):
        """Take in one event from the gateway."""
        if self.channels is None:
            self.early.append((name, message))
            return
        channel, someone = message.get('channel_id'), by_someone(name, message)
        if channel in self.channels:
            self.want(self.channels[channel], QUICK if someone else SLOW)
        if channel in self.pictures and someone and name == 'MESSAGE_CREATE':
            self.quiet[self.pictures[channel]] = time.time() + LULL

    def look(self, configs):
        """Take in the servers as they are set up now. One not seen before, which
        after forget() is all of them, counts as changed."""
        live = {cfg['guild_id']: cfg for cfg in configs if store.keeps_live(cfg)}
        self.channels = {channel: guild_id for guild_id, cfg in live.items()
                         for channel in store.input_channels(cfg)}
        self.pictures = {channel: guild_id for guild_id, cfg in live.items()
                         for channel in store.picture_channels(cfg)}
        seen = {guild_id: state_of(cfg) for guild_id, cfg in live.items()}
        for guild_id, state in seen.items():
            if self.seen.get(guild_id) != state:
                self.want(guild_id, 0)
        self.seen = seen
        self.due = {guild_id: at for guild_id, at in self.due.items() if guild_id in live}
        self.quiet = {guild_id: at for guild_id, at in self.quiet.items() if guild_id in live}
        self.failed = {guild_id: n for guild_id, n in self.failed.items() if guild_id in live}
        while self.early:
            self.hear(*self.early.pop(0))

    def forget(self):
        """Messages have gone unheard, so any server may have changed."""
        self.seen = {}

    def ready(self, running):
        """The servers whose passes can start, longest due first, leaving out the
        ones with a pass still running."""
        now, first = time.time(), dict(self.quiet)
        for guild_id, at in self.due.items():
            first[guild_id] = min(at, first.get(guild_id, at))
        return sorted((guild_id for guild_id, at in first.items()
                       if at <= now and guild_id not in running), key=first.get)

    def start(self, guild_id):
        """Take a server's pass off the list. Returns the event for it, which says
        what of the server to go over: not the pictures while people talk below
        them, and not the scores when that having stopped is all there is."""
        now = time.time()
        scores = guild_id in self.due and self.due[guild_id] <= now
        pictures = guild_id not in self.quiet or self.quiet[guild_id] <= now
        if scores:
            del self.due[guild_id]
            self.started[guild_id] = now
        if pictures:
            self.quiet.pop(guild_id, None)
        return {'guild_id': guild_id, 'scores': scores, 'pictures': pictures}

    def finish(self, guild_id, error):
        """Take in how a pass ended: error is what stopped it, or None."""
        if error is None:
            self.failed.pop(guild_id, None)
            return
        print(f'guild {guild_id}: pass failed -- {type(error).__name__}: {error}')
        times = self.failed.get(guild_id, 0)
        self.want(guild_id, min(RETRY * 2 ** times, LONGEST_RETRY))
        self.failed[guild_id] = times + 1

    def notes(self, heard_until):
        """What the next listener has to know to carry on from here. heard_until is
        when this one stopped listening, kept to the millisecond (the table takes no
        fractions): by whole seconds, one that got on the line just before that would
        seem to have come after."""
        return {'heard_until_ms': int(heard_until * 1000),
                'seen': self.seen, 'failed': self.failed,
                'due': {guild_id: int(at) for guild_id, at in {**self.quiet, **self.due}.items()}}

    def carry_on(self, notes):
        self.seen = notes['seen']
        self.failed = {guild_id: int(times) for guild_id, times in notes['failed'].items()}
        for guild_id, at in notes['due'].items():
            self.want(guild_id, int(at) - time.time())


class Every:
    """True once every so many seconds, starting with the first time it is asked."""

    def __init__(self, seconds):
        self.seconds, self.at = seconds, 0

    def __call__(self):
        if time.monotonic() < self.at:
            return False
        self.at = time.monotonic() + self.seconds
        return True

    def now(self):
        self.at = 0


def run_pass(event):
    """Have the sticky lambda go over one server, and wait until it has."""
    answer = _lambda.invoke(FunctionName=STICKY_FUNCTION, Payload=json.dumps(event).encode())
    if answer.get('FunctionError'):
        raise RuntimeError(answer['Payload'].read().decode()[:500])


def time_to_sleep(on_record):
    """Whether the last result on record (store.get_watch) is so long ago that the
    sticky lambda's schedule can do the rounds."""
    return on_record.get('played_at', 0) < time.time() - SLEEP_AFTER


def check_can_run():
    """Raise unless run_pass is allowed to do what it does. A listener that went on
    watch without that would keep the sticky lambda's schedule from doing the
    rounds, and do none itself."""
    _lambda.invoke(FunctionName=STICKY_FUNCTION, InvocationType='DryRun')


class Listener:
    """One listener: on the line from its first moments, and on watch from when the
    one before hands over until the one after asks it to, or it is time to sleep."""

    def __init__(self, line, pool):
        self.line, self.pool = line, pool
        self.id = uuid.uuid4().hex
        self.watch = Watch()
        self.joined = False     # whether it has been put forward as the newest
        self.on_watch = False
        self.passes = {}        # guild id -> its pass, while it runs
        self.rest_until = 0     # when its passes can start
        self.glance, self.look = Every(GLANCE_EVERY), Every(LOOK_EVERY)

    def listen(self, until):
        """Carry on until relieved or asleep, or until `until`. Returns how it ended."""
        while time.time() < until:
            event = self.line.next(timeout=0.5)
            if event:
                self.hear(*event)
            try:
                ended = self.keep_up()
            except (BotoCoreError, ClientError) as e:
                # The table is in trouble, and boto3's own tries haven't helped. No
                # pass starts until a look has gone through, so none can still be
                # running when the watch runs out and the schedule takes the rounds.
                print(f'listener: table call failed -- {type(e).__name__}: {e}')
                self.look.now()
                continue
            if ended:
                return ended
        return 'ran out of time'

    def hear(self, name, message):
        if name != 'READY':
            self.watch.hear(name, message)
            return
        # On the line, and whatever was posted before this went unheard.
        self.on_line_since = time.time()
        self.watch.forget()
        self.look.now()
        self.joined = self.on_watch

    def keep_up(self):
        """See to the watch and to the passes. Returns how this listener ended, once
        it has."""
        if self.line.up and not self.joined:
            store.join_watch(self.id)
            self.joined = True
        if (self.on_watch or self.line.up) and self.glance():
            on_record = store.get_watch()
            if on_record['newest'] != self.id:
                return self.hand_over(on_record['newest'])
            # A pass still running may be the one that puts another result on record.
            if time_to_sleep(on_record) and not self.passes:
                return self.go_to_sleep(on_record)
            if not self.on_watch:
                self.take_over(on_record)
        if self.on_watch:
            self.collect_passes()
            # Off the line, it lets its watch run out (WATCH_FOR), and the sticky
            # lambda's schedule does the rounds until it is back.
            if self.line.up:
                self.start_passes()
        return None

    def take_over(self, on_record):
        """Go on watch, once the listener that was has said it is done or has not
        been heard from for a while. Nothing was missed in between only if it said
        so, and this one has been on the line ever since."""
        relieved = on_record.get('holder') == self.id
        if not relieved and on_record.get('holds_until', 0) > time.time():
            return
        notes = on_record.get('notes') if relieved else None
        if notes and notes['heard_until_ms'] >= self.on_line_since * 1000:
            self.watch.carry_on(notes)
        self.on_watch = True
        print(f"listener {self.id[:8]}: on watch, {'carrying on' if self.watch.seen else 'afresh'}")

    def hand_over(self, newest):
        """Let the last passes finish, then give the watch, if it was this one's,
        to the newest listener."""
        if self.on_watch:
            heard_until = time.time()
            wait(self.passes.values())
            self.collect_passes()
            store.hand_over_watch(self.id, newest,
                                  self.watch.notes(heard_until) if self.line.up else None)
        return f'left the watch to {newest[:8]}'

    def go_to_sleep(self, on_record):
        """Give up the watch, if it is this one's, with nobody to take it."""
        if on_record.get('holder') == self.id:
            store.keep_watch(self.id, 0)
        return 'went to sleep'

    def collect_passes(self):
        for guild_id in [g for g, done in self.passes.items() if done.done()]:
            self.watch.finish(guild_id, self.passes.pop(guild_id).exception())

    def start_passes(self):
        if self.look():
            if store.keep_watch(self.id, WATCH_FOR):
                # Nobody was on watch, so the sticky lambda's schedule may be in the
                # middle of a pass. It stops after that one.
                self.rest_until = time.time() + REST
            self.watch.look(store.all_configs())
        if time.time() < self.rest_until:
            return
        for guild_id in self.watch.ready(self.passes)[:PASSES - len(self.passes)]:
            self.passes[guild_id] = self.pool.submit(run_pass, self.watch.start(guild_id))


def rehearse(seconds=30):
    """Get on the line and back off it, without going on watch. Returns whether
    that worked, and what came of it."""
    watch, until = Watch(), time.time() + seconds
    watch.look(store.all_configs())
    with Line(DISCORD_BOT_TOKEN) as line:
        while not line.up and time.time() < until:
            line.next(timeout=1)
        return line.up, (f"{'reached' if line.up else 'could not reach'} Discord, with "
                         f'{len(watch.channels)} channels to listen to in {len(watch.seen)} servers')


def lambda_handler(event, context):
    """One listener, from the schedule, while there is somebody to listen for.
    {'test': true} rehearses one instead: the deploy workflow's check that the code,
    the token and the permission to start a pass are all in order."""
    until = time.time() + context.get_remaining_time_in_millis() / 1000 - LAST_CALL
    if 'test' not in event and time_to_sleep(store.get_watch()):
        return {'statusCode': 200, 'body': json.dumps('nobody is playing')}
    check_can_run()
    if 'test' in event:
        worked, said = rehearse()
        return {'statusCode': 200 if worked else 500, 'body': json.dumps(said)}
    with Line(DISCORD_BOT_TOKEN) as line, ThreadPoolExecutor(PASSES) as pool:
        ended = Listener(line, pool).listen(until)
    print(f'listener: {ended}')
    return {'statusCode': 200, 'body': json.dumps(ended)}


def listen_here():
    """A local run, until Ctrl-C: listens for real, and keeps the test channel live by
    running its passes here, in the sticky lambda's test mode. For the servers it
    only says when a pass would start. It never goes on watch, so the deployed
    listener carries on as it was."""
    import sticky_lambda    # only here: the listener's own zip leaves it out

    def say(text):
        print(f'{datetime.now():%H:%M:%S} {text}', flush=True)

    test = sticky_lambda.test_config({})
    watch, look = Watch(), Every(LOOK_EVERY)
    with Line(DISCORD_BOT_TOKEN) as line:
        while True:
            name, message = line.next(timeout=0.5) or (None, None)
            if name == 'READY':
                say('listening')
                watch.forget()
                look.now()
            elif name:
                say(f"heard {name} in {message.get('channel_id')}")
                watch.hear(name, message)
            if line.up and look():
                watch.look([*store.all_configs(), test])
            for guild_id in watch.ready({}):
                watch.start(guild_id)
                if guild_id != test['guild_id']:
                    say(f'guild {guild_id}: a pass would start now')
                    continue
                try:
                    say(f'test channel: {sticky_lambda.run_guild(test, force=True)}')
                    watch.finish(guild_id, None)
                except Exception as e:
                    watch.finish(guild_id, e)


if __name__ == '__main__':
    try:
        listen_here()
    except KeyboardInterrupt:
        pass
