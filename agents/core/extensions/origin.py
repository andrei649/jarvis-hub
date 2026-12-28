"""H571: who made a pack of extensions. A publisher signs the pack with an Ed25519 key of his own.

The key in the file proves nothing by itself: anybody can sign with a key he made. So the owner names
the key that the publisher gave him some other way, and only a pack signed with exactly that key counts
as his. The hub checks it again when it gets a member of the pack (``submission.vouch``). A signature
says where the code is from. It is no agreement: every member still has its own card, consent and
activation.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ALGORITHM = "ed25519"
_CONTEXT = b"nerva-extension-pack-v1\n"
KEY = re.compile(r"[0-9a-f]{64}")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")


class OriginError(ValueError):
    """A reason code; never a word of the file."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _signed_bytes(pack: dict) -> bytes:
    body = {key: value for key, value in pack.items() if key != "origin"}
    return _CONTEXT + json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError:
        raise OriginError("signatures_unavailable") from None
    return ed25519


def make_key(path: str | Path) -> str:
    """Write a new private key to *path*, for its owner alone, and return the public key. A file that is
    there is never replaced: the packs it signed could not be continued."""
    key = _ed25519().Ed25519PrivateKey.generate()
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        raise OriginError("key_file_exists") from None
    except OSError:
        raise OriginError("key_file_unwritable") from None
    with os.fdopen(handle, "w", encoding="ascii", newline="\n") as out:
        out.write(key.private_bytes_raw().hex() + "\n")
    return key.public_key().public_bytes_raw().hex()


def sign(pack: dict, key_file: str | Path) -> dict:
    """*pack* with the signature of the key in *key_file*."""
    try:
        with Path(key_file).open("rb") as handle:
            text = handle.read(200).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        raise OriginError("key_file_unreadable") from None
    if KEY.fullmatch(text) is None:
        raise OriginError("key_file_unreadable")
    key = _ed25519().Ed25519PrivateKey.from_private_bytes(bytes.fromhex(text))
    return {**pack, "origin": {"algorithm": ALGORITHM, "public_key": key.public_key().public_bytes_raw().hex(),
                               "signature": key.sign(_signed_bytes(pack)).hex()}}


def publisher(pack: dict) -> str | None:
    """The public key that signed *pack*, None when nobody did. A signature that does not hold refuses
    the pack: it is never read as an unsigned one."""
    if "origin" not in pack:
        return None
    origin = pack["origin"]
    if (not isinstance(origin, dict) or set(origin) != {"algorithm", "public_key", "signature"}
            or origin["algorithm"] != ALGORITHM or not isinstance(origin["public_key"], str)
            or KEY.fullmatch(origin["public_key"]) is None or not isinstance(origin["signature"], str)
            or _SIGNATURE.fullmatch(origin["signature"]) is None):
        raise OriginError("invalid_origin")
    from cryptography.exceptions import InvalidSignature

    try:
        _ed25519().Ed25519PublicKey.from_public_bytes(bytes.fromhex(origin["public_key"])).verify(
            bytes.fromhex(origin["signature"]), _signed_bytes(pack))
    except (InvalidSignature, ValueError):
        raise OriginError("origin_not_verified") from None
    return origin["public_key"]


def require(found: str | None, named: str | None) -> None:
    """The publisher the owner named has to be the one who signed. A signed pack whose key nobody named
    is refused as well: that the file agrees with itself says nothing."""
    if named is not None and found is None:
        raise OriginError("pack_not_signed")
    if named is None and found is not None:
        raise OriginError("publisher_not_named")
    if named != found:
        raise OriginError("another_publisher")


__all__ = ["ALGORITHM", "KEY", "OriginError", "make_key", "publisher", "require", "sign"]
