"""The /settings page: what a player decides for themselves in one server.

That is whether the last call pings them, and whether they are counted at all.
Deleting what is kept about somebody also stops them being counted, or the results
they have posted would be read straight back in, so one button does both and
"Count me again" is the way back.

Nothing here does I/O: it builds payloads off the server's config, which is where
players' choices are kept (store.CONFIG_FIELDS). interaction_lambda does the rest,
and always for whoever pressed, so a payload never has to say whose page it is.
"""
import commentary

# Every custom_id on the page starts with this, so one that a later deploy no longer
# draws still reaches the handler, which answers with the page as it is now.
CUSTOM_ID_PREFIX = 'settings_'
PINGS_ON = 'settings_pings_on'
PINGS_OFF = 'settings_pings_off'
ASK_DELETE = 'settings_ask_delete'   # the button on the page, which asks first
DELETE_HERE = 'settings_delete_here'                # the two under that question
DELETE_EVERYWHERE = 'settings_delete_everywhere'
COUNT_AGAIN = 'settings_count_again'
BACK = 'settings_back'

POLICIES = 'https://github.com/floatyboat/daily-game-scorekeeper/blob/master'
PRIVACY_URL = f'{POLICIES}/PRIVACY.md'
TERMS_URL = f'{POLICIES}/TERMS.md'

COUNTED_AGAIN = "✅ You're counted again, starting with today's results."
DELETED_EVERYWHERE = '✅ Your data is being deleted in every server that has this bot.'


def _text(*lines):
    return {'type': 10, 'content': '\n'.join(lines)}


def _buttons(*buttons):
    return {'type': 1, 'components': list(buttons)}   # action row


def _setting(button, *lines):
    """One setting: what it says now, with the button that changes it beside it."""
    return {'type': 9, 'components': [_text(*lines)],
            'accessory': {'type': 2, 'style': 2, **button}}


DIVIDER = {'type': 14, 'divider': True, 'spacing': 1}


def _page(*children):
    return [{'type': 17, 'components': list(children)}]   # container


def _has_last_call(cfg):
    return bool(cfg['commentary_enabled'] and cfg['commentary_last_call_hours']
                and any(t.key == 'last_call' for t in commentary.enabled_triggers(cfg)))


def _pings(cfg, user_id):
    """Whether the last call pings them. It can be set where the server has the last
    call off, for when that changes, and says so."""
    if user_id in cfg['last_call_muted']:
        button = {'label': 'Turn on', 'custom_id': PINGS_ON}
        lines = ['**⏰ Last call pings: off**',
                 'If a streak of yours is about to end, the last call names you without a ping.']
    else:
        button = {'label': 'Turn off', 'custom_id': PINGS_OFF}
        lines = ['**⏰ Last call pings: on**',
                 'If a streak of yours is about to end, the last call pings you before the '
                 'day closes.']
    if not _has_last_call(cfg):
        lines.append('-# This server has the last call switched off for now.')
    return _setting(button, *lines)


def _data(cfg, user_id):
    """What is kept about them, and the button to delete it, or to come back."""
    if user_id in cfg['to_erase']:
        return _setting({'label': 'Count me again', 'custom_id': COUNT_AGAIN, 'disabled': True},
                        '**\U0001F5D1\uFE0F Deleting your data**',
                        "You're off the scoreboard already, and the rest is deleted within "
                        'the hour. After that you can ask to be counted again.')
    if user_id in cfg['opted_out']:
        return _setting({'label': 'Count me again', 'custom_id': COUNT_AGAIN},
                        "**\U0001F5D1\uFE0F You're not counted here**",
                        'Your data is deleted, and results you post are ignored. Only your '
                        'ID is kept, to know whose to ignore.')
    return _setting({'label': 'Delete my data', 'custom_id': ASK_DELETE},
                    '**\U0001F5D1\uFE0F Your data**',
                    'Your Discord ID is kept with your results here, and the points and '
                    'streaks they add up to.')


def page(cfg, user_id, status=None):
    """The page as a player's choices stand, as Components V2, under `status` if a
    press has something to say. Somebody who isn't counted has no streaks for the
    last call to name, so they aren't asked about it."""
    head = ['### \U0001F464 Your settings',
            '-# Only you can see this, and it is for this server only.']
    if status:
        head.append(status)
    parts = [_text(*head), DIVIDER]
    if user_id not in cfg['opted_out']:
        parts += [_pings(cfg, user_id), DIVIDER]
    parts += [_data(cfg, user_id), DIVIDER,
              _buttons({'type': 2, 'style': 5, 'label': 'Privacy policy', 'url': PRIVACY_URL},
                       {'type': 2, 'style': 5, 'label': 'Terms', 'url': TERMS_URL})]
    return _page(*parts)


def confirm():
    """What deleting does, and whether they mean it, in place of the page. Everywhere is
    how somebody reaches a server they have left, where they can't open this."""
    return _page(
        _text('### \U0001F5D1\uFE0F Delete your data?',
              'This deletes everything kept about you in this server: your results, your '
              "points and streaks, and any games you've suggested. **It can't be undone.**",
              '',
              "You'll also stop being counted. Results you post here are ignored until you "
              'come back to `/settings` and ask to be counted again, and then you start '
              'from zero.',
              '',
              '**Delete everywhere** does the same in every server that has this bot, '
              "including any you've left.",
              '',
              '-# Boards already posted in the channel stay as they are, and so do your own '
              'messages.'),
        _buttons({'type': 2, 'style': 4, 'label': 'Delete here', 'custom_id': DELETE_HERE},
                 {'type': 2, 'style': 4, 'label': 'Delete everywhere',
                  'custom_id': DELETE_EVERYWHERE},
                 {'type': 2, 'style': 2, 'label': 'Cancel', 'custom_id': BACK}))
