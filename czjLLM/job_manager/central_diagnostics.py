"""CENTRAL-04D1 bounded per-run document/worker coverage observation.

Numeric public projection only; no paths, raw identifiers or audit inference.
"""
from dataclasses import dataclass
import json
import math
import re

from czjLLM.job_manager.monitoring_core import MAX_COUNT
from czjLLM.job_manager import central_audit_performance as performance

DOC_FIELDS = ("all", "active", "errors", "matching", "omitted")
WORKER_FIELDS = ("count", "omitted", "running_rows_without_observations")
AUDIT_FIELDS = ("status", "calls", "failures", "scanned_bytes", "total_bytes")
AUDIT_MAX_BYTES = 512 * 1024 * 1024
AUDIT_MAX_ROWS = 200000
MAX_DIAGNOSTIC_AGE = 8
MAX_DIAGNOSTIC_PACKET = 2048
READ_PREFIX = b"diagnostics-v1:"
WRITE_PREFIX = b"diagnostics-update-v1:"
_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)


def _id(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("invalid run identity")
    return value


def _count(value):
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ValueError("invalid diagnostic count")
    return value


def _counts(value, fields):
    if value is None:
        return None
    if type(value) is not tuple or len(value) != len(fields):
        raise ValueError("invalid diagnostic fields")
    return tuple(_count(v) for v in value)


@dataclass(frozen=True)
class DiagnosticObservation:
    sequence: int
    documents: tuple | None = None
    workers: tuple | None = None
    audit: tuple | None = None
    performance: tuple | None = None

    def __post_init__(self):
        _count(self.sequence)
        _counts(self.documents, DOC_FIELDS)
        _counts(self.workers, WORKER_FIELDS)
        _validate_audit(self.audit)
        if self.performance is not None:
            if self.audit is None or self.audit[0] != "observed":
                raise ValueError("performance requires complete audit")
            performance.validate(self.performance, self.audit[1])
        if self.workers is not None and self.documents is None:
            raise ValueError("worker coverage requires document view")
        if self.documents is not None:
            all_rows, active, errors, matching, omitted = self.documents
            if max(active, errors, matching) > all_rows or omitted > matching:
                raise ValueError("invalid document coverage")
        if self.workers is not None:
            count, omitted, missing = self.workers
            if omitted > count or missing > self.documents[3] - self.documents[4]:
                raise ValueError("invalid worker coverage")

    def public(self):
        result = {"sequence": self.sequence,
                  "documents": dict(zip(DOC_FIELDS, self.documents)) if self.documents is not None else None,
                  "workers": dict(zip(WORKER_FIELDS, self.workers)) if self.workers is not None else None}
        if self.audit is not None:
            result["audit"] = dict(zip(AUDIT_FIELDS, self.audit))
        if self.performance is not None:
            result["performance"] = performance.public(self.performance)
        return result


def _validate_audit(value):
    if value is None:
        return
    if type(value) is not tuple or len(value) != len(AUDIT_FIELDS):
        raise ValueError("invalid audit fields")
    state, calls, failures, scanned, total = value
    if state == "observed":
        if (_count(failures) > _count(calls) or calls > AUDIT_MAX_ROWS
                or scanned is not None or total is not None):
            raise ValueError("invalid audit totals")
    elif state == "catching_up":
        if (calls is not None or failures is not None
                or _count(scanned) > _count(total) or total > AUDIT_MAX_BYTES):
            raise ValueError("invalid audit scan progress")
    elif state in ("waiting_for_audit", "unavailable_or_over_budget", "stale"):
        if any(v is not None for v in value[1:]):
            raise ValueError("unknown audit cannot carry totals")
    else:
        raise ValueError("invalid audit status")


def _from_public(data):
    required = {"sequence", "documents", "workers"}
    if type(data) is not dict or data.keys() not in (required, required | {"audit"}, required | {"audit", "performance"}):
        raise ValueError("invalid diagnostic fields")
    def unpack(value, fields):
        if value is None:
            return None
        if type(value) is not dict or value.keys() != set(fields):
            raise ValueError("invalid coverage fields")
        return tuple(value[key] for key in fields)
    audit = data.get("audit")
    if "audit" in data:
        if type(audit) is not dict or audit.keys() != set(AUDIT_FIELDS):
            raise ValueError("invalid audit fields")
        audit = tuple(audit[key] for key in AUDIT_FIELDS)
    metrics = performance.from_public(data["performance"]) if "performance" in data else None
    return DiagnosticObservation(data["sequence"], unpack(data["documents"], DOC_FIELDS),
                                 unpack(data["workers"], WORKER_FIELDS), audit, metrics)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _encode(data):
    packet = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(packet) > MAX_DIAGNOSTIC_PACKET:
        raise ValueError("diagnostic packet exceeds bound")
    return packet


def encode_update(run_id, generation, observation):
    _id(run_id)
    _id(generation)
    if type(observation) is not DiagnosticObservation:
        raise ValueError("invalid diagnostic observation")
    packet = WRITE_PREFIX + _encode({"schema": 1, "run_id": run_id, "generation": generation,
                                     "observation": observation.public()})
    if len(packet) > MAX_DIAGNOSTIC_PACKET:
        raise ValueError("diagnostic packet exceeds bound")
    return packet


def decode_update(packet):
    if (type(packet) is not bytes or len(packet) > MAX_DIAGNOSTIC_PACKET
            or not packet.startswith(WRITE_PREFIX)):
        raise ValueError("invalid diagnostic packet")
    try:
        data = json.loads(packet[len(WRITE_PREFIX):].decode("utf-8"), object_pairs_hook=_unique)
        if (type(data) is not dict or data.keys() != {"schema", "run_id", "generation", "observation"}
                or type(data["schema"]) is not int or data["schema"] != 1):
            raise ValueError("invalid diagnostic envelope")
        return _id(data["run_id"]), _id(data["generation"]), _from_public(data["observation"])
    except (ValueError, TypeError, RecursionError):
        raise ValueError("invalid diagnostic packet") from None


def encode_read(run_id):
    return READ_PREFIX + _id(run_id).encode("ascii")


def decode_read(packet):
    if type(packet) is not bytes or not packet.startswith(READ_PREFIX):
        raise ValueError("invalid diagnostic read")
    return _id(packet[len(READ_PREFIX):].decode("ascii"))


def encode_reply(reply):
    return _encode(reply)


def decode_reply(packet, run_id):
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_DIAGNOSTIC_PACKET:
        return None
    try:
        data = json.loads(packet.decode("utf-8"), object_pairs_hook=_unique)
        if (type(data) is not dict or data.keys() != {"schema", "run_id", "status", "age_seconds", "observation"}
                or type(data["schema"]) is not int or data["schema"] != 1
                or _id(data["run_id"]) != _id(run_id)):
            return None
        if data["status"] == "reported":
            age = data["age_seconds"]
            if type(age) not in (int, float) or not math.isfinite(age) or not 0 <= age <= MAX_DIAGNOSTIC_AGE:
                return None
            _from_public(data["observation"])
        elif data["status"] in ("not_observed", "unreported", "stale", "terminal", "lost_contact"):
            if data["age_seconds"] is not None or data["observation"] is not None:
                return None
        else:
            return None
        return data
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None
