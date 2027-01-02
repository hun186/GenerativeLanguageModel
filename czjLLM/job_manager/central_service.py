"""CENTRAL-02C2: internal local registry listener, not runtime-enabled.

One Linux same-UID socket, single-threaded admission and idle decision.
No TCP/HTTP, disk history, automatic startup, or production producer.
"""
import argparse
import errno
import json
import os
import re
from pathlib import Path
import socket
import sys

from czjLLM.job_manager.central_daemon_candidate import (
    _owner_directory, _owner_socket, _same_uid,
)
from czjLLM.job_manager.central_registration_ipc import (
    handle_registration, encode_registration, SERVICE_READY, _STATUSES,
    DASHBOARD_LINK_REQUEST, DASHBOARD_STATUS_REQUEST, bind_detail_update,
)
from czjLLM.job_manager.central_run_registry import RunRegistry
from czjLLM.job_manager.central_diagnostics import (
    encode_update, encode_read, decode_reply, MAX_DIAGNOSTIC_PACKET,
)
from czjLLM.job_manager.central_snapshot import (
    SNAPSHOT_REQUEST, MAX_SNAPSHOT_BYTES, decode_snapshot,
)
from czjLLM.job_manager.central_singleton import SingletonLease, SingletonUnavailable
from czjLLM.job_manager.web_monitor_tls import _valid_bind
from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS
from czjLLM.job_manager.central_managed_config import (
    CONFIG_REQUEST, validate_maintenance_policy,
)

from czjLLM.job_manager import central_audit_comparison as comparison
from czjLLM.job_manager import central_quality_protocol as quality
from czjLLM.job_manager import central_worker_activity as activity

SOCKET_NAME = "central-service.sock"


def _path(runtime_dir):
    directory = Path(runtime_dir)
    path = directory / SOCKET_NAME
    if (not directory.is_absolute() or ".." in directory.parts
            or len(os.fsencode(path)) > 100):
        raise SingletonUnavailable("invalid service socket path")
    return path


def _exchange(runtime_dir, packet, *, max_reply=512):
    if sys.platform != "linux":
        return None
    try:
        path = _path(runtime_dir)
        if not _owner_directory(path.parent) or not _owner_socket(path.lstat()):
            return None
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(1)
            client.connect(str(path))
            if not _same_uid(client):
                return None
            if client.send(packet) != len(packet):
                return None
            reply, _, flags, _ = client.recvmsg(max_reply)
            if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                return None
            return reply
    except (OSError, ValueError, SingletonUnavailable):
        return None


def probe_service(runtime_dir):
    return _exchange(runtime_dir, b"ping") == SERVICE_READY


def query_registry_config(runtime_dir):
    """Same-UID read-only discovery of the active managed Registry config."""
    reply = _exchange(runtime_dir, CONFIG_REQUEST, max_reply=64)
    if type(reply) is not bytes or not re.fullmatch(rb"[0-9a-f]{64}", reply):
        return None
    return reply.decode("ascii")


def query_service_snapshot(runtime_dir):
    """Read an existing service only; no launch, registration or idle refresh."""
    reply = _exchange(runtime_dir, SNAPSHOT_REQUEST, max_reply=MAX_SNAPSHOT_BYTES)
    return decode_snapshot(reply)


def _decode_dashboard_link(reply):
    """Accept legacy loopback HTTP or private IPv4 HTTPS discovery only."""
    if type(reply) is not bytes or len(reply) > 512:
        return None
    try:
        link = reply.decode("ascii")
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#([A-Za-z0-9_-]{43})", link)
        if match:
            return link if int(match.group(1)) <= 65535 else None
        match = re.fullmatch(r"https://([0-9.]{7,15})(?::([1-9][0-9]{0,4}))?/#([A-Za-z0-9_-]{43})", link)
        if match:
            host, port, _ = match.groups()
            if _valid_bind(host) and (port is None or 1 <= int(port) <= 65535):
                return link
        return None
    except (ValueError, UnicodeError):
        return None


def query_dashboard_link(runtime_dir):
    """Same-UID operator discovery; never starts a service or logs its link."""
    return _decode_dashboard_link(_exchange(runtime_dir, DASHBOARD_LINK_REQUEST))


def query_dashboard_status(runtime_dir):
    """Same-UID listener metadata without requesting the private link."""
    reply = _exchange(runtime_dir, DASHBOARD_STATUS_REQUEST, max_reply=32)
    if reply in (b"disabled", b"port_conflict", b"listener_failed"):
        return reply.decode("ascii"), None
    match = re.fullmatch(rb"(local|lan|mtls):([1-9][0-9]{0,4})", reply or b"")
    if match and int(match[2]) <= 65535:
        return match[1].decode("ascii"), int(match[2])
    return None


def publish_service(runtime_dir, run_id, generation, observation, *, register=False, expected_config=None):
    """Return a fixed registry status, or None for ambiguous/absent reply.

    Never treat a lost response as evidence of rejection or success. A
    producer must reconcile/retry the same full snapshot using its identity.
    """
    packet = encode_registration(run_id, generation, observation, register=register,
                                 expected_config=expected_config)
    return _status_reply(_exchange(runtime_dir, packet))


def publish_diagnostic(runtime_dir, run_id, generation, observation, *, expected_config=None):
    """Send a numeric diagnostic observation; no registration or startup."""
    return _status_reply(_exchange(runtime_dir, bind_detail_update(encode_update(run_id, generation, observation), expected_config)))


def query_diagnostic(runtime_dir, run_id):
    """Read one registered Run's fresh coverage or explicit status."""
    return decode_reply(_exchange(runtime_dir, encode_read(run_id),
                                  max_reply=MAX_DIAGNOSTIC_PACKET), run_id)


def publish_comparison(runtime_dir, run_id, generation, sequence, data, *, expected_config=None):
    return _status_reply(_exchange(runtime_dir, bind_detail_update(comparison.encode_update(run_id, generation, sequence, data), expected_config)))


def query_comparison(runtime_dir, run_id):
    return comparison.decode_reply(_exchange(runtime_dir, comparison.encode_read(run_id),
                              max_reply=comparison.MAX_COMPARISON_PACKET), run_id)


def publish_quality(runtime_dir, run_id, generation, sequence, data, *, expected_config=None):
    def send(value):
        return _status_reply(_exchange(runtime_dir, bind_detail_update(
            quality.encode_update(run_id, generation, sequence, value), expected_config)))
    status = send(data)
    # A legacy decoder rejects the extension before registry mutation. Never
    # retry on uncertain delivery or config mismatch; preserve the binding.
    if status == "invalid_request" and "repair_analysis" in data:
        status = send(quality.methods_projection(data))
    if status == "invalid_request" and "repair_methods" in data:
        status = send(quality.legacy_projection(data))
    return status


def query_quality(runtime_dir, run_id):
    reply = _exchange(runtime_dir, quality.encode_read(run_id, analysis=True),
                      max_reply=quality.MAX_PACKET)
    if _status_reply(reply) == "invalid_request":
        reply = _exchange(runtime_dir, quality.encode_read(run_id, extended=True), max_reply=quality.MAX_PACKET)
    if _status_reply(reply) == "invalid_request":
        reply = _exchange(runtime_dir, quality.encode_read(run_id), max_reply=quality.MAX_PACKET)
    return quality.decode_reply(reply, run_id)


def publish_worker_activity(runtime_dir, run_id, generation, sequence, data, *, expected_config=None):
    return _status_reply(_exchange(runtime_dir, bind_detail_update(activity.encode_update(run_id,generation,sequence,data), expected_config)))


def query_worker_activity(runtime_dir, run_id):
    return activity.decode_reply(_exchange(runtime_dir,activity.encode_read(run_id),
                                            max_reply=activity.MAX_PACKET),run_id)


def _status_reply(reply):
    if reply is None:
        return None
    try:
        data = json.loads(reply)
        if (type(data) is dict and data.keys() == {"schema", "status"}
                and type(data["schema"]) is int and data["schema"] == 1
                and isinstance(data["status"], str) and data["status"] in _STATUSES):
            return data["status"]
    except (ValueError, RecursionError):
        pass
    return None


def _remove_stale(path):
    try:
        old = path.lstat()
    except FileNotFoundError:
        return
    if not _owner_socket(old):
        raise SingletonUnavailable("unsafe service socket")
    # Only an owner socket with explicit ECONNREFUSED is considered stale.
    # A timeout, live unknown service, or other error is not unlink authority.
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(str(path))
        except OSError as exc:
            if exc.errno != errno.ECONNREFUSED:
                raise SingletonUnavailable("service socket unavailable") from None
        else:
            raise SingletonUnavailable("service socket already listening")
    current = path.lstat()
    if (not _owner_socket(current)
            or (current.st_dev, current.st_ino) != (old.st_dev, old.st_ino)):
        raise SingletonUnavailable("service socket changed")
    path.unlink()


def run_service(runtime_dir, *, idle_timeout=7200, heartbeat_timeout=20,
                dashboard_port=None, operator_registry=None, maintenance_days=None,
                maintenance_interval=3600, _history_fixture=None, history_config=None):
    """Hold singleton through cleanup; serialize admission vs idle closure.

    No other thread mutates the registry. A request not yet accepted when
    shutdown begins may lose its reply and must retry on a new generation.
    Lost contact never authorizes shutdown. Readiness is not activity.
    """
    validate_maintenance_policy(maintenance_days, maintenance_interval)
    if maintenance_days is not None and operator_registry is None:
        raise ValueError("maintenance requires explicit Registry HTTPS")
    path = _path(runtime_dir)
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS, lan_from_environment
    if operator_registry is not None:
        if (type(operator_registry) not in (OperatorRegistryTLS, LanMonitorTLS)
                or type(dashboard_port) is not int or not 0 <= dashboard_port <= 65535):
            raise ValueError("explicit registry HTTPS requires a dashboard port")
        if type(operator_registry) is LanMonitorTLS:
            if maintenance_days is not None:
                raise ValueError("LAN maintenance policy is not configurable here")
            lan_from_environment({"GLM_WEB_REMOTE":"lan", "GLM_WEB_HOST":operator_registry.host,
                                  "GLM_WEB_BIND":operator_registry.bind_host},
                                 path.parent, operator_registry.directory)
        runtime = path.parent.resolve()
        pki = Path(operator_registry.directory).resolve()
        if runtime == pki or runtime in pki.parents or pki in runtime.parents:
            raise ValueError("runtime and persistent PKI directories must be separate")
    from czjLLM.job_manager.central_history_config import (
        validate_history_location, managed_config_digest, prepare_history_store,
    )
    if history_config is not None:
        if _history_fixture is not None:
            raise ValueError("history config and fixture are mutually exclusive")
        validate_history_location(history_config, path.parent,
                                  None if operator_registry is None else operator_registry.directory)
        managed_config_digest(operator_registry, dashboard_port, history=history_config,
                              maintenance_days=maintenance_days, maintenance_interval=maintenance_interval)
    if _history_fixture is not None:
        from czjLLM.job_manager.central_history_fixture import DisposableHistorySession
        if type(_history_fixture) is not DisposableHistorySession or not _history_fixture.is_new:
            raise ValueError("invalid disposable history fixture")
    lease = SingletonLease.try_acquire(path.parent)
    if lease is None:
        return 2
    with lease:
        registry = RunRegistry(idle_timeout=idle_timeout,
                               heartbeat_timeout=heartbeat_timeout)
        _remove_stale(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(str(path))
            identity = path.lstat()
            dashboard = None
            dashboard_status = b"disabled"
            config_digest = None
            history_admission = None
            history_started = False
            history_health = None
            provision_result = None
            try:
                path.chmod(0o600)
                listener.listen(16)
                listener.settimeout(0.2)
                if history_config is not None:
                    from czjLLM.job_manager.central_history_fixture import DisposableHistorySession
                    # Only the runtime singleton owner may prepare the store.
                    # Storage refusal does not prevent live monitoring.
                    config_digest = managed_config_digest(operator_registry, dashboard_port,
                        history=history_config, maintenance_days=maintenance_days,
                        maintenance_interval=maintenance_interval)
                    result = prepare_history_store(history_config, path.parent,
                        pki_dir=None if operator_registry is None else operator_registry.directory)
                    provision_result = result
                    if result in ("created", "existing_v2"):
                        _history_fixture = DisposableHistorySession(history_config.directory,
                                                                    enable_queries=True)
                if _history_fixture is not None:
                    history_admission = _history_fixture.start(
                        registry, path.parent,
                        None if operator_registry is None else operator_registry.directory)
                    history_started = True
                if history_config is not None:
                    from czjLLM.job_manager.central_history_health import HistoryHealth
                    history_health = HistoryHealth(provision_result, _history_fixture)
                if dashboard_port is not None:
                    from czjLLM.job_manager.central_dashboard import DashboardServer
                    try:
                        dashboard = DashboardServer(path.parent, dashboard_port,
                                                    snapshot_provider=registry.snapshot,
                                                    diagnostic_provider=registry.diagnostic_snapshot,
                                                    comparison_provider=registry.comparison_snapshot,
                                                    quality_provider=registry.quality_snapshot,
                                                    worker_activity_provider=registry.worker_activity_snapshot,
                                                    operator_registry=(operator_registry if type(operator_registry) is not LanMonitorTLS else None),
                                                    tls=(operator_registry if type(operator_registry) is LanMonitorTLS else None),
                                                    maintenance_days=maintenance_days,
                                                    maintenance_interval=maintenance_interval,
                                                    _history_writer=(_history_fixture.dashboard_writer()
                                                                     if history_started else None),
                                                    _history_health=history_health)
                        dashboard.start_managed()
                        mode = ("local" if operator_registry is None else
                                "lan" if type(operator_registry) is LanMonitorTLS else "mtls")
                        dashboard_status = f"{mode}:{dashboard.server_port}".encode("ascii")
                        if operator_registry is not None:
                            config_digest = managed_config_digest(operator_registry, dashboard_port, history=history_config,
                                maintenance_days=maintenance_days, maintenance_interval=maintenance_interval)
                    except (OSError, ValueError, RuntimeError) as exc:
                        if dashboard is not None:
                            dashboard.close_managed()
                        dashboard = None
                        dashboard_status = (b"port_conflict" if getattr(exc, "errno", None) == errno.EADDRINUSE
                                            else b"listener_failed")
                        if operator_registry is not None:
                            return 3
                        if history_config is not None and history_started:
                            _history_fixture.finish()
                            history_admission = None
                            history_started = False
                while not registry.shutdown_eligible():
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        handle_registration(conn, registry, allow_readiness=True, allow_snapshot=True,
                                            dashboard_link=(lambda: dashboard.available_operator_url
                                                            if dashboard is not None else None),
                                            dashboard_status=dashboard_status,
                                            registry_config=config_digest,
                                            history_admission=history_admission,
                                            require_bound=history_config is not None)
                return 0
            finally:
                try:
                    if dashboard is not None:
                        dashboard.close_managed()
                finally:
                    if history_started:
                        _history_fixture.finish()
                try:
                    current = path.lstat()
                    if (_owner_socket(current)
                            and (current.st_dev, current.st_ino)
                            == (identity.st_dev, identity.st_ino)):
                        path.unlink()
                except FileNotFoundError:
                    pass


def main():
    parser = argparse.ArgumentParser(description="Internal local central registry service")
    parser.add_argument("runtime_dir")
    parser.add_argument("--idle-timeout", type=float, default=7200)
    parser.add_argument("--heartbeat-timeout", type=float, default=20)
    parser.add_argument("--dashboard-port", type=int, default=None)
    parser.add_argument("--history-dir")
    parser.add_argument("--lan-pki-dir")
    parser.add_argument("--lan-host")
    parser.add_argument("--lan-bind")
    parser.add_argument("--operator-pki-dir")
    parser.add_argument("--operator-host")
    parser.add_argument("--expected-server-ca-sha256")
    parser.add_argument("--expected-client-ca-sha256")
    parser.add_argument("--maintenance-days", type=int)
    parser.add_argument("--maintenance-interval", type=int, default=3600)
    args = parser.parse_args()
    registry_args = (args.operator_pki_dir, args.operator_host,
                     args.expected_server_ca_sha256, args.expected_client_ca_sha256)
    if any(value is not None for value in registry_args) and (
            args.dashboard_port is None or not all(value is not None for value in registry_args)):
        parser.error("registry HTTPS requires a dashboard port, PKI directory, host and both pins")
    lan_args = (args.lan_pki_dir, args.lan_host)
    if args.lan_bind is not None and not all(lan_args):
        parser.error("--lan-bind requires explicit LAN HTTPS")
    if any(v is not None for v in lan_args) and (not all(lan_args) or args.dashboard_port is None
            or any(v is not None for v in registry_args)):
        parser.error("LAN HTTPS requires host, PKI directory and port, without mTLS settings")
    if args.maintenance_days is not None and args.operator_pki_dir is None:
        parser.error("maintenance requires explicit Registry HTTPS")
    from czjLLM.job_manager.central_pki import PKIUnavailable
    try:
        operator_registry = None
        if args.lan_pki_dir is not None:
            from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
            operator_registry = LanMonitorTLS(args.lan_host, Path(args.lan_pki_dir), args.lan_bind)
        elif args.operator_pki_dir is not None:
            operator_registry = OperatorRegistryTLS(*registry_args)
        history_config = None
        if args.history_dir is not None:
            from czjLLM.job_manager.central_history_config import ManagedHistoryConfig
            history_config = ManagedHistoryConfig(args.history_dir)
        return run_service(args.runtime_dir, idle_timeout=args.idle_timeout,
                           heartbeat_timeout=args.heartbeat_timeout, dashboard_port=args.dashboard_port,
                           operator_registry=operator_registry, maintenance_days=args.maintenance_days,
                           maintenance_interval=args.maintenance_interval,
                           history_config=history_config)
    except (OSError, ValueError, SingletonUnavailable, OverflowError, PKIUnavailable):
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
