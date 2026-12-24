"""
oauth.py — OAuth2 helper for token lifecycle management.
Supports Google (Gmail, Calendar) and Spotify token refresh.
"""

import base64
import hashlib
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Optional

import httpx
from cryptography.fernet import Fernet

from agents.core.env_config import env_plain, env_str
from agents.core.http_client import PluginEgressError, PluginHTTPClient
from agents.core.paths import data_path
from agents.core.secret_refs import reference_in_env

from ..connector_failures import (
    LABELS,
    OTHER,
    SCOPE_MISSING,
    TEMPORARY_FAULT,
    ConnectorFailure,
    ConnectorRefused,
    describe,
    log_failure,
    may_be_done,
    next_step,
)

logger = logging.getLogger("jarvis.oauth")

_pending_verifiers: dict[str, str] = {}
_expected_states: set[str] = set()


class NotAuthenticated(RuntimeError):
    """No OAuth credential is stored for a provider.

    This is a *configuration* state, not a fault: the owner has simply not
    connected the account yet. It is raised before the request leaves the
    process, so it never reaches the ``resilient_call`` circuit breaker and can
    never be damped by it — which is why the polled read paths log it through
    :func:`log_not_authenticated` instead of at ERROR.
    """


# Providers whose missing-credential state has already been reported once.
_unauthenticated_reported: set[str] = set()


def log_not_authenticated(log: logging.Logger, provider: str, exc: BaseException) -> None:
    """Report a missing credential once at INFO, then at DEBUG.

    The autonomy tick re-probes Gmail and Calendar roughly every 60s
    (``system.autonomy_tick``). Logging an unconnected account at ERROR on every
    tick buries the real log and feeds ``log_scanner.quick_scan``'s ERROR-spike
    detector with a non-problem — a disconnected account manufactures a
    permanent, growing entry in ``memory_logs/diagnostics.md`` about itself.
    """
    if provider in _unauthenticated_reported:
        log.debug("%s is still not connected: %s", provider, exc)
        return
    _unauthenticated_reported.add(provider)
    log.info("%s is not connected — %s", provider, exc)


def clear_not_authenticated(provider: str) -> None:
    """Forget that *provider* was reported, so a later disconnect logs again.

    Called when a credential turns up, so connect → disconnect → connect gives
    one honest line per transition rather than silence after the first.
    """
    _unauthenticated_reported.discard(provider)

TOKEN_DIR = data_path("tokens")
TOKEN_DIR.mkdir(parents=True, exist_ok=True)


def _generate_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def _make_state(service: str) -> str:
    return f"{service}:{secrets.token_urlsafe(16)}"


def verify_state(state: str) -> Optional[str]:
    if state in _expected_states:
        _expected_states.discard(state)
        parts = state.rsplit(":", 1)
        if len(parts) == 2:
            return parts[0]
        return state
    return None


def _token_path(service: str) -> Path:
    return TOKEN_DIR / f"{service}_token.json"


_fernet: Optional[Fernet] = None

#: Counts the saves of this process: two in one tick of the file system's clock are still two.
_saves = 0


def _resolve_token_key() -> bytes:
    """Resolve the Fernet key used to encrypt OAuth tokens at rest.

    Order, most secure first (BACKLOG H22.10):
      1. **vault / env `JARVIS_TOKEN_KEY`** via `secrets_vault.VaultResolver`
         (H21.A) — the key never touches disk. With a vault client wired it comes
         from the vault; otherwise the resolver falls back to the environment.
      2. **legacy on-disk key file**, hardened to `0600`. A freshly generated key
         is written with restricted perms plus a warning recommending option 1 —
         previously the key was written world-default next to its own ciphertext,
         which made the encryption decorative.
    """
    from agents.core.secrets_vault import VaultResolver
    res = VaultResolver().resolve("JARVIS_TOKEN_KEY")
    if res.get("value"):
        val = res["value"]
        return val.encode() if isinstance(val, str) else val

    key_file = TOKEN_DIR / ".encryption_key"
    if key_file.exists():
        return key_file.read_bytes()
    key = Fernet.generate_key()
    key_file.write_bytes(key)
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        # chmod is best-effort (e.g. Windows) — the warning still stands.
        pass
    # FP: logs the key file path (%s), never the key bytes; the rule matches the message text.
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.warning(
        "Generated an on-disk token-encryption key (%s, perms 0600). For stronger "
        "hygiene set JARVIS_TOKEN_KEY (resolved from the secrets vault) so the key "
        "never touches disk.", key_file,
    )
    return key


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_resolve_token_key())
    return _fernet


def save_token(service: str, data: dict):
    global _saves
    data.pop("_unreadable", None)
    if "access_token" in data:
        data["access_token"] = _get_fernet().encrypt(data["access_token"].encode()).decode()
    if "refresh_token" in data:
        data["refresh_token"] = _get_fernet().encrypt(data["refresh_token"].encode()).decode()
    data["_saved_at"] = time.time()
    data["_encrypted"] = True
    _token_path(service).write_text(json.dumps(data, indent=2), encoding="utf-8")
    _saves += 1
    logger.info(f"Token saved for {service}")


def load_token(service: str) -> Optional[dict]:
    path = _token_path(service)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as exc:
        # Damaged (a crash while writing, a hand edit): the account is not connected, the hub
        # still starts, and the owner can remove the file with "disconnect" (H158).
        logger.warning("The stored sign-in for %s cannot be read (type=%s); connect it again",
                       service, type(exc).__name__)
        return None
    if data.get("_encrypted"):
        try:
            f = _get_fernet()
        except Exception as exc:  # noqa: BLE001 — a damaged key file reads nothing
            logger.warning("The stored sign-in for %s cannot be opened (type=%s); connect it again",
                           service, type(exc).__name__)
            return None
        if "access_token" in data:
            try:
                data["access_token"] = f.decrypt(data["access_token"].encode()).decode()
            except Exception:
                # A decrypt failure (rotated/missing secret key, corrupted token
                # file) would otherwise leave the still-encrypted value in place
                # and the service fails mysteriously later. Surface it so the owner
                # knows to re-authorize, instead of silent confusion.
                # FP: logs the service name, not the token; the rule matches the message text.
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                logger.warning(
                    "OAuth access_token decrypt failed for %s — re-authorize the "
                    "service (the secret key may have changed)", service)
                data["_unreadable"] = True        # what is left is ciphertext, no sign-in
        if "refresh_token" in data:
            try:
                data["refresh_token"] = f.decrypt(data["refresh_token"].encode()).decode()
            except Exception:
                # FP: logs the service name, not the token; the rule matches the message text.
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                logger.warning(
                    "OAuth refresh_token decrypt failed for %s — re-authorize the "
                    "service (the secret key may have changed)", service)
                data["_unreadable"] = True        # what is left is ciphertext, no sign-in
    return data


def _sign_in_mark(service: str) -> Optional[tuple]:
    """What changes when the stored sign-in of *service* is saved again or removed; None without one."""
    try:
        now = _token_path(service).stat()
    except OSError:
        return None
    return now.st_mtime_ns, now.st_size, _saves


def follow_google_sign_in(plugin, permission: str) -> bool:
    """Give *plugin* the stored sign-in, as far as its *permission* goes; True when it took a new
    one. Each running copy asks before a request (the skills keep their own), so a later sign-in,
    a renewal and a disconnect all count from the next request. A token the plugin was given from
    elsewhere (``.env``) is left alone."""
    return _follow_sign_in(plugin, "google", lambda data: google_grants(data, permission))


def follow_spotify_sign_in(plugin) -> bool:
    """:func:`follow_google_sign_in` for Spotify. After a disconnect the copy also forgets what
    ``.env`` gave it, which can renew itself: that comes back at the next start, as the panel says."""
    signed_in = plugin.sign_in_mark is not None
    took = _follow_sign_in(plugin, "spotify", bool)
    if signed_in and plugin.sign_in_mark is None:
        plugin.access_token = plugin.refresh_token = ""
    return took


def _follow_sign_in(plugin, service: str, usable_for) -> bool:
    mark, held = _sign_in_mark(service), plugin.access_token
    if held and mark == plugin.sign_in_mark:
        return False
    data = load_token(service)
    usable = bool(data) and not data.get("_unreadable") and usable_for(data)
    stored = (data.get("access_token") or "") if usable else ""
    plugin.sign_in_mark = mark
    if held and held not in (stored, plugin.from_sign_in):
        return False
    plugin.from_sign_in = stored
    if held == stored:
        return False
    plugin.access_token = stored
    return bool(stored)


def has_token(service: str) -> bool:
    """Whether a sign-in of *service* is stored, readable or not."""
    return _token_path(service).exists()


def forget_token(service: str) -> bool:
    """Remove the stored sign-in of *service*; whether there was one."""
    try:
        _token_path(service).unlink()
    except FileNotFoundError:
        return False
    logger.info("The stored sign-in for %s was removed", service)
    return True


async def revoke_google(data: dict) -> bool:
    """Ask Google to end this sign-in (RFC 7009); False when it could not be asked or refused."""
    value = data.get("refresh_token") or data.get("access_token")
    if not value:
        return False
    try:
        resp = await PluginHTTPClient.for_plugin("google-calendar").post(
            "https://oauth2.googleapis.com/revoke", data={"token": value}, timeout=15.0, follow_redirects=False)
        return bool(resp.is_success)
    except Exception as exc:  # noqa: BLE001 — the local sign-in is gone either way; the answer says so
        logger.warning("Google could not be asked to end the sign-in (type=%s)", type(exc).__name__)
        return False


GOOGLE_CLIENT_ID = ""
GOOGLE_CLIENT_SECRET = ""
SPOTIFY_CLIENT_ID = ""
SPOTIFY_CLIENT_SECRET = ""
REDIRECT_URI = "http://127.0.0.1:8080/api/oauth/callback"


def _app(name: str) -> str:
    """The owner's app at an account: what :func:`init_from_env` read, or, for one written as a
    reference to a stored secret (H272), what the store holds now."""
    return env_str(name).strip() if reference_in_env(name) else globals()[name]


def init_from_env():
    global GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET
    global SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET
    GOOGLE_CLIENT_ID = env_plain("GOOGLE_CLIENT_ID")
    GOOGLE_CLIENT_SECRET = env_plain("GOOGLE_CLIENT_SECRET")
    SPOTIFY_CLIENT_ID = env_plain("SPOTIFY_CLIENT_ID")
    SPOTIFY_CLIENT_SECRET = env_plain("SPOTIFY_CLIENT_SECRET")


#: The permission each Google service needs.
GOOGLE_SCOPES = {
    "gmail": "https://www.googleapis.com/auth/gmail.modify",
    "calendar": "https://www.googleapis.com/auth/calendar",
}


def google_grants(data: Optional[dict], service: str) -> bool:
    """Whether the stored Google sign-in *data* carries the permission for *service*. Google
    names what the owner allowed in ``scope`` (one box can be left unticked); a sign-in
    stored without that field cannot be judged and is taken as it is."""
    if not data:
        return False
    scope = data.get("scope")
    return not isinstance(scope, str) or not scope.strip() or GOOGLE_SCOPES[service] in scope.split()


def get_google_auth_url(service: str = "gmail") -> str:
    # One sign-in is stored for both services and a later one replaces it, so each asks for
    # both permissions: signing in for one must not take the other's away (H158).
    scope = "%20".join(GOOGLE_SCOPES.values())
    verifier, challenge = _generate_pkce()
    state = _make_state(f"google:{service}")
    _pending_verifiers[state] = verifier
    _expected_states.add(state)
    return (
        f"https://accounts.google.com/o/oauth2/v2/auth"
        f"?client_id={_app('GOOGLE_CLIENT_ID')}"
        f"&redirect_uri={REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={scope}"
        f"&access_type=offline"
        f"&prompt=consent"
        f"&state={state}"
        f"&code_challenge={challenge}"
        f"&code_challenge_method=S256"
    )


def get_spotify_auth_url() -> str:
    scope = "user-read-playback-state user-modify-playback-state playlist-read-private"
    verifier, challenge = _generate_pkce()
    state = _make_state("spotify")
    _pending_verifiers[state] = verifier
    _expected_states.add(state)
    return (
        f"https://accounts.spotify.com/authorize"
        f"?client_id={_app('SPOTIFY_CLIENT_ID')}"
        f"&redirect_uri={REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={scope}"
        f"&state={state}"
        f"&code_challenge={challenge}"
        f"&code_challenge_method=S256"
    )


def _sign_in_of(resp) -> Optional[dict]:
    """The sign-in a provider's answer carries. An answer without one (a captive portal's page,
    say) is not stored: it would replace the sign-in that is there."""
    try:
        data = resp.json() if resp.is_success else None
    except ValueError:
        data = None
    usable = isinstance(data, dict) and isinstance(data.get("access_token"), str) and data["access_token"]
    return data if usable else None


async def exchange_google_code(code: str, state: str = "") -> Optional[dict]:
    code_verifier = _pending_verifiers.pop(state, "")
    resp = await PluginHTTPClient.for_plugin("google-calendar").post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": _app("GOOGLE_CLIENT_ID"),
            "client_secret": _app("GOOGLE_CLIENT_SECRET"),
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        },
        timeout=15.0,
        follow_redirects=False,
    )
    data = _sign_in_of(resp)
    if data:
        save_token("google", data)
        return data
    logger.error("Google sign-in exchange failed (HTTP %s)", getattr(resp, "status_code", "?"))
    return None


async def exchange_spotify_code(code: str, state: str = "") -> Optional[dict]:
    code_verifier = _pending_verifiers.pop(state, "")
    auth = httpx.BasicAuth(_app("SPOTIFY_CLIENT_ID"), _app("SPOTIFY_CLIENT_SECRET"))
    resp = await PluginHTTPClient.for_plugin("spotify").post(
        "https://accounts.spotify.com/api/token",
        data={
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        },
        auth=auth,
        timeout=15.0,
        follow_redirects=False,
    )
    data = _sign_in_of(resp)
    if data:
        save_token("spotify", data)
        return data
    logger.error("Spotify sign-in exchange failed (HTTP %s)", getattr(resp, "status_code", "?"))
    return None


#: The variable whose value a Google service uses instead of the stored sign-in.
_GOOGLE_ENV = {"gmail": "GMAIL_ACCESS_TOKEN", "google_calendar": "GOOGLE_CALENDAR_TOKEN"}


def _google_renewal(service: str) -> str:
    label = LABELS[service]
    variable = _GOOGLE_ENV[service]
    first = (f"Remove {variable} from .env, or from where this hub gets it, and restart the hub. Then in"
             if env_str(variable) else "In")
    return (f"{first} Connect, Integrations, Accounts you sign in to, connect {label} again "
            "and leave every box ticked.")


def google_failure(failure_class: str, service: str, *, status: Optional[int] = None) -> ConnectorFailure:
    """A failure of one Google service, for the one Google account that is connected."""
    kind = ConnectorFailure if failure_class == TEMPORARY_FAULT else ConnectorRefused
    return kind(failure_class, service=service, account="google", status=status,
                next_step=next_step(failure_class, service, _google_renewal(service)))


async def ask_google(client, method: str, url: str, service: str, **kwargs):
    """One request. A stop by a rule of this hub or an ended key is final: tried again, it would
    open the breaker and the next read would call it a busy service."""
    try:
        return await client.request(method, url, **kwargs)
    except PluginEgressError as exc:
        raise describe(exc, service=service, account="google", renew=_google_renewal(service)) from None


def may_ask_again(exc: Exception, _plugin, method: str, *_args, **_kwargs) -> bool:
    """A change that may have been made is not sent a second time: it could make another event or
    mail, and what stops the second attempt would hide that the first one may have arrived."""
    return method == "GET" or not may_be_done(exc)


def check_google_answer(resp, service: str, method: str) -> None:
    """Raise what the refusal in *resp* means; :class:`ConnectorRefused` when trying again is useless."""
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise describe(exc, service=service, account="google", renew=_google_renewal(service),
                       writes=method != "GET") from None


def report_google_failure(log: logging.Logger, exc: Exception, service: str, *,
                          writes: bool = False) -> ConnectorFailure:
    """*exc* as a failure of *service*, logged by class. A polled read says a lasting one once."""
    failure = describe(exc, service=service, account="google", renew=_google_renewal(service), writes=writes)
    log_failure(log, failure, once=not writes)
    if failure.failure_class == OTHER and exc is not failure:
        log.debug("%s request stopped (type=%s)", service, type(exc).__name__)
    return failure


def require_google_permission(service: str, permission: str, data: Optional[dict]) -> None:
    """A stored sign-in without the permission for *service* is not a missing sign-in."""
    if data and data.get("access_token") and not google_grants(data, permission):
        raise google_failure(SCOPE_MISSING, service)


async def refresh_google_token(*, asked_by: str = "") -> Optional[str]:
    """A new access token, or None when Google does not renew the sign-in. With *asked_by* (a
    service) a Google that is down or cannot be asked raises a failure of that service instead."""
    token_data = load_token("google")
    if not token_data or "refresh_token" not in token_data:
        logger.log(logging.DEBUG if asked_by else logging.WARNING, "Google sign-in cannot be refreshed")
        return None
    try:
        resp = await PluginHTTPClient.for_plugin("google-calendar").post(
            "https://oauth2.googleapis.com/token",
            data={
                "refresh_token": token_data["refresh_token"],
                "client_id": _app("GOOGLE_CLIENT_ID"),
                "client_secret": _app("GOOGLE_CLIENT_SECRET"),
                "grant_type": "refresh_token",
            },
            timeout=15.0,
            follow_redirects=False,
        )
    except Exception as exc:  # noqa: BLE001 - a plugin's own request was refused, not carried out
        if not asked_by:
            raise
        raise describe(exc, service=asked_by, account="google", renew=_google_renewal(asked_by),
                       writes=False) from None
    data = _sign_in_of(resp)
    if data:
        if not _token_path("google").exists():
            return None          # disconnected while Google was answering: stays disconnected
        merged = {**token_data, **data}
        save_token("google", merged)
        return data["access_token"]
    status = getattr(resp, "status_code", None)
    # A polled plugin asks every minute and reports the outcome itself, once.
    logger.log(logging.DEBUG if asked_by else logging.WARNING,
               "Google sign-in refresh failed (HTTP %s)", status or "?")
    if asked_by and isinstance(status, int) and (status == 429 or status >= 500):
        # Google's sign-in service is down: the stored sign-in may well be good (D24).
        raise google_failure(TEMPORARY_FAULT, asked_by, status=status)
    return None


SPOTIFY_RENEWAL = "In Connect, Integrations, disconnect Spotify if it shows as connected, then connect it again."


async def renew_spotify(refresh: str) -> Optional[dict]:
    """The sign-in Spotify gives for the renewal value *refresh*, not stored; None when Spotify
    refuses it. A Spotify that is down or cannot be asked raises a :class:`ConnectorFailure`."""
    try:
        resp = await PluginHTTPClient.for_plugin("spotify").post(
            "https://accounts.spotify.com/api/token",
            data={"refresh_token": refresh, "grant_type": "refresh_token"},
            auth=httpx.BasicAuth(_app("SPOTIFY_CLIENT_ID"), _app("SPOTIFY_CLIENT_SECRET")),
            timeout=15.0,
            follow_redirects=False,
        )
    except Exception as exc:  # noqa: BLE001 - said as a class; the request holds the renewal value
        raise describe(exc, service="spotify", renew=SPOTIFY_RENEWAL, writes=False) from None
    data = _sign_in_of(resp)
    if data:
        return data
    status = getattr(resp, "status_code", None)
    logger.warning("Spotify sign-in refresh failed (HTTP %s)", status or "?")
    if isinstance(status, int) and (status == 429 or status >= 500):
        # Spotify's sign-in service is down: the sign-in may well be good (D24).
        raise ConnectorFailure(TEMPORARY_FAULT, service="spotify", status=status,
                               next_step=next_step(TEMPORARY_FAULT, "spotify", SPOTIFY_RENEWAL))
    return None


async def refresh_spotify_token() -> Optional[str]:
    """Renew the stored sign-in; its new access token, or None when Spotify does not renew it.
    Raises as :func:`renew_spotify` does."""
    token_data = load_token("spotify")
    if not token_data or token_data.get("_unreadable") or not token_data.get("refresh_token"):
        logger.warning("The stored Spotify sign-in cannot be renewed")
        return None
    data = await renew_spotify(token_data["refresh_token"])
    if not data or not _token_path("spotify").exists():
        return None              # refused, or disconnected while Spotify was answering
    save_token("spotify", {**token_data, **data})
    return data["access_token"]
