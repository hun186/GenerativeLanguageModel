"""Bounded independent per-Run Quality observation wire contract."""
import json
import math

from czjLLM.job_manager.central_diagnostics import _id, _count, _unique
from czjLLM.job_manager.central_quality_reader import validate_public

MAX_PACKET = 2048
MAX_AGE = 8
WRITE = b"quality-update-v1:"
READ = b"quality-v1:"
READ_EXTENDED = b"quality-v2:"
READ_ANALYSIS = b"quality-v3:"


def methods_projection(data):
    """Preserve v2 method extension, remove only v3 analysis."""
    validate_public(data)
    return {key: value for key, value in data.items() if key != "repair_analysis"}


def legacy_projection(data):
    """Remove only the optional validated extension for legacy peers."""
    validate_public(data)
    return {key: data[key] for key in ("status", "counts", "incidents")}


def _encode(data, prefix=b""):
    packet = prefix + json.dumps(data, ensure_ascii=True, allow_nan=False,
                                  separators=(",", ":"), sort_keys=True).encode("ascii")
    if len(packet) > MAX_PACKET:
        raise ValueError("quality packet exceeds budget")
    return packet


def _decode(packet, prefix=b""):
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_PACKET or not packet.startswith(prefix):
        raise ValueError("invalid quality packet")
    return json.loads(packet[len(prefix):].decode("utf-8"), object_pairs_hook=_unique)


def _schema(data, keys):
    if type(data) is not dict or data.keys() != set(keys) or type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("invalid quality envelope")


def encode_update(run_id, generation, sequence, data):
    validate_public(data)
    return _encode({"schema":1,"run_id":_id(run_id),"generation":_id(generation),
                    "sequence":_count(sequence),"quality":data}, WRITE)


def decode_update(packet):
    try:
        data = _decode(packet, WRITE)
        _schema(data, ("schema","run_id","generation","sequence","quality"))
        validate_public(data["quality"])
        return _id(data["run_id"]), _id(data["generation"]), _count(data["sequence"]), data["quality"]
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("invalid quality update") from None


def encode_read(run_id, *, extended=False, analysis=False):
    prefix = READ_ANALYSIS if analysis else READ_EXTENDED if extended else READ
    return prefix + _id(run_id).encode("ascii")


def decode_read(packet):
    if type(packet) is not bytes:
        raise ValueError("invalid quality query")
    for prefix in (READ, READ_EXTENDED, READ_ANALYSIS):
        if packet.startswith(prefix):
            return _id(packet[len(prefix):].decode("ascii"))
    raise ValueError("invalid quality query")


def _validate_reply(data, run_id):
    _schema(data, ("schema","run_id","status","sequence","age_seconds","quality"))
    if _id(data["run_id"]) != _id(run_id):
        raise ValueError("wrong quality identity")
    if data["status"] == "reported":
        _count(data["sequence"])
        age = data["age_seconds"]
        if type(age) not in (int,float) or not math.isfinite(age) or not 0 <= age <= MAX_AGE:
            raise ValueError("invalid quality age")
        validate_public(data["quality"])
    elif data["status"] in ("not_observed","unreported","stale","terminal","lost_contact"):
        if any(data[k] is not None for k in ("sequence","age_seconds","quality")):
            raise ValueError("unknown quality cannot carry observation")
    else:
        raise ValueError("invalid quality status")


def encode_reply(data):
    _validate_reply(data, data["run_id"])
    return _encode(data)


def decode_reply(packet, run_id):
    try:
        data = _decode(packet)
        _validate_reply(data, run_id)
        return data
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None
