"""H008 — the one free request that tells whether a service knows a key.

Most model providers refuse their model list to a wrong key, so ``provider_probe`` reads
that. The ones here do not (the list opens to any key), or have no model list at all
(search, image, video and voice services), so each has its own request: a read of the
account or of its own jobs where the service has one for this kind of key, else a request
that is empty on purpose, which the service turns down for being empty only after it has
accepted the key. Neither can generate, search or cost anything, and neither carries
anything of the owner's.

Every address was asked with a made-up key on 2026-12-23 and refused it; what a good key
gets is from the service's own documentation, source or client, since no real key was used.
So an answer that says neither "accepted" nor "refused" is ``not_proven``, not a failure: a
key limited to speech, or to one product, may be denied the account read and still work.
A model list is not where a key is used either: ``listing_denied`` is the same case there.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import httpx

#: The reasons Gemini's ErrorInfo gives for a bad key (a 400, not a 401).
BAD_KEY_REASONS = frozenset({"API_KEY_INVALID", "API_KEY_EXPIRED"})
#: Statuses that refuse a request for the key it carried.
DENIED = frozenset({401, 403})
#: Statuses that turn down a request for what it holds.
INCOMPLETE = frozenset({400, 422})
#: What a vendor says when a key it knows may not make this one read (OpenAI's restricted
#: keys, xAI's endpoint lists, Anthropic, LiteLLM, Portkey) …
_THIS_READ = re.compile(r"missing (required )?scope|insufficient[ _-]permission|not allowed to call this route"
                        r"|not have (enough |the |sufficient |required )*permission", re.IGNORECASE)
#: … and what it says, sometimes in the same body, when the key or its account can do nothing. The last one is
#: Google's bare sentence, which names no scope: mostly the key belongs to another project.
_WHOLE_KEY = re.compile(r"block|disabl|suspend|leak|credit|subscription|billing|countr|region|territor|denied access"
                        r"|the caller does not have permission(?! to )", re.IGNORECASE)


@dataclass(frozen=True)
class KeyCheck:
    """One request and how to read its answer (:func:`verdict_of`)."""

    url: str
    header: str = "Authorization"
    scheme: str = "Bearer "
    #: POST an empty JSON object: no model, no message, no query.
    empty: bool = False
    #: POST the key as this form field instead of a header.
    form: str = ""
    #: How the JSON of a 400 or 422 says "this field is missing" (a pattern). When set, that
    #: answer alone accepts the key: the status by itself is also what a route that moved or a
    #: request the service could not read gets, whatever the key.
    turned_down: str = ""
    #: When set, the answer refuses the key only if it holds this text.
    refusal: str = ""
    #: Text by which the service says it knows the key but limits it.
    limited: str = ""
    #: What the owner should still try, when an accepted key may be the wrong kind.
    then: str = ""

    def request(self, key: str, extra: Mapping[str, str] | None = None) -> tuple[str, dict]:
        """``(method, httpx request arguments)`` for *key*, with *extra* headers."""
        headers = {"Accept": "application/json", **(extra or {})}
        if self.form:
            return "POST", {"headers": headers, "data": {self.form: key}}
        headers[self.header] = f"{self.scheme}{key}"
        return ("POST", {"headers": headers, "json": {}}) if self.empty else ("GET", {"headers": headers})


def _coding_plan(host: str) -> KeyCheck:
    # The plan's only other route, its model list, opens to any key. Documented: "you must
    # provide a model parameter", 'Required parameter "model" missing from request'.
    return KeyCheck(f"https://{host}/v1/chat/completions", empty=True,
                    turned_down=r"^(?!.*\b(path|token|key)\b)(?=.*\b(model|messages)\b)"
                                r"(?=.*\b(provide|required|missing|empty|short)\b)")


#: Model providers whose model list answers 200 to a made-up key. DeepInfra and the Vercel
#: gateway also answer with no key, but refuse a wrong one, so they need no entry.
MODEL_CHECKS: Mapping[str, KeyCheck] = MappingProxyType({
    "alibaba-coding-plan": _coding_plan("coding-intl.dashscope.aliyuncs.com"),
    "alibaba-coding-plan-cn": _coding_plan("coding.dashscope.aliyuncs.com"),
    # The read its own command-line client validates a key with.
    "commandcode": KeyCheck("https://api.commandcode.ai/alpha/whoami"),
    "huggingface": KeyCheck("https://huggingface.co/api/whoami-v2"),
    # Not its profile or balance read: Kilo's reference says those answer 401 to an API key.
    # An empty preview has no prompt to classify, which is the part that would be billed. Its
    # published source looks at the key, then answers "invalid_preview"; an unknown route is a 400 too.
    "kilocode": KeyCheck("https://api.kilo.ai/api/gateway/auto-routing/preview", empty=True,
                         turned_down=r'"error": "invalid_preview"'),
    "novita": KeyCheck("https://api.novita.ai/openapi/v1/billing/balance/detail"),
    "nvidia": KeyCheck("https://api.ngc.nvidia.com/v3/keys/get-caller-info", form="credentials"),
    "ollama-cloud": KeyCheck("https://ollama.com/api/balance"),
})

#: Search, video, image and voice services, by the name their row has.
SERVICE_CHECKS: Mapping[str, KeyCheck] = MappingProxyType({
    "tavily": KeyCheck("https://api.tavily.com/usage"),
    "exa": KeyCheck("https://api.exa.ai/monitors?limit=1", header="x-api-key", scheme=""),
    "parallel": KeyCheck("https://api.parallel.ai/v1/monitors?limit=1", header="x-api-key", scheme=""),
    # Brave has no account read for a search key. A search with no query is turned down, and
    # only successful requests count; the key is looked at first, with the same status. A key
    # of Brave's other plans gets the same answer, and cannot search.
    "brave-free": KeyCheck("https://api.search.brave.com/res/v1/web/search", header="X-Subscription-Token",
                           scheme="", turned_down=r'"loc": \["query", "q"\]', refusal="SUBSCRIPTION_TOKEN_INVALID",
                           then="run one search: a key of a Brave plan other than the Search plan is accepted "
                                "here and finds nothing"),
    "fal": KeyCheck("https://api.fal.ai/v1/models?limit=1", scheme="Key "),
    "krea": KeyCheck("https://api.krea.ai/jobs?limit=1"),
    "elevenlabs": KeyCheck("https://api.elevenlabs.io/v1/user", header="xi-api-key", scheme="",
                           refusal="invalid_api_key", limited="missing_permissions"),
    # The model list the Codex client reads with the same sign-in.
    "codex": KeyCheck("https://chatgpt.com/backend-api/codex/models?client_version=1.0.0"),
    "fish-audio": KeyCheck("https://api.fish.audio/wallet/self/api-credit", refusal="Invalid token"),
})


def sendable(key: str) -> bool:
    """False for a key with a character no request header can carry (a pasted ellipsis, a
    smart quote, a line break): nothing is sent then."""
    return all(32 <= ord(ch) <= 126 for ch in key)


def _json_text(content: bytes) -> str:
    """A JSON answer as one line of text, or ``""``: a web page is not the provider's word."""
    try:
        body = json.loads(content)
    except ValueError:
        return ""
    return json.dumps(body, ensure_ascii=False)


def may_not_list(status: int, content: bytes) -> bool:
    """True when the provider knows the key and only denies it this read, so that the key may
    well answer messages. Anything less plain stays a refusal."""
    if status not in DENIED:
        return False
    said = _json_text(content)
    if status == 401 and not re.search(r"missing (required )?scope", said, re.IGNORECASE):
        return False
    return bool(_THIS_READ.search(said)) and not _WHOLE_KEY.search(said)


def _is_a_page(response: httpx.Response) -> bool:
    return response.content.lstrip()[:1] == b"<"


def names_a_bad_key(response: httpx.Response) -> bool:
    """A 400 whose body says the key is bad (read here, never returned): Gemini's ErrorInfo
    reasons, xAI's sentence, the OpenAI-shaped code."""
    try:
        body = response.json()
    except Exception:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, str):
        return error.startswith("Incorrect API key")
    if not isinstance(error, dict):
        return False
    details = error.get("details")
    return error.get("code") == "invalid_api_key" or (isinstance(details, list) and any(
        isinstance(d, dict) and d.get("reason") in BAD_KEY_REASONS for d in details))


def status_verdict(response: httpx.Response) -> str:
    """What a model list's answer says about the key it was read with."""
    status = response.status_code
    if 200 <= status < 300:
        return "no_listing" if _is_a_page(response) else "ok"
    if status == 400 and names_a_bad_key(response):
        return "auth_failed"
    if may_not_list(status, response.content):
        return "listing_denied"
    return {401: "auth_failed", 403: "forbidden", 404: "no_listing", 405: "no_listing",
            429: "rate_limited"}.get(status, "error")


def verdict_of(check: KeyCheck, response: httpx.Response) -> str:
    """What the answer to *check* says about the key. Unlike a model list, the address is
    not the one the key is used at, so being denied there is not yet a refusal of the key."""
    verdict, status = status_verdict(response), response.status_code
    if verdict == "ok":
        return "not_proven" if check.turned_down else verdict
    if check.refusal or check.limited:
        text = response.text
        if check.limited and check.limited in text:
            return "ok"
        if check.refusal:
            if check.refusal in text:
                return "auth_failed"
            verdict = "not_proven" if status in DENIED else verdict
    if verdict == "auth_failed":
        return verdict
    if check.turned_down and status in INCOMPLETE:
        return "ok" if re.search(check.turned_down, _json_text(response.content), re.IGNORECASE) else "not_proven"
    return "not_proven" if status in DENIED else verdict


def needs_a_key(response: httpx.Response) -> bool:
    """True when an address turned down a read *because* it carried no key. A 429, a 5xx or a
    redirect says nothing about that."""
    if response.status_code in DENIED:
        return True
    if response.status_code != 400:
        return False
    text = response.text.lower()
    return any(word in text for word in ("api key", "api_key", "apikey", "authorization", "credential"))


__all__ = ["KeyCheck", "MODEL_CHECKS", "SERVICE_CHECKS", "may_not_list", "names_a_bad_key", "needs_a_key", "sendable",
           "status_verdict", "verdict_of"]
