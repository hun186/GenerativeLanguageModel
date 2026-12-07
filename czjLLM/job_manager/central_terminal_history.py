"""CENTRAL-06A: minimal terminal history record contract, with no storage I/O."""
import json

from czjLLM.job_manager.central_run_registry import DEFAULT_MAX_RUNS, RunObservation, _count, _identifier
from czjLLM.job_manager.central_snapshot import decode_snapshot, MAX_SNAPSHOT_BYTES, _unique

SCHEMA = 1
SCOPE = "explicit_terminal_observations"
MAX_HISTORY_BATCH_BYTES = MAX_SNAPSHOT_BYTES
TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "interrupted"})
_FIELDS = ("run_id", "state", "sequence", "total", "scheduled", "completed",
           "sink_readback_verified")


def _validate(data):
    if (type(data) is not dict or set(data) != {"schema", "scope", "records"}
            or type(data["schema"]) is not int or data["schema"] != SCHEMA
            or data["scope"] != SCOPE or type(data["records"]) is not list
            or len(data["records"]) > DEFAULT_MAX_RUNS):
        raise ValueError("invalid terminal history envelope")
    previous = None
    for row in data["records"]:
        if (type(row) is not dict or set(row) != set(_FIELDS)
                or type(row["state"]) is not str or row["state"] not in TERMINAL_STATES
                or row["sink_readback_verified"] is not False):
            raise ValueError("invalid terminal history row")
        run_id = _identifier(row["run_id"])
        if previous is not None and run_id <= previous:
            raise ValueError("duplicate or unordered terminal history identity")
        previous = run_id
        for key in ("sequence", "total", "scheduled", "completed"):
            _count(row[key])


def decode_terminal_history(packet):
    """Return a strict bounded archive projection, or None if invalid."""
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_HISTORY_BATCH_BYTES:
        return None
    try:
        data = json.loads(packet.decode("utf-8"), object_pairs_hook=_unique)
        _validate(data)
        return data
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None


def project_terminal_history(snapshot_packet):
    """Derive records from one validated registry snapshot; no durable claim.

    Lost-contact and running observations never become terminal records, even
    if counters look complete. No generation token, timing guess, quality
    details or source identifiers are retained. An empty valid batch is
    distinct from a failed/unknown snapshot. Sorted records are deterministic.
    """
    snapshot = decode_snapshot(snapshot_packet)
    if snapshot is None:
        return None
    rows = [{key: row[key] for key in _FIELDS}
            for row in snapshot["runs"] if row["state"] in TERMINAL_STATES]
    rows.sort(key=lambda row: row["run_id"])
    data = {"schema": SCHEMA, "scope": SCOPE, "records": rows}
    _validate(data)
    packet = json.dumps(data, ensure_ascii=True, allow_nan=False,
                        separators=(",", ":"), sort_keys=True).encode("ascii")
    if len(packet) > MAX_HISTORY_BATCH_BYTES:
        raise ValueError("terminal history batch exceeds budget")
    return packet


def project_terminal_observation(run_id, observation):
    """Encode one explicit terminal observation; caller proves acceptance.

    No registry-wide snapshot or inferred lost-contact transition. The
    caller owns provenance; this is not a durable or authenticated receipt.
    """
    _identifier(run_id)
    if type(observation) is not RunObservation or observation.state not in TERMINAL_STATES:
        raise ValueError("explicit terminal observation required")
    row = {"run_id": run_id, "state": observation.state,
           "sequence": observation.sequence, "total": observation.total,
           "scheduled": observation.scheduled, "completed": observation.completed,
           "sink_readback_verified": False}
    data = {"schema": SCHEMA, "scope": SCOPE, "records": [row]}
    _validate(data)
    return json.dumps(data, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":"), sort_keys=True).encode("ascii")
