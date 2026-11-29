"""CENTRAL-02A: owner-restricted Linux singleton lease.

The daemon must own this lease for its entire service lifetime, including
listener/socket cleanup. No PID-file authority, unlink, or network access.
The caller supplies an absolute private runtime directory under trusted
ancestors; same-UID filesystem manipulation is outside the trust boundary.
"""
import errno
import os
from pathlib import Path
import stat
import sys


LOCK_NAME = "central-monitor.lock"


class SingletonUnavailable(RuntimeError):
    """The path or platform cannot safely support a singleton lease."""


def _private_directory(info):
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077)


def _private_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and not info.st_mode & 0o077)


def _identity(info):
    return info.st_dev, info.st_ino


class SingletonLease:
    """Nonblocking, kernel-owned flock; close in the acquiring process only.

    Never fork while holding this lease. Launch the independent daemon first,
    acquire within that daemon, and keep its descriptor non-inheritable.
    A contender receives None only for an actual lock conflict.
    """

    def __init__(self, fd):
        self._fd = fd
        self._owner_pid = os.getpid()

    @classmethod
    def try_acquire(cls, runtime_dir):
        if sys.platform != "linux":
            raise SingletonUnavailable("central singleton requires Linux")
        import fcntl

        if not isinstance(runtime_dir, (str, Path)):
            raise SingletonUnavailable("invalid runtime directory")
        directory = Path(runtime_dir)
        if not directory.is_absolute() or ".." in directory.parts:
            raise SingletonUnavailable("runtime directory must be absolute")
        dir_fd = None
        lock_fd = None
        try:
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            dstat = os.fstat(dir_fd)
            if not _private_directory(dstat):
                raise SingletonUnavailable("runtime directory must be owner-only")
            lock_fd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                              | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
            info = os.fstat(lock_fd)
            if not _private_file(info):
                raise SingletonUnavailable("singleton file must be private and regular")
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    return None
                raise
            current = os.stat(LOCK_NAME, dir_fd=dir_fd, follow_symlinks=False)
            named_dir = directory.lstat()
            if (not _private_file(current) or _identity(current) != _identity(info)
                    or not _private_directory(named_dir) or _identity(named_dir) != _identity(dstat)):
                raise SingletonUnavailable("singleton path changed")
            lease = cls(lock_fd)
            lock_fd = None
            return lease
        except OSError:
            raise SingletonUnavailable("singleton path unavailable") from None
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            if dir_fd is not None:
                os.close(dir_fd)

    def close(self):
        if self._fd is None:
            return
        if os.getpid() != self._owner_pid:
            # An accidental fork must not issue LOCK_UN on the shared
            # open-file description. Closing its inherited copy is safe.
            os.close(self._fd)
            self._fd = None
            return
        # Closing the final descriptor releases flock. Never unlink its inode.
        os.close(self._fd)
        self._fd = None

    def __enter__(self):
        if self._fd is None or os.getpid() != self._owner_pid:
            raise SingletonUnavailable("singleton lease not owned")
        return self

    def __exit__(self, *_):
        self.close()
