"""The browser that carries out Nerva's own approved plans, as a provider (H357).

``JARVIS_PLAYWRIGHT_BROWSER`` names one of :data:`REGISTRY`; a name that is not there starts
nothing and the browser tool says ``browser_engine_unsupported``. A provider only says whether its
browser is on this computer and hands over a driver for it. The approval, the site list, the pinned
addresses, the kernel and the ownership journal are the runtime's (``browser_runtime``) and the
same for each: the runtime binds them to the driver before anything is started.

A browser the owner attached (``nerva browser attach``) is not in this list. It is registered with
the broker while its program runs, and a plan asks for it by its name.
"""
from __future__ import annotations

import importlib.util
from abc import abstractmethod
from typing import Any

from .env_config import env_str
from .media_providers import ProviderBase, ProviderRegistry

CHOICE_ENV = "JARVIS_PLAYWRIGHT_BROWSER"
DEFAULT = "chromium"


class BrowserProvider(ProviderBase):
    @property
    def kind(self) -> str:
        return "browser"

    @abstractmethod
    def missing(self) -> str:
        """The code of what is not installed for it, or ""; starts nothing."""

    def is_available(self) -> bool:
        return not self.missing()

    @abstractmethod
    def driver(self, *, transport: Any, allow_private_urls: bool) -> Any:
        """A driver that has not started its browser and reaches the web only through *transport*."""


class LocalChromium(BrowserProvider):
    """Google Chrome or Chromium of this computer, without a window and with a profile that is thrown away."""

    @property
    def name(self) -> str:
        return DEFAULT

    def missing(self) -> str:
        from . import browser_runtime

        if importlib.util.find_spec("playwright") is None or importlib.util.find_spec("psutil") is None:
            return "browser_package_missing"
        return "" if browser_runtime._chrome_binary() else "browser_chrome_missing"

    def driver(self, *, transport: Any, allow_private_urls: bool) -> Any:
        from . import browser_runtime
        from .browser_playwright import PlaywrightBrowserDriver

        return PlaywrightBrowserDriver.from_env(
            browser="chromium", headless=True, **browser_runtime._launch_target(),
            allow_private_urls=allow_private_urls, transport=transport)


REGISTRY: ProviderRegistry[BrowserProvider] = ProviderRegistry((LocalChromium(),))


def chosen() -> str:
    return env_str(CHOICE_ENV, DEFAULT)


def selected() -> BrowserProvider | None:
    """The provider the owner named, or None; never another one in its place."""
    return REGISTRY.get("browser", chosen())


__all__ = ["CHOICE_ENV", "DEFAULT", "REGISTRY", "BrowserProvider", "LocalChromium", "chosen", "selected"]
