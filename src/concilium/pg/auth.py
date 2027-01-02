"""Who may sign in: the users file, and the SCRAM-SHA-256 exchange (RFC 5802, RFC 7677).

The users file holds one user per line, ``name:SCRAM-SHA-256$<iterations>:<salt>$<StoredKey>:
<ServerKey>`` (PostgreSQL's own format for a stored password: a salted hash, never the
password). Blank lines and lines starting with ``#`` are ignored. ``concilium serve --add-user``
writes it. The same verifier checks a SCRAM exchange and a cleartext password (sent inside TLS
or on the loopback interface only).

Channel binding (SCRAM-SHA-256-PLUS) is not offered; clients fall back to SCRAM-SHA-256.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import stringprep
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

ITERATIONS = 4096  # PostgreSQL's default
MECHANISM = "SCRAM-SHA-256"
_NAME = re.compile(r"[A-Za-z0-9_.@+-]{1,63}")


def valid_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name))


def saslprep(password: str) -> str:
    """RFC 4013 SASLprep, as PostgreSQL applies it: the raw password when it is not valid."""
    chars = []
    for ch in password:
        if stringprep.in_table_b1(ch):
            continue
        chars.append(" " if stringprep.in_table_c12(ch) else ch)
    s = unicodedata.normalize("NFKC", "".join(chars))
    if not s:
        return password
    for ch in s:
        if (
            stringprep.in_table_c12(ch) or stringprep.in_table_c21_c22(ch)
            or stringprep.in_table_c3(ch) or stringprep.in_table_c4(ch)
            or stringprep.in_table_c5(ch) or stringprep.in_table_c6(ch)
            or stringprep.in_table_c7(ch) or stringprep.in_table_c8(ch)
            or stringprep.in_table_c9(ch) or stringprep.in_table_a1(ch)
        ):  # fmt: skip
            return password
    if any(stringprep.in_table_d1(ch) for ch in s):
        if not (stringprep.in_table_d1(s[0]) and stringprep.in_table_d1(s[-1])):
            return password
        if any(stringprep.in_table_d2(ch) for ch in s):
            return password
    return s


def _hmac(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


@dataclass(frozen=True)
class Verifier:
    """A stored SCRAM-SHA-256 password: salt, iterations, StoredKey, ServerKey."""

    salt: bytes
    iterations: int
    stored_key: bytes
    server_key: bytes

    @classmethod
    def make(
        cls, password: str, *, salt: bytes | None = None, iterations: int = ITERATIONS
    ) -> Verifier:
        salt = salt if salt is not None else secrets.token_bytes(16)
        salted = hashlib.pbkdf2_hmac("sha256", saslprep(password).encode("utf-8"), salt, iterations)
        client_key = _hmac(salted, b"Client Key")
        return cls(
            salt, iterations, hashlib.sha256(client_key).digest(), _hmac(salted, b"Server Key")
        )

    @classmethod
    def parse(cls, text: str) -> Verifier:
        m = re.fullmatch(
            r"SCRAM-SHA-256\$(\d+):([A-Za-z0-9+/=]+)\$([A-Za-z0-9+/=]+):([A-Za-z0-9+/=]+)", text
        )
        if not m:
            raise ValueError("not a SCRAM-SHA-256 verifier")
        it, salt, stored, server = m.groups()
        return cls(
            base64.b64decode(salt), int(it), base64.b64decode(stored), base64.b64decode(server)
        )

    def __str__(self) -> str:
        return (
            f"SCRAM-SHA-256${self.iterations}:{_b64(self.salt)}$"
            f"{_b64(self.stored_key)}:{_b64(self.server_key)}"
        )

    def check_password(self, password: str) -> bool:
        """A cleartext password against this verifier, in constant time."""
        other = Verifier.make(password, salt=self.salt, iterations=self.iterations)
        return hmac.compare_digest(other.stored_key, self.stored_key)


class Users:
    """The users file, read again when it changes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._mtime: float | None = None
        self._users: dict[str, Verifier] = {}
        self._lock = threading.Lock()
        self._secret = secrets.token_bytes(32)  # for the made-up salt of an unknown user
        self.load()

    def load(self) -> None:
        users: dict[str, Verifier] = {}
        text = self.path.read_text(encoding="utf-8") if self.path.exists() else ""
        for n, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, sep, rest = line.partition(":")
            if not sep or not valid_name(name):
                raise ValueError(f"{self.path}:{n}: expected name:SCRAM-SHA-256$...")
            try:
                users[name] = Verifier.parse(rest)
            except ValueError:
                raise ValueError(
                    f"{self.path}:{n}: the password is not a SCRAM-SHA-256 hash"
                ) from None
        self._users = users
        self._mtime = self.path.stat().st_mtime if self.path.exists() else None

    def get(self, name: str) -> Verifier | None:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                mtime = None
            if mtime != self._mtime:
                self.load()
            return self._users.get(name)

    def mock(self, name: str) -> Verifier:
        """A verifier for a user who does not exist: the exchange runs the same way, and
        fails, so a client cannot tell which users exist (as PostgreSQL does)."""
        salt = _hmac(self._secret, name.encode("utf-8"))[:16]
        return Verifier(salt, ITERATIONS, secrets.token_bytes(32), secrets.token_bytes(32))

    def __len__(self) -> int:
        return len(self._users)


def add_user(path: Path, name: str, password: str) -> bool:
    """Add or replace ``name`` in the users file (created with mode 0600). True if it was new."""
    if not valid_name(name):
        raise ValueError("a user name is 1 to 63 letters, digits or _ . @ + -")
    if not password:
        raise ValueError("the password is empty")
    path = Path(path)
    lines = (
        path.read_text(encoding="utf-8").splitlines()
        if path.exists()
        else [
            "# Concilium metrics gateway users: name:SCRAM-SHA-256 hash (concilium serve --add-user)"
        ]
    )
    entry = f"{name}:{Verifier.make(password)}"
    new = True
    for i, line in enumerate(lines):
        if line.split(":", 1)[0] == name and not line.startswith("#"):
            lines[i], new = entry, False
    if new:
        lines.append(entry)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return new


class ScramError(Exception):
    pass


class ScramExchange:
    """The server side of one SCRAM-SHA-256 sign-in."""

    def __init__(self, verifier: Verifier, server_nonce: str | None = None):
        self.v = verifier
        self._server_nonce = server_nonce  # for tests: the RFC 7677 example
        self.nonce = ""
        self.client_first_bare = ""
        self.server_first = ""
        self.gs2 = ""

    def first(self, client_first: str) -> str:
        """client-first-message -> server-first-message."""
        gs2_flag, _, rest = client_first.partition(",")
        authzid, _, bare = rest.partition(",")
        if gs2_flag.startswith("p="):
            raise ScramError("channel binding is not offered by this server")
        if gs2_flag not in ("n", "y") or authzid:
            raise ScramError("malformed SCRAM message")
        self.gs2 = f"{gs2_flag},{authzid},"
        attrs = _attributes(bare)
        if "r" not in attrs or attrs.get("m"):
            raise ScramError("malformed SCRAM message")
        self.client_first_bare = bare
        self.nonce = attrs["r"] + (self._server_nonce or _b64(secrets.token_bytes(18)))
        self.server_first = f"r={self.nonce},s={_b64(self.v.salt)},i={self.v.iterations}"
        return self.server_first

    def final(self, client_final: str) -> str:
        """client-final-message -> server-final-message; ScramError if the proof is wrong."""
        without_proof, sep, proof_part = client_final.rpartition(",p=")
        if not sep:
            raise ScramError("malformed SCRAM message")
        attrs = _attributes(without_proof)
        expected_c = _b64(self.gs2.encode("ascii"))
        if attrs.get("c") != expected_c:
            raise ScramError("SCRAM channel binding check failed")
        if attrs.get("r") != self.nonce:
            raise ScramError("SCRAM nonce mismatch")
        try:
            proof = base64.b64decode(proof_part, validate=True)
        except ValueError:
            raise ScramError("malformed SCRAM proof") from None
        auth_message = f"{self.client_first_bare},{self.server_first},{without_proof}".encode()
        signature = _hmac(self.v.stored_key, auth_message)
        if len(proof) != len(signature):
            raise ScramError("password authentication failed")
        client_key = bytes(a ^ b for a, b in zip(proof, signature, strict=True))
        if not hmac.compare_digest(hashlib.sha256(client_key).digest(), self.v.stored_key):
            raise ScramError("password authentication failed")
        return "v=" + _b64(_hmac(self.v.server_key, auth_message))


def _attributes(text: str) -> dict[str, str]:
    out = {}
    for part in text.split(","):
        k, sep, v = part.partition("=")
        if sep and len(k) == 1:
            out.setdefault(k, v)
    return out
