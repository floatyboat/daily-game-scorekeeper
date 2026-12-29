import os
import random
import re
from datetime import datetime, timedelta
from dateutil import parser as dateutil_parser
from collections import defaultdict, Counter, namedtuple
from dataclasses import dataclass
from typing import NamedTuple

import share_art
from draw import GOLD, GREEN, GREY, ORANGE, PURPLE, RED, STEEL, TRACK

# Accent color constants (Discord integer colors) for the scoreboard containers.
# The accent is a container's left bar; it costs nothing against the component
# and code-point caps. Warm gold leads (points), vivid teal carries the scored
# games, muted gray recedes for everything that earns nothing.
HEADER_COLOR = 16766720       # gold  #FFD700
SCORES_COLOR = 3003583        # teal  #2DD4BF
OTHER_GAMES_COLOR = 10395294  # gray  #9E9E9E

# Wordle's guess limit. Shared by the Wordle game spec and the standalone
# bot-image grid parser (_read_grid), so it stays a module constant.
DEFAULT_WORDLE_TOTAL = 6


@dataclass
class Game:
    """One tracked game resolved for a specific date.

    Produced by build_games() from a GameSpec: display metadata plus the
    compiled regex and the score extractor. Consumed by both the scoreboard
    (emoji/title/metric/total/puzzle/url) and the parser (pattern/parse/
    needs_timestamp).
    """
    key: str
    emoji: str
    title: str
    metric: str
    total: int
    puzzle: object            # int or pre-formatted str; display only
    url: str
    pattern: re.Pattern
    needs_timestamp: bool = False
    parse: object = None                # callable(match, content) -> (score, metadata)
    breakpoints: tuple = None           # (great, good); see GameSpec
    ace: int = None                     # see GameSpec


def compute_puzzle_numbers(reference_date):
    """Build the render context threaded through build_games / format_*.

    Each game computes its own puzzle number from reference_date, so this only
    carries the date plus default totals for games whose total can be overridden
    by a parsed message (bandle, minute cryptic). match_message returns those
    overrides in its metadata dict, which callers merge back via
    puzzle_numbers.update(metadata).
    """
    pn = {'reference_date': reference_date}
    for spec in GAME_SPECS:
        if spec.total_key:
            pn[spec.total_key] = spec.total
    return pn


def make_timestamp_checker(reference_date, tz, hours_after_midnight, time_window_hours):
    """Return a callable (iso_timestamp) -> bool for checking if a timestamp falls in the window."""
    window_start = reference_date.replace(
        hour=hours_after_midnight, minute=0, second=0, microsecond=0
    )
    # Make it timezone-aware
    window_start = window_start.replace(tzinfo=tz)
    window_end = window_start + timedelta(hours=time_window_hours)

    def check(iso_timestamp):
        try:
            timestamp = dateutil_parser.isoparse(iso_timestamp)
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid ISO8601 timestamp: {iso_timestamp}") from e
        timestamp_in_ref_tz = timestamp.astimezone(tz)
        return window_start <= timestamp_in_ref_tz < window_end

    return check


# Wordle bot preview image: cell colors
_WORDLE_GREEN = (83, 141, 78)
_WORDLE_YELLOW = (181, 159, 59)
_WORDLE_GRAY = (58, 58, 60)
_WORDLE_EMPTY = (18, 18, 19)
_WORDLE_SQUARES = {'green': '🟩', 'yellow': '🟨', 'gray': '⬛'}


def _color_distance(c1, c2):
    return sum((a - b) ** 2 for a, b in zip(c1, c2)) ** 0.5


def _classify_cell(px):
    distances = {
        'green': _color_distance(px, _WORDLE_GREEN),
        'yellow': _color_distance(px, _WORDLE_YELLOW),
        'gray': _color_distance(px, _WORDLE_GRAY),
        'empty': _color_distance(px, _WORDLE_EMPTY),
    }
    closest = min(distances, key=distances.get)
    return closest if distances[closest] < 40 else 'unknown'


def _detect_grids(img):
    """Detect Wordle grid positions in a preview image.

    Two-phase scan to keep Python hot loops small:
      1. Coarse pass (every 4th row) to find rows that contain any tile-colored
         pixels — produces a small candidate list.
      2. Full scan of each candidate row to extract 5-cell player groups; stop
         as soon as a row yields at least one valid group since cells are much
         taller than the sample stride.

    Returns a list of dicts: {grid_x, grid_y, cell_size, pitch_x, pitch_y,
    avatar_cx, avatar_cy, avatar_r}. Empty list if nothing detected.
    """
    w, h = img.size
    pixels = img.load()

    # Inline tile check — 3 squared distances (GREEN/YELLOW/GRAY; EMPTY is
    # excluded, it aliases the background) under a tolerance. Hoisting the
    # color constants into locals avoids repeated global lookups in the hot loop.
    gR, gG, gB = _WORDLE_GREEN
    yR, yG, yB = _WORDLE_YELLOW
    aR, aG, aB = _WORDLE_GRAY
    tol2 = 25  # tol=5 squared

    def is_tile(px):
        r, g, b = px
        dr = r - gR; dg = g - gG; db = b - gB
        if dr * dr + dg * dg + db * db < tol2:
            return True
        dr = r - yR; dg = g - yG; db = b - yB
        if dr * dr + dg * dg + db * db < tol2:
            return True
        dr = r - aR; dg = g - aG; db = b - aB
        return dr * dr + dg * dg + db * db < tol2

    def cell_runs_on_row(y):
        runs = []
        in_run = False
        start = 0
        for x in range(w):
            if is_tile(pixels[x, y]):
                if not in_run:
                    start = x
                    in_run = True
            elif in_run:
                if x - start >= 3:
                    runs.append((start, x - 1))
                in_run = False
        if in_run and w - start >= 3:
            runs.append((start, w - 1))
        return runs

    def group_by_player(runs):
        if not runs:
            return []
        bands = []
        cur = [runs[0]]
        for r in runs[1:]:
            # Cells in same grid have gaps < 4px (1px stride gap). Player separators are wider.
            if r[0] - cur[-1][1] < 8:
                cur.append(r)
            else:
                bands.append(cur)
                cur = [r]
        bands.append(cur)
        valid = []
        for band in bands:
            if len(band) != 5:
                continue
            widths = [r[1] - r[0] + 1 for r in band]
            if max(widths) - min(widths) <= 2:
                valid.append(band)
        return valid

    # Phase 1: coarse pass — find rows with tile pixels. Cells are ≥15px tall,
    # so sampling every 4 rows cannot miss a grid row entirely.
    candidate_ys = []
    for y in range(0, h, 4):
        for x in range(0, w, 8):  # also stride horizontally — cells are ≥15px wide
            if is_tile(pixels[x, y]):
                candidate_ys.append(y)
                break

    # Phase 2: full scan of each candidate row; keep best
    best_bands = []
    for y in candidate_ys:
        runs = cell_runs_on_row(y)
        if not runs:
            continue
        bands = group_by_player(runs)
        if len(bands) > len(best_bands):
            best_bands = bands

    if not best_bands:
        return []

    grids = []
    for band in best_bands:
        grid_x = band[0][0]
        cell_size = band[0][1] - band[0][0] + 1
        pitch_x = band[1][0] - band[0][0]
        cx = (band[0][0] + band[0][1]) // 2

        # Walk column cx top-to-bottom, find tile runs (each = one row of cells)
        tile_rows = []
        in_run = False
        rs = 0
        for y in range(h):
            if is_tile(pixels[cx, y]):
                if not in_run:
                    rs = y
                    in_run = True
            elif in_run:
                if abs((y - rs) - cell_size) <= 2:
                    tile_rows.append((rs, y - 1))
                in_run = False
        if in_run and abs((h - rs) - cell_size) <= 2:
            tile_rows.append((rs, h - 1))

        if not tile_rows:
            continue

        grid_y = tile_rows[0][0]
        pitch_y = tile_rows[1][0] - tile_rows[0][0] if len(tile_rows) > 1 else pitch_x

        # Each avatar is a circle about as wide as its grid, a small gap away:
        # directly above it, or for somebody playing alone, level with it on the
        # left.
        grid_width = pitch_x * 5 - (pitch_x - cell_size)
        avatar_r = grid_width // 2
        if len(best_bands) > 1:
            avatar_cx = grid_x + grid_width // 2
            avatar_cy = max(0, grid_y - avatar_r - 18)
        else:
            avatar_cx = grid_x - avatar_r - 26
            avatar_cy = grid_y + DEFAULT_WORDLE_TOTAL * pitch_y // 2

        grids.append({
            'grid_x': grid_x,
            'grid_y': grid_y,
            'cell_size': cell_size,
            'pitch_x': pitch_x,
            'pitch_y': pitch_y,
            'avatar_cx': avatar_cx,
            'avatar_cy': avatar_cy,
            'avatar_r': avatar_r,
        })

    return grids


# The digits 0 to 9 of the 'Wordle No. 2017' over every picture, eight pixels to
# each. The app draws them the same to the pixel every time, wherever they stand
# in the number.
_DIGIT_WIDTH = 8
_DIGIT_ROWS = (
    '   ###      ##     ###    ####       ##   ######   ####  #######  ####     ###  ',
    '  #  ##   ####   ##  ##  ##  ##     ###   #       ##  ##      ## ##   #   #  ## ',
    ' ##   ##    ##   #    ##      #     ###   #      ##           #  ##   ## #    ##',
    ' ##   ##    ##        #      ##    # ##   ####   ######      #    ##  #  #    ##',
    ' #     #    ##       ##    ###    #  ##   #   #  ##   ##    ##    #####  ##   ##',
    ' ##   ##    ##       #        #  ##  ##       ## ##    #    #    ##   ##  ######',
    ' ##   ##    ##     ##         ## #######      ## ##   ##   ##    #    ##      ##',
    '  #   #     ##    ##     ##   #      ##  ##   #   ##  #    ##    ##   ## ##  ## ',
    '   ###    #####  #######  ####       ##   ####     ###     #      #####   ####  ',
)


def _digit_shapes(rows):
    """Rows of pixels, cut into the digits standing side by side in them."""
    return [tuple(row[x:x + _DIGIT_WIDTH] for row in rows)
            for x in range(0, len(rows[0]), _DIGIT_WIDTH)]


_DIGITS = {shape: str(digit) for digit, shape in enumerate(_digit_shapes(_DIGIT_ROWS))}
_NUMBER_LEFT = 274      # where the four digits of a picture's number begin


def _read_number(img):
    """The puzzle number over a picture, or None where it isn't there as the app
    draws it."""
    strip = img.convert('L').crop((_NUMBER_LEFT, 0, _NUMBER_LEFT + 4 * _DIGIT_WIDTH, img.height))
    pixels = strip.load()
    rows = [''.join('#' if pixels[x, y] > 128 else ' ' for x in range(strip.width))
            for y in range(strip.height)]
    top = next((y for y, row in enumerate(rows) if '#' in row), 0)
    digits = [_DIGITS.get(shape) for shape in _digit_shapes(rows[top:top + len(_DIGIT_ROWS)])]
    return None if None in digits else int(''.join(digits))


def _read_grid(img, grid):
    """The filled rows of one 5x6 Wordle grid, in the squares a typed share
    would have."""
    rows = []
    for row in range(DEFAULT_WORDLE_TOTAL):
        y = grid['grid_y'] + row * grid['pitch_y'] + grid['cell_size'] // 2
        cells = [_classify_cell(img.getpixel(
                     (grid['grid_x'] + col * grid['pitch_x'] + grid['cell_size'] // 2, y)))
                 for col in range(5)]
        if all(c == 'empty' for c in cells):
            break
        rows.append(''.join(_WORDLE_SQUARES.get(c, '⬛') for c in cells))
    return rows


def _grid_score(rows):
    """What a grid's rows score: 1..6, 7 for X/6, or None for a game nobody has
    started or finished."""
    if rows and rows[-1] == '🟩' * 5:
        return len(rows)
    return DEFAULT_WORDLE_TOTAL + 1 if len(rows) == DEFAULT_WORDLE_TOTAL else None


def _avatar_ahash(img_crop):
    """8x8 grayscale average hash over the inscribed square of the crop.

    Taking an inscribed square discards the corners, which are the part most
    affected by the Wordle bot's circular avatar mask — the rendered crop has
    black corners while the reference CDN avatar has image pixels in the
    corners, and matching those directly blows up the hamming distance.
    """
    w, h = img_crop.size
    side = min(w, h)
    inscribed = int(side * 0.707)  # sqrt(2)/2 — inscribed square of the circle
    left = (w - inscribed) // 2
    upper = (h - inscribed) // 2
    inner = img_crop.crop((left, upper, left + inscribed, upper + inscribed))
    small = inner.convert('L').resize((8, 8))
    pixels = list(small.getdata())
    avg = sum(pixels) / 64
    bits = 0
    for i, p in enumerate(pixels):
        if p > avg:
            bits |= 1 << i
    return bits


def _hamming(a, b):
    return bin(a ^ b).count('1')


def _match_avatar(img, grid, candidate_hashes, max_distance=12, margin=4):
    """Crop the avatar at grid position, compare against candidate hashes.

    candidate_hashes maps user_id -> one hash or several, because a member can
    be rendered with either their server-profile avatar or their global one and
    the pool carries whichever it could find. Each user is scored by their
    closest picture, so `margin` below always compares two *different people*
    rather than two pictures of the same one.

    Returns matched user_id or None. Over two months of images from a server
    of about 20 players, a player's own picture came within 9 of 64 bits and
    nobody else's closer than 16, so max_distance sits between the two. The
    best match also has to beat the second-best by at least `margin` bits,
    which keeps two look-alikes (one initial shared by two people, say) from
    being guessed at.
    """
    if not candidate_hashes:
        return None
    cx, cy, r = grid['avatar_cx'], grid['avatar_cy'], grid['avatar_r']
    w, h = img.size
    left = max(0, cx - r)
    upper = max(0, cy - r)
    right = min(w, cx + r)
    lower = min(h, cy + r)
    if right - left < 8 or lower - upper < 8:
        return None
    crop = img.crop((left, upper, right, lower))
    crop_hash = _avatar_ahash(crop)

    scored = []
    for uid, hashes in candidate_hashes.items():
        if not hashes:
            continue
        scored.append((uid, min(_hamming(crop_hash, ah) for ah in hashes)))
    if not scored:
        return None
    scored.sort(key=lambda x: x[1])
    best_uid, best_d = scored[0]
    if best_d > max_distance:
        return None
    if len(scored) > 1 and scored[1][1] - best_d < margin:
        return None
    return best_uid


class WordlePicture(NamedTuple):
    """What a Wordle bot preview image shows."""
    puzzle: int     # the number over it, or None where that can't be read
    grids: list     # (user_id_or_None, score, squares) for each grid we could attribute


def parse_wordle_image(image_bytes, candidate_hashes=None):
    """Parse a Wordle bot preview image into a WordlePicture.

    Its grids are the finished ones we could attribute, each to the candidate
    user its avatar matched. In a multi-player image an unmatchable grid is
    dropped. In a single-player one its user is None, and the caller assigns
    whoever ran the app: nearly always the player, though somebody else can take
    up the game they opened.
    """
    from PIL import Image
    import io

    img = Image.open(io.BytesIO(image_bytes)).convert('RGB')
    grids = _detect_grids(img)
    results = []
    for grid in grids:
        rows = _read_grid(img, grid)
        score = _grid_score(rows)
        if score is None:
            continue
        uid = _match_avatar(img, grid, candidate_hashes)
        if uid or len(grids) == 1:
            results.append((uid, score, '\n'.join(rows)))
    puzzle = _read_number(img)
    if puzzle is None:
        print('Wordle picture: no number read, going by when it was posted')
    return WordlePicture(puzzle, results)


_wordle_fetch_session = None


def _get_wordle_fetch_session():
    """Lazy module-level Session so CDN connections are reused across calls."""
    global _wordle_fetch_session
    if _wordle_fetch_session is None:
        import requests
        _wordle_fetch_session = requests.Session()
        _wordle_fetch_session.mount(
            'https://',
            requests.adapters.HTTPAdapter(pool_connections=2, pool_maxsize=8),
        )
    return _wordle_fetch_session


# The official Wordle Discord bot. One application, so it carries this same ID
# in every server it joins -- there is nothing per-server to discover, which is
# why it is a constant here rather than a setting each admin has to find and
# type in. It costs a server without that bot nothing: every path below keys on
# a message's author being this exact ID, and none is reached until the
# text-pattern loop has already failed to match, so the work starts when a grid
# actually shows up and not before.
WORDLE_BOT_ID = '1211781489931452447'


# Parsed results per attachment. Attachments are immutable, so a decoded grid
# never changes; the avatar-hash pool rides in the key because multi-player
# attribution depends on it, and a changed pool (a member's new avatar) must
# recompute. Without this, the sticky pass would download and decode every image
# of the day again with each new message. Only a completed download is cached --
# a transient CDN failure stays retryable -- and callers must treat the returned
# grids as read-only. Cleared wholesale if it somehow outgrows any plausible
# day's population.
_wordle_result_cache = {}


def parse_wordle_attachment(attachment, candidate_hashes=None):
    """Download and parse a Wordle bot image attachment.

    Returns parse_wordle_image's WordlePicture, or None on skip/failure.
    Skips recap images (streak summaries) — those use "solved" in their
    description rather than "finished"/"unfinished".
    """
    if not attachment.get('content_type', '').startswith('image/'):
        return None
    desc = attachment.get('description', '')
    if 'finished' not in desc:
        return None
    cache_key = (attachment.get('id') or attachment['url'].split('?', 1)[0],
                 tuple(sorted((candidate_hashes or {}).items())))
    if cache_key in _wordle_result_cache:
        return _wordle_result_cache[cache_key]
    try:
        img_response = _get_wordle_fetch_session().get(attachment['url'], timeout=4)
        img_response.raise_for_status()
    except Exception:
        return None
    try:
        result = parse_wordle_image(img_response.content, candidate_hashes)
    except Exception:
        result = None
    if len(_wordle_result_cache) > 128:
        _wordle_result_cache.clear()
    _wordle_result_cache[cache_key] = result
    return result


def get_connections_results(content):
    """Parse connections-style emoji grids and return (mistakes, solved_groups)."""
    squares = re.findall(r'[🟨🟩🟦🟪🟡🟢🔵🟣]', content)
    if len(squares) % 4 == 0:
        rows = [squares[i:i+4] for i in range(0, len(squares), 4)]
        solved_groups = sum(1 for row in rows if len(set(row)) == 1)
        mistakes = len(rows) - solved_groups

        is_vertical = False
        if len(rows) == 4 and solved_groups == 0:
            vert = set()
            for col in range(4):
                column = [rows[row][col] for row in range(4)]
                if len(set(column)) == 1:
                    vert.add(column[0])
                else:
                    break
            is_vertical = len(vert) == 4

        if is_vertical:
            return (-1, 0)
        else:
            return (mistakes, solved_groups)
    return (69, 0)


@dataclass
class GameSpec:
    """A game's complete definition -- THE single place to add or change a game.
    Whatever is specific to one game goes here, never in a list of games or a
    check for one elsewhere.

    build_games() resolves each spec into a Game for a given reference date:
      puzzle(reference_date)          -> displayed puzzle number (int) or label (str)
      pattern(reference_date, puzzle) -> compiled regex matched against a message
      parse(match, content)           -> (score, metadata) once the pattern matches;
                                         return (None, {}) to decline and let other
                                         games try the same message
    The pictures (boards.py) draw each result by its
      art       one of share_art's types of drawing, told what to look for in
                this game's shares
    Optional:
      unit      what follows a score in the pictures (Enclose's %)
      total_key puzzle_numbers slot whose value overrides `total` (bandle and
                minute cryptic read their total off the message); parse must
                emit it in its metadata
      disabled  the game's DEFAULT place in /play and the rotation: a guild
                starts with it in neither. Every game is counted everywhere
                regardless, and admins set each game's settings either way per
                guild on the game pages in /setup (store.GAME_FIELDS); this
                flag only decides what a guild has before it chooses. Flipping
                it on a shipped game would also move guilds that chose for
                other games but never this one: tools/hold_game_default.py
                writes their current state in first.
      off_rotation
                for a game that isn't `disabled`, out of the rotation by
                default all the same: a guild starts with it on /play and
                counted, on the board for no points until the guild puts it
                in the rotation (or runs without one, when every counted game
                scores). The same care applies to flipping it as to
                `disabled`.
      breakpoints
                (great, good): where a result stops being great, and where it
                stops being good, for the reaction the sticky pass puts on
                it (performance_tier). Both are in the metric's own number --
                guesses, connections mistakes, time and timed_win seconds,
                travle +N, fermi the percentile its share reports, beat the
                share of the day's players its share says it beat, score, golf
                and maptap the points themselves -- so a breakpoint reads in the
                same units as the board line beside it. Lower is better, except
                for the metrics that count upward (HIGHER_IS_BETTER). A score
                game still carries its real ceiling in `total`, which is what a
                result has to reach to be aced unless `ace` sets the bar lower.
                None: no great, good or rough, though an aced or pooped result
                still reads as one -- Minute Cryptic is the one game tiered on
                something else, the day's community par.
      ace       for a game that counts upward, the score that aces it when the
                ceiling is out of practical reach -- Perceptle's top grade,
                since a perfect 100 there takes five flawless tests. `total`
                keeps the ceiling all the same, as the one score nobody can
                beat (commentary.beatable). None aces at `total`.
    """
    key: str
    emoji: str
    title: str
    metric: str
    total: int
    url: str
    puzzle: object              # callable(reference_date) -> int | str
    pattern: object             # callable(reference_date, puzzle) -> re.Pattern
    parse: object               # callable(match, content) -> (score, metadata)
    art: share_art.Art
    unit: str = ''
    needs_timestamp: bool = False
    total_key: str = None       # puzzle_numbers key that overrides `total`
    disabled: bool = False
    off_rotation: bool = False  # on /play by default, yet out of the rotation
    breakpoints: tuple = None   # (great, good), see performance_tier
    ace: int = None             # counting-up games only; None aces at `total`


# --- Per-game score extractors -------------------------------------------------
# Trivial extractions are written inline in the specs below; these cover games
# whose scoring needs more than one expression. Each returns (score, metadata),
# or (None, {}) to decline the message after a pattern match (so another game may
# still claim it).

def _parse_bandle(m, content):
    score_str = m.group(1)
    total = int(m.group(2))
    score = total + 1 if score_str.lower() == 'x' else int(score_str)
    return score, {'bandle_total': total}


def _parse_pips(m, content):
    pips_match = re.search(r'(\d+):(\d+)', content, re.IGNORECASE)
    if not pips_match:
        return None, {}
    minutes = int(pips_match.group(1))
    seconds = int(pips_match.group(2))
    return minutes * 60 + seconds, {}


# The hint tray the share text draws above its result line: one circle per hint
# the puzzle offered, the taken ones leading in the order they were spent and
# the untaken trailing. Any colored-circle emoji counts toward the tray's SIZE,
# so a change of palette can't cost us the total. Telling the taken ones apart
# by kind does need the palette, and the two colors below are it -- a change
# there costs only the split, which _parse_minutecryptic notices and falls
# back on.
_MINUTECRYPTIC_HINT = re.compile('[\u26aa\u26ab\U0001F534\U0001F535\U0001F7E0-\U0001F7E4]')
_MINUTECRYPTIC_LETTER = '\U0001F7E1'    # a revealed letter
_MINUTECRYPTIC_NUDGE = '\u26aa'         # a prose nudge

# The enumeration closing the clue line -- '(6)', or '(3,4)' for two words --
# which is the answer's length and so how many letter hints the puzzle has to
# give. It is the last parenthesized run of digits in the captured span; the
# solver count sits past the hint number, outside the capture.
_MINUTECRYPTIC_ENUM = re.compile(r'\((\d[\d\s,\u2010-\u2015-]*)\)')

# What the share says about the community par, which is the whole tier for this
# game (performance_tier). The hint line always puts it one of three ways --
# 'N under the community par', 'matched the community par', 'N over the
# community par' -- and this is matched from the end of the hint count, where
# the spec's pattern stops, and held to that one line so nothing further down
# the share can stand in for it.
_MINUTECRYPTIC_PAR = re.compile(
    r'[^\n]*?(?:(\d+)\s+(over|under)|matched)\s+the\s+community\s+par',
    re.IGNORECASE)


def _parse_minutecryptic(m, content):
    """(weighted, hints, letters, letters available, par delta) -- golf on
    hints, where a revealed letter costs more than a nudge.

    Minute Cryptic gives two kinds of help and its share text counts them as
    one: a nudge, a line of prose about the wordplay, and a revealed letter,
    which on a six-letter answer is a sixth of the solution outright -- take
    all six and you have simply been handed it. So a nudge costs 1 and the Nth
    letter costs N+1 (2, 3, 4 ...), folded into one weighted number the board
    ranks on, the way travle folds its hint penalty into +N. `hints` is the raw
    count the share text prints, carried so the board line can show the player
    the number they actually see; `letters available` is what the poop rule
    reads, since revealing every one of them earns nothing.

    Minute Cryptic sets its own hint count per puzzle, and the tray is the only
    place the share text says what it was. A message without one (an older
    share, or one retyped without the emoji) leaves the total to the spec's
    default, the same fallback bandle takes -- and, having no colors to read,
    scores every hint alike, exactly as this game did before letters were
    weighted. Any tray whose colors don't add up to the stated hint count takes
    that same fallback, so an unfamiliar palette costs the weighting rather
    than the result.

    `par delta` is how the day went against everyone else: negative under the
    community par, 0 level with it, positive over it -- None when the share
    didn't say, which leaves the result untiered rather than guessed at. It is
    carried for the reaction alone and never ranks (score_sort_key), because
    par is the same number for every player on a given day.
    """
    hints = int(m.group(2))
    span = m.group(1)
    available = len(_MINUTECRYPTIC_HINT.findall(span))
    letters = span.count(_MINUTECRYPTIC_LETTER)
    if letters + span.count(_MINUTECRYPTIC_NUDGE) != hints:
        letters = 0
    # L letters cost 2 + 3 + ... + (L+1), which is L(L+3)/2, and every other
    # hint a flat 1.
    weighted = (hints - letters) + letters * (letters + 3) // 2
    # How many letters were on offer, when the clue says. Only counted if the
    # tray leaves room for a nudge beside them and for the letters already
    # taken -- a reading that says otherwise has matched something that isn't
    # the enumeration, and a wrong one here would poop a player who solved.
    enum = _MINUTECRYPTIC_ENUM.findall(span)
    n_letters = sum(int(d) for d in re.findall(r'\d+', enum[-1])) if enum else 0
    letters_available = n_letters if letters <= n_letters < available else 0
    par = _MINUTECRYPTIC_PAR.match(content[m.end():])
    if par is None:
        par_delta = None
    elif par.group(2):
        par_delta = int(par.group(1)) * (-1 if par.group(2).lower() == 'under' else 1)
    else:
        par_delta = 0
    return ((weighted, hints, letters, letters_available, par_delta),
            {'minutecryptic_total': available} if available else {})


def _minutecryptic_poop(score, total):
    """A Minute Cryptic result that earns nothing: every letter revealed, which
    is the answer handed over however few nudges went with it -- or, for a
    share with no tray to bound it, more hints than the fallback total, the
    same guard 'guesses' keeps. One definition, spent by the points fold and by
    the board line, so the zero and the medal can never disagree."""
    _, hints, letters, letters_available = score[:4]
    return bool((letters_available and letters >= letters_available)
                or (total and hints > total))


def _parse_gerrymandle(m, content):
    """(tier, hints, untimed, seconds) -- the result, then the help, then the clock.

    Only a win scores: a tie or a loss is a poop however fast it was, so the
    tier leads and the ascending sort every other tuple metric uses puts the
    wins on top, ties next, losses last. Inside a block hints outrank the
    clock, because a hint is a lasting advantage while the timer only measures
    how long someone sat with it.

    Hints come as their own badge line ("\U0001F50D Used 2 hints"), which the
    share text omits entirely at zero -- so no line IS zero, and a clean solve
    needs nothing parsed. Only the badge block belonging to THIS result is
    read: everything from the outcome line to the blank line the share text
    always puts before its link, so a second game pasted into the same message
    cannot donate its hint count.

    The time is written M:SS or H:MM:SS, and dropped entirely for a player who
    has the in-game timer hidden. `untimed` is the flag for that: it sorts
    those results below every timed one otherwise equal to them rather than
    inventing a clock for them, and they still score.
    """
    tier = {'won': 0, 'tied': 1}.get(m.group(1).lower(), 2)
    badges = content[m.end():].split('\n\n', 1)[0]
    hint_match = re.search(r'\bUsed (\d+) hints?\b', badges, re.IGNORECASE)
    hints = int(hint_match.group(1)) if hint_match else 0
    clock = re.search(r'\bin (?:(\d+):)?(\d+):(\d+)', m.group(2), re.IGNORECASE)
    if not clock:
        return (tier, hints, 1, 0), {}
    hours, minutes, seconds = (int(g or 0) for g in clock.groups())
    return (tier, hints, 0, hours * 3600 + minutes * 60 + seconds), {}


def _parse_maptap(m, content):
    score_match = re.search(r'Final Score: (\d+)', content, re.IGNORECASE)
    if not score_match:
        return None, {}
    weighted_score = int(score_match.group(1))
    # Parse individual round scores from the emoji line: it has multiple numbers
    # interspersed with emojis; their sum is the unweighted raw score.
    raw_score = weighted_score
    for line in content.split('\n'):
        if 'final score' in line.lower() or 'maptap' in line.lower():
            continue
        nums = re.findall(r'\d+', line)
        if len(nums) >= 3:
            raw_score = sum(int(n) for n in nums)
            break
    return (weighted_score, raw_score), {}


def _chronophoto_date(ref):
    """Regex source for day `ref` as a Chronophoto share writes it.

    The share dates itself with the player's own calendar day. Until
    2026-11-10 it read '11/7/2026'; since then the browser writes it in its own
    style, with the month as a word. In English that is 'Nov 7, 2026' or
    '7 Nov 2026', in a few regions with the day zero-padded or a comma before
    the year, and some browsers spell out 'Sept', 'June' and 'July' where
    others write 'Sep', 'Jun' and 'Jul'. The old form stays, since it is what a
    replay of channel history (tools/backfill.py) finds. The month names are
    English, so a browser in another language is read only where it happens to
    write the date the same way (Spanish '11 nov 2026', but not '11 dic 2026').

    The date is all that ties a share to its day -- the board reads the
    channel's latest messages, which reach back months in a quiet channel --
    so the day, the month and the year must all be the board's.
    """
    month = rf'{ref.strftime("%b")}[a-z]*'
    day = rf'0?{ref.day}'
    return (rf'(?:{ref.month}/{ref.day}/{ref.year}'
            rf'|{month}\s{day},\s{ref.year}'
            rf'|{day}\s{month},?\s{ref.year})')


def _parse_quizl(m, content):
    return len(re.findall('\U0001F7E9', content)), {}   # count green squares


# What a number format can put between thousands: a comma, a period, an
# apostrophe of either kind or a space (\s takes the no-break ones too).
# Optional, because some formats leave a four-digit number ungrouped.
_THOUSANDS_SEPARATOR = r"[,.'’\s]?"


def _wordle_number(n):
    """Regex source for puzzle number n as a Wordle share writes it.

    The other games' shares print bare digits. Wordle's groups the number the
    way the device sharing it formats numbers, so one puzzle arrives as
    '1,930', '1.930', '1 930' or a bare '1930' -- one player has posted two of
    those from two devices. A pattern pinned to the comma drops every share
    grouped any other way, and nothing says it did.
    """
    return f'{n:,}'.replace(',', _THOUSANDS_SEPARATOR)


def _parse_wordle(m, content):
    score_str = m.group(1)
    score = DEFAULT_WORDLE_TOTAL + 1 if score_str.upper() == 'X' else int(score_str)
    return score, {}


# A country guessed in order, on the path: the only square a perfect run has.
_TRAVLE_CHECK = '\u2705'


def _travle_perfect(squares):
    """Every square a check: the run travle's own share labels '(Perfect)'.

    Read off the squares rather than that label, so a change of wording costs
    nothing and any colour travle invents disqualifies a run by simply not
    being a check. It is a stricter thing than +0, which only says no guess was
    wasted: a player can reach the target in the minimum number of guesses with
    a country that wasn't on the path (travle greens it), and that is a solve,
    not a perfect one.
    """
    marks = squares.replace('\uFE0F', '').strip()
    return bool(marks) and set(marks) == {_TRAVLE_CHECK}


def _parse_travle(m, content):
    plus_str = m.group(1)
    away_str = m.group(2)
    hints = int(m.group(3)) if m.group(3) else 0
    squares = m.group(4) or ''
    checkmarks = squares.count(_TRAVLE_CHECK)  # path countries guessed in-order
    # Escalating hint penalty (+1/+2/+3 per successive hint, since hint 2 reveals
    # all outlines and hint 3 adds initials) folded into the +N/away count, so
    # hint-assisted results rank below clean ones on the same currency as wrong
    # guesses. Triangular: 0/1/3/6 for 0-3 hints.
    penalty = hints * (hints + 1) // 2
    # Encode as (tier, effective_n, hints, -checkmarks): -1=perfect, 0=solved
    # (+N), 1=failed but got at least one correct country (check or green),
    # 2=complete wiff (no greens). Perfect sits below a plain solve the way
    # connections' VERT sits below a clean grid -- best on the same currency
    # everything else ranks on, which is what lets performance_tier ace it
    # without a second number to carry. hints is a tiebreak (fewer ranks higher
    # at equal effective_n); raw +N = effective_n - penalty. Negate checkmarks
    # so ascending tuple order ranks more checks higher (in-order tiebreaker).
    if plus_str is not None:
        effective_n = int(plus_str) + penalty
        tier = -1 if effective_n == 0 and _travle_perfect(squares) else 0
        return (tier, effective_n, hints, -checkmarks), {}
    tier = 1 if (checkmarks or '\U0001F7E9' in squares) else 2
    return (tier, int(away_str) + penalty, hints, -checkmarks), {}


def _parse_fermi(m, content):
    """(multiple, percentile) -- how far off the day's estimates were, and the
    share of the field that did better.

    The multiple ranks (it is the finer number, and the one the share leads
    with); the percentile is what the reaction reads, because the multiple's
    scale belongs to the day's puzzle rather than to the player -- a nasty
    prompt leaves the whole world in the tens, and 37x can be a good day. It is
    optional: a share without one still scores, it just has no tier.
    """
    pct = m.group(2)
    return (float(m.group(1).replace(',', '')),
            float(pct) if pct is not None else None), {}


def _standing_line(pattern, m, content, link):
    """The line where a beat game's share says how much of the day's field it
    beat, matched by `pattern`, or None for a share without one.

    The line sits between the result `m` matched and the site's `link`, so
    only that stretch is read: nothing pasted after the share can stand in
    for it.
    """
    return pattern.search(content[m.end():].split(link, 1)[0])


# The standing line a Targon Climb share closes on once five players have
# finished the day: the share of them the climb beat, or the top spot outright.
_TARGONCLIMB_STANDING = re.compile(r'Higher than (\d+)% of players|(Highest) climb of the day',
                                   re.IGNORECASE)


def _parse_targonclimb(m, content):
    """(metres, share of the day's players beaten) -- the beat metric's two
    halves: the climb ranks, its standing tiers (performance_tier).

    The standing line comes after the lines saying where the climb got to.
    'Highest climb of the day so far' is the whole field beaten. A share made
    before five players had finished, or while the site's standings were
    down, has no standing line at all; it still scores, it just has no tier.
    """
    standing = _standing_line(_TARGONCLIMB_STANDING, m, content, 'targonclimb.com')
    if standing is None:
        beaten = None
    elif standing.group(2):
        beaten = 100
    else:
        beaten = int(standing.group(1))
    return (int(m.group(1).replace(',', '')), beaten), {}


# The line a Chainle share carries under its tally once twelve players have
# finished the day: the share of them it beat.
_CHAINLE_STANDING = re.compile(r'Beat (\d+)% of players', re.IGNORECASE)


def _parse_chainle(m, content):
    """(points, share of the day's players beaten) -- the beat metric's two
    halves, as with Targon Climb: the tally ranks, its standing tiers.

    The site prints the standing only once twelve players have finished the
    day, and only above 0%, so a share without one may be the first of a small
    field or the last of a big one; it still scores, it just has no tier.
    """
    standing = _standing_line(_CHAINLE_STANDING, m, content, 'chainle.io')
    return (int(m.group(1).replace(',', '')),
            int(standing.group(1)) if standing else None), {}


# Costcodle's guess limit. Shared by the Costcodle game spec and its extractor,
# which scores a price that was never landed as one guess past it.
COSTCODLE_TOTAL = 6


def _parse_costcodle(m, content):
    score_str = m.group(1)
    score = COSTCODLE_TOTAL + 1 if score_str.upper() == 'X' else int(score_str)
    return score, {}


def _parse_catfishing(m, content):
    """The score off the heading. A close answer is worth half a right one, so
    a score can end in .5 ('#899 - 6.5/10'); a whole one stays an int, so the
    board line reads '7' rather than '7.0'."""
    score = float(m.group(1))
    return (int(score) if score.is_integer() else score), {}


# A total as the browser sharing it writes it, in its own locale's style:
# grouped by a comma, a period, an apostrophe or a space of any width, or not
# at all -- in threes, or past 99,999 in India's twos ('1,00,000'). It has to
# end on a digit, so the space in front of whatever follows is never taken in.
_LOCALE_NUMBER = r"\d(?:[\d,.'’\u00a0\u202f ]*\d)?"


def _parse_anthropeum(m, content):
    """(points, share of the day's players beaten) -- the beat metric's two
    halves, as with Targon Climb: the total ranks, its standing tiers.

    The share gives the standing the other way up, as the top N% of the day's
    players the total sits in, so 100 - N is the share beaten. A share made
    before the day's figures had loaded carries none; it still scores, it just
    has no tier.
    """
    top = m.group(2)
    return (int(re.sub(r'\D', '', m.group(1))),
            100 - int(top) if top is not None else None), {}


def _geographido_oracle(name):
    """The sentence a geographido.com Oracle daily shares for the game called
    `name` ('I got 444 / 500 pts · 5/5 solved in today’s Oracle 1:
    Guesstination!'), its points in group 1.

    It names no puzzle and no date, only "today’s" -- which a past day played
    from the site's archive replaces with that day ("Fri, Dec 12’s"), so the
    word alone keeps a replay off. The games' numbering in front of the name
    ('Oracle 1:') is let pass rather than pinned.
    """
    return re.compile(
        r'I got (\d+)\s*/\s*\d+\s*pts\s*·\s*\d+\s*/\s*\d+\s*solved\s+in\s+'
        rf"today['’]s\s+[^\n!]*?{name}\b",
        re.IGNORECASE)


# --- The single source of truth ------------------------------------------------
# List order is only the order games are declared in. Each server tries a
# message against its games most-played first (scoreboard.by_participation),
# and match_message keeps the first game that claims it -- so no two patterns
# may claim the same message, or which game counts it would depend on what a
# server plays. The scoreboard sorts by its own play order at render time.
#
# Adding a game is one entry here and nothing else, unless its share calls for a
# type of drawing that share_art doesn't have. Discord's payload caps bound
# what this list feeds (setup_panel.check_limits refuses a deploy past them):
# the /setup game pages list ten games a page, the forms that change a setting
# across every game are menus of 25 options at most (two to a setting past 25
# games, which holds them inside a form's five fields up to 50 games), and
# /play holds MAX_PLAY_GAMES (30) buttons, a server's whole list.

GAME_SPECS = [
    GameSpec(
        key='connections', emoji='🔗', title='Connections', metric='connections',
        total=4, url='https://www.nytimes.com/games/connections',
        breakpoints=(0, 3),        # mistakes; the VERT is the ace
        puzzle=lambda ref: (ref - datetime(2023, 6, 12)).days + 1,
        pattern=lambda ref, n: re.compile(rf'Connections.*?Puzzle #{n}', re.IGNORECASE | re.DOTALL),
        parse=lambda m, c: (get_connections_results(c), {}),
        art=share_art.Groups('🟨🟩🟦🟪'),
    ),
    GameSpec(
        key='bandle', emoji='🎵', title='Bandle', metric='guesses',
        total=6, total_key='bandle_total', url='https://bandle.app/daily',
        breakpoints=(2, 4),
        puzzle=lambda ref: (ref - datetime(2022, 8, 18)).days + 1,
        pattern=lambda ref, n: re.compile(rf'Bandle #{n} (\d+|x)/(\d+)', re.IGNORECASE),
        parse=_parse_bandle,
        art=share_art.Squares(),
    ),
    GameSpec(
        key='sports', emoji='🏈', title='Sports Connections', metric='connections',
        total=4, url='https://www.nytimes.com/athletic/connections-sports-edition',
        breakpoints=(0, 3),        # mistakes; the VERT is the ace
        puzzle=lambda ref: (ref - datetime(2024, 9, 24)).days + 1,
        pattern=lambda ref, n: re.compile(rf'Connections: Sports Edition.*? #{n}', re.IGNORECASE | re.DOTALL),
        parse=lambda m, c: (get_connections_results(c), {}),
        art=share_art.Groups('🟡🟢🔵🟣', dots=True),
    ),
    GameSpec(
        key='pips', emoji='🎲', title='Pips', metric='time',
        total=0, url='https://www.nytimes.com/games/pips',
        breakpoints=(210, 540),     # 3:30 and 9:00; TIME_ACE_SECONDS aces
        puzzle=lambda ref: (ref - datetime(2025, 8, 18)).days + 1,
        pattern=lambda ref, n: re.compile(rf'Pips #{n} Hard', re.IGNORECASE),
        parse=_parse_pips,
        art=share_art.Clock(r'Pips #\d+ (?P<note>\w{1,12})\W+(?P<time>\d{1,3}:\d\d)'),
    ),
    GameSpec(
        key='maptap', emoji='🎯', title='MapTap', metric='maptap',
        # Final Score is out of 1000. The maptap line never prints a total, so
        # the ceiling is carried for the ace alone.
        total=1000, url='https://maptap.gg',
        breakpoints=(900, 800),
        puzzle=lambda ref: (ref - datetime(2024, 6, 22)).days + 1,
        # Not a Challenge Round share: that mode isn't tracked, and its date
        # reads like this one's whenever the short month is the whole name.
        pattern=lambda ref, n: re.compile(rf'(.*)MapTap(?! Challenge)(.*){ref.strftime("%B")} {ref.day}', re.IGNORECASE),
        parse=_parse_maptap,
        art=share_art.Columns(of=100),
    ),
    GameSpec(
        key='chronophoto', emoji='📷', title='Chronophoto', metric='score',
        # The daily five photos make a ceiling of 5000, carried for the ace;
        # no score game's line prints its total.
        total=5000, url='https://www.chronophoto.app/?mode=daily',
        breakpoints=(4000, 2500),
        puzzle=lambda ref: f'{ref.month}/{ref.day}/{ref.year}',
        pattern=lambda ref, n: re.compile(
            rf"I got a score of (\d+) on today's Chronophoto: {_chronophoto_date(ref)}",
            re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Columns(of=1000, rounds=r'Round \d: (\d{1,4})\b'),
    ),
    GameSpec(
        key='globle', emoji='🌍', title='Globle', metric='guesses',
        total=0, url='https://globle.org', needs_timestamp=True, disabled=True,
        breakpoints=(5, 10),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r"I guessed today['’]s Globle in (\d+) tr", re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Guesses(),
    ),
    GameSpec(
        key='worldle', emoji='🗺️', title='Worldle', metric='guesses',
        total=0, url='https://worldlegame.io', needs_timestamp=True, disabled=True,
        breakpoints=(2, 4),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r"I guessed today['’]s Worldle in (\d+) tr", re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Guesses(),
    ),
    GameSpec(
        key='flagle', emoji='🏁', title='Flagle', metric='guesses',
        total=0, url='https://flagle.org', needs_timestamp=True, disabled=True,
        breakpoints=(2, 4),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r"I guessed today['’]s Flag in (\d+) tr", re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Guesses(),
    ),
    GameSpec(
        key='quizl', emoji='⁉️', title='Quizl', metric='score',
        total=5, url='https://quizl.io',
        breakpoints=(3, 2),         # greens, of five
        puzzle=lambda ref: (ref - datetime(2022, 3, 16)).days + 1,
        pattern=lambda ref, n: re.compile(rf'Quizl#{n}', re.IGNORECASE),
        parse=_parse_quizl,
        art=share_art.Squares(),
    ),
    GameSpec(
        key='wordle', emoji='📗', title='Wordle', metric='guesses',
        total=DEFAULT_WORDLE_TOTAL, url='https://www.nytimes.com/games/wordle',
        breakpoints=(3, 5),
        puzzle=lambda ref: (ref - datetime(2021, 6, 19)).days,
        pattern=lambda ref, n: re.compile(rf'Wordle\s+{_wordle_number(n)}\s+([1-6X])/6', re.IGNORECASE),
        parse=_parse_wordle,
        art=share_art.Grid({'🟩': '#538D4E', '🟨': '#B59F3B', '⬛': '#3A3A3C', '⬜': '#3A3A3C'},
                           across=5, down=6),
    ),
    GameSpec(
        key='travle', emoji='✈️', title='Travle', metric='travle',
        total=0, url='https://travle.earth',
        breakpoints=(0, 2),         # +N; a Perfect run is the ace
        puzzle=lambda ref: (ref - datetime(2022, 12, 15)).days + 1,
        pattern=lambda ref, n: re.compile(rf'#travle\s+#{n}\s+(?:\+(\d+)|\((\d+)\s+away\))(?:[^\n]*?\((\d+)\s+hints?\))?[^\n]*(?:\n([^\n]*))?', re.IGNORECASE),
        parse=_parse_travle,
        art=share_art.Symbols('[✅❌🟩🟧🟥]+'),
    ),
    GameSpec(
        key='dialed_color', emoji='🎨', title='Color', metric='score',
        total=50, url='https://dialed.gg/color?d=1', needs_timestamp=True,
        breakpoints=(45, 35),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r'dialed\.gg/(?:color)?\?\S*&s=(\d+(?:\.\d+)?)',
                                          re.IGNORECASE),
        parse=lambda m, c: (float(m.group(1)), {}),
        art=share_art.Squares(),
    ),
    GameSpec(
        key='dialed_sound', emoji='🔊', title='Sound', metric='score',
        total=50, url='https://dialed.gg/sound?d=1', needs_timestamp=True, disabled=True,
        breakpoints=(45, 35),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r'dialed\.gg/sound\?\S*&s=(\d+(?:\.\d+)?)', re.IGNORECASE),
        parse=lambda m, c: (float(m.group(1)), {}),
        art=share_art.Squares(),
    ),
    GameSpec(
        key='dialed_color2', emoji='🎭', title='Color-Toon', metric='score',
        total=50, url='https://dialed.gg/color2?d=1', needs_timestamp=True,
        breakpoints=(45, 35),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        pattern=lambda ref, n: re.compile(r'dialed\.gg/color2\?\S*&s=(\d+(?:\.\d+)?)', re.IGNORECASE),
        parse=lambda m, c: (float(m.group(1)), {}),
        art=share_art.Squares(),
    ),
    GameSpec(
        key='enclose', emoji='🐴', title='Enclose', metric='score',
        total=100, unit='%', url='https://enclose.horse',
        breakpoints=(95, 90),       # 100 is aced
        puzzle=lambda ref: (ref - datetime(2025, 12, 30)).days + 1,
        pattern=lambda ref, n: re.compile(rf'enclose\.horse Day {n}\b.*?(\d+)%', re.IGNORECASE | re.DOTALL),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Ring(r'([^\w\s])\ufe0f?\s+(\d{1,3})%'),
    ),
    GameSpec(
        key='minutecryptic', emoji='🧩', title='Minute Cryptic', metric='cryptic',
        total=8, total_key='minutecryptic_total', url='https://www.minutecryptic.com',
        puzzle=lambda ref: (ref - datetime(2024, 6, 26)).days + 1,
        # Scored like golf on hints used, so fewer is better and 0 is a clean
        # solve -- but a revealed letter costs more than a nudge, so what ranks
        # is the weighted figure _parse_minutecryptic builds out of the tray.
        # How many hints were on offer changes from puzzle to puzzle, so like
        # bandle the total comes off the message -- group 1 is everything
        # between the date and the count, which is where the hint tray sits,
        # and the clue's enumeration with it.
        # The leading emoji on the hint line varies with par (🏆 under, 🤝 at,
        # 🏋 over), so match the count and not the emoji -- the same line says
        # it again in words, which is what _parse_minutecryptic reads and what
        # tiers the result, no breakpoints needed (performance_tier).
        # The share text heads on the date, not the puzzle number, so the
        # pattern derives its own '7 August, 2026' from ref and ignores n --
        # n is the real puzzle number, used only for the '#773' display label.
        pattern=lambda ref, n: re.compile(
            r'Minute Cryptic\s*[-–—]\s*'
            + re.escape(f'{ref.day} {ref.strftime("%B")}, {ref.year}')
            + r'(.*?)(\d+)\s+hints?\b',
            re.IGNORECASE | re.DOTALL),
        parse=_parse_minutecryptic,
        art=share_art.Dots({'⚪': '#E9EFF2', '🟡': '#F0C541', '🟣': '#9C6ADE'}),
    ),
    GameSpec(
        key='gerrymandle', emoji='🗳️', title='Gerrymandle', metric='timed_win',
        total=0, url='https://gerrymandle.com',
        breakpoints=(120, 240),     # 2:00 and 4:00, on a win
        puzzle=lambda ref: (ref - datetime(2026, 5, 11)).days + 1,
        # The headline line is all the pattern claims; _parse_gerrymandle digs
        # the clock out of it, because everything after the verb is optional and
        # reorderable -- the percentage only appears when the player shares
        # their district split, and the time only when they haven't hidden the
        # in-game timer. Anchoring on the verb alone keeps the match from
        # depending on which of those they happen to have switched on.
        pattern=lambda ref, n: re.compile(rf'Gerrymandle #{n}\s+(Won|Tied|Lost)\b([^\n]*)',
                                          re.IGNORECASE),
        parse=_parse_gerrymandle,
        # A win alone is its time: a tie or a loss has nothing to draw.
        art=share_art.Clock(r'Won\b[^\n]* in (?P<time>[\d:]{4,8})!?'
                            r'(?:\n\W*(?:Used )?(?P<note>Perfect game|\d{1,3} hints?))?'),
    ),
    GameSpec(
        key='krillion', emoji='🦐', title='Krillion', metric='score',
        total=700, url='https://krillion.io',
        breakpoints=(400, 200),
        puzzle=lambda ref: (ref - datetime(2026, 7, 16)).days + 1,
        # Seven rounds, each scored by how obscure the answer was (10 for one
        # the whole school reaches for, up to 100 for the day's gem), so higher
        # is better, with a ceiling of 700. No score game's line prints its
        # total, so the score still reads as a tally here, not a fraction.
        #
        # The share text puts the score alone on the line under the heading,
        # which is why the pattern spans the newline to reach it. That heading
        # is also what separates a real dive from a replay: the archive and
        # unlimited modes build the same text with a marker wedged in front of
        # the number ('Krillion ⟲ #41', 'Krillion ∞ #41'), so requiring the '#'
        # to follow the name directly keeps a re-run of an old puzzle off
        # today's board.
        pattern=lambda ref, n: re.compile(rf'Krillion #{n} 🦐\s*\n\s*(\d+)',
                                          re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Symbols('^[🌟🦑🏮🐟🫧⬛]+$', one_line=True, nothing='⬛'),
    ),
    GameSpec(
        key='fermi', emoji='⚛️', title='Fermi', metric='fermi',
        total=0, url='https://fermi.gg',
        breakpoints=(25, 50),
        puzzle=lambda ref: (ref - datetime(2026, 7, 27)).days + 1,
        # Three estimation rounds, each scored by how far off the guess was as a
        # multiple of the true answer, so 1.00× is exact and lower is better.
        # The summary line carries both halves of the score -- '37.4× score ·
        # top 66%' -- and both are kept: the multiple ranks the board, the
        # percentile tiers the reaction (_parse_fermi says why), which is the
        # metric of its own this needs. Its breakpoints are therefore a place in
        # the field, not a multiple: the top quarter is great, the top half
        # good, and a top 1% finish is the ace -- the nearest thing a game
        # scored against the whole world has to a perfect round. No poop; there
        # is no fail state.
        #
        # The share text opens 'Fermi · No. 49' while the site's own header
        # writes '#049', so the separator class and the optional 'No.' take
        # either and 0* eats the padding. The anchor doing the real work is the
        # second half: '× score' appears once, on the summary line, and never on
        # the per-round lines above it ('01  9.29×'), so the lazy span between
        # the two cannot pick up a round by mistake. The multiple takes commas
        # ('1,600× score'), which a bare \d+ would have read as 600, and the
        # percentile is optional so an odd share still scores.
        pattern=lambda ref, n: re.compile(
            rf'Fermi[\s·#–—-]*(?:No\.?\s*)?0*{n}\b.*?'
            rf'(\d[\d,]*(?:\.\d+)?)×\s*score(?:[\s·]*top\s*<?\s*(\d+(?:\.\d+)?)%)?',
            re.IGNORECASE | re.DOTALL),
        parse=_parse_fermi,
        art=share_art.Arrows(r'^\d\d ([↑↓]) (\d[\d,]{0,8}(?:\.\d{1,2})?)×'),
    ),
    GameSpec(
        key='sizeitup', emoji='📏', title='Size It Up', metric='score',
        total=500, url='https://magnitudle.com/size-it-up', needs_timestamp=True, disabled=True,
        breakpoints=(325, 250),
        puzzle=lambda ref: (ref - datetime(2026, 8, 10)).days + 1,
        # Five rounds of resizing a silhouette against a known reference, each
        # worth up to 100 for how close it came, so higher is better, with a
        # ceiling of 500. As with krillion, the line prints no total.
        #
        # The share has had three layouts, and the pattern takes all three,
        # since the older ones are what a replay of channel history
        # (tools/backfill.py) finds. Since 2026-11-18 it heads 'Size It Up',
        # then the puzzle's number on a line of its own ('#101'), a blank line
        # and 'Score: 362/500'. From 2026-11-03 the puzzle's date ('2026-11-03')
        # stood where the number is now, under a 'Magnitudle — Size It Up'
        # heading, and before that a bare 'Size It Up' sat over 'Overall Score
        # 195'.
        #
        # The number turns over at the player's own midnight (the site keys
        # its puzzle on the browser's time zone), as the date did, and the
        # pattern holds either to the board's day, so yesterday's share posted
        # today stays off today's board. A replay from the site's archive
        # shares under its own day's number, which alone keeps it off, and
        # unlimited mode leaves the number line empty; the note each closes on
        # ('Practice', 'Unlimited') is never read. The dated layout put that
        # tag on the date line instead ('2026-10-20 · Practice'), which the
        # pattern refuses by wanting the score line straight after the date.
        # The first layout carried no date at all, so like the dialed games
        # the result is tied to its posting window as well, and a numbered
        # share keeps that rule: posted after the window closes, it is not
        # counted. The first line is the variant's label, which is what keeps
        # the sister games off this board: 'Size It Up: Pop Culture' and 'Size
        # It Up: Geography' put a colon where this pattern needs the number or
        # the score line.
        pattern=lambda ref, n: re.compile(
            rf'Size It Up\s*(?:(?:#{n}|{ref.strftime("%Y-%m-%d")})\s*Score:|Overall Score)\s*(\d+)',
            re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Bars(),
    ),
    GameSpec(
        key='chainle', emoji='⛓️', title='Chainle', metric='beat',
        total=5000, url='https://chainle.io',
        breakpoints=(75, 50),
        puzzle=lambda ref: (ref - datetime(2026, 8, 20)).days + 1,
        # Five rounds of finding the word that links the clues, each worth up
        # to 1000 for how well it does, so higher is better, with a ceiling of
        # 5000. As with krillion, the line prints no total: the share text
        # prints a tally, not a fraction. The share also says how the tally
        # stood among everyone who had finished the day ('Beat 88% of
        # players'), and that is what tiers the reaction, the beat metric as
        # with Targon Climb: the tally ranks the board, and beating three
        # quarters of the field is great, half of it good, and the top 1%
        # (FIELD_ACE) the ace, as is a perfect 5000.
        #
        # The tally is always grouped the en-US way ('3,040'), whatever the
        # device, so unlike Wordle's number its comma is only ever a comma.
        # What has moved is the layout around it: 'Chainle #44 · 3,040 🔗'
        # today, and as late as #41 a bare heading with '2,770/5,000' on the
        # line under it. So the pattern asks only for the first number after
        # the heading, across a dot or a line break, which both layouts
        # satisfy -- the old one is still what a replay of channel history
        # (tools/backfill.py) finds. The standing line, which the old layout
        # never had, sits under the heading (_parse_chainle).
        #
        # A game replayed from the site's archive shares this same text under
        # its own day's number, with nothing marking it as a replay, so the
        # number alone is what keeps one off today's board.
        pattern=lambda ref, n: re.compile(rf'Chainle #{n}\b\s*·?\s*(\d[\d,]*)', re.IGNORECASE),
        parse=_parse_chainle,
        art=share_art.LinkedSquares(),
    ),
    GameSpec(
        key='costcodle', emoji='🛒', title='Costcodle', metric='guesses',
        total=COSTCODLE_TOTAL, url='https://costcodle.com', disabled=True,
        breakpoints=(3, 5),
        puzzle=lambda ref: (ref - datetime(2023, 9, 20)).days + 1,
        # Six guesses at what a Costco product costs, each answered with which
        # way to go and how far off it was; one within 5% of the price wins.
        # The heading carries the whole result -- 'Costcodle #1109 5/6', or
        # X/6 when no guess landed -- so the rows of arrows under it are never
        # read.
        #
        # The site counts the days since 21 September 2023, rounds a part day
        # up and adds one, which makes that date itself #2 -- hence a puzzle
        # number that starts counting from the day before.
        pattern=lambda ref, n: re.compile(rf'Costcodle #{n} ([1-6X])/6', re.IGNORECASE),
        parse=_parse_costcodle,
        art=share_art.Steps(r'^(?:([⬆⬇])\ufe0f?([🟥🟨])|✅)'),
    ),
    GameSpec(
        key='seldom', emoji='🦄', title='Seldom', metric='golf',
        total=0, url='https://www.playseldom.com', disabled=True,
        breakpoints=(50, 250),
        puzzle=lambda ref: (ref - datetime(2026, 4, 21)).days + 1,
        # Five answers to the day's prompt, each scored 0 to 100 by how many of
        # a hundred people would call it obvious, so the tally counts down: lower
        # is better, and 0 -- five answers nobody would have called obvious --
        # is the perfect round. No other game ranks that way round, hence the
        # golf metric. There is no ceiling to carry in `total` either: a hint
        # taken adds to the tally, which can then pass 500. The breakpoints are
        # the site's own grades, grouped the way its share text treats them:
        # LEGENDARY (up to 50) gets a boast of its own, BRILLIANT and NICE (up
        # to 250) are shared alike, and past 250 the share names no grade.
        #
        # Under the heading sits a line that changes with the grade -- the
        # boast, or the day's question -- then a line per answer, each opening
        # with its emoji, so the first line holding a number alone is the
        # tally. A hint tax, when there was one, follows it in brackets
        # ('62 (55 + 7 hint tax)').
        #
        # A puzzle replayed from the archive shares the same text under its own
        # day's number, so the number alone keeps it off today's board. The site
        # turns the day over at midnight UTC, which means an evening share in
        # the Americas already carries tomorrow's number and lands on
        # tomorrow's board.
        pattern=lambda ref, n: re.compile(
            rf'Seldom #{n}\b.*?^(\d+)(?: \([^)\n]*\))?\s*$',
            re.IGNORECASE | re.DOTALL | re.MULTILINE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Bars({'🟨': GOLD, '🟧': ORANGE, '⬜': STEEL, '⬛': TRACK}, solid=True),
    ),
    GameSpec(
        key='farflung', emoji='🧭', title='Farflung', metric='score',
        total=500, url='https://farflung.game',
        breakpoints=(350, 250),
        puzzle=lambda ref: (ref - datetime(2026, 10, 5)).days + 1,
        # Five prompts, each answered with a pin on the map and paid in
        # kilometres for how rare a place it is: 40 for the one everybody
        # picks, up to 100 for the day's gem, nothing for a miss. So higher is
        # better, with a ceiling of 500, which the site calls reaching the
        # edge. The breakpoints are the site's own landmarks on the way there:
        # the ice from 350 km, the mountains from 250.
        #
        # The heading carries the whole result -- 'Farflung #17 · 255/500 km'
        # -- and the line under it lists the five pins' grades or, failing
        # that, says something about the field, so only the heading is read.
        # Anything after 'km' marks how the day was played (an asterisk for
        # each help switched off, ⌕ for a pin placed by typing its name) and
        # leaves the distance alone, so the pattern stops at the slash.
        #
        # The number turns over at the player's own midnight, as Wordle's
        # does, and a missed day caught up later shares under that day's
        # number, which alone keeps it off today's board. Practice and
        # unlimited runs share as 'Farflung ∞', and the similarly named game
        # at farflunggame.com heads its share with a date, so neither matches.
        pattern=lambda ref, n: re.compile(rf'Farflung #{n}\b\s*·?\s*(\d[\d,]*)\s*/',
                                          re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1).replace(',', '')), {}),
        art=share_art.RankedSquares({'Miss': None, 'Common': GREY, 'Uncommon': GREEN, 'Rare': RED,
                                     'Elusive': PURPLE, 'Farflung': GOLD}),
    ),
    GameSpec(
        key='eraly', emoji='⏳', title='Eraly', metric='score',
        total=700, url='https://eraly.io',
        breakpoints=(470, 350),
        puzzle=lambda ref: (ref - datetime(2026, 10, 16)).days + 1,
        # Seven prompts from history, each answered with a year and paid by
        # how close it came: 100 for the year itself, then 85, 60 or 30 within
        # 5, 20 or 50 years (windows that widen the further back the prompt
        # goes), 10 for anything further and nothing for a round left
        # unanswered. So higher is better, with a ceiling of 700, and every
        # total is a multiple of five. The breakpoints are the site's own: the
        # share turns the total into the year the player travelled to, across
        # six eras that take a sixth of the 700 each, and the results card
        # names the era reached. The modern era (1900 on) begins two thirds of
        # the way, which in fives is 470, and the industrial (1700 on) halfway,
        # at 350.
        #
        # The heading carries the year ('Eraly #26 · I travelled to 1625 AD')
        # and the line under it the total, after a ten-step bar ('▰▰▰▰▰▱▱▱▱▱
        # 315/700'). The first number before a slash is the one read, so a
        # share that lost its line breaks still counts. A day replayed from the
        # archive marks its heading ('Eraly #12 (Archive) ·'), which the
        # pattern refuses by wanting the dot straight after the number; the
        # one mark let through is the pumpkin on the Halloween puzzle. Infinite
        # mode has no share at all.
        #
        # The number turns over at the player's own midnight, as Wordle's does.
        pattern=lambda ref, n: re.compile(rf'Eraly #{n}(?: 🎃)? ·[^/]*?(\d+)/',
                                          re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.TitledSquares(r'travelled to ([\w ]{1,12})'),
    ),
    GameSpec(
        key='perceptle', emoji='👁️', title='Perceptle', metric='score',
        total=100, url='https://perceptle.com',
        breakpoints=(85, 70), ace=95,
        puzzle=lambda ref: (ref - datetime(2026, 7, 18)).days + 1,
        # Five tests of perception -- counting dots flashed for two seconds,
        # calling where a ball will land, swinging a line to an angle, keeping
        # a beat, marking a fraction of a line -- each scored out of 100 on a
        # bell curve around the exact answer, and the day's result is their
        # average, rounded. So higher is better, out of 100. The tiers are the
        # site's own grades: S from 95, A from 85, B from 70. A perfect 100
        # takes five flawless tests, so the S is the ace (`ace`), and a C or
        # below reads rough.
        #
        # The heading carries the whole result, the grade and then the score
        # in brackets ('Perceptle #118 - B (72)'); the line under it gives each
        # test's own score and is never read. Fridays play a harder variant,
        # scored more loosely, whose heading carries a joker ('Perceptle #119
        # 🃏 - A (88)'), so the pattern takes whatever stands between the
        # number and the bracket. A day replayed from the archive shares under
        # its own day's number, which alone keeps it off today's board, and a
        # practice round has no share at all. The number turns over at the
        # player's own midnight.
        pattern=lambda ref, n: re.compile(rf'Perceptle #{n}\b[^\n(]*\((\d+)\)',
                                          re.IGNORECASE),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Columns(of=100),
    ),
    GameSpec(
        key='biscuit', emoji='🏒', title='Biscuit', metric='score',
        total=710, url='https://biscuit.puckdoku.com', disabled=True,
        breakpoints=(430, 330), ace=650,
        puzzle=lambda ref: (ref - datetime(2026, 11, 26)).days + 1,
        # Seven hockey prompts, 25 seconds each, every answer paid by how few
        # of the day's players gave it: 100 for the one hardly anybody found,
        # down to 5 for one half the rink shot, nothing when the clock runs
        # out. A closing shootout, a guess at a number, adds up to 10 more. So
        # higher is better, with a ceiling of 710, out of reach in practice.
        # The tiers are the site's own bands, named for how far the puck
        # flies: Hall of Famer from 650 is the ace (`ace`), Out of Town from
        # 430 great and Left the Building from 330 good.
        #
        # The share has had two layouts, and the pattern takes both, since the
        # first is what a replay of channel history (tools/backfill.py) finds.
        # Since mid-December 2026 the heading is the number alone ('BISCUIT
        # #20'), with the score on the line under it ('420 / 710'), closing on
        # the player's streak when there is one (' · 3 in a row'). Before that
        # the heading carried the whole result after a dash ('BISCUIT #11 —
        # 556 / 710'), over a line naming the band and how the game was
        # played. A game replayed from the archive marks its heading in both
        # ('BISCUIT #5 (archive)'), which the pattern refuses by wanting the
        # score straight after the number. A game played with the clock
        # switched off ended the first layout's second line with ' · no
        # clock'; the site keeps those off its own leaderboard, and the parse
        # declines them for the same reason. The current layout no longer
        # marks them, so a no-clock game shared in it counts like any other.
        #
        # The site puts each new game up by hand in the late afternoon,
        # Toronto time, so a game shared after that already carries the next
        # day's number and lands on the next day's board. The count runs from
        # 26 November 2026, the day the first game closed.
        pattern=lambda ref, n: re.compile(
            rf'BISCUIT #{n}(?:\s*[—–-]\s*|\s+)(\d+)\s*/\s*\d+\s*([^\n]*)', re.IGNORECASE),
        parse=lambda m, c: ((None, {}) if 'no clock' in m.group(2).lower()
                            else (int(m.group(1)), {})),
        art=share_art.Squares(),
    ),
    GameSpec(
        key='targonclimb', emoji='🏔️', title='Targon Climb', metric='beat',
        total=7000, url='https://targonclimb.com', disabled=True,
        breakpoints=(75, 50),
        puzzle=lambda ref: (ref - datetime(2026, 11, 12)).days + 1,
        # Seven League of Legends prompts, each answered with anything that
        # fits and paid in metres by how rare the answer is: 1000 for the
        # day's deepest cut, down to 100 for the commonest, nothing for a miss.
        # So higher is better, with a ceiling of 7000, seven deepest cuts. The
        # share also says how the climb stood among everyone who had finished
        # the day ('Higher than 61% of players today'), and both are kept, as
        # with fermi: the metres rank the board, the share of the field tiers
        # the reaction, which is the beat metric. Its breakpoints are fermi's
        # read the other way up: beating three quarters of the field is great,
        # half of it good, and the top 1% (FIELD_ACE) the ace, as is a perfect
        # 7000.
        #
        # The heading carries the climb ('Targon Climb #27 · 1,950 m', the
        # metres always grouped with a comma), and the standing line comes
        # after the lines saying where it got to (_parse_targonclimb). A
        # practice climb heads its share 'Targon Climb practice' with no number
        # to match, and a past climb replayed from the archive shares under its
        # own day's number, which alone keeps it off today's board. The number
        # turns over at the player's own midnight.
        pattern=lambda ref, n: re.compile(rf'Targon Climb #{n}\b\s*·?\s*(\d[\d,]*)\s*m\b',
                                          re.IGNORECASE),
        parse=_parse_targonclimb,
        art=share_art.Caption('🏔', r'\d m\b[^\n]*\n[^\w\n]*(\w[^\n]{0,40})'),
    ),
    GameSpec(
        key='catfishing', emoji='🐈', title='Catfishing', metric='score',
        total=10, url='https://catfishing.net',
        breakpoints=(8, 5),
        puzzle=lambda ref: (ref - datetime(2024, 6, 23)).days,
        # Ten Wikipedia articles a day, each to be named from nothing but its
        # categories: a right answer scores 1 and a close one half
        # (_parse_catfishing), so higher is better, out of 10. The breakpoints
        # are the site's own line and half the day: from 8 its share adds a
        # 🎉, and from 5 half the day was named.
        #
        # The share opens on the site's address -- plain, as a link, in angle
        # brackets or as 'catfishing dot net', whichever the player picked --
        # over the heading that carries the whole result ('#899 - 6.5/10'),
        # then the answers as two rows of five emoji whose set changes with
        # the season. Only the heading is read. A share made for Markdown
        # escapes its '#' ('\#899'), which the pattern takes. The number after
        # the slash counts only the questions the day showed, so a day with
        # one withdrawn shares out of 9; the ceiling stays 10 all the same.
        #
        # A past day replayed from the archive shares the same text under its
        # own day's number, which alone keeps it off today's board. The number
        # turns over at the player's own midnight.
        pattern=lambda ref, n: re.compile(
            rf'catfishing(?:\.net|\s+dot\s+net)>?\s*\\?#{n}\s*-\s*(\d+(?:\.\d+)?)\s*/',
            re.IGNORECASE),
        parse=_parse_catfishing,
        art=share_art.Symbols('[\u2600-\u27bf\U0001f300-\U0001faff]{5,}'),
    ),
    GameSpec(
        key='anthropeum', emoji='🏺', title='Anthropeum', metric='beat',
        total=100000, url='https://anthropeum.com', off_rotation=True,
        breakpoints=(75, 50),
        puzzle=lambda ref: f'{ref.month}/{ref.day}/{ref.year}',
        # Ten artifacts a day, each placed on a map and in a year and paid up
        # to 5,000 for the place and 5,000 for the year, so higher is better,
        # with a ceiling of 100,000. The share also says where the total
        # stands among everyone who has played the day ('top 81% of players
        # today'), and both are kept, the beat metric as with Targon Climb:
        # the points rank the board, the share of the field beaten tiers the
        # reaction (_parse_anthropeum turns the site's top N% into it). The top
        # quarter is great, the top half good, and the top 1% (FIELD_ACE) the
        # ace, as is a perfect 100,000.
        #
        # The heading carries the date, the month always in English
        # ('Anthropeum.com · Nov 10 2026'), over a square for each artifact,
        # then the total, grouped the way the player's browser writes numbers
        # ('58,014', '58.014', '58 014'), and the standing. The date is the
        # player's own and the only thing tying a share to its day, so the
        # pattern holds all of it to the board's day; a past day can't be
        # replayed. The first shares closed on a '!' the site has since
        # dropped, and nothing after the standing is read.
        pattern=lambda ref, n: re.compile(
            rf'Anthropeum\.com\s*·\s*{ref.strftime("%b")}\s+{ref.day}\s+{ref.year}\D*?'
            rf'({_LOCALE_NUMBER})(?:\s*·\s*top\s+(\d+)%)?',
            re.IGNORECASE),
        parse=_parse_anthropeum,
        art=share_art.Squares(),
    ),
    GameSpec(
        key='guesstination', emoji='🧳', title='Guesstination', metric='score',
        total=500, url='https://geographido.com/oracle-guesser', needs_timestamp=True,
        off_rotation=True,
        breakpoints=(430, 344),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        # Five countries a day, each to be named from the one-word clues an
        # oracle gives: 100 for a country named on the first clue, 2 fewer for
        # each clue after it down to 86, nothing for one never named. So higher
        # is better, with a ceiling of 500, and the breakpoints are how many
        # were named: five can't make less than 430, four less than 344 nor
        # three more than 300, so the whole day is great and all but one good.
        #
        # The share is a sentence (_geographido_oracle), then a tick or a cross
        # for each country and the game's link; only the sentence is read. It
        # names no puzzle and no date, so like Globle's the result is tied to
        # its posting window. The site turns the day over at midnight New York.
        pattern=lambda ref, n: _geographido_oracle('Guesstination'),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Symbols('[✅❌]+'),
    ),
    GameSpec(
        key='hintercontinental', emoji='🌐', title='Hintercontinental', metric='score',
        total=400, url='https://geographido.com/oracle-master', needs_timestamp=True,
        off_rotation=True,
        breakpoints=(344, 258),
        puzzle=lambda ref: f'{ref.strftime("%B")} {ref.day}',
        # Guesstination turned around: the player writes the one-word clues and
        # the oracle guesses, four countries a day, paid the same way -- 100
        # for a country it names on the first clue, 2 fewer for each clue after
        # it down to 86, nothing for one it never names. So higher is better,
        # with a ceiling of 400 (500 until 29 November 2026, when the day was
        # five), and the breakpoints are again how many were named: all four
        # can't make less than 344, three less than 258 nor two more than 200.
        # The share reads like Guesstination's, and is held to its posting
        # window the same way.
        pattern=lambda ref, n: _geographido_oracle('Hintercontinental'),
        parse=lambda m, c: (int(m.group(1)), {}),
        art=share_art.Symbols('[✅❌]+'),
    ),
]


def _draw_seats(pool, count, mode, keep_players, promote_players,
                prev_rotation, results):
    """The drawn seats of a new day's rotation: up to `count` of the pool's games.

    prev_rotation is yesterday's list only when it actually governed the day
    just scored, else None -- None or mode='random' means a fresh sample of
    `count` games. Swap mode treats membership as earned by participation
    (distinct posters in `results`, the same len(day_games[key]) count the
    archive stores -- poop results keep a game in), against two independent
    thresholds: a member that drew at least keep_players holds its seat, and an
    off-rotation game that drew at least promote_players wins one. Separate
    numbers, so a server can make seats easy to win and hard to hold, or the
    reverse. `count` is a hard cap -- more qualifiers than slots keeps
    the most played, and the sort is stable, so an exact tie favors the
    sitting member over the newcomer. Remaining slots are filled at random
    from the rest of the pool -- never a key that just fell out, unless
    nothing else is left to keep the board from shrinking.
    """
    target = min(count, len(pool))
    if target <= 0:
        return []
    if mode != 'swap' or not prev_rotation:
        return random.sample(list(pool), target)
    pooled = set(pool)
    prev = [k for k in prev_rotation if k in pooled]
    prev_set = set(prev)

    def played(k):
        return len(results.get(k) or {})

    keep = [k for k in prev if played(k) >= keep_players]
    promoted = [k for k in pool
                if k not in prev_set and played(k) >= promote_players]
    dropped = [k for k in prev if played(k) < keep_players]
    rotation = keep + promoted
    if len(rotation) > target:
        rotation.sort(key=lambda k: -played(k))
        rotation = rotation[:target]
    taken = set(rotation)
    pool = [k for k in pool if k not in taken and k not in set(dropped)]
    random.shuffle(pool)
    while len(rotation) < target and pool:
        rotation.append(pool.pop())
    random.shuffle(dropped)
    while len(rotation) < target and dropped:
        rotation.append(dropped.pop())
    return rotation


def next_rotation(pool, count, mode, keep_players, promote_players,
                  prev_rotation, results, fixed=()):
    """Draw the rotation for a new day: the game keys that will score on it.

    The `fixed` games (a server's rotation_fixed, see store.fixed_games) in
    the pool are seated first, whatever they drew, and count toward `count`:
    as many as that or more, and they are the whole rotation. Only the seats
    left are drawn (_draw_seats), from the rest of the rotation alone, and
    yesterday's list is read against those same games, so a fixed game never
    holds, wins or blocks a drawn seat. With nothing fixed, this is exactly
    _draw_seats.
    """
    fixed = set(fixed)
    seated = [k for k in pool if k in fixed]
    rest = [k for k in pool if k not in fixed]
    return seated + _draw_seats(rest, count - len(seated), mode, keep_players,
                                promote_players, prev_rotation, results)


def _alnum(text):
    """Letters and digits only, lowercased -- 'Color-Toon' and
    'colorToon' are the same answer to "which game is this?"."""
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def _site(url):
    """A game's page identity: host (minus scheme and www.) plus its path, with
    the query string dropped -- `dialed.gg/sound` and `nytimes.com/games/wordle`.
    Compared whole, never as a prefix: dialed.gg hosts three separate tracked
    games and nytimes.com/games four, so a host-level match would read a fourth
    game on either as already supported."""
    m = re.search(r'(?:https?://)?(?:www\.)?([^\s?#<>]+)', url or '', re.IGNORECASE)
    return m.group(1).rstrip('/').lower() if m else ''


def match_suggestion(name='', url='', text=''):
    """The GameSpec a /suggest submission is plainly already about, or None.

    Deliberately narrow: an exact name/key hit, or the game's own page among the
    links in the submission. match_message() cannot answer this -- its patterns
    are pinned to one day's puzzle number and a suggestion gets pasted whenever
    -- and a looser scan (spec titles as substrings) would read the games called
    "Color" and "Sound" into any text that mentions them, discarding a real
    suggestion to save the devs a duplicate. Anything less than obvious is
    forwarded instead and read by a human, which is the cheaper mistake.
    """
    key = _alnum(name)
    sites = {s for s in
             [_site(url)] + [_site(u) for u in re.findall(r'https?://\S+', text or '')]
             if s}
    for spec in GAME_SPECS:
        if key and key in (_alnum(spec.title), _alnum(spec.key)):
            return spec
        if _site(spec.url) in sites:
            return spec
    return None


# Compiled patterns per (game, reference date). The pattern lambdas are pure
# functions of (ref, puzzle) and puzzle itself derives from ref, so a compiled
# pattern can be reused across the several build_games calls one render
# makes. Totals are deliberately not cached: total_key values are discovered
# during parsing and must be re-resolved on every call. reference_date is
# midnight-aligned, so a warm container gains one small batch per calendar day.
_pattern_cache = {}


def build_games(puzzle_numbers, keys=None):
    """Resolve GAME_SPECS into concrete Game descriptors for one reference date.

    keys picks the games and their order: a guild's counted games
    (store.counted_games), so a game it doesn't count is skipped by the
    parser and the scoreboard alike. None builds every game, in GAME_SPECS
    order. The scoreboard re-sorts for display.
    """
    ref = puzzle_numbers['reference_date']
    by_key = {spec.key: spec for spec in GAME_SPECS}
    games = []
    for key in (by_key if keys is None else keys):
        spec = by_key.get(key)
        if spec is None:
            continue   # a key stored for a game since removed
        puzzle = spec.puzzle(ref)
        total = puzzle_numbers.get(spec.total_key, spec.total) if spec.total_key else spec.total
        pattern = _pattern_cache.get((spec.key, ref))
        if pattern is None:
            pattern = _pattern_cache[(spec.key, ref)] = spec.pattern(ref, puzzle)
        games.append(Game(
            key=spec.key, emoji=spec.emoji, title=spec.title, metric=spec.metric,
            total=total, puzzle=puzzle, url=spec.url,
            pattern=pattern,
            needs_timestamp=spec.needs_timestamp,
            parse=spec.parse,
            breakpoints=spec.breakpoints,
            ace=spec.ace,
        ))
    return games


class Entry(NamedTuple):
    """One result found in a message."""
    game: str
    score: object
    metadata: dict      # what else the share tells about the day's puzzle
    uid: str            # whose it is, for a grid matched by its avatar; else None
    share: str          # the text it was read from, or the squares of a picture


def _match_picture(msg, wordle, timestamp_checker, avatar_hashes):
    """The Entries in a message from the Wordle bot, for the day `wordle`, its
    Game, was built for.

    The number on a picture says what day it is for, as a typed share's does: a
    player whose clock is ahead of the server's posts tomorrow's puzzle tonight.
    A picture whose number can't be read goes by when it was posted.
    """
    entries = []
    for attachment in msg.get('attachments') or ():
        picture = parse_wordle_attachment(attachment, avatar_hashes)
        if picture is None:
            continue
        on_day = (timestamp_checker(msg['timestamp']) if picture.puzzle is None
                  else picture.puzzle == wordle.puzzle)
        if on_day:
            entries += [Entry('wordle', score, {}, uid, squares)
                        for uid, score, squares in picture.grids]
    return entries


def match_message(msg, games, timestamp_checker, avatar_hashes=None):
    """Run a single message through all games, including Wordle bot image parsing.

    Returns a list of Entry, more than one only for a multi-player Wordle bot
    image, where each is attributed to the user matched by avatar. Returns [] if
    no match. The first game whose pattern matches and yields a non-None score wins,
    trying `games` in order (a server's most-played first; see GAME_SPECS).
    """
    content = msg['content']
    timestamp = msg['timestamp']

    for game in games:
        match = game.pattern.search(content)
        if not match:
            continue
        if game.needs_timestamp and not timestamp_checker(timestamp):
            continue
        score, metadata = game.parse(match, content)
        if score is None:
            # Pattern matched but no usable score (e.g. pips with no time); let
            # other games try this message.
            continue
        return [Entry(game.key, score, metadata, None, content)]

    # Wordle bot image parsing -- a separate input path (bot attachments, not text).
    wordle = next((game for game in games if game.key == 'wordle'), None)
    if wordle and msg['author']['id'] == WORDLE_BOT_ID:
        return _match_picture(msg, wordle, timestamp_checker, avatar_hashes)

    return []


# The points scales a server can pick (config field `scoring`, under Basics in
# /setup). Declared here rather than in store because the semantics live
# here: points_per_game spends them, store only offers them as a menu.
#   placement  first place is worth the day's turnout, one fewer per place
#              (rotation_points_base); the default, and the rotation's scale
#   per_game   1 + every player beaten in that game; the pre-rotation scale
#   off        no points at all -- scores only, no crown, streaks unaffected
SCORING_PLACEMENT = 'placement'
SCORING_PER_GAME = 'per_game'
SCORING_OFF = 'off'


def score_sort_key(metric, score):
    """Sort key under which a better result of `metric` sorts FIRST.

    The one ranking rule, spent by compute_points, the board lines and the
    commentary's tie and sweep checks, so no surface can rank a game
    differently from the points it pays.
    """
    if metric == 'connections':
        return (score[0], -score[1])
    if metric == 'score':
        return -score
    if metric == 'maptap':
        return (-score[0], -score[1])
    if metric == 'fermi':
        # The multiple alone: the percentile beside it is the same number at a
        # coarser resolution (both come off one day's puzzle), so it can only
        # merge players the multiple separates, and a share that carried none
        # would have nothing to compare.
        return score[0]
    if metric == 'beat':
        # The points alone. The share of the field beside them is a snapshot
        # of whoever had finished when the player shared, so two players level
        # on points are level however the field grew between their posts --
        # and a share made before there was a field has none to compare.
        return -score[0]
    if metric == 'cryptic':
        # The four numbers the board ranks on. The par difference beside them
        # is the day's, not the player's -- every share that day reports the
        # same par -- so it is the reaction's business (performance_tier) and
        # ranking never reaches for it, which is also what keeps a share that
        # carried none out of a comparison.
        return score[:4]
    return score


BOARD_HEADING_EMOJI = '\U0001F9EE'
BOARD_TITLE = 'Daily Game Scoreboard'


def board_heading(title, reference_date=None):
    """The heading line every text board opens with. Without a date it is the
    prefix scoreboard.is_scoreboard_message knows a daily board by, so the two
    can't drift."""
    head = f'### {BOARD_HEADING_EMOJI} {title}'
    if reference_date is None:
        return head
    return f"{head} - {reference_date.strftime('%B %d, %Y')}"


def is_poop(metric, score, total):
    """A result that earns nothing: the game was failed outright.

    The one definition of a poop, per metric. Spent by compute_points (0
    points, place still held), scoring_players (not a play for streak
    purposes, whatever the scoring mode says) and the board line's medal, so
    the zero, the streak and the emoji can never disagree.
    """
    if metric == 'connections':
        mistakes, solved = score
        return mistakes == total and solved == 0
    if metric == 'guesses':
        return bool(total > 0 and score > total)
    if metric == 'score':
        return score == 0
    if metric in ('maptap', 'beat'):
        return score[0] == 0
    if metric == 'travle':
        return score[0] == 2
    if metric == 'timed_win':
        return score[0] != 0
    if metric == 'cryptic':
        return _minutecryptic_poop(score, total)
    return False


# --- How a single result went ---------------------------------------------------
# The sticky pass reacts to every fresh result with one to four emoji
# (sticky_lambda.react_to_results): the place it took the moment it was posted,
# then its tier, then a flourish or two if it earned one. A poop reads the same
# in every game (is_poop); an ace is whatever a perfect round means there, and
# great, good and rough come from the game's own breakpoints
# (GameSpec.breakpoints) -- or, for Minute Cryptic, from the day's community
# par, the one scale a puzzle that sets its own hint count has. Every tier
# speaks, the rough ones included: a rough day gets a wince and a failed one
# gets a poop, which is the bot noticing rather than scolding -- the pools are
# wry, never cutting.

ACED, GREAT, GOOD, ROUGH, POOP = 'aced', 'great', 'good', 'rough', 'poop'

# The metrics that count upward, whose breakpoints are therefore read the other
# way round. They are in the game's own numbers either way, like every other
# metric's -- its points, or for beat the share of the field it beat: what a
# number means is a question about one game -- 45 is a great Color and a
# hopeless Krillion -- and breakpoints have always been per game.
HIGHER_IS_BETTER = ('score', 'maptap', 'beat')

# The board's podium: the day's winner and each game's top three.
MEDALS = ('\U0001F451', '\U0001F948', '\U0001F949')
# The sticky's champion: whoever took the crown on the last board, until the
# next one. A trophy rather than the board's crown, which the lead commentary
# also gives whoever leads the day in progress: under today's counts a crown
# would read as today's leader, not the last board's winner.
CHAMPION_EMOJI = '\U0001F3C6'
# What a failed result (is_poop) takes instead of a medal: it earned no place.
POOP_MEDAL = '\U0001F4A9'
# The podium a reaction marks. A set of its own, so the board keeps its crown
# while a reaction reads as the medals it sits beside: silver and bronze are
# the same characters either way, and only first place differs.
PLACE_EMOJI = ('\U0001F947', '\U0001F948', '\U0001F949')

# What each tier reacts with: a pool drawn from at random (result_reactions),
# so two great days in a row don't read the same. The ace is the one fixed
# point -- 100 is the only thing a perfect result should ever say -- so its
# pool holds that alone. The first entry of each is its representative, which
# is what /help shows (tier_examples), and the order here is the
# order they list, best first. Same rules as FLOURISH below: every entry is a
# single code point needing no variation selector, and nothing here is a
# game's emoji, a place or one of the app's own signs.
#
# The registers run swagger, warmth, wince, grim, which is what keeps the
# middle two apart at a glance: GREAT is a standout day and swaggers about it,
# GOOD is a day nothing went wrong on and simply reads pleased. Nothing that
# shrugs, sweats or settles belongs in GOOD -- a player reading that face
# should never wonder whether they did badly.
TIER_EMOJI = {
    ACED: ('\U0001F4AF',),
    GREAT: ('\U0001F60E', '\U0001F60F', '\U0001FAE1', '\U0001F44C',
            '\U0001F601', '\U0001F919', '\U0001F9BE', '\U0001F485',
            '\U0001F624', '\U0001F3C4'),
    GOOD: ('\U0001F642', '\U0001F60A', '\U0001F604', '\U0001F60C',
           '\U0001F917', '\U0001F31E'),
    ROUGH: ('\U0001F62C', '\U0001F616', '\U0001FAE0', '\U0001F635',
            '\U0001F915', '\U0001FAE3', '\U0001F974', '\U0001F648',
            '\U0001F937', '\U0001F605'),
    POOP: ('\U0001F4A9', '\U0001F480', '\U0001FAA6', '\U0001F198',
           '\U0001FAAB', '\U0001F972', '\U0001FAE5'),
}
BELOW_PODIUM = '\U0001F44D'

# Where a result measured against the day's whole field stops being merely
# great and becomes its ace: a finish in the top 1% -- fermi's percentile at 1
# or under, a beat game's share of the field beaten at 99 or over -- the closest
# a game scored against everyone who played it comes to the perfect round the
# other games ace on.
FIELD_ACE = 1

# Where a clock stops being merely quick and becomes an ace. A timed game has
# no perfect round to reach for, so its ace is a time: Pips inside two minutes,
# a Gerrymandle won inside one. Per metric rather than per spec, since each is
# the only game measured that way.
TIME_ACE_SECONDS = 120
TIMED_WIN_ACE_SECONDS = 60

# The flourish a standout result picks up on top of its tier and place, drawn
# at random so two aces in a row don't read the same. Nothing here is a game's
# emoji, a place, a tier or one of the app's own signs (\U0001F525 streaks,
# \U0001F3C6 points and the champion, \U0001F494 a broken streak), so a
# flourish can never be mistaken for something that means anything -- it only
# means "nice one".
# Every entry is a single code point that needs no variation selector, so what
# Discord stores is exactly what we sent and the pass's own dedup sees it.
FLOURISH = ('\U0001F389', '\U0001F973', '\U0001F38A', '\U0001F64C', '\U0001F44F',
            '\u2B50', '\u2728', '\U0001F31F', '\U0001F680', '\U0001F4AA',
            '\U0001F929', '\U0001F92F', '\U0001F4A5', '\U0001F9E0')
# How many a tier is worth. Only the top two earn one: a flourish everywhere is
# just noise with extra steps.
FLOURISH_COUNT = {ACED: 2, GREAT: 1}


def performance_tier(game, score):
    """ACED, GREAT, GOOD, ROUGH or POOP for one result of `game`, or None when
    the game has nothing to say about it.

    POOP is is_poop, so the reaction and the board's medal can't disagree.
    ACED is the best a game has to offer, which is a different thing in each:
    a guesses game in one, a connections grid solved vertically, a travle
    Perfect, a cryptic with no hints at all, a score, maptap or beat result at
    its ceiling (`total`) or at the `ace` its spec sets below a ceiling out of
    reach, a golf tally of 0, a fermi or beat result in the field's top 1%
    (FIELD_ACE), a clock under TIME_ACE_SECONDS or, on a win,
    TIMED_WIN_ACE_SECONDS.

    Minute Cryptic is then tiered on the day's community par -- under it GREAT,
    level GOOD, over it ROUGH -- since a puzzle that sets its own hint count
    has no fixed scale of its own. Every other game is measured against
    game.breakpoints (great, good): at least as good as `great` is GREAT, at
    least as good as `good` is GOOD, worse is ROUGH. A travle that missed the
    target is ROUGH whatever its count, and a gerrymandle won with the timer
    hidden has no time to measure, so no tier. No breakpoints -- or a share
    that named neither a par nor a percentile -- is no tier either.
    """
    metric, total = game.metric, game.total
    if is_poop(metric, score, total):
        return POOP
    ace_at = total if game.ace is None else game.ace
    if ((metric == 'guesses' and score == 1)
            or (metric in ('connections', 'travle') and score[0] < 0)
            or (metric == 'cryptic' and score[1] == 0)
            or (metric in HIGHER_IS_BETTER and ace_at
                and (score if metric == 'score' else score[0]) >= ace_at)
            or (metric == 'golf' and score == 0)
            or (metric == 'fermi' and score[1] is not None and score[1] <= FIELD_ACE)
            or (metric == 'beat' and score[1] is not None and score[1] >= 100 - FIELD_ACE)
            or (metric == 'time' and score <= TIME_ACE_SECONDS)
            or (metric == 'timed_win' and not score[2]
                and score[3] <= TIMED_WIN_ACE_SECONDS)):
        return ACED
    if metric == 'cryptic':
        # Par, not the weighted hints the board ranks on: how many the rest of
        # the world needed is the only number that means the same thing two
        # days running, when the puzzle itself decides how much help is on
        # offer. _parse_minutecryptic carries the difference; a share that
        # didn't report one goes untiered.
        delta = score[4]
        if delta is None:
            return None
        return GREAT if delta < 0 else GOOD if delta == 0 else ROUGH
    if not game.breakpoints:
        return None
    great, good = game.breakpoints
    if metric in HIGHER_IS_BETTER:
        if metric == 'beat':
            # The share of the field, not the points: the points' scale belongs
            # to the day's prompts, the share to the player, as with fermi's
            # percentile. A share made before there was a field to beat leaves
            # the result untiered rather than guessed at.
            if score[1] is None:
                return None
            value = score[1]
        else:
            value = score if metric == 'score' else score[0]
        return GREAT if value >= great else GOOD if value >= good else ROUGH
    if metric == 'travle':
        if score[0] > 0:
            return ROUGH
        value = score[1]
    elif metric == 'timed_win':
        if score[2]:
            return None
        value = score[3]
    elif metric == 'connections':
        value = score[0]
    elif metric == 'fermi':
        # The percentile, not the multiple: see _parse_fermi. A share that
        # reported none leaves the result untiered rather than guessed at.
        if score[1] is None:
            return None
        value = score[1]
    else:  # guesses, time, golf: the score is the number
        value = score
    return GREAT if value <= great else GOOD if value <= good else ROUGH


def place_at_post(metric, score, earlier):
    """The place a result took in its game the moment it was posted: 1 plus
    every one of `earlier` (the scores already in) strictly better by
    score_sort_key, so a tie shares the better place, as on the board. None
    for the first result in a game, which has beaten nobody yet."""
    if not earlier:
        return None
    key = score_sort_key(metric, score)
    return 1 + sum(1 for s in earlier if score_sort_key(metric, s) < key)


def tier_examples():
    """(tier, emoji) for every tier that reacts, best first: the first entry of
    each TIER_EMOJI pool, which is the one /help shows. It can only show a
    sample, since the rest of the pool is drawn from at random, so this is here
    to keep that blurb in step with the pools rather than having it reach into
    the shape of TIER_EMOJI itself."""
    return [(tier, pool[0]) for tier, pool in TIER_EMOJI.items()]


def result_reactions(tier, place, seed=''):
    """The emoji a result is reacted with, in order: its place -- a medal on the
    podium, a thumbs up below it -- then its tier, then a flourish or two if it
    was great enough to earn one. A poop gets no place, as it gets no medal on
    the board, and neither does a result with no place.

    Every tier speaks, drawn at random from its own TIER_EMOJI pool, except the
    ace: 100 is the only thing a perfect result says, so its pool is that one
    emoji. A tier of None -- a game with nothing to measure -- still says
    nothing.

    Never nothing, though: a result those rules would leave bare -- an untiered
    one that is first in its game, the only way left to come away empty --
    takes the thumbs up alone. It says "counted" rather than "well played",
    which is the one thing every result has earned, and it keeps no reaction
    meaning what it should: the bot didn't read the message.

    Both draws ride on `seed` -- anything stable per result; the sticky passes
    the message id. Stable is the whole point: the pass is stateless and
    re-runs over the same result for as long as REACTION_WINDOW holds it open,
    skipping the emoji it already added, so a fresh draw each time would pile a
    new emoji on every pass instead of leaving the first ones alone. The tier
    draw takes `seed + tier` rather than the flourish's bare `seed`, which
    keeps the two independent: a result whose tier moves between passes (a
    percentage game whose ceiling shifts) re-draws its tier without disturbing
    the flourishes already on it.
    """
    emojis = []
    if place and tier != POOP:
        emojis.append(PLACE_EMOJI[place - 1] if place <= len(PLACE_EMOJI) else BELOW_PODIUM)
    if tier in TIER_EMOJI:
        emojis.append(random.Random(seed + tier).choice(TIER_EMOJI[tier]))
    emojis = emojis or [BELOW_PODIUM]
    count = FLOURISH_COUNT.get(tier, 0)
    if count:
        emojis += random.Random(seed).sample(FLOURISH, count)
    return emojis


def compute_points(results, games, minimum_players=1, first_place_points=None):
    """Compute total points per user across all games.

    Takes the already-built games list (from build_games) rather than rebuilding
    it, so a single render shares one build instead of resolving GAME_SPECS
    (regex compilation, puzzle-number math) twice.

    Scoring: you earn 1 point plus 1 for every player you beat (i.e. ranked
    strictly below you). Last place gets 1, and the sole player in a 1-player
    game gets 1. With no ties this is identical to N-rank+1 (1st gets N, each
    place below earns one fewer); ties differ -- tied players only get credit
    for those they actually beat, not each other. Poop scores (failed games)
    earn 0 points.

    first_place_points switches to the rotation scale, which is pure
    PLACEMENT: first place is worth first_place_points, each place below earns
    one fewer, and the single game's turnout doesn't enter into it. Ties take
    the best place in the group and cost the group nothing -- three players
    tied behind the winner are all 2nd and all earn one less than the winner --
    while the next player down skips the places the tie consumed (1,2,2,2,5),
    so a tie is worth more here than on the per-game scale, where it pays what
    the group's LAST place would. Every place still lands at
    first_place_points - place + 1 >= 1 as long as first_place_points is at
    least the field size, which rotation_points_base guarantees. Pass that for
    it; None keeps the per-game scale.

    Returns {user_id: int}.
    """
    points = defaultdict(int)

    for game in games:
        game_key, metric, total = game.key, game.metric, game.total
        if game_key not in results or not results[game_key] or len(results[game_key]) < minimum_players:
            continue

        players = sorted(results[game_key].items(),
                         key=lambda x: score_sort_key(metric, x[1]))
        # Ties by the ranking rule rather than by the score itself, which can
        # carry what ranking ignores (a beat game's share of the field).
        ranks = [score_sort_key(metric, score) for _, score in players]

        n = len(players)

        # Walk the sorted players, grouping ties
        i = 0
        while i < len(players):
            current_score = players[i][1]

            # Collect tied players
            j = i + 1
            while j < len(players) and ranks[j] == ranks[i]:
                j += 1

            # A poop holds its place but earns nothing.
            if not is_poop(metric, current_score, total):
                if first_place_points is None:
                    # Per-game scale: 1 point + 1 for each player strictly below
                    # (players[j:]); tied players (players[i:j]) don't count as
                    # beaten, so a tie pays what its last place would.
                    player_points = 1 + (n - j)
                else:
                    # Rotation scale: placement alone. The group's place is i+1
                    # -- the best in the tie, not the last -- and the walk
                    # resumes at j, so the next player skips the places the tie
                    # consumed. Poops hold their places too; they just earn 0.
                    player_points = first_place_points - i
                for k in range(i, j):
                    points[players[k][0]] += player_points

            i = j

    return dict(points)


def rotation_points_base(results, games, minimum_players=1):
    """What first place is worth on a rotation day: how many players turned out
    across `games`. A 4-player day pays 4 for first in its 2-player game just
    as it does in its 4-player one.

    Pass the rotation's games: a win rides on everyone who showed up anywhere
    in the rotation rather than on the turnout of the one game being scored.

    Games below minimum_players score nobody, so their players don't count here
    either -- the same games the board leaves off. That also keeps the number
    at least as big as any scoring game's field, so no place can fall below 1
    point.

    Poops count. A failed result is participation, the same way it already
    counts in the per-game field it pads out (and in swap-mode earn-in).
    """
    players = set()
    for game in games:
        scores = results.get(game.key) or {}
        if len(scores) >= minimum_players:
            players.update(scores)
    return len(players)


def points_per_game(results, games, minimum_players=1, rotation=None,
                    scoring=SCORING_PLACEMENT):
    """{game_key: {user_id: points}} for every game in `games`.

    compute_points scores each game independently, so scoring them one at a
    time sums to exactly the totals the posted points summary shows. One helper
    so the archive, the board and the live views all agree on what a result is
    worth.

    scoring picks the scale (SCORING_*): `placement` shares one
    rotation_points_base across the scored games -- the rotation's, or every
    game when rotation is None, so an unrestricted day pools everyone who
    played anything -- `per_game` pays 1 + players beaten in each game, and
    `off` pays nothing anywhere.

    rotation (the day's key list, or None on an unrestricted day) narrows
    which games are scored on the day's scale. Games outside it always keep
    the per-game scale for their frozen points: they earn no board points at
    all, so the day's pool is not the yardstick they belong on. Streak
    eligibility is scoring_players, not this: a scale that pays nothing must
    not read as nobody having played.
    """
    if scoring == SCORING_OFF:
        return {g.key: {} for g in games}
    rot = set(rotation) if rotation else None
    scored = games if rot is None else [g for g in games if g.key in rot]
    base = (rotation_points_base(results, scored, minimum_players)
            if scoring == SCORING_PLACEMENT else None)
    return {g.key: compute_points(results, [g], minimum_players,
                                  base if rot is None or g.key in rot else None)
            for g in games}


def scored_totals(points_by_game, rotation=None):
    """{user_id: points} summed over a day's SCORED games, from per-game points
    in points_per_game's shape -- fresh, or as the archive froze them.
    Off-rotation games are left out entirely: their per-game points are frozen
    for the archive, never counted toward the day. The one step from a game's
    points to the day's, so the board and the crown store.finalize_day folds
    can never add a day up differently.
    """
    rot = set(rotation) if rotation else None
    totals = defaultdict(int)
    for game_key, pts in points_by_game.items():
        if rot is None or game_key in rot:
            for uid, p in pts.items():
                totals[uid] += p
    return dict(totals)


def total_points(results, games, minimum_players=1, rotation=None,
                 scoring=SCORING_PLACEMENT):
    """{user_id: points} for the day -- the board's points summary, and the
    live standings the commentary compares hour to hour. Only the scored games
    are scored at all, since scored_totals would drop the rest anyway."""
    rot = set(rotation) if rotation else None
    scored = games if rot is None else [g for g in games if g.key in rot]
    return scored_totals(points_per_game(results, scored, minimum_players, rotation,
                                         scoring), rotation)


def crowned(totals):
    """Who takes the day's crown (MEDALS[0]): everyone on the top total, as
    long as it is above 0 -- the first rank format_points_summary prints, so a
    tie shares the crown and a day nobody scored on crowns nobody. Sorted, so
    the order is stable wherever it is stored or shown."""
    top = max(totals.values(), default=0)
    return sorted(uid for uid, p in totals.items() if p == top) if top > 0 else []


def scoring_players(results, games, minimum_players=1):
    """{game_key: {user_id, ...}} -- who a day's streaks count as having played.

    A result by itself is not a play for streak purposes: a poop is a failed
    game, and a failed game keeps nothing alive -- not that player's streak
    for the game, and not the game's own streak when nobody solved it. Games
    below minimum_players score nobody, so they don't extend streaks either --
    the same games the board leaves off.

    The single definition of streak eligibility, shared by the finalize fold
    and every live view. Deliberately keyed on is_poop rather than on points:
    the scoring mode decides what a result is WORTH, and a server that has
    switched points off still has streaks to keep.
    """
    plays = {}
    for game in games:
        scores = results.get(game.key) or {}
        if len(scores) < minimum_players:
            plays[game.key] = set()
            continue
        plays[game.key] = {uid for uid, score in scores.items()
                           if not is_poop(game.metric, score, game.total)}
    return plays


def format_points_summary(points):
    """Format the points summary section.

    Returns empty string if no points earned.
    """
    users_with_points = {uid: p for uid, p in points.items() if p > 0}

    if not users_with_points:
        return ''

    sorted_users = sorted(users_with_points.items(), key=lambda x: -x[1])

    medals = MEDALS
    message = ''

    rank = 0
    prev_val = None
    i = 0
    while i < len(sorted_users):
        current_val = sorted_users[i][1]
        if current_val != prev_val:
            rank = i + 1

        j = i + 1
        while j < len(sorted_users) and sorted_users[j][1] == current_val:
            j += 1

        medal = f"{medals[rank - 1]} " if rank <= len(medals) else ""
        unit = 'pt' if current_val == 1 else 'pts'
        for k in range(i, j):
            uid = sorted_users[k][0]
            message += f'{medal}<@{uid}>: {current_val} {unit}\n'

        prev_val = current_val
        i = j

    return message + '\n'


# Ranks that keep a real mention when the board is over its text budget --
# exactly the ranks that earn a medal, so the reduction never splits a line's
# treatment from how it renders.
PODIUM = 3

_MARKDOWN_SPECIALS = re.compile(r'([*_~`|\\<>])')


def _plain_name(name):
    """A display name safe to drop into the board's markdown.

    Escapes what would otherwise become formatting (or look like a mention),
    and trims a runaway name so one player can't eat the text budget that
    swapping their mention out was meant to buy.
    """
    return _MARKDOWN_SPECIALS.sub(r'\\\1', name[:32])


def _mmss(seconds):
    """A clock as M:SS, shared by every timed metric. Past an hour the minutes
    just keep counting (73:20) rather than growing an hours field -- a daily
    puzzle that took that long is a curiosity, not a format to design for."""
    return f'{seconds // 60}:{seconds % 60:02d}'


def format_travle_score(score):
    """A travle result as it reads wherever it is printed: '+N' on a solve (a
    Perfect is a solve, and reads as one), 'N away' on a miss, then the
    countries guessed in order and any hints. N is the number on the player's
    own share: the hint penalty _parse_travle folds in for ranking is taken
    back out. Shared by the board line and the commentary's tie line, so a
    tie reads exactly like the lines it names."""
    tier, effective_n, hints, neg_checks = score
    checks = -neg_checks
    raw_n = effective_n - hints * (hints + 1) // 2
    parts = [f'{checks}✓'] if tier <= 0 or checks else []
    if hints:
        parts.append(f"{hints} hint{'' if hints == 1 else 's'}")
    extra = f" ({', '.join(parts)})" if parts else ''
    return f'+{raw_n}{extra}' if tier <= 0 else f'{raw_n} away{extra}'


def _format_game_players(game_scores, metric, total, names=None,
                         mention_limit=None, show_totals=True):
    """Format ranked player lines for a single game.

    Returns a markdown string with medal emojis, player mentions, and scores.

    show_totals=False is the scoreboard's first text-budget reduction (see
    _REDUCTIONS): scores drop the "/N" they are out of. Only the scale goes --
    the score, the medal and the poop still render, so no line loses its result.

    mention_limit is the scoreboard's text-budget reduction (see _REDUCTIONS):
    None mentions everyone, PODIUM mentions only the medal ranks, 0 mentions
    nobody. Anyone past the limit renders as a plain name from `names` instead.
    A `<@id>` costs 21 characters against Discord's 4000-character budget
    however short the name it renders as, so this buys room without dropping
    anyone from the board -- it only costs those players their ping. Anyone
    `names` can't resolve keeps their mention: unidentifiable is a worse
    failure than over budget, and the ladder has another rung to try.
    """
    def mention(uid, rank):
        name = (names or {}).get(uid)
        if mention_limit is not None and rank > mention_limit and name:
            return _plain_name(name)
        return f'<@{uid}>'

    # The "/N" every score with a maximum carries, and the one place the
    # show_totals rung is spent. Games with total=0 -- an open scale -- never
    # had one, and score games never print theirs: there `total` is only the
    # ceiling their reaction breakpoints take a percentage of.
    out_of = f'/{total}' if show_totals and total else ''

    medals = MEDALS
    lines = ''

    if metric == 'maptap':
        # Rank by the default (weighted) score; the unweighted raw score is only
        # a tiebreaker, and is shown only where a weighted score is tied.
        sorted_players = sorted(game_scores.items(), key=lambda x: (-x[1][0], -x[1][1]))
        weighted_counts = Counter(v[0] for v in game_scores.values())
        rank = 0
        prev_val = None
        i = 0
        while i < len(sorted_players):
            weighted = sorted_players[i][1][0]
            unweighted = sorted_players[i][1][1]
            score_tuple = (weighted, unweighted)
            if score_tuple != prev_val:
                rank = i + 1
            tied = [mention(sorted_players[i][0], rank)]
            j = i + 1
            while j < len(sorted_players) and (sorted_players[j][1][0], sorted_players[j][1][1]) == score_tuple:
                tied.append(mention(sorted_players[j][0], rank))
                j += 1
            medal = f"{medals[rank - 1]} " if rank <= len(medals) else ""
            if is_poop(metric, score_tuple, total):
                medal = f'{POOP_MEDAL} '
            players_str = " ".join(reversed(tied))
            if weighted_counts[weighted] > 1:
                lines += f'{medal}{players_str}: {weighted} ({unweighted} unweighted)\n'
            else:
                lines += f'{medal}{players_str}: {weighted}\n'
            prev_val = score_tuple
            i = j
        return lines

    players = sorted(game_scores.items(), key=lambda x: score_sort_key(metric, x[1]))
    # Ties by the ranking rule, exactly as compute_points groups them.
    ranks = [score_sort_key(metric, score) for _, score in players]

    i = 0

    while i < len(players):
        current_score = players[i][1]
        rank = i + 1

        tied_players = [mention(players[i][0], rank)]
        j = i + 1
        while j < len(players) and ranks[j] == ranks[i]:
            tied_players.append(mention(players[j][0], rank))
            j += 1

        medal = f"{medals[rank - 1]} " if rank <= len(medals) else ""
        if is_poop(metric, current_score, total):
            medal = f'{POOP_MEDAL} '

        if metric == 'time':
            score_str = _mmss(current_score)
        elif metric == 'timed_win':
            tier, hints, untimed, seconds = current_score
            # A win is just its time -- the clock IS the result, and "won" in
            # front of every top line would be noise. The other two say so.
            parts = [{1: 'tied', 2: 'lost'}[tier]] if tier else []
            if not untimed:
                parts.append(_mmss(seconds))
            score_str = ' '.join(parts) or 'won'
            if hints:
                # Hints outrank the clock, so they have to be visible: two
                # players a second apart are otherwise ordered by something
                # the line doesn't show.
                score_str += f" ({hints} hint" + ("s)" if hints != 1 else ")")
        elif metric == 'connections':
            mistakes, solved = current_score
            if mistakes == -1:
                score_str = "VERT 🧗"
            elif mistakes == total:
                score_str = f"{mistakes}{out_of} ({solved} solved)"
            else:
                score_str = f"{mistakes}{out_of}"
        elif metric in ('score', 'golf'):
            score_str = f"{current_score}"
        elif metric == 'travle':
            score_str = format_travle_score(current_score)
        elif metric == 'cryptic':
            # (weighted, hints, letters, letters available). The raw hint count
            # leads, because that is the number on the player's own share; the
            # letters follow it because they are what ranks two players apart
            # on an otherwise identical line -- the same reason travle prints
            # its hints and maptap its unweighted score.
            hints, letters = current_score[1], current_score[2]
            score_str = f"{hints}{out_of}"
            if letters:
                score_str += f" ({letters} letter" + ("s)" if letters != 1 else ")")
        elif metric in ('fermi', 'beat'):
            # The number the share leads with: fermi's multiple, a beat game's
            # points. The share of the field rides along in the score for the
            # reaction's sake, and stays off the line: it is the same result
            # said twice, and the world's field is not what this board ranks.
            score_str = f'{current_score[0]}'
        else:  # guesses -- a plain number, lower wins
            if total and current_score > total:
                current_score = 'X'
            score_str = f"{current_score}{out_of}"

        players_str = " ".join(reversed(tied_players))
        lines += f'{medal}'
        lines += f"{players_str}: {score_str}\n"

        i = j

    return lines


def puzzle_label(puzzle, reference_date):
    """Display label shown after a game's title, e.g. '#1234', on the board in
    words and on its picture (history.Day.puzzle) alike.

    Games with a real integer puzzle number show it directly. Date-keyed games
    (puzzle is a non-int, used only for pattern matching) have no puzzle number,
    so we show a date-derived one: the month followed by the zero-padded day, so
    1/20 -> #120, 11/4 -> #1104, 1/3 -> #103.
    """
    if type(puzzle) == int:
        return f'#{puzzle}'
    return f'#{reference_date.month}{reference_date.day:02d}'


# Minimum streak length to display, everywhere streaks appear: game title
# suffixes, /play labels, sticky flair, personal markers, and break callouts.
# Shorter streaks still accrue -- they just don't render, and what doesn't
# render doesn't sort either (shown_streak).
STREAK_MIN = int(os.getenv('MINIMUM_STREAK') or 3)


def shown_streak(n):
    """A server streak as every surface treats it: itself once it reaches
    STREAK_MIN, 0 below that.

    The single definition of "this streak is visible", spent by the renderers
    and by game_sort_key alike so the two can never disagree. A streak the
    surface doesn't print doesn't reorder it either: an invisible tiebreak
    reads as an arbitrary shuffle to the only person who can see the result.

    Server numbers only -- /stats is deliberately outside the threshold and
    must not route through here.
    """
    return n if n >= STREAK_MIN else 0


def game_sort_key(game, results, streaks):
    """The app-wide game ordering, shared by the scoreboard sections, the /play
    list and the sticky's shortcut row: today's players desc -> active VISIBLE
    streak desc -> distinct players in the last 30 days desc -> all-time
    distinct players desc -> title.

    Only a streak the surface actually shows sorts (shown_streak): below
    STREAK_MIN it is 0 here exactly as it is absent from every label, so the
    order never moves a game for a reason nothing on screen explains.

    The 30-day tier is what keeps the tail current: all-time player sets only
    grow, so a game the server has drifted away from outranks a newer one
    forever on that number alone. results supplies today's live counts; streaks
    is a gather_streaks() bundle or None (which degrades to count -> title).
    """
    bundle = streaks or {}
    return (-len(results.get(game.key) or {}),
            -shown_streak(bundle.get('games', {}).get(game.key, 0)),
            -bundle.get('players_30d', {}).get(game.key, 0),
            -bundle.get('players_total', {}).get(game.key, 0),
            game.title.lower())


def game_link_button(game, streak=0):
    """One game as a Discord link button, shared by every surface that lists
    games: the /play list and the sticky's shortcut row.

    Label is emoji + title, plus a fire suffix while the game's server streak
    is alive. Today's player count sorts games (game_sort_key) but is
    deliberately not in the label -- the counts read as a scoreboard the
    scoreboard already renders, and they churned the label on every play.
    """
    label = f'{game.emoji} {game.title}'
    if shown_streak(streak):
        label += f' \U0001F525{streak}'
    return {'type': 2, 'style': 5, 'label': label, 'url': game.url}


def sticky_row_games(games, results, streaks, limit):
    """The games the sticky's game row shows: the first `limit` in the
    app-wide order, or none at all at limit 0 (the default -- and then the
    ordering pass never runs).

    Defined here, next to the ordering it depends on, because the /play list is
    the COMPLEMENT of this set: interaction_lambda has to name exactly the
    games sticky_lambda renders, and two copies of "the top N" would drift
    apart the first time game_sort_key changed.
    """
    if not limit:
        return []
    return sorted(games, key=lambda g: game_sort_key(g, results, streaks))[:limit]


def top_game_buttons(games, results, streaks, limit):
    """Link buttons for the games the sticky's game row shows."""
    game_streaks = (streaks or {}).get('games', {})
    return [game_link_button(g, game_streaks.get(g.key, 0))
            for g in sticky_row_games(games, results, streaks, limit)]


def _server_streak_line(streaks):
    """The board's one server-wide streak line, or '' below the display minimum.

    Rides on the heading's own Text Display rather than taking a component of
    its own -- it reads as a byline under the title, and the component budget
    is the scarcer of the two caps on a game-heavy board.

    This is the only streak on the board that isn't per-game, and it is the
    server's, not a player's: only the picture has room to say whose each of
    theirs is, so a fire emoji here always means "this server", never "you".
    """
    n = (streaks or {}).get('server', 0)
    return f"\n\U0001F525 **{n}-day streak**" if shown_streak(n) else ''


def _streak_break_lines(results, streaks, games_by_key):
    """One line per game streak that ended on the displayed day, in the
    app-wide order.

    Rendered at the foot of the off-rotation games where that container exists
    (see _render_scoreboard) and at the foot of the scores otherwise: either way
    it sits under games rather than in the header, because a broken streak is a
    result for that game too.
    """
    if not streaks:
        return []
    broken = streaks['broken']
    ended = [games_by_key[key] for key, n in broken.items()
             if key in games_by_key and shown_streak(n)]
    ended.sort(key=lambda g: game_sort_key(g, results, streaks))
    return [f"\U0001F494 {g.title} streak ended at {broken[g.key]}" for g in ended]


# Discord's two caps on a single Components-V2 message, both measured against
# the live API rather than taken from the docs (which only state the first):
#
#   40 components   every node in the tree, nested children included
#                   (rejected as COMPONENT_MAX_TOTAL_COMPONENTS_EXCEEDED)
#   4000 characters the raw `content` of every Text Display, summed
#                   (rejected as COMPONENT_DISPLAYABLE_TEXT_SIZE_EXCEEDED)
#
# The character cap counts code points -- exactly Python's len() of the markup
# we send. So a `<@id>` mention costs 21 however short the name it renders as,
# and an astral emoji costs 1, not the 2 a UTF-16 length would report. That
# makes the preflight below exact: the board is built and measured in-process,
# with no network call, so it never has to guess whether a post will be
# rejected. (Discord separately 500s past ~2500 emoji in one Text Display --
# far beyond the few dozen a real board carries, so it isn't modelled here.)
MAX_TOTAL_COMPONENTS = 40
MAX_DISPLAYABLE_TEXT = 4000


def count_components(components):
    """What Discord counts against MAX_TOTAL_COMPONENTS: every node, nested."""
    return sum(1 + count_components(c.get('components') or [])
               for c in components)


def displayable_text(components):
    """What Discord counts against MAX_DISPLAYABLE_TEXT: every Text Display's
    raw content, summed."""
    return sum((len(c.get('content') or '') if c.get('type') == 10 else 0)
               + displayable_text(c.get('components') or [])
               for c in components)


def over_budget(components):
    """The caps this board currently breaks, as a set of _REDUCTIONS tags."""
    over = set()
    if count_components(components) > MAX_TOTAL_COMPONENTS:
        over.add('components')
    if displayable_text(components) > MAX_DISPLAYABLE_TEXT:
        over.add('text')
    return over


# How a board is rendered. The full style is what every board has always used;
# the ladder below relaxes one field at a time when a cap is exceeded.
_Style = namedtuple('_Style', 'separators merge_games totals mention_limit '
                              'urls puzzle_labels game_streaks')
_FULL_STYLE = _Style(separators=True, merge_games=False, totals=True,
                     mention_limit=None, urls=True, puzzle_labels=True,
                     game_streaks=True)

# (field, relaxed value, the cap it relieves), least-lossy first.
#
# The two caps need different rungs and neither ladder helps the other: losing
# separators or merging games costs components but not a character, while
# dropping mentions and URLs costs characters but leaves the component count
# untouched. So each reduction is applied only when its own cap is the one over
# budget -- a text-heavy board keeps its separators, and a game-heavy one keeps
# every mention. Ordered so the board gives up decoration before it gives up
# information: dividers, then per-game structure, then the scale each score is
# out of, then pings below the podium, then links and the puzzle numbers beside
# them (the board's date already says which puzzle each game's was), then the
# last pings, and only at the end the streaks -- the server line, the per-game
# fire suffixes and the "streak ended" callouts, which are the one thing on the
# board a player cannot read off their own line. No rung drops a game or a
# result, so the board stays complete however far down the ladder it goes -- a
# board that silently omits a game is indistinguishable from one an admin
# turned off.
#
# Past the last rung the text is irreducible: a line is down to a name, a score
# and a newline, and 4000 characters holds around 200-230 of those however the
# games and players divide up (tools/check_caps.py measures the frontier). A day
# bigger than that does not fit in one message at any formatting, and nothing
# here truncates to hide it -- see format_scoreboard_components for what happens
# instead.
_REDUCTIONS = (
    ('separators', False, 'components'),
    ('merge_games', True, 'components'),
    ('totals', False, 'text'),
    ('mention_limit', PODIUM, 'text'),
    ('urls', False, 'text'),
    ('puzzle_labels', False, 'text'),
    ('mention_limit', 0, 'text'),
    ('game_streaks', False, 'text'),
)


def format_scoreboard_components(results, reference_date, puzzle_numbers, title=BOARD_TITLE,
                                 minimum_players=1, streaks=None, counted=None, rotation=None,
                                 rotation_off='shown', names=None, scoring=SCORING_PLACEMENT,
                                 live=False):
    """Format the scoreboard as Discord Components V2, within Discord's caps:
    the board in words, for a day with nothing on it to draw, or when its
    picture (boards.py) can't be drawn or sent.

    Renders the full board, measures it, and if it breaks either cap re-renders
    with the next reduction from _REDUCTIONS that relieves the cap it actually
    broke, until it fits. Rendering is pure local string work, so a board is
    measured before anything is sent and the post is never the thing that finds
    out it was too big.

    names ({user_id: display name}) feeds the podium_only reduction; without it
    that rung is a no-op and the ladder falls through to dropping URLs.

    streaks is an optional gather_streaks() bundle; it adds the server-wide
    streak line under the heading, per-game fire suffixes on title lines, and
    "streak ended" callouts. Every one of those is the server's: only the
    picture has room for the players' own. None renders exactly the
    streak-less board. counted is the guild's counted games
    (store.counted_games), the ones its results were parsed for; None renders
    every game.

    rotation is the day's rotation (key list) or None for an unrestricted
    board. Scored games keep the points summary and the scores section to
    themselves, under a "Scored Games" heading; off-rotation games that were
    played render below them as a separate "Other Games" zero-point section -- unless
    rotation_off is 'hidden', which drops that section and nothing else. Both
    headings appear only on a rotation board: without one there is no split to
    label.

    scoring is the server's points scale (SCORING_*, see points_per_game). It
    shapes the points summary, which `off` drops entirely.

    live marks a board whose day is still open (the Scores button, a
    days_back=0 preview) rather than the closed day the posted board scores:
    an empty one (empty_board_lines) says "nobody has played yet" rather than
    "nobody played".

    Returns a list[dict] suitable for the 'components' field in a Discord message.
    """
    style, applied = _FULL_STYLE, set()
    while True:
        components = _render_scoreboard(
            results, reference_date, puzzle_numbers, title, minimum_players,
            streaks, counted, rotation, rotation_off, names, style,
            scoring, live)
        over = over_budget(components)
        if not over:
            return components
        size = (f'{count_components(components)} components, '
                f'{displayable_text(components)} chars')
        for i, (field, value, cap) in enumerate(_REDUCTIONS):
            if i not in applied and cap in over:
                applied.add(i)
                style = style._replace(**{field: value})
                print(f'scoreboard: {cap} over budget ({size}) -- '
                      f'retrying with {field}={value}')
                break
        else:
            # Out of rungs. Post it anyway and let Discord reject it: a loud
            # 400 in the logs beats silently inventing a truncation rule here.
            print(f'scoreboard: STILL over budget after every reduction ({size}); '
                  f'posting as-is')
            return components


# --- The empty board ---------------------------------------------------------
# A day with nothing on it used to get "No results found!" and nothing else,
# on two surfaces that don't mean the same thing by it: a live view (the Scores
# button, a days_back=0 preview) is a day still open, where nobody has played
# YET, and the posted board is a day that is over.
# The live view draws its headline from a small pool by the date, so a run of
# quiet days doesn't read like a stuck record, and closes on a subtext line
# naming the next thing the reader can do about it. The posted board only says
# there were no results: it is the record of yesterday, and nothing done now
# changes it. The accent goes gray on both: gold on this board means the day
# was scored, and this one wasn't.
EMPTY_LIVE_EMOJI = '\u23F3'
EMPTY_LIVE_LINES = (
    'No scores yet today.',
    'Nothing on the board yet today.',
    'The board is still empty today.',
)
EMPTY_CLOSED_EMOJI = '\U0001F997'
EMPTY_CLOSED_LINE = 'No results yesterday.'
EMPTY_LIVE_NUDGE = 'Post a result in this channel and it lands on the board right away.'
# How many of the day's games the live empty board names before it stops
# counting them out, the same cap the sticky's own game row keeps.
EMPTY_GAMES_SHOWN = 5


def empty_board_lines(reference_date, games, rotation, streaks, live):
    """The body of a board with no results on it: a headline and, on a live
    board, links to the day's games and one line of what to do next.

    Returns (lines, closing): everything that sits directly under the heading,
    and the one line that closes the board, or None for a board that ends on
    its headline. They are split because the day's streak callouts go between
    them -- a broken streak is news about the day, and the closing line is
    what to do about the next one, so it reads last.

    live is "the day this board covers is still open" -- the Scores button,
    against the closed day the posted board scores. It
    decides every line here: an open day is told that nobody has played yet,
    what it has to play and how to get on the board, and a closed one only
    that it had no results: there is nothing left to do about a day that is
    over, and its games and puzzle numbers are that day's, not this one's.
    """
    emoji = EMPTY_LIVE_EMOJI if live else EMPTY_CLOSED_EMOJI
    # Stable for the day, like every other pick the app makes from a pool: two
    # clicks an hour apart are the same empty board, not two different ones.
    # Seeded on the date as a string rather than its ordinal: consecutive ints
    # land on correlated draws from a pool this small, which is exactly the run
    # of days a pool is here to break up.
    day = getattr(reference_date, 'date', lambda: reference_date)()
    headline = (random.Random(f'empty-board:{day}').choice(EMPTY_LIVE_LINES)
                if live else EMPTY_CLOSED_LINE)
    lines = [f'{emoji} **{headline}**']

    if live and games:
        # Ordered the way every other list of games in the app is ordered, so
        # the names here are the ones the sticky is already showing. "Today's
        # games" is only true of a rotation day, where the day really does have
        # a set of its own; an unrestricted server gets the same few names under
        # a label that doesn't overclaim what they are.
        rot = set(rotation) if rotation is not None else None
        playable = sorted((g for g in games if rot is None or g.key in rot),
                          key=lambda g: game_sort_key(g, {}, streaks))
        named = [f'{g.emoji} [{g.title}]({g.url})' for g in playable[:EMPTY_GAMES_SHOWN]]
        if named:
            rest = len(playable) - len(named)
            label = "Today's games" if rot is not None else 'Games to play'
            lines.append(f"-# {label}: {', '.join(named)}"
                         f"{f' and {rest} more' if rest else ''}")

    streak = shown_streak((streaks or {}).get('server', 0))
    if not live:
        closing = None
    elif streak:
        # The heading is already showing the number; what it doesn't say is
        # what a day with nothing on it would cost.
        closing = f'That {streak}-day streak needs one result today.'
    else:
        closing = EMPTY_LIVE_NUDGE
    return lines, (f'-# {closing}' if closing else None)


def _render_scoreboard(results, reference_date, puzzle_numbers, title,
                       minimum_players, streaks, counted, rotation,
                       rotation_off, names, style, scoring, live):
    """One pass of the board at a given style. See format_scoreboard_components."""
    games = build_games(puzzle_numbers, counted)
    rot = set(rotation) if rotation is not None else None
    components = []

    # --- Header container ---
    header_text = board_heading(title, reference_date)
    if style.game_streaks:
        header_text += _server_streak_line(streaks)
    header_children = [{"type": 10, "content": header_text}]
    break_lines = (_streak_break_lines(results, streaks, {g.key: g for g in games})
                   if style.game_streaks else [])
    break_child = ([{"type": 10, "content": "\n".join(break_lines)}]
                   if break_lines else [])

    if not results:
        # Break callouts still render: a no-results day is exactly when every
        # alive streak snaps. There is no scores section to sit at the foot of,
        # so they go at the foot of the only container there is.
        empty, closing = empty_board_lines(reference_date, games, rotation,
                                           streaks, live)
        return [{"type": 17, "accent_color": OTHER_GAMES_COLOR,
                 "components": header_children
                 + [{"type": 10, "content": "\n".join(empty)}]
                 + break_child
                 + ([{"type": 10, "content": closing}] if closing else [])}]

    # --- Points container (gold accent) ---
    # The same fold the archive freezes (points_per_game, via total_points):
    # off-rotation games earn no points on the board whatever was frozen for
    # them, and the server's scoring mode picks the scale. Under `off` there is
    # no summary at all -- the heading keeps its gold, since the day was still
    # played; gray is for a day nobody scored.
    points = total_points(results, games, minimum_players, rotation, scoring)
    points_section = format_points_summary(points)
    if points_section:
        header_children.append({"type": 10, "content": points_section.rstrip('\n')})
    accent = HEADER_COLOR if points_section or scoring == SCORING_OFF else OTHER_GAMES_COLOR
    components.append({"type": 17, "accent_color": accent, "components": header_children})

    # Canonical app-wide ordering, same as the /play list
    games.sort(key=lambda g: game_sort_key(g, results, streaks))

    qualified = [g for g in games if g.key in results and results[g.key]
                 and len(results[g.key]) >= minimum_players
                 and (rot is None or g.key in rot)]

    game_streaks = streaks['games'] if streaks and style.game_streaks else {}

    def game_text(game):
        titled = f"[{game.title}]({game.url})" if style.urls else game.title
        label = f" {puzzle_label(game.puzzle, reference_date)}" if style.puzzle_labels else ''
        score_text = f"**{titled} {game.emoji}{label}**"
        streak = game_streaks.get(game.key, 0)
        if shown_streak(streak):
            score_text += f" \U0001F525{streak}"
        return score_text + "\n" + _format_game_players(
            results[game.key], game.metric, game.total, names,
            style.mention_limit, show_totals=style.totals).rstrip('\n')

    def game_sections(game_list):
        # Merging folds every game into one Text Display: the games read the
        # same, but the section costs one component instead of one per game.
        if style.merge_games:
            return ([{"type": 10, "content": "\n\n".join(game_text(g) for g in game_list)}]
                    if game_list else [])
        children = []
        for g_idx, game in enumerate(game_list):
            if g_idx > 0 and style.separators:
                children.append({"type": 14, "spacing": 1})  # Separator
            children.append({"type": 10, "content": game_text(game)})
        return children

    # --- Scores container ---
    scores_children = game_sections(qualified)

    # Heading only when a rotation governs the day and there are scored games to
    # head: it exists to pair with the off-rotation heading below, and an
    # unrestricted board has nothing to contrast with. Keyed on `qualified`, not
    # on scores_children, so a container holding only streak-break callouts is
    # not labelled as scores.
    # No separator under either heading: it reads as a label on the games below,
    # not as a section of its own, and the container edge already divides them.
    if rot is not None and qualified:
        scores_children = [{"type": 10, "content": "**Scored Games**"}] + scores_children

    # Where the break callouts land. A rotation board has an off-rotation
    # container for exactly the games that didn't score today, which is what a
    # broken streak is -- so they read as part of that block rather than as a
    # footnote under games that did score. Without one (no rotation, or
    # 'hidden' suppressing it) they stay at the foot of the scores, which is
    # the only place left that isn't the header.
    breaks_below = rot is not None and rotation_off != 'hidden'
    if break_child and not breaks_below:
        if scores_children and style.separators:
            scores_children.append({"type": 14, "spacing": 1})  # Separator
        scores_children += break_child

    if scores_children:
        components.append({"type": 17, "accent_color": SCORES_COLOR, "components": scores_children})

    # --- Off-rotation container ---
    # Games outside the rotation that were played: rendered with scores but no
    # points, always below the scored games -- or not at all under 'hidden'.
    # Renders for break callouts alone, since suppressing it would drop them.
    if breaks_below:
        exhibition = [g for g in games if g.key not in rot and results.get(g.key)
                      and len(results[g.key]) >= minimum_players]
        # The heading labels games, so it appears only when there are games to
        # label -- a container holding nothing but callouts isn't "Other Games".
        children = ([{"type": 10, "content": "**Other Games**"}]
                    + game_sections(exhibition)) if exhibition else []
        if break_child:
            if children and style.separators:
                children.append({"type": 14, "spacing": 1})  # Separator
            children += break_child
        if children:
            components.append({"type": 17, "accent_color": OTHER_GAMES_COLOR,
                               "components": children})

    return components

