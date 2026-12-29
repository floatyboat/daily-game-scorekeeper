"""The /setup panel: every per-server setting, one section and one form at a time.

`/setup` answers with a panel listing the server's whole configuration, a
section per group of settings, each with an Edit button that opens that
section's form filled in with what is stored. Submitting the form saves it and
redraws the panel in place. A server with no board channel yet skips the panel:
`/setup` saves the channel it was run in as the board channel, since nothing
else a server could set posts anywhere without one, and opens the Basics form
on it.

Games is the one section with pages instead of a form: every game, most-played
first, each with a Settings button opening that game's own form (counted, the
rotation, /play, reactions, link previews), and buttons opening forms that
change one pair of those settings across every game at once.

Why a panel of forms rather than one form: Discord caps a form (a modal) at
five fields, won't open one form from another, and there are thirty-odd
settings. Each form is built straight off store.CONFIG_FIELDS -- a field's
`section` puts it on a form, and its type, bounds and choices pick the input --
and read back through the same declarations, so a setting cannot exist on one
side only. check_limits() holds the forms, the pages and the panel inside
Discord's caps.

Nothing here does I/O: it builds payloads and turns a submission into config
updates. interaction_lambda does the rest (the channel checks, the write, the
sticky cleanup).
"""
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import commentary
import store
from game_parser import CHAMPION_EMOJI, GAME_SPECS, SCORING_OFF, game_sort_key, shown_streak
from scoreboard import (MAX_PLAY_GAMES, MAX_SELECT_OPTIONS, TEXT_CHANNEL_TYPES, listing,
                        reference_date)

# Every custom_id /setup puts on a control starts with this, the menus older
# deploys drew included, so a stale one still reaches the handler.
CUSTOM_ID_PREFIX = 'setup_'
EDIT_PREFIX = 'setup_edit:'   # + form key: an Edit button, on the panel or a game page
FORM_PREFIX = 'setup_form:'   # + form key: the form that button opens
PAGE_PREFIX = 'setup_page:'   # + page number: a game page, or PANEL: the panel
PANEL = 'panel'
GAME_PREFIX = 'setup_game:'   # + game key: a game's Settings button
GAME_FORM_PREFIX = 'setup_game_form:'   # + game key: the form that button opens
TOGGLES = 'toggles'           # custom_id of the checkbox group holding a form's on/off fields
ROTATION_CHOICE = 'rotation'  # custom_id of a game form's rotation choice

FIELDS = {f.name: f for f in store.CONFIG_FIELDS}

# Discord's caps on what this module builds, held by check_limits().
MAX_FORM_FIELDS = 5      # top-level components in a modal
MAX_TITLE = 45           # modal title
MAX_LABEL = 45           # a form field's label
MAX_HINT = 100           # its description, and an option's label or description
MAX_GROUP_OPTIONS = 10   # options in a checkbox or radio group
MAX_COMPONENTS = 40      # components in a message, nested ones included
MAX_TEXT = 4000          # characters across a message's text displays
GAMES_PER_PAGE = 10      # a game page's games: 3 components each, under MAX_COMPONENTS


class Invalid(ValueError):
    """A submitted value that can't be saved; the message tells the admin why."""


MISSING = object()   # a field the submission didn't carry: leave it as it is


def _sentence(text):
    """`text` with its first letter capitalized and the rest untouched."""
    return text[:1].upper() + text[1:]


# --- Pick lists -----------------------------------------------------------------

@dataclass(frozen=True)
class Catalog:
    """A setting that is a set of picks from a list declared in code -- a
    per-game setting across every game, the commentary kinds -- stored as
    overrides of each entry's coded default.

        entries  standing (see ranked) -> the entries, in menu order; each has
                 a `key`
        option   entry -> its menu option, minus the tick
        enabled  (entry, overrides) -> whether it is on for the server
        cap      the most picks a server may have, or None
    """
    entries: object
    option: object
    enabled: object
    cap: int = None

    def overrides(self, picked, stored):
        """Picks -> the map to store. An entry the picks switched is recorded
        as chosen; every other entry keeps what was stored, so a choice the
        server made once survives a later save of the same menu. An entry
        never chosen stays absent and keeps following its coded default, which
        is how an entry added later reaches every server with its own."""
        chosen = dict(stored)
        for e in self.entries(None):
            if (e.key in picked) != self.enabled(e, stored):
                chosen[e.key] = e.key in picked
        return chosen


def ranked(standing, specs=GAME_SPECS):
    """`specs` most-played first, the order every list of games here is in and a
    server's parse tries them in (scoreboard.by_participation). standing is the
    server's gather_streaks bundle; None orders them by title."""
    return sorted(specs, key=lambda s: game_sort_key(s, {}, standing))


def _game_option(spec):
    return {'label': spec.title, 'value': spec.key, 'emoji': {'name': spec.emoji}}


CATALOGS = {
    # Each per-game setting, ticked across every game. /play is one button per
    # game it lists, so On /play is capped at what one /play holds
    # (scoreboard.MAX_PLAY_GAMES); the rest are uncapped -- more games always in
    # the rotation than seats makes the rotation exactly them, which the
    # Rotation summary says.
    **{f.name: Catalog(entries=ranked, option=_game_option, enabled=f.chosen,
                       cap=MAX_PLAY_GAMES if f.name == store.PLAY else None)
       for f in store.GAME_FIELDS.values()},
    'commentary_overrides': Catalog(
        entries=lambda standing: commentary.TRIGGERS,
        option=lambda t: {'label': t.label, 'value': t.key, 'description': t.describe[:MAX_HINT]},
        enabled=commentary.trigger_enabled),
}


# --- What the panel says under each heading -------------------------------------
# Each summary is (cfg, standing) -> its lines.

def _channel(channel_id):
    return f'<#{channel_id}>' if channel_id else '*not set*'


def _amount(field, n):
    """A number the way its field counts: '09:00', '3 hours'."""
    if field.unit == 'clock':
        return f'{n:02d}:00'
    if field.unit:
        return f"{n} {field.unit}{'' if n == 1 else 's'}"
    return str(n)


def _chosen(name, cfg):
    """The label of a choice field's current value."""
    return next(label for value, label, _ in FIELDS[name].choices if value == cfg[name])


def _switches(section):
    return [f for f in store.section_fields(section) if f.coerce is bool]


def _game_list(specs, standing):
    return ', '.join(f'{s.emoji} {s.title}' for s in ranked(standing, specs))


def _off_in_basics(consequence):
    return f'Off (switched on under Basics), so {consequence}.'


def _summarize_basics(cfg, standing):
    board = cfg[store.BOARD_CHANNEL]
    where = f'Board and scores: {_channel(board)}'
    more = [_channel(c) for c in store.input_channels(cfg) if c != board]
    if more:
        where += f' · scores also from {listing(more)}'
    on = [f.label for f in _switches('basics') if cfg[f.name]]
    off = [f.label for f in _switches('basics') if not cfg[f.name]]
    lines = [where,
             f"Timezone `{cfg['timezone']}` · scoring: **{_chosen('scoring', cfg)}**",
             f"On: {', '.join(on)}" if on else 'Every feature is off.']
    if on and off:
        lines.append(f"-# Off: {', '.join(off)}")
    return lines


def _how_many(keys, out_of):
    """'all 27', or '20 of 27'."""
    return f'all {len(out_of)}' if len(keys) == len(out_of) else f'{len(keys)} of {len(out_of)}'


def _games_counts(cfg):
    """The Games summary's first line: what is counted, what can score, and
    what /play lists."""
    counted = store.counted_games(cfg)
    if not counted:
        return '⚠️ Counting no games, so the board stays empty until some are counted.'
    if cfg['rotation_enabled']:
        fixed = store.fixed_games(cfg)
        always = f' ({len(fixed)} always in)' if fixed else ''
        scoring = f'{len(store.rotation_pool(cfg))} in the rotation{always}'
    else:
        scoring = 'every one scores (the rotation is off)'
    return (f'Counting {_how_many(counted, GAME_SPECS)} · {scoring} · '
            f'{len(store.games_with(cfg, store.PLAY))} on /play')


def _summarize_games(cfg, standing):
    counted = store.counted_games(cfg)
    lines = [_games_counts(cfg)]
    if counted:
        reacting = _how_many(store.games_with(cfg, store.REACTIONS), counted)
        reactions = (f'reactions on for {reacting}' if cfg['reactions_enabled']
                     else 'reactions off under Basics')
        stripping = store.games_with(cfg, store.STRIP_PREVIEWS)
        previews = f'link previews stripped for {_how_many(stripping, counted)}'
        if stripping and cfg['keep_first_preview']:
            previews += ", after each game's first of the day"
        # Both happen on the sticky's pass, so without it they are settings only.
        idle = '' if cfg['sticky_enabled'] else ' (both wait for the sticky, off under Basics)'
        lines.append(f'-# {_sentence(reactions)} · {previews}{idle}')
    uncounted = [s for s in GAME_SPECS if s.key not in set(counted)]
    if uncounted:
        lines.append(f'-# Not counted: {_game_list(uncounted, standing)}')
    return lines


def _summarize_schedule(cfg, standing):
    window = _amount(FIELDS['time_window_hours'], cfg['time_window_hours'])
    return [f"Day starts {cfg['hours_after_midnight']:02d}:00 · board posts "
            f"{store.post_hour(cfg):02d}:00 · results count for {window}"]


def _summarize_board(cfg, standing):
    n = cfg['minimum_players']
    need = 'Any game with a player is on it' if n <= 1 else f'A game needs {n} players'
    pinned = _amount(FIELDS['pin_keep_days'], cfg['pin_keep_days'])
    return [f"{need} · off-rotation games {cfg['rotation_off_mode']} · {pinned} of boards pinned"]


def _summarize_channels(cfg, standing):
    live, leaders = cfg[store.LIVE_CHANNEL], cfg[store.LEADERBOARD_CHANNEL]
    lines = [f"Live scores {f'in {_channel(live)}' if live else 'off'} · leaderboard "
             f"{f'in {_channel(leaders)}' if leaders else 'off'}"]
    # It is drawn from the points of the days on record, which the daily
    # board's own run writes.
    if leaders and not cfg['daily_enabled']:
        lines.append('-# The leaderboard only moves on with the daily board, off under Basics')
    elif leaders and cfg['scoring'] == SCORING_OFF:
        lines.append('-# The leaderboard needs points, and scoring is off under Basics')
    return lines


def _summarize_rotation(cfg, standing):
    if not cfg['rotation_enabled']:
        return [_off_in_basics('every counted game scores, every day')]
    by_key = {s.key: s for s in GAME_SPECS}
    seats = cfg['rotation_count']
    pool = store.rotation_pool(cfg)
    fixed = [by_key[k] for k in store.fixed_games(cfg)]
    if not pool:
        return ['⚠️ No games in the rotation, so nothing scores: put some in under Games.']
    # Every seat taken before the draw, or a rotation no bigger than its seats:
    # either way nothing is drawn, the mode and the thresholds are never
    # consulted, and the summary doesn't name them.
    if len(fixed) >= seats:
        over = f' (more than the {seats} seats)' if len(fixed) > seats else ''
        shape = (f"{_amount(FIELDS['rotation_count'], len(fixed))} a day, all of them "
                 f"always in{over}, so nothing is drawn")
    elif len(pool) <= seats:
        shape = (f"All {len(pool)} in the rotation score every day ({seats} seats), "
                 "so nothing is drawn")
    else:
        shape = (f"{_amount(FIELDS['rotation_count'], seats)} a day from {len(pool)}, "
                 f"{_chosen('rotation_mode', cfg).lower()} draw")
        # The thresholds are swap rules, so a random draw isn't told two
        # numbers that are never consulted.
        if cfg['rotation_mode'] == 'swap':
            shape += (f" (a seat is kept at {cfg['rotation_keep_players']}+ players, "
                      f"won at {cfg['rotation_promote_players']}+)")
    lines = [shape + (' · announced' if cfg['rotation_announce'] else ' · drawn silently')]
    if fixed:
        lines.append(f'-# Always in (set under Games): {_game_list(fixed, standing)}')
    tz = ZoneInfo(cfg['timezone'])
    today = store.day_str(reference_date(datetime.now(tz), tz, cfg['hours_after_midnight']))
    todays = [by_key[k] for k in store.current_rotation(cfg, today) or () if k in by_key]
    if todays:
        lines.append(f"-# Today's games: {_game_list(todays, standing)}")
    return lines


def _crown_phrase(cfg):
    """The sticky's champion, said plainly when it is moot: the crown is the
    board's to give, so with the board paused or scoring off nobody holds it."""
    champion = f'the {CHAMPION_EMOJI} champion'
    if not cfg['daily_enabled']:
        return f'{champion} (unused while the board is off)'
    if cfg['scoring'] == SCORING_OFF:
        return f'{champion} (unused while scoring is off)'
    return champion


def _summarize_sticky(cfg, standing):
    if cfg['sticky_enabled']:
        n = cfg['sticky_games']
        shows = [_crown_phrase(cfg)] if cfg['sticky_crown'] else []
        shows.append(f"{n} game button{'' if n == 1 else 's'}" if n else 'no game buttons')
        state = f"On in {_channel(store.sticky_channel(cfg))}, with {' and '.join(shows)}"
    else:
        state = _off_in_basics('none of the below happens')
    return [state,
            f"Wordle recap {'deleted' if cfg['delete_wordle_recap'] else 'kept'} · reactions "
            "and link stripping ride on its pass, in every scores channel (set per game "
            "under Games)"]


def _summarize_commentary(cfg, standing):
    if not cfg['commentary_enabled']:
        return [_off_in_basics('nothing posts between the boards')]
    on = commentary.enabled_triggers(cfg)
    # Only the tuning of the kinds actually posting: with a kind switched off
    # -- the nudge ships that way -- its hours would describe nothing.
    keys = {t.key for t in on}
    tuning = []
    if 'midday' in keys:
        every = ' in every game' if cfg['commentary_top_scores'] == 'all' else ''
        tuning.append(f"top scores{every} at {cfg['commentary_midday_hour']:02d}:00")
    if 'last_call' in keys:
        tuning.append(f"last call {cfg['commentary_last_call_hours']}h before the close"
                      if cfg['commentary_last_call_hours'] else 'no last call (0 hours)')
    if 'nudge' in keys:
        tuning.append(f"nudges {cfg['commentary_nudge_after_hours']}h after a player's "
                      'last result')
    where = _channel(store.sticky_channel(cfg))
    lines = [f"Posting in {where}: {', '.join(t.label for t in on)}" if on
             else '⚠️ Every kind is off, so nothing posts.']
    if tuning:
        lines.append(f"-# {_sentence(', '.join(tuning))}")
    return lines


# --- The panel ------------------------------------------------------------------

@dataclass(frozen=True)
class Section:
    """One part of the panel, and the form that edits it.

        key           ConfigField.section of the fields its form edits
        title         the panel's heading, and the form's title
        emoji         marks the heading
        summary       (cfg, standing) -> the lines the panel shows under the heading
        toggles       the label over the form's on/off fields, if it has any
        toggles_hint  the line under that label
        form_title    the form's title, where it differs from `title`
        pages         the section opens the game pages rather than a form
    """
    key: str
    title: str
    emoji: str
    summary: object
    toggles: str = 'Options'
    toggles_hint: str = None
    form_title: str = None
    pages: bool = False


BASICS = 'basics'

# Panel order. Basics comes first because it is what makes the bot post; the
# rest tune what Basics has switched on.
SECTIONS = (
    # A form can't carry buttons or links, so the hint is the form's only way
    # to point at the other sections: a new server meets this form before it
    # has ever seen the panel.
    Section(BASICS, 'Basics', '\U0001F4CD', _summarize_basics, toggles='Features',
            toggles_hint="Each one's settings are on the panel that opens after you submit.",
            form_title='Set up the scoreboard'),
    Section('games', 'Games', '\U0001F3AE', _summarize_games, pages=True),
    Section('schedule', 'Schedule', '\U0001F550', _summarize_schedule),
    Section('board', 'Board', '\U0001F3C6', _summarize_board),
    Section('channels', 'Live scores & leaderboard', '\U0001F4FA', _summarize_channels),
    Section('rotation', 'Rotation', '\U0001F504', _summarize_rotation),
    Section('sticky', 'Sticky', '\U0001F4CC', _summarize_sticky),
    Section('commentary', 'Commentary', '\U0001F4AC', _summarize_commentary),
)
# The forms a game page opens to change a pair of per-game settings across every
# game at once, the previews one with the switch over how they are stripped. The
# pages carry their buttons, so the panel doesn't list them.
GAME_FORMS = (
    Section('games_play', 'Counted & /play', '\U0001F3AE', None,
            form_title='Counted and on /play'),
    Section('games_rotation', 'Rotation', '\U0001F504', None, form_title='The rotation'),
    Section('games_reactions', 'Reactions & previews', '\u2728', None, toggles='Link previews',
            form_title='Reactions and link previews'),
)
GAME_FORM_KEYS = frozenset(f.key for f in GAME_FORMS)
# Every section with a form of its own, by key.
FORMS = {s.key: s for s in SECTIONS + GAME_FORMS if not s.pages}


def go_live_hint(cfg):
    """What a server still has to set before anything posts, or None once its
    board channel is: the sticky follows it until given one of its own, and
    the extra scores channels are optional."""
    if not cfg[store.BOARD_CHANNEL]:
        return '⚠️ Nothing posts yet: pick a board channel under **Basics**.'
    return None


def panel(cfg, standing, status=()):
    """The panel's Components V2 body: a heading over `status` (what a save
    just did), then every section with its summary and Edit button -- the
    Basics one highlighted while the server isn't live. standing orders the
    games it names (ranked)."""
    hint = go_live_hint(cfg)
    head = ['### ⚙️ Scoreboard setup', *status] + ([hint] if hint else [])
    children = [{'type': 10, 'content': '\n'.join(head)},     # text display
                {'type': 14, 'divider': True, 'spacing': 1}]  # separator
    for s in SECTIONS:
        button = ({'label': 'Open', 'custom_id': f'{PAGE_PREFIX}1'} if s.pages
                  else {'label': 'Edit', 'custom_id': EDIT_PREFIX + s.key})
        children.append({
            'type': 9,   # section: text with a button beside it
            'components': [{'type': 10, 'content': '\n'.join(
                [f'**{s.emoji} {s.title}**', *s.summary(cfg, standing)])}],
            'accessory': {'type': 2, 'style': 1 if hint and s.key == BASICS else 2, **button},
        })
    return [{'type': 17, 'components': children}]   # container


def section_for(custom_id):
    """The form an Edit button or a submitted form belongs to, or None for a
    control this deploy didn't draw."""
    for prefix in (EDIT_PREFIX, FORM_PREFIX):
        if custom_id.startswith(prefix) and custom_id[len(prefix):] in FORMS:
            return custom_id[len(prefix):]
    return None


def page_for(custom_id):
    """What a page button shows: a page number, PANEL, or None for a control
    this deploy didn't draw."""
    if not custom_id.startswith(PAGE_PREFIX):
        return None
    page = custom_id[len(PAGE_PREFIX):]
    if page == PANEL:
        return PANEL
    return int(page) if page.isdigit() else None


def game_for(custom_id):
    """The game a Settings button or a submitted game form belongs to, or None
    for a game this deploy doesn't have."""
    for prefix in (GAME_PREFIX, GAME_FORM_PREFIX):
        if custom_id.startswith(prefix):
            return next((s for s in GAME_SPECS if s.key == custom_id[len(prefix):]), None)
    return None


# --- The game pages -------------------------------------------------------------

def _paged(specs):
    """`specs` shared evenly over as few pages as hold GAMES_PER_PAGE each:
    27 games make three pages of nine, not two of ten and one of seven."""
    n = len(specs)
    count = max(1, -(-n // GAMES_PER_PAGE))
    return [specs[n * i // count:n * (i + 1) // count] for i in range(count)]


def page_of(key, standing):
    """The game page a game is on."""
    for number, page in enumerate(_paged(ranked(standing)), 1):
        if any(s.key == key for s in page):
            return number
    return 1


# Where a game can stand in the rotation, in the order it moves up through them:
# (value, label, describe) triples, like every other fixed choice in /setup.
ROTATION_CHOICES = (
    ('out', 'Out of the rotation', 'Counted and shown, never worth points'),
    ('in', 'In the rotation', "Can be drawn as one of the day's games"),
    ('always', 'Always in the rotation', 'Takes one of the daily seats every day'),
)
ROTATION_LABELS = {value: label for value, label, _ in ROTATION_CHOICES}


def _rotation_choice(cfg, spec):
    """Where a game stands in the rotation: 'out', 'in' or 'always'. Always in
    puts a game in the rotation whatever its own setting says."""
    if store.game_on(cfg, store.FIXED, spec):
        return 'always'
    return 'in' if store.game_on(cfg, store.ROTATION, spec) else 'out'


def _game_state(cfg, spec):
    """A game's settings, as its line on the game page says them: what differs
    from on, and where it stands in the rotation while there is one."""
    if not store.game_on(cfg, store.COUNTED, spec):
        return 'Not counted'
    parts = [ROTATION_LABELS[_rotation_choice(cfg, spec)]] if cfg['rotation_enabled'] else []
    parts.append('on /play' if store.game_on(cfg, store.PLAY, spec) else 'not on /play')
    if cfg['reactions_enabled'] and not store.game_on(cfg, store.REACTIONS, spec):
        parts.append('no reactions')
    if not store.game_on(cfg, store.STRIP_PREVIEWS, spec):
        parts.append('previews kept')
    return _sentence(' · '.join(parts))


def _game_line(cfg, spec, standing):
    """A game's line on its page: its name, with the server streak and the
    players this month while it has them, over its settings."""
    bundle = standing or {}
    streak = shown_streak(bundle.get('games', {}).get(spec.key, 0))
    fire = f' \U0001F525{streak}' if streak else ''
    n = bundle.get('players_30d', {}).get(spec.key, 0)
    month = f" · {n} player{'' if n == 1 else 's'} this month" if n else ''
    return f'{spec.emoji} **{spec.title}**{fire}{month}\n-# {_game_state(cfg, spec)}'


def games_page(cfg, standing, number, status=()):
    """One game page's Components V2 body: the Games counts, then each of its
    games with a Settings button, then the page buttons and the buttons that
    open the forms changing a pair of settings across every game. standing is
    the server's gather_streaks bundle, which orders the games and gives each
    line its streak and players; None orders them by title."""
    pages = _paged(ranked(standing))
    number = min(max(number, 1), len(pages))
    head = [f'### \U0001F3AE Games · page {number} of {len(pages)}', *status, _games_counts(cfg),
            '-# Most-played first. **Settings** changes one game; the buttons at the bottom '
            'change several at once.']
    children = [{'type': 10, 'content': '\n'.join(head)}]
    for spec in pages[number - 1]:
        children.append({
            'type': 9,
            'components': [{'type': 10, 'content': _game_line(cfg, spec, standing)}],
            'accessory': {'type': 2, 'style': 2, 'label': 'Settings',
                          'custom_id': GAME_PREFIX + spec.key},
        })
    children.append({'type': 1, 'components': [   # action row
        {'type': 2, 'style': 2, 'label': '\u25C0 Previous',
         'custom_id': f'{PAGE_PREFIX}{number - 1}', 'disabled': number == 1},
        {'type': 2, 'style': 2, 'label': 'Next \u25B6',
         'custom_id': f'{PAGE_PREFIX}{number + 1}', 'disabled': number == len(pages)},
        {'type': 2, 'style': 2, 'label': '\u2699\uFE0F Back to setup',
         'custom_id': PAGE_PREFIX + PANEL},
    ]})
    children.append({'type': 1, 'components': [
        {'type': 2, 'style': 2, 'label': f'\u270F\uFE0F {f.title}',
         'custom_id': EDIT_PREFIX + f.key} for f in GAME_FORMS]})
    return [{'type': 17, 'components': children}]   # container


# --- A game's own form ------------------------------------------------------------

# The checkboxes under the rotation choice: a game's on/off settings, labelled as
# their fields are.
GAME_TOGGLES = (store.COUNTED, store.PLAY, store.REACTIONS, store.STRIP_PREVIEWS)


def game_form(spec, cfg):
    """MODAL: one game's settings, as they stand -- where it is in the
    rotation, then its on/off settings."""
    current = _rotation_choice(cfg, spec)
    hint = ('Which days it can score' if cfg['rotation_enabled'] else
            'Unused while the rotation is off under Basics: every counted game scores')
    rotation = _label('Rotation', hint, {
        'type': 21, 'custom_id': ROTATION_CHOICE, 'required': True,   # radio group
        'options': [{'value': value, 'label': label, 'description': describe,
                     'default': value == current} for value, label, describe in ROTATION_CHOICES]})
    toggles = _label('This game', None, {
        'type': 22, 'custom_id': TOGGLES, 'required': False,   # checkbox group
        'min_values': 0, 'max_values': len(GAME_TOGGLES),
        'options': [{'value': name, 'label': FIELDS[name].label,
                     'description': FIELDS[name].describe,
                     'default': store.game_on(cfg, name, spec)} for name in GAME_TOGGLES]})
    return {'type': 9, 'data': {'custom_id': GAME_FORM_PREFIX + spec.key,
                                'title': f'{spec.emoji} {spec.title}',
                                'components': [rotation, toggles]}}


def read_game_form(spec, values, cfg):
    """A submitted game form -> the config updates: each per-game setting it
    changed, as its map with this game's choice recorded. A setting submitted
    as it stood stays as it was -- a default it followed keeps following it."""
    wanted = {}
    ticked = values.get(TOGGLES)
    if ticked is not None:
        wanted.update({name: name in ticked for name in GAME_TOGGLES})
    choice = values.get(ROTATION_CHOICE)
    if choice in ROTATION_LABELS:
        wanted[store.ROTATION] = choice != 'out'
        wanted[store.FIXED] = choice == 'always'
    return {name: {**cfg[name], spec.key: on} for name, on in wanted.items()
            if on != store.game_on(cfg, name, spec)}


# --- The forms ------------------------------------------------------------------

def _shown(cfg):
    """`cfg` as the forms show it. post_hour is the one setting whose unset
    value means something ("when the day starts"), so its form shows that hour,
    and a form saved without touching it compares equal and leaves it unset."""
    return {**cfg, 'post_hour': store.post_hour(cfg)}


def _label(text, hint, component):
    """One form field: Discord's Label around a single input."""
    label = {'type': 18, 'label': text, 'component': component}
    if hint:
        label['description'] = hint
    return label


def _has_menu(field):
    """A whole number bounded tightly enough to offer every value in one menu."""
    return (field.coerce is int and field.minimum is not None and field.maximum is not None
            and field.maximum - field.minimum < MAX_SELECT_OPTIONS)


def _channel_input(field, cfg):
    """A channel picker. The board channel is the one a server must have; the
    sticky's shows empty while it follows the board channel; the extra scores
    channels take several."""
    required = field.name == store.BOARD_CHANNEL
    most = store.MAX_EXTRA_INPUTS if field.name == store.EXTRA_INPUTS else 1
    select = {'type': 8, 'custom_id': field.name,   # channel select
              'channel_types': list(TEXT_CHANNEL_TYPES),
              'min_values': 1 if required else 0, 'max_values': most, 'required': required}
    current = store.channel_ids(cfg[field.name])
    if current:
        select['default_values'] = [{'id': str(c), 'type': 'channel'} for c in current]
    return [_label(field.label, field.describe, select)]


def _catalog_inputs(field, cfg, standing):
    """One multi-select, or as few as hold every entry when they outnumber
    MAX_SELECT_OPTIONS, the entries shared out evenly between them: 26 games
    make two menus of 13, not one of 25 and one of 1. A lone menu holds a
    capped catalog to its cap by itself; menus split across a form can't see
    each other's ticks, so _read_catalog re-checks the cap on every submit."""
    catalog = CATALOGS[field.name]
    entries = list(catalog.entries(standing))
    n = len(entries)
    count = -(-n // MAX_SELECT_OPTIONS)   # menus needed, rounded up
    chunks = [entries[n * i // count:n * (i + 1) // count] for i in range(count)]
    inputs = []
    for i, chunk in enumerate(chunks):
        options = [{**catalog.option(e), 'default': catalog.enabled(e, cfg[field.name])}
                   for e in chunk]
        most = len(options)
        if catalog.cap and len(chunks) == 1:
            # The picker stops taking ticks at max_values, which is where the
            # cap is felt. It widens past the cap only for a menu that already
            # shows more ticked -- a default-on entry shipped into a server at
            # the cap -- rather than pre-ticking more than it allows.
            most = min(most, max(catalog.cap, sum(o['default'] for o in options)))
        select = {'type': 3, 'custom_id': f'{field.name}:{i}', 'options': options,   # string select
                  'min_values': 0, 'max_values': most, 'required': False}
        if catalog.cap:
            select['placeholder'] = f'Up to {catalog.cap}'
        text = field.label if len(chunks) == 1 else f'{field.label} ({i + 1} of {len(chunks)})'
        inputs.append(_label(text, field.describe, select))
    return inputs


def _choice_input(field, current):
    options = [{'value': value, 'label': label, 'description': hint, 'default': value == current}
               for value, label, hint in field.choices]
    return [_label(field.label, field.describe, {
        'type': 21, 'custom_id': field.name, 'options': options, 'required': True})]   # radio group


def _menu_input(field, current):
    options = [{'label': _amount(field, n), 'value': str(n), 'default': n == current}
               for n in range(field.minimum, field.maximum + 1)]
    return [_label(field.label, field.describe, {
        'type': 3, 'custom_id': field.name, 'options': options,   # string select
        'min_values': 1, 'max_values': 1, 'required': True})]


def _text_input(field, current):
    longest = len(str(field.maximum)) if field.maximum is not None else 4
    return [_label(field.label, field.describe, {
        'type': 4, 'custom_id': field.name, 'style': 1, 'required': True,   # text input
        'value': str(current), 'placeholder': str(field.default),
        'max_length': longest if field.coerce is int else 64})]


def _inputs(field, cfg, standing):
    """The Label(s) one field that isn't on/off takes up on its form."""
    if field.name in store.CHANNEL_FIELDS:
        return _channel_input(field, cfg)
    if field.name in CATALOGS:
        return _catalog_inputs(field, cfg, standing)
    current = _shown(cfg)[field.name]
    if field.choices:
        return _choice_input(field, current)
    if _has_menu(field):
        return _menu_input(field, current)
    return _text_input(field, current)


def _toggles(section, fields, cfg):
    """A form's on/off fields, together as one checkbox group."""
    options = [{'value': f.name, 'label': f.label, 'description': f.describe,
                'default': bool(cfg[f.name])} for f in fields]
    return _label(section.toggles, section.toggles_hint, {
        'type': 22, 'custom_id': TOGGLES, 'options': options,   # checkbox group
        'min_values': 0, 'max_values': len(options), 'required': False})


def form_fields(key, cfg, standing):
    """The section's form, field by field in declaration order. The on/off
    fields share one checkbox group, placed where the first of them is
    declared."""
    section = FORMS[key]
    fields = store.section_fields(key)
    switches = [f for f in fields if f.coerce is bool]
    components = []
    for f in fields:
        if f.coerce is not bool:
            components += _inputs(f, cfg, standing)
        elif f is switches[0]:
            components.append(_toggles(section, switches, cfg))
    return components


def form(key, cfg, standing):
    """MODAL (interaction response type 9): the section's form, filled in
    with what the server has now. standing orders the games in its menus
    (ranked)."""
    section = FORMS[key]
    return {'type': 9, 'data': {'custom_id': FORM_PREFIX + key,
                                'title': section.form_title or section.title,
                                'components': form_fields(key, cfg, standing)}}


# --- Reading a submitted form ---------------------------------------------------

def _read_catalog(field, values, cfg):
    catalog = CATALOGS[field.name]
    menus = [v for k, v in values.items() if k.startswith(f'{field.name}:')]
    if not menus:
        return MISSING
    picked = set().union(*menus)
    if catalog.cap and len(picked) > catalog.cap:
        raise Invalid(f'**{field.label}** takes up to {catalog.cap}, and that was '
                      f'{len(picked)}: untick {len(picked) - catalog.cap} and save again.')
    return catalog.overrides(picked, cfg[field.name])


def _quoted(typed):
    """What an admin typed, as inline code that a backtick in it can't close."""
    return '`{}`'.format(typed.replace('`', "'"))


def _timezone(name):
    try:
        ZoneInfo(name)
    except Exception:
        raise Invalid(f"{_quoted(name)} isn't a timezone: use an IANA name like "
                      '`America/New_York` or `Europe/London`.') from None
    return name


def _read(field, values, cfg):
    """One field's submitted value as it would be stored, or MISSING when the
    submission doesn't carry it. The sticky channel left blank reads as None,
    following the board channel; the board channel can't be left blank."""
    if field.coerce is bool:
        ticked = values.get(TOGGLES)
        return MISSING if ticked is None else field.name in ticked
    if field.name in CATALOGS:
        return _read_catalog(field, values, cfg)
    raw = values.get(field.name)
    if raw is None:
        return MISSING
    if field.name == store.EXTRA_INPUTS:
        # In the order they were made, so a list saved as it was shown is
        # unchanged whatever order the picker hands it back in.
        return sorted({str(c) for c in raw}, key=int)
    if field.name in store.CHANNEL_FIELDS:
        if not raw:
            return MISSING if field.name == store.BOARD_CHANNEL else None
        return str(raw[0])
    if field.choices:
        return field.apply(raw)
    if field.coerce is int:
        # A menu submits [value] and a text box the bare text, and a field can
        # move from one to the other (rotation_count did at 26 games), so read
        # either: a form opened before such a deploy is submitted after it.
        if isinstance(raw, list):
            if not raw:
                return MISSING
            raw = raw[0]
        try:
            return field.apply(int(raw))
        except ValueError:
            raise Invalid(f'**{field.label}** takes a whole number, not '
                          f'{_quoted(raw)}.') from None
    if field.name == 'timezone':
        return _timezone(raw)
    return raw


def read_form(key, values, cfg):
    """A submitted form -> (updates, problems).

    `values` is the submission by custom_id (interaction_lambda.modal_values).
    `updates` holds only what changed: a field submitted as it was shown is
    left alone, so a setting the server never chose keeps following its
    default. `problems` are the reasons a value wasn't taken, worded for the
    admin; the rest of the form saves regardless.
    """
    read, problems = {}, []
    for field in store.section_fields(key):
        try:
            value = _read(field, values, cfg)
        except Invalid as e:
            problems.append(str(e))
            continue
        if value is not MISSING:
            read[field.name] = value
    # The board channel picked for the sticky is the default spelled out:
    # stored empty, the sticky keeps following the board channel wherever it
    # moves next.
    if store.STICKY_CHANNEL in read and read[store.STICKY_CHANNEL] == cfg[store.BOARD_CHANNEL]:
        read[store.STICKY_CHANNEL] = None

    shown = _shown(cfg)
    updates = {k: v for k, v in read.items() if v != shown[k]}
    merged = {**cfg, **updates}
    if (updates.keys() & {'hours_after_midnight', 'post_hour'}
            and store.post_hour(merged) < merged['hours_after_midnight']):
        problems.append("**Board posts at** can't be earlier than **Day starts at**: the day "
                        'has to close before its board posts. The schedule was left as it was.')
        updates.pop('hours_after_midnight', None)
        updates.pop('post_hour', None)
    return updates, problems


# The settings that only act on the sticky's pass over each new result.
_STICKY_PASS = ('delete_wordle_recap', 'reactions_enabled', store.REACTIONS,
                store.STRIP_PREVIEWS, 'keep_first_preview')


def _sticky_work(cfg):
    """Whether anything that happens on the sticky's pass is switched on."""
    return bool(cfg['delete_wordle_recap'] or store.games_with(cfg, store.STRIP_PREVIEWS)
                or (cfg['reactions_enabled'] and store.games_with(cfg, store.REACTIONS)))


def status_lines(cfg, updates, problems):
    """What the panel or a game page says over the rest after a save: what was
    refused, then what saved, with anything about it the summaries can't show."""
    lines = [f'⚠️ {p}' for p in problems]
    if not updates:
        return lines or ['Nothing changed.']
    after = {**cfg, **updates}
    notes = []
    if 'scoring' in updates:
        notes.append('The new scale applies from the next board; days already scored '
                     'keep their points.')
    if updates.get('rotation_enabled'):
        notes.append('The first draw is announced with the next daily board.'
                     if after['rotation_announce'] else
                     "Today's games are drawn silently, with no announcement post.")
    if updates.keys() & {store.ROTATION, store.FIXED} and after['rotation_enabled']:
        notes.append('Games join or leave the rotation, and take or give up a seat always in '
                     f"it, at the next draw, when the day starts at "
                     f"{after['hours_after_midnight']:02d}:00; today's games stand.")
    if updates.get('daily_enabled') is False:
        notes.append('No daily posts while the board is off, and the sticky drops its '
                     'Yesterday link.')
    if updates.get(store.LIVE_CHANNEL):
        notes.append("Live scores show up within a minute, or with the day's first result.")
    if updates.get(store.LEADERBOARD_CHANNEL) and after['last_finalized_day']:
        notes.append('The leaderboard goes up within the hour.')
    elif updates.get(store.LEADERBOARD_CHANNEL):
        notes.append('The leaderboard goes up after the first daily board.')
    if after['sticky_enabled'] and any(updates.get(field) == store.sticky_channel(after)
                                       for field in store.KEPT_MESSAGES):
        notes.append("In the sticky's channel only the sticky stays at the bottom. For a picture "
                     'that does too, pick a channel of its own.')
    if updates.get('reactions_enabled'):
        notes.append('Reactions need **Add Reactions** in the scores channels. Most servers '
                     "give it to everyone; where yours doesn't, grant it to the bot's role.")
    if store.REACTIONS in updates and not after['reactions_enabled']:
        notes.append('Reactions are off under Basics, so no game gets them until they are '
                     'switched on there.')
    if updates.get('keep_first_preview'):
        notes.append("Previews already stripped don't come back, so games already posted "
                     'today start tomorrow.')
    if (not after['sticky_enabled'] and updates.keys() & {'sticky_enabled', *_STICKY_PASS}
            and _sticky_work(after)):
        notes.append('Link stripping, the recap cleanup and reactions all happen on the '
                     "sticky's pass, so they wait until the sticky is back on.")
    saved = '✅ Saved everything else.' if problems else '✅ Saved.'
    return lines + [saved] + [f'-# {n}' for n in notes]


# --- Holding it all inside Discord's caps ---------------------------------------

def _walk(components):
    for c in components:
        yield c
        yield from _walk(c.get('components', ()))
        if 'component' in c:
            yield c['component']
        if 'accessory' in c:
            yield c['accessory']


def _form_problems(name, title, fields):
    """One form against Discord's caps: its title, how many fields it has, and
    each field's label, hint and options."""
    problems = []
    if len(title) > MAX_TITLE:
        problems.append(f'{name}: form title over {MAX_TITLE} chars')
    if not 1 <= len(fields) <= MAX_FORM_FIELDS:
        problems.append(f'{name}: {len(fields)} form fields, Discord takes 1-{MAX_FORM_FIELDS}')
    for label in fields:
        text, inner = label['label'], label['component']
        if len(text) > MAX_LABEL or len(label.get('description', '')) > MAX_HINT:
            problems.append(f'{name}: {text!r} has a label or hint over the cap')
        options = inner.get('options', ())
        if inner['type'] in (21, 22) and len(options) > MAX_GROUP_OPTIONS:
            problems.append(f'{name}: {text!r} has {len(options)} options, Discord '
                            f'takes {MAX_GROUP_OPTIONS}')
        if any(len(o['label']) > MAX_HINT or len(o.get('description', '')) > MAX_HINT
               for o in options):
            problems.append(f'{name}: {text!r} has an option over {MAX_HINT} chars')
    return problems


def _message_problems(name, components):
    """One Components V2 message against Discord's caps on its size."""
    shown = list(_walk(components))
    problems = []
    if len(shown) > MAX_COMPONENTS:
        problems.append(f'{name}: {len(shown)} components, Discord takes {MAX_COMPONENTS}')
    if sum(len(c.get('content', '')) for c in shown) > MAX_TEXT:
        problems.append(f'{name}: text over {MAX_TEXT} chars')
    return problems


def check_limits(cfg=None):
    """Every form, game page and the panel against Discord's caps, built from
    `cfg` (default: a fresh server's). Discord refuses a payload over them
    whole -- an admin clicking Edit gets "interaction failed" -- so
    register_commands runs this before registering anything. Returns the
    problems found."""
    cfg = cfg or store.default_config()
    problems = [f'{f.name}: section {f.section!r} has no form' for f in store.CONFIG_FIELDS
                if f.section and f.section not in FORMS]
    for s in FORMS.values():
        problems += _form_problems(s.key, s.form_title or s.title, form_fields(s.key, cfg, None))
    for spec in GAME_SPECS:
        data = game_form(spec, cfg)['data']
        problems += _form_problems(spec.key, data['title'], data['components'])
    # With a long stand-in for the status lines a save puts over the rest.
    status = ['x' * 300]
    problems += _message_problems('panel', panel(cfg, None, status))
    for number in range(1, len(_paged(GAME_SPECS)) + 1):
        problems += _message_problems(f'games page {number}',
                                      games_page(cfg, None, number, status))
    return problems
