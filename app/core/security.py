from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

_HASHER: Final = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def verify_password(password_hash: str, candidate: str) -> bool:
    try:
        return _HASHER.verify(password_hash, candidate)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def generate_link_code(length: int = 8) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def constant_time_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def derive_fernet_key(secret: str) -> bytes:
    """Pakai kunci Fernet valid apa adanya, atau turunkan deterministik dari secret."""
    cleaned = secret.strip()
    if cleaned:
        try:
            raw = base64.urlsafe_b64decode(cleaned.encode("ascii"))
            if len(raw) == 32:
                return cleaned.encode("ascii")
        except Exception:
            pass
        digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)
    raise ValueError("EMBEDDING_ENCRYPTION_KEY wajib diisi untuk enkripsi embedding wajah.")


class EmbeddingCipher:
    def __init__(self, key: str) -> None:
        self._fernet = Fernet(derive_fernet_key(key))

    def encrypt_bytes(self, payload: bytes) -> bytes:
        return self._fernet.encrypt(payload)

    def decrypt_bytes(self, token: bytes) -> bytes:
        try:
            return self._fernet.decrypt(token)
        except InvalidToken as exc:
            raise ValueError("Embedding terenkripsi tidak valid atau kunci salah.") from exc
