"""Argon2 password, login-code, and PIN hashing plus constant-time comparison."""

import hmac

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_password_hasher = PasswordHasher()


def hash_secret(plaintext: str) -> str:
    """Hash a password, login code, or PIN using Argon2id."""
    return _password_hasher.hash(plaintext)


def verify_secret(hashed: str | None, plaintext: str) -> bool:
    """Verify a plaintext secret against an Argon2 hash without raising on mismatch."""
    if not hashed or not plaintext:
        return False
    try:
        return _password_hasher.verify(hashed, plaintext)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings in constant time."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
