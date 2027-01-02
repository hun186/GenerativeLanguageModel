"""CENTRAL-03A1: explicit caller-driven Linux service launch and reconnect.

Call from a monitoring worker, never the computation thread. This slice is
not wired into the production GLM entry point.
"""
import hmac
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from czjLLM.job_manager.central_registration_ipc import encode_registration
from czjLLM.job_manager.central_service import (
    _path, probe_service, publish_service, query_dashboard_status, query_registry_config,
)
from czjLLM.job_manager.central_managed_config import validate_maintenance_policy
from czjLLM.job_manager.central_history_config import managed_config_digest, validate_history_location
from czjLLM.job_manager.central_pki import PKIUnavailable
from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
from czjLLM.job_manager.central_singleton import SingletonUnavailable


def _valid_timeout(value, minimum, maximum):
    return (type(value) in (int, float) and math.isfinite(value)
            and minimum <= value <= maximum)


def ensure_service(runtime_dir, *, idle_timeout=7200, startup_timeout=5,
                   dashboard_port=None, operator_registry=None,
                   maintenance_days=None, maintenance_interval=3600, history_config=None,
                   startup_receipt=None):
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
        validate_maintenance_policy(maintenance_days, maintenance_interval)
        if maintenance_days is not None and operator_registry is None:
            return False
        directory = _path(runtime_dir).parent
        if history_config is not None:
            validate_history_location(history_config, directory,
                None if operator_registry is None else operator_registry.directory)
        expected = managed_config_digest(operator_registry, dashboard_port, history=history_config,
                    maintenance_days=maintenance_days, maintenance_interval=maintenance_interval)
        def ready():
            if expected is None:
                return probe_service(directory)
            actual = query_registry_config(directory)
            return actual is not None and hmac.compare_digest(actual, expected)
        if ready():
            if startup_receipt is not None:
                startup_receipt.setdefault("admission", "reused")
            return True
        if expected is not None and probe_service(directory):
            # An existing mismatched/legacy daemon must not be killed,
            # reconfigured, or mistaken for the requested HTTPS mode.
            return ready()
        deadline = time.monotonic() + startup_timeout
        args = [sys.executable, "-m", "czjLLM.job_manager.central_service",
                str(directory), "--idle-timeout", str(idle_timeout)]
        if type(dashboard_port) is int and 0 <= dashboard_port <= 65535:
            args.extend(("--dashboard-port", str(dashboard_port)))
        if type(operator_registry) is LanMonitorTLS:
            args.extend(("--lan-pki-dir", str(operator_registry.directory),
                         "--lan-host", operator_registry.host))
            if operator_registry.bind_host != operator_registry.host:
                args.extend(("--lan-bind", operator_registry.bind_host))
        elif operator_registry is not None:
            args.extend(("--operator-pki-dir", str(operator_registry.directory),
                         "--operator-host", operator_registry.host,
                         "--expected-server-ca-sha256", operator_registry.server_pin,
                         "--expected-client-ca-sha256", operator_registry.client_pin))
            if maintenance_days is not None:
                args.extend(("--maintenance-days", str(maintenance_days),
                             "--maintenance-interval", str(maintenance_interval)))
        if history_config is not None:
            args.extend(("--history-dir", str(history_config.directory)))
        child = subprocess.Popen(
            args,
            cwd=str(Path(__file__).resolve().parents[2]),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        if startup_receipt is not None:
            startup_receipt["admission"] = "launch_requested"
        threading.Thread(target=child.wait, daemon=True).start()
        while time.monotonic() < deadline:
            if ready():
                return True
            if expected is not None and probe_service(directory):
                return ready()
            time.sleep(0.05)
        return False
    except (OSError, ValueError, SingletonUnavailable, PKIUnavailable):
        return False


def publish_reconnecting(runtime_dir, run_id, generation, observation, *,
                         idle_timeout=7200, startup_timeout=5, dashboard_port=None,
                         operator_registry=None, maintenance_days=None,
                         maintenance_interval=3600, history_config=None, startup_receipt=None):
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
    try:
        validate_maintenance_policy(maintenance_days, maintenance_interval)
    except ValueError:
        return None
    if maintenance_days is not None and operator_registry is None:
        return None
    policy = ({"maintenance_days": maintenance_days, "maintenance_interval": maintenance_interval}
              if maintenance_days is not None else {})
    bound = {}
    if history_config is not None:
        policy["history_config"] = history_config
    if startup_receipt is not None:
        policy["startup_receipt"] = startup_receipt
    if operator_registry is not None or history_config is not None:
        try:
            bound["expected_config"] = managed_config_digest(
                operator_registry, dashboard_port, history=history_config,
                maintenance_days=maintenance_days, maintenance_interval=maintenance_interval)
        except ValueError:
            return None
    if (operator_registry is not None or history_config is not None) and not ensure_service(
            runtime_dir, idle_timeout=idle_timeout, startup_timeout=startup_timeout,
            dashboard_port=dashboard_port, operator_registry=operator_registry, **policy):
        return None
    if startup_receipt is not None and operator_registry is None and history_config is None and dashboard_port:
        listener = query_dashboard_status(runtime_dir)
        if listener is not None and listener[1] is not None and listener != ("local", dashboard_port):
            return "configuration_mismatch"
    status = publish_service(runtime_dir, run_id, generation, observation, **bound)
    if status == "not_registered":
        status = publish_service(runtime_dir, run_id, generation, observation,
                                 register=True, **bound)
    if status is not None:
        if startup_receipt is not None:
            startup_receipt.setdefault("admission", "reused")
        return status
    if not ensure_service(runtime_dir, idle_timeout=idle_timeout,
                          startup_timeout=startup_timeout, dashboard_port=dashboard_port,
                          operator_registry=operator_registry, **policy):
        return None
    return publish_service(runtime_dir, run_id, generation, observation,
                           register=True, **bound)
