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
    # H134: 'on' lays the owner's own theme (below) over the look it starts from; H212: or the
    # installed theme that was chosen last.
    'own_theme': ('off', 'on'),
    # H663: 'off' shows no tip on any page and refuses the tips and tours of the agents (pointer_tool.py).
    'tips': ('on', 'off'),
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
    theme, problems, schemes = _chosen(value)
    if theme is None or problems or _look_is_pinned():
        document.pop('own_theme', None)
    return {
        'revision': _revision(value), 'sequence': _sequence(value), 'configured': bool(document),
        'preferences': {**DEFAULTS, **document},
        'theme': None if theme is None or problems else
        {'id': theme['id'], 'name': theme['name'], 'base': theme['base'], 'css': owner_theme.css(theme), 'schemes': schemes},
        'themes': _named(value),
        'pinned': sorted(OPTIONS.keys() & _pins().keys()),
    }


# ── themes from elsewhere (H212) ───────────────────────────────────
# '_installed' keeps them beside the owner's own '_theme', as the same kind of data (theme_import.py
# makes them), and '_chosen' is the id of the one that 'own_theme' shows; without it, the owner's own.
INSTALLED_LIMIT = 32
_ABOUT = ('source', 'extension', 'version', 'licence')


def _installed(value: dict) -> list[dict]:
    """The rows of installed themes as they are kept, without what is not one."""
    rows = value.get('_installed')
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get('theme'), dict)] if isinstance(rows, list) else []


def _schemes(theme: dict | None) -> list[str]:
    """The schemes an installed theme is drawn in: those it has colours for."""
    return [scheme for scheme in owner_theme.SCHEMES if theme and scheme in theme['colours']] or list(owner_theme.SCHEMES)


def _chosen(value: dict) -> tuple[dict | None, list[dict], list[str]]:
    """The theme that 'own_theme' shows, what stands against it, and the schemes it is drawn in.

    A theme made for an editor has one scheme. As with Classic, the page then has that one whatever
    scheme is chosen, so using the theme always shows it and the choice is kept for the other looks."""
    wanted = value.get('_chosen')
    if isinstance(wanted, str):
        for row in _installed(value):
            if row['theme'].get('id') == wanted:
                theme, problems = owner_theme.stored(row['theme'])
                return theme, problems, _schemes(theme)
    theme, problems = owner_theme.stored(value.get('_theme'))
    return theme, problems, list(owner_theme.SCHEMES)


def _named(value: dict) -> list[dict]:
    """Every theme that can be chosen now: the owner's own (``made``) first, then the installed ones."""
    kept = [(value.get('_theme'), True), *((row['theme'], False) for row in _installed(value))]
    judged = [(*owner_theme.stored(theme), made) for theme, made in kept]
    return [{'id': theme['id'], 'name': theme['name'], 'made': made}
            for theme, problems, made in judged if theme is not None and not problems]


def _pins() -> dict:
    """The choices an administrator made for everybody (G1)."""
    pins = settings_db._pinned('appearance', 'preferences', {})
    return pins if isinstance(pins, dict) else {}


def _look_is_pinned() -> bool:
    """An administrator who pins the look means the look on screen, not one under a theme."""
    return 'look' in _pins()


def read_appearance() -> dict:
    # Unlike general fallback getters, a DB failure must remain visible to this
    # sync client. It must not replace cached owner choices with invented defaults.
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        return _response(_stored(conn.execute(_ROW).fetchone()))
    finally:
        conn.close()


def _change(change, asked=()) -> dict:
    """Read, let *change* edit the stored value in place, and write it, as one step.

    *asked* names the choices that the writer sent. A pinned one among them must be as pinned; one
    that this write leaves alone does not stand in its way, whatever the owner had chosen before."""
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        # Serialize read/merge/write across processes: different devices changing
        # different fields cannot clobber each other's preferences.
        conn.execute('BEGIN IMMEDIATE')
        value = _stored(conn.execute(_ROW).fetchone())
        document = _document(value)
        before = dict(document)
        change(value, document)
        from agents.core.managed_scope import check_setting_write

        untouched = {key: pin for key, pin in _pins().items() if key not in asked and document.get(key) == before.get(key)}
        check_setting_write('appearance', 'preferences', {**document, **untouched})     # G1: pinned leaves are refused
        kept = {**document, '_revision': uuid.uuid4().hex, '_sequence': _sequence(value) + 1}
        for name in ('_theme', '_installed', '_chosen'):        # kept even while it cannot be used: the owner's only copy
            if name in value:
                kept[name] = value[name]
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

    return _change(change, asked=patch.keys())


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
        value.pop('_chosen', None)
        choices['own_theme'] = 'on'

    return _change(change)


def delete_theme(theme_id: str) -> dict:
    """Forget the owner's theme; the page goes back to the look chosen before it."""
    def change(value: dict, choices: dict) -> None:
        if not _is_current(value, theme_id):
            raise RevisionConflict()
        on_screen = _chosen(value)[0]
        value.pop('_theme', None)
        if 'own_theme' in choices and (on_screen is None or on_screen['id'] == theme_id):    # not an installed one in use
            choices['own_theme'] = 'off'

    return _change(change)


class ThemesFull(Exception):
    """No more themes are kept until one is removed."""


def read_themes() -> list[dict]:
    """Every theme beside the shipped looks, with the rules that draw its card on the page."""
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        value = _stored(conn.execute(_ROW).fetchone())
    finally:
        conn.close()
    listed = [(value.get('_theme'), None), *((row['theme'], row) for row in _installed(value))]
    themes = []
    for kept, row in listed:
        theme, problems = owner_theme.stored(kept)
        if theme is None:
            continue
        about = {key: row[key][:200] if isinstance(row.get(key), str) else '' for key in _ABOUT} if row else None
        themes.append({'id': theme['id'], 'name': theme['name'], 'base': theme['base'], 'css': owner_theme.css(theme),
                       'schemes': _schemes(theme) if row else list(owner_theme.SCHEMES),
                       'usable': not problems, 'from': about})
    return themes


def install_theme(theme: dict, about: dict) -> dict:
    """Keep *theme* (theme_import.py) beside the others. What is on the page does not change."""
    def change(value: dict, _choices: dict) -> None:
        rows = [row for row in _installed(value) if row['theme'].get('id') != theme['id']]
        if len(rows) >= INSTALLED_LIMIT:
            raise ThemesFull()
        value['_installed'] = [*rows, {'theme': theme, **{key: about[key] for key in _ABOUT}}]

    return _change(change)


def use_theme(theme_id: str) -> dict:
    """Show one of the themes that are kept. ``LookupError`` when it is gone or cannot be used."""
    def change(value: dict, choices: dict) -> None:
        if theme_id not in [theme['id'] for theme in _named(value)]:
            raise LookupError(theme_id)
        value['_chosen'] = theme_id
        choices['own_theme'] = 'on'

    return _change(change)


def remove_theme(theme_id: str) -> dict:
    """Forget an installed theme. If it was on the page, the page goes back to the
    shipped look chosen last, also when the owner's own theme was shown before it: that one is kept."""
    def change(value: dict, choices: dict) -> None:
        rows = _installed(value)
        left = [row for row in rows if row['theme'].get('id') != theme_id]
        if len(left) == len(rows):
            raise LookupError(theme_id)
        if left:
            value['_installed'] = left
        else:
            value.pop('_installed', None)
        if value.get('_chosen') == theme_id:
            value.pop('_chosen')
            if 'own_theme' in choices:
                choices['own_theme'] = 'off'

    return _change(change)
