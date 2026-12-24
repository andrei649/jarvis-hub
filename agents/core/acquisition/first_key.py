"""When the key this hub signs with may be made, and what to say when it is lost.

Skills and extensions Nerva acquired and packaged model providers are signed with one key, and the
Acquisition page and the provider packages can each make it. A new key opens nothing the lost one
signed, and would take the place the lost one is restored to. So both ask here, one at a time.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from pathlib import Path

from agents.core.secrets import SecretStoreError

from .managed_signing import ManagedSigningKeyStore, SigningError

_ONE_AT_A_TIME = threading.Lock()


def signed_folders(signing: ManagedSigningKeyStore, providers: Path | None = None) -> list[Path]:
    """The folders that hold something the key of ``signing`` signed. ``providers`` is the package
    store of the providers when it is not the one next to the acquisition folder."""
    from .package_store import AcquiredPackageStore, PackageStoreError

    acquired = signing.root.parent / "packages"
    providers = providers or signing.root.parent.parent / "provider-plugins" / "packages"
    # The journal of withdrawn providers is signed too, even when it is empty.
    found = [providers] if any((providers / name).exists() for name in ("registry.enc", "revocations.enc")) else []
    if (acquired / "registry.enc").exists():
        try:
            held = AcquiredPackageStore(acquired, signing=signing).list_records(include_retained=True)
        except (PackageStoreError, SecretStoreError, OSError):
            held = True
        if held:
            found.append(acquired)
    return found


def key_lost(signing: ManagedSigningKeyStore, providers: Path | None = None) -> str | None:
    """Why the signing key cannot be used, and the way back; None when it can, or when there is
    none and nothing was ever signed."""
    trouble = signing.trouble()
    if trouble is None:
        return None
    if trouble != "missing":
        return (f"the key this hub signs packages with cannot be read: {trouble}. If a backup has the folder "
                f"{signing.root}, put it back whole and restart the hub")
    signed = signed_folders(signing, providers)
    if not signed:
        return None
    return ("the key this hub signs packages with is missing, and a new one cannot check what the old one signed. "
            f"Put the folder {signing.root} back whole from a backup and restart the hub. Without a backup those "
            f"packages are lost: stop the hub and move away {' and '.join(map(str, signed))}")


def other_key(signing: ManagedSigningKeyStore, folder: Path) -> str:
    """What to say when the key can be read and is not the one that signed what is in ``folder``."""
    return ("the signing key of this hub is not the one it was signed with. "
            f"Put the folders {signing.root} and {folder} back from the same backup and restart the hub")


def make_first_key(signing: ManagedSigningKeyStore, *, providers: Path | None = None,
                   record: Callable[[], None] = lambda: None) -> bool:
    """Make the first key from the system's random source; False when there is one already.
    ``record`` runs before it is written, and nothing is written when it fails."""
    with _ONE_AT_A_TIME:
        if lost := key_lost(signing, providers):
            raise SigningError(lost)
        if signing.trouble() is None:
            return False
        record()
        try:
            signing.provision(key_id="owner", version=1, key=secrets.token_bytes(32))
        except SigningError as exc:
            raise SigningError(
                f"the signing key could not be made: {exc.__cause__ or exc}. Nothing is signed yet, so if the folder "
                f"{signing.root} is what is damaged, stop the hub, move it away and ask again") from exc
        return True


__all__ = ["key_lost", "make_first_key", "other_key", "signed_folders"]
