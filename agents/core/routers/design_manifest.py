"""design_manifest.py router — 0.53 Design System Manifest read surface (T-0.53).

Exposes `core.design_manifest.build_manifest()` (a pure parse of the HUD's stylesheets in
`frontend/src`: tokens per look, scheme and owner axis + the component-class inventory) at
`GET /api/design-manifest`. Open like the sibling meters (`/api/metrics/kernel`,
`/api/metrics/capabilities`): design tokens are not personal data and the route never
mutates anything, only reads stylesheets already shipped in the repo.

There is no built-in Figma token sync, by decision
(`docs/decisions/2026-11-25-nerva-finish-line.md`): Figma is reached through its vendor's or
community's MCP server and Nerva's own MCP client: optional, per tool, removable. The
stylesheets are the source of these tokens and this route only reads them.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from agents.core.appearance import DEFAULTS
from agents.core.design_manifest import build_manifest
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["observe"])


@router.get("/api/design-manifest")
async def design_manifest():
    """The HUD design-system manifest: tokens (base + per-variant) + the
    component-class inventory, parsed live from the stylesheets in `frontend/src`,
    and which look an install starts with."""
    manifest = await asyncio.to_thread(build_manifest)
    return nocache_json({**manifest, "default_look": DEFAULTS["look"]})
