"""Narrow display preferences shared by browsers of the same owner instance."""
import asyncio
import logging
import sqlite3
from collections import OrderedDict
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agents.core import theme_import
from agents.core.app_state import get_orch
from agents.core.appearance import (
    INSTALLED_LIMIT,
    RevisionConflict,
    ThemesFull,
    delete_theme,
    install_theme,
    read_appearance,
    read_theme,
    read_themes,
    remove_theme,
    save_theme,
    update_appearance,
    use_theme,
)
from agents.core.owner_theme import ThemeRefused
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json, read_bounded_body

logger = logging.getLogger(__name__)
router = APIRouter(tags=['preferences'], dependencies=[Depends(user_guard)])


class AppearancePatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: str | None = Field(None, alias='_revision', max_length=64)
    font: str | None = Field(None, max_length=32)
    accent: str | None = Field(None, max_length=32)
    look: str | None = Field(None, max_length=32)
    scheme: str | None = Field(None, max_length=32)
    density: str | None = Field(None, max_length=32)
    layout: str | None = Field(None, max_length=32)
    motion: str | None = Field(None, max_length=32)
    scanline: str | None = Field(None, max_length=32)
    dotgrid: str | None = Field(None, max_length=32)
    lang: str | None = Field(None, max_length=32)
    own_theme: str | None = Field(None, max_length=32)
    tips: str | None = Field(None, max_length=32)


class OwnerTheme(BaseModel):
    """The owner's theme (agents/core/owner_theme.py judges every value)."""
    model_config = ConfigDict(extra='forbid')
    name: str = Field(max_length=200)
    base: str = Field(max_length=32)
    colours: dict[Literal['dark', 'light'], dict[str, str]] = Field(default_factory=dict)
    fonts: dict[str, str] = Field(default_factory=dict, max_length=8)
    shape: str = Field('theme', max_length=32)


class ThemeSave(BaseModel):
    model_config = ConfigDict(extra='forbid')
    theme: OwnerTheme
    replaces: str | None = Field(None, max_length=32)


@router.get('/api/preferences/appearance')
def appearance_get():
    try:
        return nocache_json(read_appearance())
    except RevisionConflict:
        return nocache_json({'error': 'appearance revision changed'}, status_code=409)
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.put('/api/preferences/appearance')
def appearance_put(body: AppearancePatch):
    try:
        return nocache_json(update_appearance(body.model_dump(exclude_unset=True, exclude={'expected_revision'}), body.expected_revision))
    except RevisionConflict:
        return nocache_json({'error': 'appearance revision changed'}, status_code=409)
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.get('/api/preferences/appearance/theme')
def theme_get():
    try:
        return nocache_json(read_theme())
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.put('/api/preferences/appearance/theme')
def theme_put(body: ThemeSave):
    """Keep the owner's theme and show it. 422 says which value or pair of colours to change."""
    try:
        return nocache_json(save_theme(body.theme.model_dump(), body.replaces))
    except ThemeRefused as refused:
        return nocache_json({'error': 'the theme cannot be used', 'problems': refused.problems}, status_code=422)
    except RevisionConflict:
        return nocache_json({'error': 'the theme was changed in another window'}, status_code=409)
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.delete('/api/preferences/appearance/theme')
def theme_delete(theme_id: str = Query(alias='id', max_length=32)):
    try:
        return nocache_json(delete_theme(theme_id))
    except RevisionConflict:
        return nocache_json({'error': 'the theme was changed in another window'}, status_code=409)
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


# ── themes from elsewhere (H212) ───────────────────────────────────
# A guest of the hub may choose among the themes that are kept, as among the looks. What is read,
# fetched, kept and removed is the owner's.
THEMES = '/api/preferences/appearance/themes'
_OWNER = [Depends(admin_guard)]
_REFUSED = {'bad_reference': 422, 'not_found': 404, 'egress_denied': 403, 'no_answer': 502}
# What was shown to the owner, by id: installing takes the theme from here, so it is the one that was
# seen and nothing is read or fetched a second time.
_shown: OrderedDict[str, tuple[dict, dict]] = OrderedDict()
_SHOWN_LIMIT = 4 * theme_import.THEMES_LIMIT


def _theme_refused(code: str):
    return nocache_json({'error': code}, status_code=_REFUSED.get(code, 422))


def _show(found: dict):
    """Answer with the themes of one file, and keep them for the install that may follow."""
    about = {key: found[key] for key in ('source', 'extension', 'version', 'licence')}
    themes = []
    for entry in found['themes']:
        _shown[entry['id']] = (entry['theme'], about)
        _shown.move_to_end(entry['id'])
        themes.append({key: value for key, value in entry.items() if key != 'theme'})
    while len(_shown) > _SHOWN_LIMIT:
        _shown.popitem(last=False)
    return nocache_json({**found, 'themes': themes})


@router.get(THEMES)
def themes_get():
    """The owner's theme and the installed ones, each with the rules that draw its card."""
    try:
        return nocache_json({'themes': read_themes(), 'limit': INSTALLED_LIMIT})
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.put(f'{THEMES}/file', dependencies=_OWNER)
async def themes_read_file(request: Request):
    """The themes in the request's body, a ``.vsix`` or one VS Code colour theme. Nothing is kept."""
    raw = await read_bounded_body(request, theme_import.PACKAGE_LIMIT)
    if raw is None:
        return _theme_refused('too_large')
    try:
        return _show(await asyncio.to_thread(theme_import.read, raw))
    except theme_import.ImportRefused as refused:
        return _theme_refused(refused.code)


class ThemeWanted(BaseModel):
    model_config = ConfigDict(extra='forbid')
    extension: str = Field(min_length=3, max_length=300)


class ThemeSearch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(min_length=1, max_length=300)


def _market_client(orch):
    """The hub's governed way out, for the Marketplace's one host: each request is put to the kernel."""
    from agents.core.http_client import RequiredEgressHTTPClient
    from agents.core.routers.skill_taps import _egress_gate

    return RequiredEgressHTTPClient(
        plugin_name='theme-import',
        authorize_egress=_egress_gate(orch, [0], 'theme from the VS Code Marketplace', frozenset({theme_import.HOST})))


async def _market(method: str, url: str, limit: int, **kwargs) -> bytes:
    """What the Marketplace answers, or ``ImportRefused``. A redirect is not followed."""
    from agents.core.http_client import PluginEgressError, name_lookup_failed

    orch = get_orch()
    if not orch:
        raise theme_import.ImportRefused('no_answer')
    body = bytearray()
    try:
        async with _market_client(orch) as client, client.stream(method, url, follow_redirects=False, **kwargs) as response:
            if response.status_code == 404:
                raise theme_import.ImportRefused('not_found')
            if response.status_code != 200:
                raise theme_import.ImportRefused('no_answer')
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > limit:
                    raise theme_import.ImportRefused('too_large')
    except theme_import.ImportRefused:
        raise
    except PluginEgressError as exc:
        # A hub without a connection may go there; the owner is not told to look for a rule.
        raise theme_import.ImportRefused('no_answer' if name_lookup_failed(exc) else 'egress_denied') from exc
    except Exception as exc:  # noqa: BLE001 (its own words are not for the page)
        logger.warning('the VS Code Marketplace did not answer (type=%s)', type(exc).__name__)
        raise theme_import.ImportRefused('no_answer') from exc
    return bytes(body)


@router.post(f'{THEMES}/search', dependencies=_OWNER)
async def themes_search(body: ThemeSearch):
    """Theme extensions of the VS Code Marketplace for some words. The words go to Microsoft."""
    try:
        raw = await _market('POST', theme_import.SEARCH_URL, theme_import.SEARCH_LIMIT, json=theme_import.search_body(body.text),
                            headers={'Accept': 'application/json;api-version=3.0-preview.1'})
        return nocache_json({'found': theme_import.search_results(raw)})
    except theme_import.ImportRefused as refused:
        return _theme_refused(refused.code)


@router.post(f'{THEMES}/fetch', dependencies=_OWNER)
async def themes_fetch(body: ThemeWanted):
    """The themes of one extension of the VS Code Marketplace. Nothing is kept."""
    try:
        publisher, name, version = theme_import.reference(body.extension)
        raw = await _market('GET', theme_import.package_url(publisher, name, version), theme_import.PACKAGE_LIMIT)
        found = await asyncio.to_thread(theme_import.read, raw, 'marketplace')
        theme_import.check_asked(found, publisher, name, version)
        return _show(found)
    except theme_import.ImportRefused as refused:
        return _theme_refused(refused.code)


class ThemeChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[0-9a-f]{12}$')


def _changed_themes(change, *args):
    try:
        return nocache_json(change(*args))
    except LookupError:
        return nocache_json({'error': 'no such theme'}, status_code=404)
    except ThemesFull:
        return nocache_json({'error': 'full', 'limit': INSTALLED_LIMIT}, status_code=409)
    except (sqlite3.Error, OSError):
        return nocache_json({'error': 'appearance preferences unavailable'}, status_code=503)


@router.post(THEMES, dependencies=_OWNER)
def themes_install(body: ThemeChoice):
    """Keep a theme that was just shown. 410: the hub no longer has it, show it again."""
    seen = _shown.get(body.id)
    if seen is None:
        return nocache_json({'error': 'show it again'}, status_code=410)
    return _changed_themes(install_theme, *seen)


@router.put(f'{THEMES}/use')
def themes_use(body: ThemeChoice):
    """Put a kept theme on the page, in every browser of this hub."""
    return _changed_themes(use_theme, body.id)


@router.delete(THEMES, dependencies=_OWNER)
def themes_remove(theme_id: str = Query(alias='id', max_length=32)):
    return _changed_themes(remove_theme, theme_id)
