"""CENTRAL-02B1: detached Linux lifecycle candidate, not a production service.

Readiness-only private Unix socket. No HTTP listener, job registration, or
automatic runtime invocation until authenticated transport is integrated.
"""
import argparse
import math
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

from czjLLM.job_manager.central_singleton import SingletonLease, SingletonUnavailable

SOCKET_NAME = "central-ready.sock"
_REPLY = b"GLM-CENTRAL-READY-1"
_REQUEST = b"ping"
_MAX_IDLE = 86400


def _socket_path(runtime_dir):
    directory = Path(runtime_dir)
    if not directory.is_absolute() or ".." in directory.parts:
        raise SingletonUnavailable("invalid central runtime directory")
    path = directory / SOCKET_NAME
    if len(os.fsencode(path)) > 100:
        raise SingletonUnavailable("central runtime path too long")
    return path


def _owner_directory(path):
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077)


def _owner_socket(info):
    return stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid()


def _same_uid(sock):
    _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.geteuid()


def probe_ready(runtime_dir):
    if sys.platform != "linux":
        return False
    try:
        path = _socket_path(runtime_dir)
        if not _owner_directory(path.parent) or not _owner_socket(path.lstat()):
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(0.25)
            client.connect(str(path))
            if not _same_uid(client):
                return False
            client.sendall(_REQUEST)
            return client.recv(64) == _REPLY
    except (OSError, ValueError, SingletonUnavailable):
        return False


def _timeout(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= _MAX_IDLE:
        raise ValueError("invalid candidate idle timeout")
    return value


def run_candidate(runtime_dir, idle_timeout=7200):
    """Own lease through socket cleanup. Only readiness protocol is accepted."""
    idle_timeout = _timeout(idle_timeout)
    path = _socket_path(runtime_dir)
    lease = SingletonLease.try_acquire(path.parent)
    if lease is None:
        return 2
    with lease:
        try:
            old = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not _owner_socket(old) or probe_ready(runtime_dir):
                return 3
            # A stale, owner-owned socket under the held singleton lease.
            path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(str(path))
            identity = path.lstat()
            try:
                path.chmod(0o600)
                listener.listen(8)
                listener.settimeout(0.2)
                deadline = time.monotonic() + idle_timeout
                while time.monotonic() < deadline:
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        conn.settimeout(0.2)
                        try:
                            if _same_uid(conn) and conn.recv(64) == _REQUEST:
                                conn.sendall(_REPLY)
                        except OSError:
                            pass
                return 0
            finally:
                try:
                    current = path.lstat()
                    if (_owner_socket(current) and (current.st_dev, current.st_ino)
                            == (identity.st_dev, identity.st_ino)):
                        path.unlink()
                except FileNotFoundError:
                    pass


def ensure_candidate(runtime_dir, *, idle_timeout=7200, startup_timeout=5):
    """Bounded readiness wait; launch fixed module without shell or inherited FDs.

    Call only from a future background producer. Concurrent contenders may
    start candidates, but only the lease holder can publish readiness.
    A candidate timeout never kills an existing or still-starting service.
    """
    if sys.platform != "linux":
        return False
    try:
        path = _socket_path(runtime_dir)
        idle_timeout = _timeout(idle_timeout)
        if type(startup_timeout) not in (int, float) or not math.isfinite(startup_timeout) or not 0 < startup_timeout <= 10:
            return False
        if probe_ready(path.parent):
            return True
        child = subprocess.Popen(
            [sys.executable, "-m", "czjLLM.job_manager.central_daemon_candidate",
             str(path.parent), "--idle-timeout", str(idle_timeout)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        threading.Thread(target=child.wait, daemon=True).start()
        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            if probe_ready(path.parent):
                return True
            time.sleep(0.05)
        return False
    except (OSError, ValueError, SingletonUnavailable):
        return False


def main():
    parser = argparse.ArgumentParser(description="Internal central readiness candidate")
    parser.add_argument("runtime_dir")
    parser.add_argument("--idle-timeout", type=float, default=7200)
    args = parser.parse_args()
    try:
        return run_candidate(args.runtime_dir, args.idle_timeout)
    except (OSError, ValueError, SingletonUnavailable):
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
