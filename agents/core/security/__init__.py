from .scanner import PIIScanner, SecretScanner, is_valid_cnp, is_valid_iban
from .ssrf import (
    blocked_requests,
    check_ssrf,
    is_private_ip,
    reset_blocked_requests,
    resolve_and_validate,
)
from .audit import AuditLogger
from .types import RedactionMode, ScanFinding, ScanResult, SecurityEvent, SecurityEventType, ThreatLevel

__all__ = [
    "AuditLogger",
    "GuardedCacheMaterial",
    "GuardrailBindingError",
    "GuardrailsEngine",
    "PIIScanner",
    "RedactionMode",
    "ScanFinding",
    "ScanResult",
    "SecretScanner",
    "SecurityBlockError",
    "SecurityEvent",
    "SecurityEventType",
    "ThreatLevel",
    "bind_guardrails",
    "blocked_requests",
    "check_ssrf",
    "is_private_ip",
    "reset_blocked_requests",
    "resolve_and_validate",
    "is_valid_cnp",
    "is_valid_iban",
]

#: Read on first use. ``guardrails`` reaches the model backends, and with them httpx; the command line
#: takes ``store_seal`` from this package before any other package is installed (tests/test_cli_compatibility_repairs.py).
_GUARDRAILS = frozenset({"GuardedCacheMaterial", "GuardrailBindingError", "GuardrailsEngine", "SecurityBlockError",
                         "bind_guardrails"})


def __getattr__(name: str):
    if name not in _GUARDRAILS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from . import guardrails

    return getattr(guardrails, name)
