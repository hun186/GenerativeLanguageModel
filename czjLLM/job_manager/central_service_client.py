"""CENTRAL-03A1: explicit caller-driven Linux service launch and reconnect.

Call from a monitoring worker, never the computation thread. This slice is
not wired into the production GLM entry point.
"""
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from czjLLM.job_manager.central_registration_ipc import encode_registration
from czjLLM.job_manager.central_service import _path, probe_service, publish_service
from czjLLM.job_manager.central_singleton import SingletonUnavailable


def _valid_timeout(value, minimum, maximum):
    return (type(value) in (int, float) and math.isfinite(value)
            and minimum <= value <= maximum)


def ensure_service(runtime_dir, *, idle_timeout=7200, startup_timeout=5,
                   dashboard_port=None):
    """Reuse authenticated readiness or launch the real singleton service.

    No shell, inherited descriptors, or foreground process group. Contending
    launchers may spawn children; the service itself owns the only lease.
    Timeout never kills an existing service. Individual probes have their own
    bounded socket timeout, so an in-flight probe may finish after deadline.
    """
    if sys.platform != "linux":
        return False
    if (not _valid_timeout(idle_timeout, 0, 86400)
            or not _valid_timeout(startup_timeout, 0.1, 10)):
        return False
    try:
        directory = _path(runtime_dir).parent
        if probe_service(directory):
            return True
        deadline = time.monotonic() + startup_timeout
        args = [sys.executable, "-m", "czjLLM.job_manager.central_service",
                str(directory), "--idle-timeout", str(idle_timeout)]
        if type(dashboard_port) is int and 0 <= dashboard_port <= 65535:
            args.extend(("--dashboard-port", str(dashboard_port)))
        child = subprocess.Popen(
            args,
            cwd=str(Path(__file__).resolve().parents[2]),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        threading.Thread(target=child.wait, daemon=True).start()
        while time.monotonic() < deadline:
            if probe_service(directory):
                return True
            time.sleep(0.05)
        return False
    except (OSError, ValueError, SingletonUnavailable):
        return False


def publish_reconnecting(runtime_dir, run_id, generation, observation, *,
                         idle_timeout=7200, startup_timeout=5, dashboard_port=None):
    """Return fixed service status or None; never infer a successful ACK.

    The caller owns stable run identity, generation and monotonic sequence.
    A missing registration is repaired with the same full snapshot. An
    ambiguous response may have committed: resubmit exactly that snapshot.
    Accepted/duplicate are registry-only acknowledgements, not sink proof.
    Explicit conflicts/rejections are returned without spawning or retrying.
    """
    encode_registration(run_id, generation, observation)
    if sys.platform != "linux":
        return None
    if (not _valid_timeout(idle_timeout, 0, 86400)
            or not _valid_timeout(startup_timeout, 0.1, 10)):
        return None
    status = publish_service(runtime_dir, run_id, generation, observation)
    if status == "not_registered":
        status = publish_service(runtime_dir, run_id, generation, observation,
                                 register=True)
    if status is not None:
        return status
    if not ensure_service(runtime_dir, idle_timeout=idle_timeout,
                          startup_timeout=startup_timeout, dashboard_port=dashboard_port):
        return None
    return publish_service(runtime_dir, run_id, generation, observation,
                           register=True)
