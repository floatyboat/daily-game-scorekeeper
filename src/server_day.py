"""One server's day, read once a pass for everything the pass makes of it: the
results in its scores channels, the streaks the table holds behind them, and who
everybody is.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cached_property
from typing import Callable
from zoneinfo import ZoneInfo

import store
from boards import Board
from game_parser import (
    BOARD_TITLE, build_games, format_scoreboard_components, points_per_game, shown_streak,
)
from history import build_day
from people import Roster, build_avatar_pool
from pictures import leaderboard_picture
from scoreboard import (
    Parse, gather_players_streaks, gather_streaks, parse_results, player_aggs_loader,
)


@dataclass
class ServerDay:
    """What a pass knows about one scoring day, each part worked out when it is
    first asked for."""
    cfg: dict
    date: datetime          # naive midnight of the scoring day (scoreboard.reference_date)
    messages: list          # what it was read out of, newest first
    parse: Parse
    roster: Roster
    player_aggs: Callable   # uid -> their own aggregates (scoreboard.player_aggs_loader)

    @cached_property
    def day(self):
        return store.day_str(self.date)

    @property
    def results(self):
        """{game key: {uid: score}}."""
        return self.parse.results

    @cached_property
    def games(self):
        """Every game the server counts, built for this day."""
        return build_games(self.parse.puzzle_numbers, store.counted_games(self.cfg))

    @cached_property
    def rotation(self):
        """The games that score today, or None when all of them do."""
        return store.current_rotation(self.cfg, self.day)

    @cached_property
    def streaks(self):
        """The server's own streaks and turnout (scoreboard.gather_streaks)."""
        return gather_streaks(self.cfg['guild_id'], self.date, self.results, self.games,
                              self.cfg['minimum_players'])

    @cached_property
    def crown(self):
        """What the day did to the crown: ({uid: boards in a row} for whoever it went
        to, [uid of whoever had it the day before and lost it]). Empty where the store
        can't say, like the streaks."""
        guild_id, before = self.cfg['guild_id'], store.prev_day_str(self.day)
        crowned = self.history.crowned
        try:
            runs = store.crown_runs(store.get_crown(guild_id), self.day, crowned)
            had_it = {uid for item in store.fetch_days(guild_id, before, before)
                      for uid in store.day_crowned(item)}
        except Exception as e:
            print(f'store: crown read failed, going without it -- {type(e).__name__}: {e}')
            return {}, []
        return runs, sorted(had_it.difference(crowned, self.cfg['opted_out']))

    @cached_property
    def points(self):
        """{game key: {uid: points}} on the server's scale."""
        return points_per_game(self.results, self.games, self.cfg['minimum_players'],
                               self.rotation, self.cfg['scoring'])

    @cached_property
    def item(self):
        """The day as the archive keeps one (store.day_data)."""
        return store.day_data(self.day, self.results, self.points, self.parse.puzzle_numbers,
                              self.rotation, self.cfg['scoring'])

    @cached_property
    def history(self):
        """The day as a history.Day, just as it will read once it is archived,
        and with when each result came in and the text it came in as well."""
        day = build_day(self.item)
        for post in self.parse.posts:
            result = day.games[post.game][post.uid]
            result.posted = datetime.fromisoformat(post.msg['timestamp'])
            result.share = post.share
        return day

    def board(self, closed=False, players_streaks=True):
        """The day as its pictures are drawn from it: the games this server's
        board shows, so none with too few players in it, and none outside the
        rotation where the server hides those. closed says the day is over,
        which is what ends a streak."""
        cfg = self.cfg
        shown = {game: rows for game, rows in self.history.games.items()
                 if len(rows) >= cfg['minimum_players']
                 and (self.rotation is None or game in self.rotation
                      or cfg['rotation_off_mode'] == 'shown')}
        streaks = gather_players_streaks(
            cfg['guild_id'], self.date, self.results, self.games, self.player_aggs,
            cfg['minimum_players'], closed, cfg['opted_out']) if players_streaks else {}
        return Board(replace(self.history, games=shown), self.roster.name, self.streaks or {},
                     streaks, closed)

    def text_board(self, title=BOARD_TITLE, live=False):
        """The same board in words, as message components: what goes out for a
        day with nothing on it, and where a picture can't be sent. live says the
        day is still open."""
        cfg = self.cfg
        return format_scoreboard_components(
            self.results, self.date, self.parse.puzzle_numbers, title=title,
            minimum_players=cfg['minimum_players'], streaks=self.streaks,
            counted=store.counted_games(cfg), rotation=self.rotation,
            rotation_off=cfg['rotation_off_mode'],
            names={uid: self.roster.person(uid).name for uid in self.history.players},
            scoring=cfg['scoring'], live=live)


def read_day(session, cfg, date, messages):
    """The ServerDay for `date` out of `messages`, the server's scores channels'
    as one list, newest first (scoreboard.fetch_day, merged)."""
    guild_id, tz = cfg['guild_id'], ZoneInfo(cfg['timezone'])
    parse = parse_results(messages, date, tz, cfg['hours_after_midnight'],
                          cfg['time_window_hours'], keys=store.counted_games(cfg),
                          opted_out=cfg['opted_out'], guild_id=guild_id,
                          avatar_hashes=build_avatar_pool(session, messages, guild_id))
    return ServerDay(cfg, date, messages, parse, Roster(session, guild_id, messages),
                     player_aggs_loader(guild_id))


# --- The days before it ---------------------------------------------------------
# Kept for the life of the process: a closed day no longer changes, so they are
# read again only once there is another, or the server counts other games or people.
_archives = {}   # guild_id -> (what archived_days read them for, [history.Day])


def archived_days(cfg):
    """Every day a server has on record, through its last_finalized_day, as
    history.Days, oldest first. A game it no longer counts is left out of them,
    as if nobody had played it, and so is anyone who has opted out, whether or
    not their results have been erased yet."""
    guild_id, through = cfg['guild_id'], cfg['last_finalized_day']
    if not through:
        return []
    counted, opted_out = store.counted_games(cfg), cfg['opted_out']
    key = through, counted, opted_out
    if _archives.get(guild_id, (None,))[0] != key:
        days = []
        for item in store.fetch_days(guild_id, '0000-00-00', through):
            games = {game: item['games'][game] for game in counted if game in item['games']}
            days.append(build_day(store.without_players({**item, 'games': games}, opted_out)))
        _archives[guild_id] = key, days
    return _archives[guild_id][1]


def server_leaderboard(session, cfg):
    """The server's leaderboard through its last day on record, as a Picture:
    what its channel keeps and /leaderboard answers with. None while it has
    nothing to show."""
    guild_id, end = cfg['guild_id'], cfg['last_finalized_day']
    if not end:
        return None
    streak = store.display_streak(store.get_server_agg(guild_id), store.next_day_str(end),
                                  played=False)
    return leaderboard_picture(archived_days(cfg), end, Roster(session, guild_id),
                               shown_streak(streak))
