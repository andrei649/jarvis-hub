"""A KV version 2 vault over HTTP (HashiCorp Vault, OpenBao).

One mapped reference is ``mount/path#field``. The only request made is
``GET <address>/v1/<mount>/data/<path>`` with the stored token; nothing is written.
It crosses the hub's plugin egress client, so the address is resolved once and pinned,
the call is on the egress ledger and the Action Kernel's ``plugin.egress`` hook applies.
Redirects are not followed. Plain HTTP is accepted for this machine only.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .base import ErrorKind, FetchResult, valid_env_name

EGRESS_IDENTITY = "secret-vault"
MAX_RESPONSE_BYTES = 1024 * 1024
_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"
_REFERENCE = re.compile(rf"(?P<mount>{_SEGMENT})/(?P<path>{_SEGMENT}(?:/{_SEGMENT}){{0,15}})#(?P<field>{_SEGMENT})")
_NAMESPACE = re.compile(rf"{_SEGMENT}(?:/{_SEGMENT}){{0,7}}/?")
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def valid_reference(value: object) -> bool:
    return isinstance(value, str) and _REFERENCE.fullmatch(value.strip()) is not None


def check_config(config: dict) -> None:
    """Raise ``ValueError`` unless *config* names an address this source may call."""
    parsed = urlsplit(str(config.get("address") or ""))
    host = (parsed.hostname or "").lower()
    if (not host or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")
            or not (parsed.scheme == "https" or (parsed.scheme == "http" and host in _LOOPBACK))):
        raise ValueError("vault address must be HTTPS (HTTP on this machine only), host and port alone")
    parsed.port  # noqa: B018 - raises ValueError on a malformed port
    if config.get("namespace") and not _NAMESPACE.fullmatch(str(config["namespace"])):
        raise ValueError("vault namespace is malformed")


async def _get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    from agents.core.http_client import (
        PluginEgressError,
        PluginHTTPClient,
        PluginTimeouts,
        _host_is_local,
    )
    from agents.core.resilience import CircuitBreaker

    home = urlsplit(url)

    class _VaultClient(PluginHTTPClient):
        def _manifest_mode(self, asked: str) -> str:
            target = urlsplit(asked)
            if (target.scheme, target.hostname, target.port) != (home.scheme, home.hostname, home.port):
                raise PluginEgressError("egress blocked: not the configured vault")
            # The owner configured this one address, and off this machine it must present a
            # certificate the trust store accepts, so a private address is expected here.
            return "lan" if _host_is_local(target.hostname or "") else "public"

    client = _VaultClient(EGRESS_IDENTITY, PluginTimeouts(connect=min(timeout, 5.0), read=timeout, total=timeout),
                          CircuitBreaker(key=EGRESS_IDENTITY))
    try:
        async with asyncio.timeout(timeout):
            async with client.stream("GET", url, headers=headers) as response:
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise ValueError("vault response exceeded the size limit")
                return response.status_code, body
    finally:
        await client.close()


def http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    """One bounded GET from any thread, including one that runs an event loop."""
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["answer"] = asyncio.run(_get(url, headers, timeout))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller's thread
            box["error"] = exc

    thread = threading.Thread(target=work, name="secret-vault-get", daemon=True)
    thread.start()
    thread.join(timeout + 5.0)
    if thread.is_alive():
        raise TimeoutError("vault request did not end")
    if "error" in box:
        raise box["error"]
    return box["answer"]


def _document(body: bytes) -> dict:
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    data = value.get("data") if isinstance(value, dict) else None
    return data if isinstance(data, dict) else {}


def _seconds_left(stamp: object, now: float) -> float | None:
    """Seconds until an RFC 3339 *stamp*; None when there is none. Unreadable is over."""
    if not stamp:
        return None
    # Vault writes nanoseconds, which datetime does not read.
    text = re.sub(r"(\.\d{6})\d+", r"\1", str(stamp)).replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        return 0.0
    return moment.timestamp() - now


def _status_error(status: int, body: bytes) -> ErrorKind:
    if status in (401, 403):
        return ErrorKind.AUTH_FAILED
    if status == 404:
        # A deleted or destroyed version answers 404 with its metadata; a path that was
        # never written answers 404 without any.
        return ErrorKind.REVOKED if isinstance(_document(body).get("metadata"), dict) else ErrorKind.MISSING
    if status == 429 or status >= 500:
        return ErrorKind.NETWORK
    return ErrorKind.INTERNAL


def fetch(cfg: dict, token: str, get: Callable[[str, dict[str, str], float], tuple[int, bytes]] = http_get,
          *, wall: Callable[[], float] = time.time) -> FetchResult:
    result = FetchResult()
    refs = cfg.get("env")
    try:
        check_config(cfg)
    except ValueError:
        result.error, result.error_kind = "vault address is missing or malformed", ErrorKind.NOT_CONFIGURED
        return result
    if not token or not isinstance(refs, dict) or not refs:
        result.error, result.error_kind = "vault token or references are missing", ErrorKind.NOT_CONFIGURED
        return result
    try:
        budget = min(max(float(cfg.get("timeout_seconds", 10)), 0.1), 30.0)
    except (TypeError, ValueError):
        budget = 10.0
    deadline = time.monotonic() + budget
    headers = {"X-Vault-Token": token, "Accept": "application/json"}
    if cfg.get("namespace"):
        headers["X-Vault-Namespace"] = str(cfg["namespace"])
    base = str(cfg["address"]).rstrip("/")
    by_path: dict[str, list[tuple[str, str]]] = {}
    for name in sorted(refs):
        match = _REFERENCE.fullmatch(str(refs[name]).strip())
        if not valid_env_name(name) or match is None:
            result.name_errors[name] = ErrorKind.REF_INVALID
            continue
        by_path.setdefault(f"{base}/v1/{match['mount']}/data/{match['path']}", []).append((name, match["field"]))
    for url, wanted in by_path.items():
        error: ErrorKind | None = None
        body = b""
        remaining = deadline - time.monotonic()
        try:
            if remaining <= 0:
                raise TimeoutError
            status, body = get(url, headers, remaining)
            error = None if status == 200 else _status_error(status, body)
        except TimeoutError:
            error = ErrorKind.TIMEOUT
        except PermissionError as exc:   # the egress policy or the kernel said no
            error = ErrorKind.NETWORK if "DNS resolution failed" in str(exc) else ErrorKind.REFUSED
        except ValueError:
            error = ErrorKind.INTERNAL
        except Exception:  # noqa: BLE001 - a transport failure; its text can name the address
            error = ErrorKind.NETWORK
        document = _document(body) if error is None else {}
        values = document.get("data") if isinstance(document.get("data"), dict) else {}
        metadata = document.get("metadata") if isinstance(document.get("metadata"), dict) else {}
        left = _seconds_left(metadata.get("deletion_time"), wall())
        if error is None and metadata.get("destroyed") is True:
            error = ErrorKind.REVOKED
        elif error is None and left is not None and left <= 0:
            error = ErrorKind.EXPIRED
        for name, field in wanted:
            value = values.get(field)
            if error is not None:
                result.name_errors[name] = error
            elif not isinstance(value, str) or not value.strip():
                result.name_errors[name] = ErrorKind.MISSING
            else:
                result.secrets[name] = value.rstrip("\r\n")
                if left is not None:
                    result.expires_in[name] = left
    return result
