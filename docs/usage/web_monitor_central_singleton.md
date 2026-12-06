# CENTRAL-02A Linux singleton lease

One owner-only runtime directory (0700 or stricter), one persistent regular
lock inode (0600 or stricter, owner UID, one link). Nonblocking Linux flock
held by daemon for its entire listener/IPC lifetime; non-inheritable
descriptor. Lock contention returns None; unsafe/missing parent paths,
symlink, hardlink, FIFO, excessive permissions and unsupported platform
raise a sanitized SingletonUnavailable. Runtime directory creation is
nonrecursive: parent must exist and be trusted. Do not place it on an
untrusted/shared filesystem; same-UID interference is outside this scope.
Never unlink or replace lock file, even after a crash. Kernel releases
the lock when the last open-file description closes. Do not fork while
holding; future launcher must acquire within the independent daemon and
never pass the lease to workers. Shutdown must hold lease through cleanup.
Tests cover actual separate Python process contention, SIGKILL recovery
with identical inode, concurrent contenders and unsafe paths. No PID
guessing or automatic signaling of unrelated processes.
No actual daemon, IPC, TLS, port binding or ENV behavior in this slice;
future startup must use readiness handshake and distinguish contention
from an unrelated occupied port. Context sync before ready.
