"""Bounded, secret-free LAN startup observation; never starts or stops a service."""
import hmac
import os
import stat
import sys

from czjLLM.cli_tools.central_lan_diagnostics import _local_bind, _tls_probe
from .central_history_config import managed_config_digest
from .central_service import probe_service, query_registry_config


def observe_lan_startup(runtime, config, port, history, registration_status):
    """Observe actual local bind/config/TLS; no bearer discovery or public reachability claim."""
    try:
        if not _local_bind(config.bind_host):
            return "namespace_bind_unavailable"
        if not probe_service(runtime):
            return "registry_unavailable"
        actual = query_registry_config(runtime)
        expected = managed_config_digest(config, port, history=history)
        if actual is None or not hmac.compare_digest(actual, expected):
            return "configuration_mismatch"
        if registration_status not in ("accepted", "duplicate"):
            return "registration_unconfirmed"
        if _tls_probe(config, port) != "verified_api_denied":
            return "https_unverified"
        return "local_https_verified"
    except Exception:
        # Monitoring diagnostics must never affect the compute path.
        return "observation_unavailable"


_MESSAGES = {
    "namespace_bind_unavailable": "listener address is not bindable in this network namespace; check Docker bind/advertised identity.",
    "registry_unavailable": "managed registry unavailable; check the read-only LAN diagnostic (port/PKI/startup).",
    "configuration_mismatch": "existing registry configuration differs; do not kill a running service.",
    "registration_unconfirmed": "registry found, but current run registration is unconfirmed.",
    "https_unverified": "registry accepted the run, but local verified HTTPS check failed.",
    "observation_unavailable": "startup observation unavailable; compute is independent.",
    "configuration_rejected": "LAN configuration rejected; check explicit mode, listener and trusted deployment identity.",
}


def _write_notice_best_effort(data):
    """One raw write, never take Python's buffered stderr lock.

    For pipes/terminals reopen the same fd via procfs with independent
    nonblocking flags; never change the caller's stderr file status flags.
    Regular files are written using a duplicate of the existing descriptor,
    retaining its offset/append policy. A stalled filesystem may stall only
    this disposable daemon worker, not a buffered interpreter shutdown lock.
    Unsupported sinks (including sockets) and full pipes drop the notice.
    """
    fd = duplicate = None
    try:
        duplicate = os.dup(sys.stderr.fileno())
        original = os.fstat(duplicate)
        if stat.S_ISFIFO(original.st_mode) or (stat.S_ISCHR(original.st_mode) and os.isatty(duplicate)):
            fd = os.open(f"/proc/self/fd/{duplicate}",
                         os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOCTTY)
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino, opened.st_rdev) != (original.st_dev, original.st_ino, original.st_rdev):
                return
        elif stat.S_ISREG(original.st_mode):
            fd = duplicate
        else:
            return
        os.write(fd, data)
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        if fd is not None and fd != duplicate:
            os.close(fd)
        if duplicate is not None:
            os.close(duplicate)


def emit_lan_notice(status, config=None, port=None):
    """Print only fixed states and configured public endpoint, never a token."""
    try:
        if status == "local_https_verified":
            authority = config.host if port == 443 else f"{config.host}:{port}"
            message = (f"local HTTPS verified: https://{authority}/ "
                       "(external reachability not verified). "
                       "Retrieve the private link with central_dashboard RUNTIME_DIR --link.")
        else:
            message = _MESSAGES[status]
        _write_notice_best_effort(f"[GLM Central LAN] {status}: {message}\n".encode("ascii"))
    except Exception:
        # A broken/non-interactive stderr must not stop monitoring or compute.
        pass
