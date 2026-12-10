"""Portable LAN identity selection, without guessing a Docker host address."""
import ipaddress
import os
from pathlib import Path
import json
import shutil
import stat
import subprocess
import sys

from .central_pki import _trusted_parent
from .web_monitor_tls import _valid_bind

HOST_FILE_ENV = "GLM_CENTRAL_LAN_HOST_FILE"


def _private_lan_ip(value):
    if not _valid_bind(value) or ipaddress.IPv4Address(value).is_loopback:
        raise ValueError("LAN advertised identity must be a private non-loopback IPv4")
    return value


def read_deployment_host(path):
    """Read one bounded, administrator-selected address; no symlink or shell parsing."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("LAN host file must be absolute")
    _trusted_parent(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o022 or info.st_nlink != 1
                or not 0 < info.st_size <= 16):
            raise ValueError("unsafe LAN host file")
        raw = os.read(fd, 17)
        if len(raw) != info.st_size:
            raise ValueError("invalid LAN host file")
        return _private_lan_ip(raw.decode("ascii").removesuffix("\n"))
    finally:
        os.close(fd)


def native_private_addresses():
    """Current Linux namespace IPv4 candidates; no DNS, packets or route guessing."""
    if sys.platform != "linux":
        raise ValueError("automatic LAN identity requires Linux")
    executable = shutil.which("ip", path="/usr/sbin:/usr/bin:/sbin:/bin")
    if executable is None:
        raise ValueError("native LAN auto requires iproute2; supply deployment host file")
    try:
        result = subprocess.run([executable, "-j", "-4", "address", "show"],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=3, check=True,
                                env={"PATH":os.defpath, "LC_ALL":"C"})
        if len(result.stdout) > 1024 * 1024:
            raise ValueError("LAN address dump too large")
        interfaces = json.loads(result.stdout)
        if not isinstance(interfaces, list):
            raise ValueError("invalid LAN address dump")
        addresses = set()
        for interface in interfaces:
            records = interface["addr_info"]
            if not isinstance(records, list):
                raise ValueError("invalid LAN interface addresses")
            for record in records:
                if record["family"] != "inet":
                    raise ValueError("unexpected address family")
                addr = record["local"]
                if not isinstance(addr, str):
                    raise ValueError("invalid IPv4 address")
                ipaddress.IPv4Address(addr)
                try:
                    addresses.add(_private_lan_ip(addr))
                except ValueError:
                    continue
        return tuple(sorted(addresses))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError("native LAN address enumeration unavailable; supply deployment host file") from None


def select_lan_identity(env):
    """Return (advertised IPv4, default bind). Explicit legacy values unchanged.

    An explicit or conventional deployment file is trusted operator metadata.
    Native auto selection is opt-in, unique-address only, and refuses known
    containers. Container marker detection is advisory, not isolation proof.
    """
    explicit = env.get("GLM_WEB_HOST")
    custom = env.get(HOST_FILE_ENV)
    if explicit is not None and explicit != "auto":
        if custom is not None:
            raise ValueError("explicit LAN host and deployment host file conflict")
        return explicit, None
    default = Path.home() / ".glm-central-lan-host"
    if custom is not None:
        if not custom:
            raise ValueError("empty LAN host file")
        return read_deployment_host(custom), "0.0.0.0"
    # lstat distinguishes missing file from an existing invalid symlink.
    try:
        default.lstat()
    except FileNotFoundError:
        pass
    else:
        return read_deployment_host(default), "0.0.0.0"
    if explicit != "auto":
        return "127.0.0.1", None  # preserve historical implicit LAN loopback
    if any(Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv")):
        raise ValueError("container auto LAN identity requires deployment host file")
    addresses = native_private_addresses()
    if len(addresses) != 1:
        raise ValueError("automatic LAN identity ambiguous; supply deployment host file")
    return addresses[0], addresses[0]
