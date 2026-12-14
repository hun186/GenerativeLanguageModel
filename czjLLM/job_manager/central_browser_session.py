"""Bounded in-memory LAN browser session state; no HTTP or disk integration.

Only a trusted caller that has verified the existing bearer may issue a session.
A store belongs to one DashboardServer generation. Tokens are never persisted.
"""
import hashlib
import re
import secrets
import threading
import time

_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
DEFAULT_TTL_SECONDS = 8 * 3600
MAX_SESSIONS = 64


def _digest(value):
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        return None
    return hashlib.sha256(value.encode("ascii")).digest()


class BrowserSessions:
    def __init__(self, *, ttl=DEFAULT_TTL_SECONDS, capacity=MAX_SESSIONS):
        if type(ttl) is not int or not 1 <= ttl <= DEFAULT_TTL_SECONDS:
            raise ValueError("invalid session lifetime")
        if type(capacity) is not int or not 1 <= capacity <= MAX_SESSIONS:
            raise ValueError("invalid session capacity")
        self._ttl = ttl
        self._capacity = capacity
        self._lock = threading.Lock()
        self._entries = {}
        self._closed = False

    def _prune(self, now):
        for key, expiry in tuple(self._entries.items()):
            if expiry <= now:
                del self._entries[key]

    def issue(self, *, replace=None):
        """Authenticated caller only; atomically replace its presented session.

        A full store admits only replacement of a currently valid token.
        Generation failure/collision preserves the old entry; never evict
        another session. An explicit authenticated login starts a new TTL.
        """
        old = _digest(replace)
        with self._lock:
            if self._closed:
                return None
            now = time.monotonic()
            self._prune(now)
            replacing = old in self._entries
            if len(self._entries) >= self._capacity and not replacing:
                return None
            token = secrets.token_urlsafe(32)
            key = _digest(token)
            if key is None or key in self._entries:
                return None
            if replacing:
                del self._entries[old]
            self._entries[key] = now + self._ttl
            return token

    def allows(self, token):
        key = _digest(token)
        if key is None:
            return False
        with self._lock:
            self._prune(time.monotonic())
            return key in self._entries

    def revoke(self, token):
        key = _digest(token)
        if key is None:
            return False
        with self._lock:
            self._prune(time.monotonic())
            return self._entries.pop(key, None) is not None

    def clear(self):
        with self._lock:
            self._entries.clear()

    def close(self):
        """Permanently retire this generation, including racing admissions."""
        with self._lock:
            self._closed = True
            self._entries.clear()
