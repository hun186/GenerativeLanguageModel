"""Bounded, read-only central registry snapshot contract (CENTRAL-04A)."""
import json
import math

from czjLLM.job_manager.central_run_registry import (
    DEFAULT_MAX_RUNS, _count, _identifier,
)

SNAPSHOT_REQUEST = b"snapshot-v1"
MAX_SNAPSHOT_BYTES = 128 * 1024
STATES = frozenset({"running", "lost_contact", "completed", "failed",
                    "cancelled", "interrupted"})
_FIELDS = {"schema", "scope", "runs", "counts", "capacity",
           "idle_seconds", "shutdown_eligible"}
_ROW_FIELDS = {"run_id", "state", "sequence", "total", "scheduled",
               "completed", "observation_age_seconds", "sink_readback_verified"}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate snapshot field")
        result[key] = value
    return result


def _age(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid snapshot age")


def decode_snapshot(packet):
    """Return a validated complete snapshot or None, never guessed empty data."""
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_SNAPSHOT_BYTES:
        return None
    try:
        data = json.loads(packet.decode("utf-8"), object_pairs_hook=_unique)
        if (type(data) is not dict or data.keys() != _FIELDS
                or type(data["schema"]) is not int or data["schema"] != 1
                or data["scope"] != "one_monitor_generation"
                or type(data["capacity"]) is not int
                or not 1 <= data["capacity"] <= DEFAULT_MAX_RUNS
                or type(data["shutdown_eligible"]) is not bool
                or type(data["runs"]) is not list
                or len(data["runs"]) > data["capacity"]
                or type(data["counts"]) is not dict
                or data["counts"].keys() != STATES):
            return None
        if data["idle_seconds"] is not None:
            _age(data["idle_seconds"])
        counts = dict.fromkeys(STATES, 0)
        ids = set()
        for row in data["runs"]:
            if (type(row) is not dict or row.keys() != _ROW_FIELDS
                    or not isinstance(row["state"], str)
                    or row["state"] not in STATES
                    or row["sink_readback_verified"] is not False):
                return None
            rid = _identifier(row["run_id"])
            if rid in ids:
                return None
            ids.add(rid)
            for key in ("sequence", "total", "scheduled", "completed"):
                _count(row[key])
            _age(row["observation_age_seconds"])
            counts[row["state"]] += 1
        for key, count in data["counts"].items():
            if type(count) is not int or count != counts[key]:
                return None
        active = counts["running"] + counts["lost_contact"]
        if ((active > 0) != (data["idle_seconds"] is None)
                or (data["shutdown_eligible"] and active)):
            return None
        return data
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None


def encode_snapshot(registry):
    packet = json.dumps(registry.snapshot(), ensure_ascii=True,
                        allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(packet) > MAX_SNAPSHOT_BYTES:
        raise ValueError("snapshot exceeds bound")
    return packet
