"""CENTRAL-06C: explicit offline history directory access, Linux only.

Trusted, quiescent, disposable databases only. No automatic provisioning,
recovery, deletion, retention or runtime integration.
"""
import os
from pathlib import Path
import sqlite3
import sys

from .central_pki import _trusted_parent, PKIUnavailable
from .central_singleton import _private_directory, _private_file, _identity

HISTORY_FILENAME = "terminal-history.sqlite3"
# Preliminary file inspection ceiling only; not a retention/disk policy.
MAX_DATABASE_BYTES = 16 * 1024 * 1024
# Advisory pre-write available-space floor: budget room for main DB growth,
# rollback journal and other filesystem use. Not a reservation or quota.
MIN_FREE_HISTORY_BYTES = 64 * 1024 * 1024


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


def read_offline_history_page(directory, *, after=None):
    """Read one validated page of a trusted disposable, quiescent database.

    No creation, recovery, repair or write. Directory flock coordinates only
    cooperating offline readers/future writers; unrelated SQLite connections
    and same-UID mutations remain outside this contract. No runtime API.
    """
    return _offline_operation(directory, after=after)


def append_offline_history(directory, packet):
    """Explicit append to an existing initialized disposable history store.

    None means unavailable/uncertain, including a failed post-commit check.
    Reconcile by readback before retry; no creation or automatic recovery.
    A cooperating directory lock is not a defense against same-UID actors.
    """
    from .central_terminal_history import decode_terminal_history
    if decode_terminal_history(packet) is None:
        return "invalid_request"
    return _offline_operation(directory, packet=packet, write=True)


def read_offline_history_page_v2(directory, *, after=None):
    """Read an existing v1/v2 store using the same offline path checks."""
    return _offline_operation(directory, after=after, version=2)


def append_offline_history_v2(directory, packet, metric_packets=()):
    """Append an immutable pair to an existing v2 store, never migrate v1."""
    from .central_terminal_history_store import _paired_input
    validated = _paired_input(packet, metric_packets)
    if validated is None:
        return "invalid_request"
    _, paired = validated
    return _offline_operation(directory, packet=packet, write=True, version=2,
                              metric_packets=tuple(paired.values()))


def _offline_operation(directory, *, after=None, packet=None, write=False,
                       version=1, metric_packets=()):
    if preflight_history_directory(directory) != "existing_database":
        return None
    import fcntl
    from .central_terminal_history_store import (
        read_disposable_history, append_disposable_history,
        read_disposable_history_v2, append_disposable_history_v2,
    )

    path = Path(directory)
    dir_fd = file_fd = None
    connection = None
    try:
        dir_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fcntl.flock(dir_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original_dir = os.fstat(dir_fd)
        if not _private_directory(original_dir):
            return None
        file_fd = os.open(HISTORY_FILENAME, os.O_RDONLY | os.O_NOFOLLOW
                          | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dir_fd)
        original_file = os.fstat(file_fd)
        if not _private_file(original_file) or not 0 < original_file.st_size <= MAX_DATABASE_BYTES:
            return None

        def still_current(*, allow_write=False):
            current_dir = path.lstat()
            current_file = (path / HISTORY_FILENAME).lstat()
            return (preflight_history_directory(path) == "existing_database"
                    and _identity(current_dir) == _identity(original_dir)
                    and _identity(current_file) == _identity(original_file)
                    and (allow_write or
                         (current_file.st_size, current_file.st_mtime_ns, current_file.st_ctime_ns)
                         == (original_file.st_size, original_file.st_mtime_ns, original_file.st_ctime_ns)))

        # WAL header versions are 2. Do not open WAL or attempt hot-journal
        # recovery; the preflight already refuses all sidecars.
        header = os.read(file_fd, 100)
        if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
                or header[18:20] != b"\x01\x01" or not still_current()):
            return None
        # A definite V2 pre-write refusal is distinguishable from an
        # uncertain transaction. Use the opened directory's filesystem,
        # not the working directory or total capacity. This is advisory:
        # concurrent writers, quotas and journal overhead can still fail.
        if write and version == 2:
            space = os.fstatvfs(dir_fd)
            if type(space.f_frsize) is not int or space.f_frsize <= 0:
                return None
            if type(space.f_bavail) is not int or space.f_bavail < 0:
                return None
            if space.f_bavail * space.f_frsize < MIN_FREE_HISTORY_BYTES:
                return "storage_budget_exceeded" if still_current() else None
        mode = "rw" if write else "ro"
        connection = sqlite3.connect((path / HISTORY_FILENAME).as_uri() + "?mode=" + mode,
                                     uri=True, timeout=0)
        connection.execute("PRAGMA trusted_schema=OFF")
        if write:
            # Do not change journal mode or recover unexpected sidecars.
            if connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                return None
            connection.execute("PRAGMA synchronous=FULL")
            if connection.execute("PRAGMA synchronous").fetchone() != (2,):
                return None
            # Limit the main database only, not journal or filesystem usage.
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            if type(page_size) is not int or page_size <= 0:
                return None
            max_pages = MAX_DATABASE_BYTES // page_size
            if max_pages < 1 or connection.execute(
                    f"PRAGMA max_page_count={max_pages}").fetchone() != (max_pages,):
                return None
        else:
            connection.execute("PRAGMA query_only=ON")
        if not still_current():
            return None
        if version == 2:
            result = (append_disposable_history_v2(connection, packet, metric_packets) if write
                      else read_disposable_history_v2(connection, after=after))
        else:
            result = (append_disposable_history(connection, packet) if write else
                      read_disposable_history(connection, after=after))
        connection.close()
        connection = None
        # After a successful append, mtime/size may legitimately change.
        # If identity, private-file policy or sidecar checks fail, the result
        # is uncertain; never report accepted or attempt another write here.
        return result if still_current(allow_write=write and result == "accepted") else None
    except (OSError, ValueError, TypeError, sqlite3.Error, PKIUnavailable):
        return None
    finally:
        if connection is not None:
            connection.close()
        if file_fd is not None:
            os.close(file_fd)
        if dir_fd is not None:
            os.close(dir_fd)
