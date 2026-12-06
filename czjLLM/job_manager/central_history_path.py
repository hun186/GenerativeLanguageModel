"""CENTRAL-06C2: read-only offline history directory preflight, Linux only.

No SQLite open, creation, chmod, unlink, lease, or runtime authorization.
The caller must still establish a safe open/lease and revalidate before use.
"""
import os
from pathlib import Path
import stat
import sys

from .central_pki import _trusted_parent, PKIUnavailable
from .central_singleton import _private_directory, _private_file, _identity

HISTORY_FILENAME = "terminal-history.sqlite3"
# Preliminary file inspection ceiling only; not a retention/disk policy.
MAX_DATABASE_BYTES = 16 * 1024 * 1024


def preflight_history_directory(directory):
    """Return fixed status strings; never paths or exception text.

    Offline dedicated directory only, empty or exactly one private database.
    Any sidecar or unexpected entry is refused, never removed. Same-UID
    malicious changes, SQLite contents and post-check races are not covered.
    """
    if sys.platform != "linux":
        return "unsupported_platform"
    if not isinstance(directory, (str, Path)):
        return "invalid_path"
    path = Path(directory)
    if not path.is_absolute() or ".." in path.parts or path == path.parent:
        return "invalid_path"
    fd = None
    try:
        _trusted_parent(path)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        initial = os.fstat(fd)
        if not _private_directory(initial):
            return "unsafe_directory"
        # Bound enumeration by two entries, not an unbounded listdir.
        with os.scandir(fd) as entries:
            first = next(entries, None)
            if first is None:
                status = "empty_directory"
            elif first.name != HISTORY_FILENAME or next(entries, None) is not None:
                return "unexpected_entry"
            else:
                info = os.stat(HISTORY_FILENAME, dir_fd=fd, follow_symlinks=False)
                if not _private_file(info):
                    return "unsafe_database"
                if not 0 < info.st_size <= MAX_DATABASE_BYTES:
                    return "database_size_invalid"
                status = "existing_database"
        current = path.lstat()
        if not _private_directory(current) or _identity(initial) != _identity(current):
            return "unsafe_directory"
        _trusted_parent(path)
        if status == "existing_database":
            named = os.stat(HISTORY_FILENAME, dir_fd=fd, follow_symlinks=False)
            if (not _private_file(named) or _identity(named) != _identity(info)
                    or named.st_size != info.st_size):
                return "unsafe_database"
        return status
    except (OSError, ValueError, PKIUnavailable):
        return "unavailable"
    finally:
        if fd is not None:
            os.close(fd)
