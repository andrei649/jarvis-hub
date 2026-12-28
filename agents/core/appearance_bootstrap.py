"""The owner's look in the first bytes of the page (H134).

The HUD's page used to arrive in the default look and take the owner's once its program ran, or
once the hub answered: a browser that had never been here, or a change made on another device,
showed one look and then another. Here the hub writes the choices into the page it sends:

* the attributes on ``<html>`` that the stylesheets select on, and the colour of the browser's bar;
* the owner's own theme as one ``<style>``, built from checked values only (owner_theme.css);
* ``<meta name="nerva-appearance">``, from which the page's program starts, so that it draws the
  same thing again instead of its own older copy.

The page is served before sign-in. It carries display choices and nothing else: not the theme's
name, not who chose it. When the settings cannot be read the page goes out as it was built.
"""
from __future__ import annotations

import html as markup
import json
import logging
import re

from agents.core import owner_theme
from agents.core.appearance import read_appearance

logger = logging.getLogger(__name__)


def _ground(look: str, scheme: str, own: dict | None) -> str:
    """The page's colour: the owner's when the theme sets one (css() writes it first)."""
    if own and (colour := re.search(rf'\[data-scheme="{scheme}"\]{{--n-bg:(#[0-9a-f]{{6}});', own['css'])):
        return colour[1]
    return owner_theme.ground(look, scheme)


def paint(appearance: dict) -> dict:
    """What the first frame needs to know, with nothing left to look up. The script in
    frontend/index.html reads the same shape from here or from the browser's own copy
    (frontend/src/theme/apply.ts, ``paintOf``)."""
    preferences, theme = appearance['preferences'], appearance['theme']
    own = theme if theme and preferences['own_theme'] == 'on' else None
    look = own['base'] if own else preferences['look']
    known = owner_theme.looks()[look]
    schemes = [scheme for scheme in owner_theme.SCHEMES if scheme in known and (not own or scheme in own['schemes'])]
    return {
        'look': look, 'own': own['id'] if own else '',
        'schemes': schemes, 'fallback': known['fallback'] if known['fallback'] in schemes else schemes[0],
        'grounds': {scheme: _ground(look, scheme, own) for scheme in schemes},
        **{key: preferences[key] for key in ('scheme', 'font', 'density', 'layout', 'motion')},
    }


def _resolved(shown: dict) -> str:
    """The scheme to send. 'system' is the browser's to answer: the page's own script does it
    before anything is drawn, and this is what stays when the browser does not say."""
    return shown['scheme'] if shown['scheme'] in shown['schemes'] else shown['fallback']


def _attributes(tag: str, values: dict[str, str]) -> str:
    """*tag* with *values* set: replaced where it has the attribute, added where it has not."""
    for name, value in values.items():
        written = f'{name}="{markup.escape(value)}"'
        tag, found = re.subn(rf'\b{re.escape(name)}="[^"]*"', lambda _match, text=written: text, tag, count=1)
        if not found:
            tag = tag.removesuffix('>') + f' {written}>'
    return tag


def dress(page: str, appearance: dict) -> str:
    """*page* in the owner's look."""
    shown = paint(appearance)
    scheme = _resolved(shown)
    own = appearance['theme'] if shown['own'] else None
    attributes = {f'data-{key}': shown[key] for key in ('look', 'font', 'density', 'layout')}
    attributes |= {'data-scheme': scheme, 'style': f'color-scheme:{scheme}'}
    if shown['motion'] != 'system':
        attributes['data-motion'] = shown['motion']
    if own:
        attributes['data-own-theme'] = own['id']
    page = re.sub(r'<html\b[^>]*>', lambda match: _attributes(match[0], attributes), page, count=1)
    page = re.sub(r'<meta name="theme-color"[^>]*>',
                  f'<meta name="theme-color" content="{shown["grounds"][scheme]}" />', page, count=1)
    start = {
        'sequence': appearance['sequence'], 'configured': appearance['configured'],
        'preferences': appearance['preferences'], 'paint': shown,
        'theme': {'id': own['id'], 'base': own['base'], 'schemes': own['schemes']} if own else None,
    }
    head = f'<meta name="nerva-appearance" content="{markup.escape(json.dumps(start, separators=(",", ":")))}" />\n'
    head += f'<style id="nerva-own-theme-sent">{own["css"] if own else ""}</style>'
    return page.replace('<head>', '<head>\n' + head, 1)


def dressed(page: str) -> str:
    """*page* in the look the owner saved, or unchanged when that cannot be read: a page in the
    wrong colours is better than no page. Reads the settings database: call it in a thread."""
    try:
        return dress(page, read_appearance())
    except Exception:       # colours never decide whether the page opens
        logger.warning('the saved appearance could not be used; the page starts in its default look', exc_info=True)
        return page
