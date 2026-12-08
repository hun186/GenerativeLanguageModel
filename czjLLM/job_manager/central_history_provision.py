"""H2: explicit disposable SQLite V2 initialization, Linux local storage.

Caller supplies an existing empty private directory or an existing trusted
store. No directory creation, migration, overwrite, automatic recovery or
runtime configuration. A crash can leave a staging entry; refuse it on a
later invocation, never automatically delete unknown remnants.
"""
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from .central_history_owner import HistoryOwnerLease
from .central_history_path import (
    HISTORY_FILENAME, MAX_DATABASE_BYTES, preflight_history_directory,
    read_offline_history_page_v2,
)
from .central_pki import _trusted_parent, PKIUnavailable
from .central_singleton import _private_directory, _private_file, _identity
from .central_terminal_history_store import initialize_disposable_history_v2, read_disposable_history_v2


def _existing(directory):
    lease = HistoryOwnerLease.try_acquire(directory)
    if lease is None:
        return "unavailable"
    try:
        page = read_offline_history_page_v2(directory)
        if page is None or not lease.matches(directory):
            return "unavailable"
        return "existing_v2" if page["store_version"] == 2 else "unsupported_version"
    finally:
        lease.close()


def provision_disposable_history_v2(directory):
    """Publish an initialized empty database without replacing a named file.

    Returns created/existing_v2/unsupported_version/unavailable. Existing V2
    recognition validates the first bounded page, not full integrity. A failed
    post-publication check is unavailable, never permission to delete/retry a
    possibly published database. Only a staging inode created by this call
    may be cleaned up. All callers must respect the cooperating local locks.
    """
    if sys.platform != "linux":
        return "unavailable"
    state = preflight_history_directory(directory)
    if state == "existing_database":
        return _existing(directory)
    if state != "empty_directory":
        return "unavailable"
    import fcntl

    path = Path(directory)
    dir_fd = stage_fd = None
    stage = None
    original = None
    connection = None
    try:
        _trusted_parent(path)
        dir_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fcntl.flock(dir_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        dstat = os.fstat(dir_fd)
        if not _private_directory(dstat):
            return "unavailable"

        def directory_current():
            _trusted_parent(path)
            named = path.lstat()
            return _private_directory(named) and _identity(named) == _identity(dstat)

        def only_entries(expected):
            with os.scandir(dir_fd) as entries:
                names = []
                for _ in range(len(expected) + 1):
                    entry = next(entries, None)
                    if entry is None:
                        break
                    names.append(entry.name)
            return set(names) == set(expected) and len(names) == len(expected)

        if not directory_current() or not only_entries(()) or preflight_history_directory(path) != "empty_directory":
            return "unavailable"
        candidate = ".history-init-" + uuid4().hex
        stage_fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
                           | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
        stage = candidate
        original = os.fstat(stage_fd)
        if not _private_file(original):
            return "unavailable"

        def stage_current():
            named = os.stat(stage, dir_fd=dir_fd, follow_symlinks=False)
            return (_private_file(named) and _identity(named) == _identity(original)
                    and directory_current())

        if not stage_current():
            return "unavailable"
        connection = sqlite3.connect((path / stage).as_uri() + "?mode=rw", uri=True, timeout=0)
        connection.execute("PRAGMA trusted_schema=OFF")
        if connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            return "unavailable"
        connection.execute("PRAGMA synchronous=FULL")
        if connection.execute("PRAGMA synchronous").fetchone() != (2,):
            return "unavailable"
        if initialize_disposable_history_v2(connection) != "initialized":
            return "unavailable"
        page = read_disposable_history_v2(connection)
        if page is None or page["store_version"] != 2 or page["metric_packets"] != ():
            return "unavailable"
        connection.close()
        connection = None
        if (not stage_current() or not only_entries((stage,))
                or not 0 < os.fstat(stage_fd).st_size <= MAX_DATABASE_BYTES):
            return "unavailable"
        os.fsync(stage_fd)
        # Atomic no-clobber publication on the same filesystem. Until the
        # staging name is removed, preflight rejects the two-entry directory.
        os.link(stage, HISTORY_FILENAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd,
                follow_symlinks=False)
        named = os.stat(HISTORY_FILENAME, dir_fd=dir_fd, follow_symlinks=False)
        staging = os.stat(stage, dir_fd=dir_fd, follow_symlinks=False)
        if (_identity(named) != _identity(original) or _identity(staging) != _identity(original)
                or not directory_current()):
            return "unavailable"
        os.unlink(stage, dir_fd=dir_fd)
        stage = None
        os.fsync(dir_fd)
        final = os.stat(HISTORY_FILENAME, dir_fd=dir_fd, follow_symlinks=False)
        if (not _private_file(final) or _identity(final) != _identity(original)
                or not directory_current()
                or preflight_history_directory(path) != "existing_database"):
            return "unavailable"
        return "created"
    except (OSError, ValueError, TypeError, sqlite3.Error, PKIUnavailable):
        return "unavailable"
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        # Never remove the final name, journal, other caller's files or an
        # inode that has been replaced. Crash remnants remain fail-closed.
        if stage is not None and original is not None:
            try:
                named = os.stat(stage, dir_fd=dir_fd, follow_symlinks=False)
                if _identity(named) == _identity(original):
                    os.unlink(stage, dir_fd=dir_fd)
            except OSError:
                pass
        if stage_fd is not None:
            os.close(stage_fd)
        if dir_fd is not None:
            os.close(dir_fd)
