"""Time-based one-time passwords (RFC 6238), standard library only."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote

DIGITS = 6
STEP_S = 30
WINDOW = 1  # steps accepted either side of now, for clock drift
RECOVERY_CODES = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i


def new_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode()


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def verify(
    secret: str, code: str, *, last_step: int | None = None, now: float | None = None
) -> int | None:
    """The matching time step, or None. A step at or before ``last_step`` never matches again."""
    typed = code.strip().replace(" ", "")
    if len(typed) != DIGITS or not (typed.isascii() and typed.isdigit()):
        return None
    current = int((time.time() if now is None else now) // STEP_S)
    matched = None
    for step in range(current - WINDOW, current + WINDOW + 1):
        same = hmac.compare_digest(code_at(secret, step), typed)
        if same and matched is None and (last_step is None or step > last_step):
            matched = step
    return matched


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_S}"
    )


def new_recovery_codes() -> list[str]:
    raw = ["".join(secrets.choice(_ALPHABET) for _ in range(10)) for _ in range(RECOVERY_CODES)]
    return [f"{r[:5]}-{r[5:]}" for r in raw]


def clean_recovery(code: str) -> str | None:
    c = code.strip().lower().replace(" ", "").replace("-", "")
    return c if len(c) == 10 and all(ch in _ALPHABET for ch in c) else None
