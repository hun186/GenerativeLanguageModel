"""H1: lifetime owner lease for an existing dedicated local Linux store.

Cooperating history sessions only. The existing SQLite POSIX byte-range
locks and per-operation directory flock remain independent of this file
flock on local Linux filesystems. No provision, unlink, recovery, or fork
while owned; no network-filesystem or hostile same-UID guarantee.
"""
import os
from pathlib import Path
import sys

from .central_history_path import HISTORY_FILENAME, MAX_DATABASE_BYTES, preflight_history_directory
from .central_pki import _trusted_parent, PKIUnavailable
from .central_singleton import _private_directory, _private_file, _identity


class HistoryOwnerLease:
    """One worker owns an open database inode until its final I/O ends."""
    def __init__(self, directory, fd, directory_identity, database_identity):
        self._directory = directory
        self._fd = fd
        self._directory_identity = directory_identity
        self._database_identity = database_identity
        self._pid = os.getpid()

    @classmethod
    def try_acquire(cls, directory):
        if sys.platform != "linux" or preflight_history_directory(directory) != "existing_database":
            return None
        import fcntl
        path = Path(directory)
        fd = dir_fd = None
        try:
            dir_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            info = os.fstat(dir_fd)
            if not _private_directory(info):
                return None
            fd = os.open(HISTORY_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
                         | os.O_NONBLOCK, dir_fd=dir_fd)
            db = os.fstat(fd)
            if not _private_file(db) or not 0 < db.st_size <= MAX_DATABASE_BYTES:
                return None
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lease = cls(path, fd, _identity(info), _identity(db))
            if not lease.matches(path):
                return None
            fd = None
            return lease
        except (OSError, ValueError, PKIUnavailable):
            return None
        finally:
            if fd is not None:
                os.close(fd)
            if dir_fd is not None:
                os.close(dir_fd)

    def matches(self, directory):
        """Check named identities, private permissions and existing-store shape."""
        if self._fd is None or os.getpid() != self._pid or Path(directory) != self._directory:
            return False
        try:
            _trusted_parent(self._directory)
            if preflight_history_directory(self._directory) != "existing_database":
                return False
            d = self._directory.lstat()
            f = (self._directory / HISTORY_FILENAME).lstat()
            held = os.fstat(self._fd)
            return (_private_directory(d) and _private_file(f) and _private_file(held)
                    and _identity(d) == self._directory_identity
                    and _identity(f) == _identity(held) == self._database_identity)
        except (OSError, ValueError, PKIUnavailable):
            return False

    def close(self):
        # Never unlink or explicitly unlock an inherited open description.
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
