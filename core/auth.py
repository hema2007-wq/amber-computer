"""Basic local authentication (FR-74, S5). Not production-grade security.

Anyone who can change the code, configuration or database, or capture terminal
input, can defeat it.
"""

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from core.contracts import Money, Strict

MIN_LENGTH = 8
_ISSUED = object()


class AuthError(Exception):
    pass


class Person(Strict):
    name: str
    role: str
    limit: Money | None = None


class Principal:
    """Proof that a person's passphrase was checked. Only Authenticator makes one."""

    def __init__(self, person: Person, token: object):
        if token is not _ISSUED:
            raise AuthError("A principal comes only from checking a passphrase")
        self.name, self.role, self.limit = person.name, person.role, person.limit


def _hash(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


class Authenticator:
    def __init__(self, people: list[Person], hash_file: str | Path):
        self.people = {p.name: p for p in people}
        self.hash_file = Path(hash_file)

    def _hashes(self) -> dict:
        if not self.hash_file.exists():
            return {}
        return json.loads(self.hash_file.read_text(encoding="utf-8"))

    def is_enrolled(self, name: str) -> bool:
        return name in self._hashes()

    def enrol(self, name: str, passphrase: str) -> None:
        if name not in self.people:
            raise AuthError(f"{name} is not in the people file")
        if self.is_enrolled(name):
            # Resetting is a deliberate manual edit of the hash file.
            raise AuthError(f"{name} is already enrolled")
        if len(passphrase) < MIN_LENGTH:
            raise AuthError(f"Use at least {MIN_LENGTH} characters")
        salt = secrets.token_bytes(16)
        hashes = self._hashes()
        hashes[name] = {"salt": salt.hex(), "hash": _hash(passphrase, salt).hex()}
        temp = self.hash_file.with_suffix(".tmp")
        temp.write_text(json.dumps(hashes), encoding="utf-8")
        os.replace(temp, self.hash_file)

    def verify(self, name: str, passphrase: str) -> Principal:
        stored = self._hashes().get(name)
        # Hash either way, so a wrong name takes as long as a wrong passphrase.
        salt = bytes.fromhex(stored["salt"]) if stored else b"\0" * 16
        given = _hash(passphrase, salt)
        if (
            stored is None
            or name not in self.people
            or not hmac.compare_digest(given, bytes.fromhex(stored["hash"]))
        ):
            raise AuthError("Name or passphrase is wrong")
        return Principal(self.people[name], _ISSUED)
