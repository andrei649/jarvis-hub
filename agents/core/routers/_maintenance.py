"""H190 — the owner's maintenance operations cross the Action Kernel.

The Command Center lists every operation with its reversibility
(``frontend/src/panels/maintenance-operations.json``). Those that had only ``admin_guard`` in
front of them ask the kernel here, before anything is read or erased: closing the open
conversations, "forget me", a reset of the long-term memory, and a rebuild of the code index.
Backups and exports only copy, so an emergency stop never blocks them; the skill curator, a
restore and the removal of single memories already cross the kernel with an approval card.
"""

from __future__ import annotations

from agents.core.app_state import get_orch
from agents.core.web_helpers import nocache_json

KIND = "admin.maintenance"
CAPABILITY = "admin:maintenance"


def refused_by_kernel(request, op: str):
    """The 403 to answer when the kernel denies *op* (a halt, a wrong capability token), else None."""
    from agents.core.kernel import kernel_enabled

    if not kernel_enabled():
        return None
    from agents.core.routers._deps import presented_capability
    from agents.core.routers.security import _admin_kernel_denial

    denied = _admin_kernel_denial(get_orch(), KIND, CAPABILITY, {"op": op}, presented_capability(request))
    if denied is None:
        return None
    return nocache_json({"error": f"kernel denied: {denied}", "reason": "kernel_denied"}, status_code=403)
