"""Narrow display preferences shared by browsers of the same owner instance."""
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from agents.core.appearance import (
    RevisionConflict,
    delete_theme,
    read_appearance,
    read_theme,
    save_theme,
    update_appearance,
)
from agents.core.owner_theme import ThemeRefused
from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json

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
