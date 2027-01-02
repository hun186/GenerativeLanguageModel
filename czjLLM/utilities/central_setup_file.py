"""Small, managed operator opt-in. Private dotenv files remain independent."""

import os
from pathlib import Path
import re
import stat
import tempfile


FILENAME = ".glm-central.env"
HEADER = "# GLM central setup v1"
KEYS = frozenset({"GLM_UI_MODE", "GLM_WEB_REMOTE", "GLM_WEB_HOST", "GLM_WEB_BIND",
                  "GLM_WEB_PORT", "GLM_CENTRAL_LAN_HOST_FILE"})
_VALUE = re.compile(r"[A-Za-z0-9_./-]{1,320}\Z")
_MAX_BYTES = 2048


def read_setup(root):
    """None means absent, ValueError means present but not a managed file."""
    path = Path(root) / FILENAME
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("setup file unavailable") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or not 0 < info.st_size <= _MAX_BYTES):
            raise ValueError("setup file must be a private managed regular file")
        data = stream.read(_MAX_BYTES + 1)
    try:
        lines = data.decode("ascii").splitlines()
        if len(data) != info.st_size or not lines or lines[0] != HEADER:
            raise ValueError
        entries = {}
        for line in lines[1:]:
            key, value = line.split("=", 1)
            if key not in KEYS or key in entries or not _VALUE.fullmatch(value):
                raise ValueError
            entries[key] = value
        if entries.get("GLM_UI_MODE") not in ("auto", "central"):
            raise ValueError
        return entries
    except (UnicodeError, ValueError):
        raise ValueError("invalid managed setup file") from None


def write_setup(root, values, *, expected):
    """Serialize cooperating writers and atomically publish only this file."""
    import fcntl

    if (set(values) - KEYS or values.get("GLM_UI_MODE") not in ("auto", "central")
            or any(not _VALUE.fullmatch(value) for value in values.values())):
        raise ValueError("invalid setup values")
    root = Path(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("setup requires an operator-owned checkout")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read_setup(root) != expected:
            raise ValueError("setup changed after preview")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=root, encoding="ascii",
                                             prefix=".glm-central-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(HEADER + "\n")
                for key, value in sorted(values.items()):
                    stream.write(f"{key}={value}\n")
                stream.flush()
                os.fsync(stream.fileno())
            target = root / FILENAME
            if expected is None:
                os.link(temporary, target)
            else:
                os.replace(temporary, target)
            os.fsync(fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    finally:
        os.close(fd)
