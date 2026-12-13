"""Explicit one-time LAN deployment metadata handoff; no daemon or Docker access."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from czjLLM.job_manager.central_lan_identity import _private_lan_ip, read_deployment_host
from czjLLM.job_manager.central_pki import _trusted_parent


def _ip_json(*args):
    executable = shutil.which("ip", path="/usr/sbin:/usr/bin:/sbin:/bin")
    if executable is None:
        raise ValueError("iproute2 unavailable")
    result = subprocess.run([executable, "-j", "-4", *args],
                            stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=3, check=True,
                            env={"PATH":os.defpath, "LC_ALL":"C"})
    if len(result.stdout) > 1024 * 1024:
        raise ValueError("address dump too large")
    records = json.loads(result.stdout)
    if not isinstance(records, list):
        raise ValueError("invalid ip output")
    return records


def detect_host_address(interface=None):
    """Operator-selected interface, or unique default-route interface, on host."""
    if sys.platform != "linux":
        raise ValueError("Linux required")
    if any(Path(p).exists() for p in ("/.dockerenv", "/run/.containerenv")):
        raise ValueError("run detection in host namespace")
    if interface is None:
        routes = _ip_json("route", "show", "default")
        if not routes or any(not isinstance(r, dict) or not isinstance(r.get("dev"), str)
                             or not r["dev"] or r.get("nexthops") for r in routes):
            raise ValueError("default interface unavailable or ambiguous")
        interfaces = {r["dev"] for r in routes}
        if len(interfaces) != 1:
            raise ValueError("default interface ambiguous")
        interface = interfaces.pop()
    if (not isinstance(interface, str) or not interface or interface.startswith("-")
            or len(interface.encode("utf-8")) > 15 or any(c.isspace() for c in interface)):
        raise ValueError("invalid interface")
    records = _ip_json("address", "show", "dev", interface)
    if len(records) != 1 or records[0].get("ifname") != interface:
        raise ValueError("interface unavailable")
    addresses = set()
    for entry in records[0]["addr_info"]:
        if entry["family"] != "inet":
            raise ValueError("unexpected address family")
        value = entry["local"]
        if not isinstance(value, str):
            raise ValueError("invalid address")
        import ipaddress
        ipaddress.IPv4Address(value)
        try:
            addresses.add(_private_lan_ip(value))
        except ValueError:
            continue
    if len(addresses) != 1:
        raise ValueError("private address unavailable or ambiguous")
    return addresses.pop()


def install_host_address(raw, home=None):
    """Create only conventional owner metadata; never replace a different file."""
    if sys.platform != "linux":
        raise ValueError("Linux required")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 16:
        raise ValueError("invalid address input")
    address = _private_lan_ip(raw.decode("ascii").removesuffix("\n"))
    path = (Path.home() if home is None else Path(home)) / ".glm-central-lan-host"
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("invalid home")
    _trusted_parent(path)
    data = (address + "\n").encode("ascii")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        if read_deployment_host(path) != address:
            raise ValueError("existing deployment address differs")
        return "unchanged"
    try:
        if os.write(fd, data) != len(data):
            raise OSError("incomplete metadata write")
        os.fsync(fd)
    finally:
        os.close(fd)
    if read_deployment_host(path) != address:
        raise ValueError("metadata readback mismatch")
    return "installed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    detect = sub.add_parser("detect")
    detect.add_argument("--interface")
    sub.add_parser("install")
    args = parser.parse_args(argv)
    try:
        if args.command == "detect":
            print(detect_host_address(args.interface))
        else:
            print(install_host_address(sys.stdin.buffer.read(17)))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError, RuntimeError):
        print("LAN host metadata unavailable; check host interface, trusted file and existing identity.", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
