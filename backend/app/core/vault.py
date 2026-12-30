"""The vault: age-encrypted blobs in PostgreSQL.

This module is the only place that turns a stored secret back into plaintext, so moving to
OpenBao later means replacing this file, not its callers.

* Every blob is encrypted to the server identity and, once the owner has finished setup, to an
  offline **recovery key** that only the owner holds. If this server is lost, a database backup
  plus that key is enough to get every credential back with the stock ``age`` tool.
* The plaintext is an envelope that names the row it belongs to. A blob copied onto another row
  does not open, which plain age would not notice.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pyrage
from pyrage import x25519

MAX_SECRET_BYTES = 32 * 1024


class VaultError(Exception):
    """The blob cannot be opened: wrong key, wrong row or damaged data."""


class Vault:
    def __init__(self, identity: x25519.Identity):
        self._identity = identity
        self._recipient = identity.to_public()
        self._recovery: x25519.Recipient | None = None
        self._mac_key = hmac.new(
            str(identity).encode(), b"kesiv-fleet/mac/v1", hashlib.sha256
        ).digest()

    @classmethod
    def from_file(cls, path: Path) -> Vault:
        lines = path.read_text(encoding="ascii").splitlines()
        keys = [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]
        if len(keys) != 1:
            raise VaultError("the vault identity file must hold exactly one age identity")
        return cls(x25519.Identity.from_str(keys[0]))

    # ------------------------------------------------------------------ recovery key
    def set_recovery(self, recipient: str | None) -> None:
        self._recovery = x25519.Recipient.from_str(recipient) if recipient else None

    def with_recovery(self, recipient: str) -> Vault:
        """A copy that seals to another recovery key; the live vault changes only after commit."""
        copy = Vault(self._identity)
        copy.set_recovery(recipient)
        return copy

    @classmethod
    def from_recovery_key(cls, key: str) -> tuple[Vault, str]:
        """The owner's offline key as a vault that can open everything, and its public half."""
        try:
            identity = x25519.Identity.from_str(key.strip())
        except (pyrage.IdentityError, ValueError) as exc:
            raise VaultError("this is not an age secret key") from exc
        return cls(identity), str(identity.to_public())

    @staticmethod
    def new_recovery_key() -> tuple[str, str]:
        """``(private key to show once, public recipient to keep)``."""
        identity = x25519.Identity.generate()
        return str(identity), str(identity.to_public())

    # ------------------------------------------------------------------ seal / open
    def seal(self, ref: str, value: str) -> bytes:
        if not value or len(value.encode()) > MAX_SECRET_BYTES:
            raise ValueError("secret is empty or too long")
        recipients = [self._recipient] + ([self._recovery] if self._recovery else [])
        return pyrage.encrypt(json.dumps({"ref": ref, "value": value}).encode(), recipients)

    def open(self, ref: str, blob: bytes) -> str:
        try:
            envelope = json.loads(pyrage.decrypt(bytes(blob), [self._identity]))
        except (pyrage.DecryptError, ValueError) as exc:
            raise VaultError("cannot decrypt") from exc
        if not hmac.compare_digest(str(envelope.get("ref")), ref):
            raise VaultError("this blob belongs to another record")
        return str(envelope["value"])

    # ------------------------------------------------------------------ keyed hashes
    def mac(self, purpose: str, value: str) -> str:
        """Keyed hash for short values (recovery codes) so a database leak does not reveal them."""
        return hmac.new(self._mac_key, f"{purpose}|{value}".encode(), hashlib.sha256).hexdigest()
