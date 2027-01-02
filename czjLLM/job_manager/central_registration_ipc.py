"""CENTRAL-02C1: bounded same-UID registration packet handler.

No listener or producer integration yet. One AF_UNIX SOCK_SEQPACKET
connection, one request and one reply, owned/closed by the caller.
"""
import hmac
import json
import os
import re
import socket
import struct
import sys

from czjLLM.job_manager.central_run_registry import RunObservation, _identifier
from czjLLM.job_manager.central_managed_config import CONFIG_REQUEST
from czjLLM.job_manager.central_snapshot import SNAPSHOT_REQUEST, encode_snapshot
from czjLLM.job_manager.central_diagnostics import (
    READ_PREFIX, WRITE_PREFIX, decode_read, decode_update, encode_reply,
)

from czjLLM.job_manager import central_audit_comparison as comparison
from czjLLM.job_manager import central_quality_protocol as quality
from czjLLM.job_manager import central_worker_activity as activity

MAX_PACKET_BYTES = 2048
IO_TIMEOUT = 0.5
SERVICE_READY = b"GLM-CENTRAL-SERVICE-1"
DASHBOARD_LINK_REQUEST = b"dashboard-link-v1"
DASHBOARD_STATUS_REQUEST = b"dashboard-status-v1"
BOUND_REGISTRATION_PREFIX = b"registry-publish-v1:"
BOUND_DETAIL_PREFIX = b"registry-detail-v1:"
_DETAIL_LIMITS = ((comparison.WRITE, comparison.MAX_COMPARISON_PACKET),
                  (activity.WRITE, activity.MAX_PACKET),
                  (quality.WRITE, quality.MAX_PACKET), (WRITE_PREFIX, MAX_PACKET_BYTES))
MAX_WIRE_PACKET = comparison.MAX_COMPARISON_PACKET + len(BOUND_DETAIL_PREFIX) + 65
_FIELDS = frozenset({"schema", "op", "run_id", "generation", "sequence",
                     "total", "scheduled", "completed", "state"})
_STATUSES = frozenset({"accepted", "not_registered", "capacity_exceeded",
                       "identity_conflict", "duplicate", "out_of_order",
                       "terminal", "counter_regression", "invalid_request",
                       "configuration_mismatch"})


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _decode(packet):
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_PACKET_BYTES:
        raise ValueError("invalid packet size")
    try:
        data = json.loads(packet.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(data) is not dict or data.keys() != _FIELDS:
            raise ValueError("invalid fields")
        if type(data["schema"]) is not int or data["schema"] != 1:
            raise ValueError("invalid schema")
        if data["op"] not in ("register", "update"):
            raise ValueError("invalid operation")
        run_id = _identifier(data["run_id"])
        generation = _identifier(data["generation"])
        obs = RunObservation(data["sequence"], data["total"], data["scheduled"],
                             data["completed"], data["state"])
        return run_id, generation, obs, data["op"] == "register"
    except (ValueError, TypeError, RecursionError):
        raise ValueError("invalid registration packet") from None


def encode_registration(run_id, generation, observation, *, register=False, expected_config=None):
    """Encode a full snapshot; no arbitrary objects or fields on the wire."""
    _identifier(run_id)
    _identifier(generation)
    if type(observation) is not RunObservation or type(register) is not bool:
        raise ValueError("invalid observation")
    data = {"schema": 1, "op": "register" if register else "update",
            "run_id": run_id, "generation": generation,
            "sequence": observation.sequence, "total": observation.total,
            "scheduled": observation.scheduled, "completed": observation.completed,
            "state": observation.state}
    packet = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if expected_config is not None:
        if type(expected_config) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_config):
            raise ValueError("invalid expected registry configuration")
        packet = BOUND_REGISTRATION_PREFIX + expected_config.encode("ascii") + b":" + packet
    if len(packet) > MAX_PACKET_BYTES:
        raise ValueError("invalid registration packet size")
    return packet


def apply_packet(registry, packet, *, history_admission=None):
    """Pure packet validation before registry mutation, fixed safe status."""
    try:
        run_id, generation, obs, register = _decode(packet)
    except ValueError:
        return "invalid_request"
    if history_admission is not None:
        return history_admission.publish(registry, run_id, generation, obs, register=register)
    return registry.publish(run_id, generation, obs, register=register)


def _detail_limit(packet):
    for prefix, limit in _DETAIL_LIMITS:
        if packet.startswith(prefix):
            return limit
    raise ValueError("unsupported detail update")


def bind_detail_update(packet, expected_config=None):
    if type(packet) is not bytes or not 0 < len(packet) <= _detail_limit(packet):
        raise ValueError("invalid detail packet")
    if expected_config is None:
        return packet
    if type(expected_config) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_config):
        raise ValueError("invalid expected registry configuration")
    return BOUND_DETAIL_PREFIX + expected_config.encode("ascii") + b":" + packet


def _apply_bound_detail(registry, packet, registry_config):
    prefix_len = len(BOUND_DETAIL_PREFIX)
    pin = packet[prefix_len:prefix_len+64]
    payload = packet[prefix_len+65:]
    if (not re.fullmatch(rb"[0-9a-f]{64}", pin)
            or packet[prefix_len+64:prefix_len+65] != b":"):
        return "invalid_request"
    try:
        if not 0 < len(payload) <= _detail_limit(payload):
            return "invalid_request"
        if (type(registry_config) is not str
                or not hmac.compare_digest(pin, registry_config.encode("ascii"))):
            return "configuration_mismatch"
        if payload.startswith(comparison.WRITE):
            return registry.publish_comparison(*comparison.decode_update(payload))
        if payload.startswith(activity.WRITE):
            return registry.publish_worker_activity(*activity.decode_update(payload))
        if payload.startswith(quality.WRITE):
            return registry.publish_quality(*quality.decode_update(payload))
        return registry.publish_diagnostic(*decode_update(payload))
    except ValueError:
        return "invalid_request"


def _apply_bound_registration(registry, packet, registry_config, *, history_admission=None):
    # Same packet and same daemon as mutation; never fall back on mismatch.
    prefix_len = len(BOUND_REGISTRATION_PREFIX)
    pin = packet[prefix_len:prefix_len+64]
    if (not re.fullmatch(rb"[0-9a-f]{64}", pin)
            or packet[prefix_len+64:prefix_len+65] != b":"):
        return "invalid_request"
    if (type(registry_config) is not str
            or not hmac.compare_digest(pin, registry_config.encode("ascii"))):
        return "configuration_mismatch"
    return apply_packet(registry, packet[prefix_len+65:], history_admission=history_admission)


def handle_registration(conn, registry, *, allow_readiness=False, allow_snapshot=False, dashboard_link=None, dashboard_status=None, registry_config=None, history_admission=None, require_bound=False):
    """One bounded request on a connected same-UID Linux Unix seqpacket.

    Return True only if a complete allowed reply was sent. Unauthorized peers receive
    no reply and cannot mutate the registry. Caller closes the connection.
    """
    if sys.platform != "linux":
        return False
    try:
        if (conn.family != socket.AF_UNIX
                or conn.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET):
            return False
        _, uid, _ = struct.unpack("3i", conn.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        if uid != os.geteuid():
            return False
        conn.settimeout(IO_TIMEOUT)
        packet, _, flags, _ = conn.recvmsg(MAX_WIRE_PACKET)
        if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            status = "invalid_request"
        elif packet.startswith(BOUND_DETAIL_PREFIX):
            status = _apply_bound_detail(registry, packet, registry_config)
        elif len(packet) > comparison.MAX_COMPARISON_PACKET:
            status = "invalid_request"
        elif packet.startswith(comparison.WRITE):
            if require_bound:
                status = "configuration_mismatch"
                reply = json.dumps({"schema": 1, "status": status}, separators=(",", ":")).encode("ascii")
                return conn.send(reply) == len(reply)
            try:
                run_id, generation, seq, data = comparison.decode_update(packet)
                status = registry.publish_comparison(run_id, generation, seq, data)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith(activity.WRITE):
            if require_bound:
                status = "configuration_mismatch"
                reply = json.dumps({"schema": 1, "status": status}, separators=(",", ":")).encode("ascii")
                return conn.send(reply) == len(reply)
            try:
                run_id, generation, sequence, data = activity.decode_update(packet)
                status = registry.publish_worker_activity(run_id, generation, sequence, data)
            except ValueError:
                status = "invalid_request"
        elif len(packet) > MAX_PACKET_BYTES:
            status = "invalid_request"
        elif packet.startswith(comparison.READ):
            try:
                reply = comparison.encode_reply(registry.comparison_snapshot(comparison.decode_read(packet)))
                return conn.send(reply) == len(reply)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith(activity.READ):
            try:
                reply = activity.encode_reply(registry.worker_activity_snapshot(activity.decode_read(packet)))
                return conn.send(reply) == len(reply)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith(quality.WRITE):
            if require_bound:
                status = "configuration_mismatch"
                reply = json.dumps({"schema": 1, "status": status}, separators=(",", ":")).encode("ascii")
                return conn.send(reply) == len(reply)
            try:
                run_id, generation, sequence, data = quality.decode_update(packet)
                status = registry.publish_quality(run_id, generation, sequence, data)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith((quality.READ, quality.READ_EXTENDED, quality.READ_ANALYSIS)):
            try:
                snapshot = registry.quality_snapshot(quality.decode_read(packet))
                if snapshot["quality"] is not None:
                    if packet.startswith(quality.READ):
                        snapshot = {**snapshot, "quality": quality.legacy_projection(snapshot["quality"])}
                    elif packet.startswith(quality.READ_EXTENDED):
                        snapshot = {**snapshot, "quality": quality.methods_projection(snapshot["quality"])}
                reply = quality.encode_reply(snapshot)
                return conn.send(reply) == len(reply)
            except ValueError:
                status = "invalid_request"
        elif allow_readiness and packet == b"ping":
            return conn.send(SERVICE_READY) == len(SERVICE_READY)
        elif packet == CONFIG_REQUEST and registry_config is not None:
            reply = registry_config.encode("ascii")
            return conn.send(reply) == len(reply)
        elif packet == DASHBOARD_LINK_REQUEST and dashboard_link is not None:
            link = dashboard_link() if callable(dashboard_link) else dashboard_link
            if link is None:
                return False
            reply = link.encode("ascii")
            return conn.send(reply) == len(reply)
        elif packet == DASHBOARD_STATUS_REQUEST and dashboard_status is not None:
            return conn.send(dashboard_status) == len(dashboard_status)
        elif allow_snapshot and packet == SNAPSHOT_REQUEST:
            reply = encode_snapshot(registry)
            return conn.send(reply) == len(reply)
        elif packet.startswith(WRITE_PREFIX):
            if require_bound:
                status = "configuration_mismatch"
                reply = json.dumps({"schema": 1, "status": status}, separators=(",", ":")).encode("ascii")
                return conn.send(reply) == len(reply)
            try:
                run_id, generation, obs = decode_update(packet)
                status = registry.publish_diagnostic(run_id, generation, obs)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith(READ_PREFIX):
            try:
                reply = encode_reply(registry.diagnostic_snapshot(decode_read(packet)))
                return conn.send(reply) == len(reply)
            except ValueError:
                status = "invalid_request"
        elif packet.startswith(BOUND_REGISTRATION_PREFIX):
            status = _apply_bound_registration(registry, packet, registry_config,
                                               history_admission=history_admission)
        else:
            status = ("configuration_mismatch" if require_bound else
                      apply_packet(registry, packet, history_admission=history_admission))
        if status not in _STATUSES:
            return False
        reply = json.dumps({"schema": 1, "status": status},
                           separators=(",", ":")).encode("ascii")
        return conn.send(reply) == len(reply)
    except (OSError, ValueError, struct.error):
        return False
