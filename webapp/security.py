"""Password hashing, signed session cookies and login throttling."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional, Tuple

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

SESSION_COOKIE = "provider_session"
MIN_PASSWORD_LENGTH = 12
ROLES = ("admin", "analyst", "viewer")


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password must be at most 72 bytes.")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], password_hash.encode("ascii"))
    except ValueError:
        return False


# A fixed dummy hash so that unknown e-mails take the same time as wrong passwords.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser-password", bcrypt.gensalt(rounds=12)).decode("ascii")


def burn_time() -> None:
    bcrypt.checkpw(b"not-the-password", _DUMMY_HASH.encode("ascii"))


class SessionSigner:
    def __init__(self, secret_key: str, max_age_seconds: int):
        self._s = URLSafeTimedSerializer(secret_key, salt="heatpump-session-v1")
        self.max_age = max_age_seconds

    def dumps(self, user_id: int, epoch: int) -> str:
        return self._s.dumps({"uid": user_id, "ep": epoch})

    def loads(self, token: str) -> Optional[Tuple[int, int]]:
        try:
            data = self._s.loads(token, max_age=self.max_age)
        except (BadSignature, SignatureExpired):
            return None
        try:
            return int(data["uid"]), int(data["ep"])
        except (KeyError, TypeError, ValueError):
            return None


class LoginThrottle:
    """In-memory sliding-window limiter keyed by (client ip, e-mail)."""

    def __init__(self, attempts: int, window_seconds: int):
        self.attempts = attempts
        self.window = window_seconds
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _key(self, ip: str, email: str) -> str:
        return f"{ip}|{email.strip().lower()}"

    def blocked(self, ip: str, email: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[self._key(ip, email)]
            while q and now - q[0] > self.window:
                q.popleft()
            return len(q) >= self.attempts

    def record_failure(self, ip: str, email: str) -> None:
        with self._lock:
            self._hits[self._key(ip, email)].append(time.monotonic())

    def reset(self, ip: str, email: str) -> None:
        with self._lock:
            self._hits.pop(self._key(ip, email), None)
