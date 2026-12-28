"""Instance-owner display preferences; no arbitrary settings or styling inputs."""
from __future__ import annotations

import json
import uuid

from agents.core import owner_theme, settings_db

OPTIONS = {
    'font': ('theme', 'system-sans', 'system-serif', 'system-mono', 'jetbrains-mono'),
    'accent': ('cyan', 'amber', 'green', 'violet'),
    # Theme contract v1 (frontend/src/theme/CONTRACT.md §7): index 0 is the default and the
    # coercion target. The seven Nerva themes; obsidian/graphite are the HUD v2 looks (Classic).
    'look': ('ledger', 'obsidian', 'graphite', 'presence', 'briefing', 'workbench', 'threshold', 'console', 'atlas'),
    # The colour scheme; 'system' follows the browser's prefers-color-scheme. Native ignores it.
    'scheme': ('dark', 'light', 'system'),
    'density': ('normal', 'compact', 'comfy'),
    # H134: how wide a page is drawn; never which parts it has or their order.
    'layout': ('standard', 'wide', 'centred'),
    'motion': ('system', 'calm', 'lively'),
    'scanline': ('on', 'off'),
    'dotgrid': ('off', 'on'),
    # H221: HUD language; the codes mirror frontend/src/data.ts LANGUAGES (translated tables only).
    'lang': ('en', 'ro'),
    # H134: 'on' lays the owner's own theme (below) over the look it starts from.
    'own_theme': ('off', 'on'),
}
DEFAULTS = {key: values[0] for key, values in OPTIONS.items()}
_ROW = "SELECT value FROM settings WHERE category='appearance' AND key='preferences'"


def _stored(row) -> dict:
    try:
        value = json.loads(row['value']) if row else {}
    except (ValueError, TypeError):
        value = {}
    return value if isinstance(value, dict) else {}


def _document(value: dict) -> dict:
    return {key: value[key] if value[key] in choices else choices[0]
            for key, choices in OPTIONS.items() if key in value}


class RevisionConflict(Exception):
    """The shared appearance changed since the client read it."""


def _revision(value: dict) -> str:
    revision = value.get('_revision', '0')
    return revision if isinstance(revision, str) else '0'


def _sequence(value: dict) -> int:
    """How often the appearance was saved: a browser tells an older copy of the page by it."""
    count = value.get('_sequence', 0)
    return count if type(count) is int and 0 <= count < 2 ** 53 else 0


def _response(value: dict) -> dict:
    """What a reader sees of the stored *value*: checked choices, an administrator's pins over
    them (G1), and the owner's theme only while it can be used."""
    document = _document(value)
    pinned = settings_db._pinned('appearance', 'preferences', document)
    if pinned is not document and isinstance(pinned, dict):
        document = _document(pinned)
    theme, problems = owner_theme.stored(value.get('_theme'))
    if theme is None or problems or _look_is_pinned():
        document.pop('own_theme', None)
    return {
        'revision': _revision(value), 'sequence': _sequence(value), 'configured': bool(document),
        'preferences': {**DEFAULTS, **document},
        'theme': None if theme is None or problems else
        {'id': theme['id'], 'name': theme['name'], 'base': theme['base'], 'css': owner_theme.css(theme)},
    }


def _look_is_pinned() -> bool:
    """An administrator who pins the look means the look on screen, not one under a theme."""
    pins = settings_db._pinned('appearance', 'preferences', {})
    return isinstance(pins, dict) and 'look' in pins


def read_appearance() -> dict:
    # Unlike general fallback getters, a DB failure must remain visible to this
    # sync client. It must not replace cached owner choices with invented defaults.
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        return _response(_stored(conn.execute(_ROW).fetchone()))
    finally:
        conn.close()


def _change(change) -> dict:
    """Read, let *change* edit the stored value in place, and write it, as one step."""
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        # Serialize read/merge/write across processes: different devices changing
        # different fields cannot clobber each other's preferences.
        conn.execute('BEGIN IMMEDIATE')
        value = _stored(conn.execute(_ROW).fetchone())
        document = _document(value)
        change(value, document)
        from agents.core.managed_scope import check_setting_write

        check_setting_write('appearance', 'preferences', document)     # G1: pinned leaves are refused
        kept = {**document, '_revision': uuid.uuid4().hex, '_sequence': _sequence(value) + 1}
        if '_theme' in value:       # kept even while it cannot be used: it is the owner's only copy
            kept['_theme'] = value['_theme']
        conn.execute("""INSERT INTO settings(category,key,value,label,kind,opts)
                        VALUES('appearance','preferences',?,'Appearance preferences','json','[]')
                        ON CONFLICT(category,key) DO UPDATE SET value=excluded.value""", (json.dumps(kept),))
        conn.commit()
        return _response(kept)
    finally:
        conn.close()


def update_appearance(patch: dict, expected_revision: str | None = None) -> dict:
    if not patch.keys() <= OPTIONS.keys():
        raise ValueError('unknown appearance field')

    def change(value: dict, document: dict) -> None:
        if expected_revision is not None and expected_revision != _revision(value):
            raise RevisionConflict()
        document.update({key: choice if choice in OPTIONS[key] else DEFAULTS[key] for key, choice in patch.items()})
        # Choosing a look leaves the owner's theme, also from a client that knows no such theme.
        if 'look' in patch and 'own_theme' not in patch and document.get('own_theme') == 'on':
            document['own_theme'] = 'off'

    return _change(change)


def read_theme() -> dict:
    """The owner's theme to edit, what stands against using it, and what a theme can be made of."""
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        theme, problems = owner_theme.stored(_stored(conn.execute(_ROW).fetchone()).get('_theme'))
    finally:
        conn.close()
    return {'theme': theme, 'problems': problems, 'catalogue': owner_theme.catalogue()}


def _is_current(value: dict, replaces: str | None) -> bool:
    theme, _problems = owner_theme.stored(value.get('_theme'))      # judged as the reader saw it
    return (theme['id'] if theme else None) == replaces


def save_theme(document: object, replaces: str | None) -> dict:
    """Keep *document* as the owner's theme and put it on screen. *replaces* is the id of the
    theme it was edited from (None: there was none), so two devices cannot overwrite each other."""
    theme = {'id': uuid.uuid4().hex[:12], **owner_theme.judge(document)}

    def change(value: dict, choices: dict) -> None:
        if not _is_current(value, replaces):
            raise RevisionConflict()
        value['_theme'] = theme
        choices['own_theme'] = 'on'

    return _change(change)


def delete_theme(theme_id: str) -> dict:
    """Forget the owner's theme; the page goes back to the look chosen before it."""
    def change(value: dict, choices: dict) -> None:
        if not _is_current(value, theme_id):
            raise RevisionConflict()
        value.pop('_theme', None)
        if 'own_theme' in choices:
            choices['own_theme'] = 'off'

    return _change(change)
