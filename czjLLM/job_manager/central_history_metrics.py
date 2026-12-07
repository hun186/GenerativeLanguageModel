"""CENTRAL-06D1: pure bounded pre-terminal numeric observation projection.

Trusted caller supplies an accepted terminal transition and received-at
monotonic timestamps from one registry generation. This module performs
no registry capture, storage, authentication, or final sink verification.
"""
import json
import math

from . import central_diagnostics as diagnostics
from . import central_quality_protocol as quality
from . import central_audit_performance as performance
from .central_quality_reader import validate_public
from .central_run_registry import RunObservation, _identifier, _count, _TERMINAL

MAX_METRIC_RECORD_BYTES = 4096
SCOPE = "pre_terminal_observed_not_final"


def _fields(value, fields):
    if type(value) is not dict or value.keys() != set(fields):
        raise ValueError("invalid history metric fields")


def _age_ms(received, terminal_at, limit):
    if (type(received) not in (int, float) or type(terminal_at) not in (int, float)
            or not math.isfinite(received) or not math.isfinite(terminal_at)):
        raise ValueError("invalid observation time")
    age = terminal_at - received
    if not 0 <= age < limit:
        raise ValueError("stale or future observation")
    return math.ceil(age * 1000)


def _sample(sample, terminal_at, limit):
    if type(sample) is not tuple or len(sample) != 2:
        raise ValueError("invalid observation sample")
    packet, received = sample
    return packet, _age_ms(received, terminal_at, limit)


def _validate(data):
    _fields(data, ("schema", "scope", "run_id", "terminal_state",
                   "terminal_sequence", "quality", "audit"))
    if (type(data["schema"]) is not int or data["schema"] != 1
            or data["scope"] != SCOPE
            or type(data["terminal_state"]) is not str
            or data["terminal_state"] not in _TERMINAL):
        raise ValueError("invalid metric scope")
    _identifier(data["run_id"])
    _count(data["terminal_sequence"])
    q = data["quality"]
    if q is not None:
        _fields(q, ("sequence", "age_ms", "observation"))
        _count(q["sequence"])
        if not 0 <= _count(q["age_ms"]) <= quality.MAX_AGE * 1000:
            raise ValueError("invalid quality age")
        validate_public(q["observation"])
        if (q["observation"]["status"] != "observed"
                or "repair_analysis" in q["observation"]):
            raise ValueError("invalid archived quality observation")
    audit = data["audit"]
    if audit is not None:
        _fields(audit, ("sequence", "age_ms", "calls", "failures", "performance"))
        _count(audit["sequence"])
        if not 0 <= _count(audit["age_ms"]) <= diagnostics.MAX_DIAGNOSTIC_AGE * 1000:
            raise ValueError("invalid audit age")
        diagnostics.DiagnosticObservation(
            audit["sequence"],
            audit=("observed", audit["calls"], audit["failures"], None, None),
            performance=(None if audit["performance"] is None else
                         performance.from_public(audit["performance"])),
        )


def decode_history_metrics(packet):
    """Strict bounded read; unknown observations remain None."""
    if type(packet) is not bytes or not 0 < len(packet) <= MAX_METRIC_RECORD_BYTES:
        return None
    try:
        data = json.loads(packet.decode("utf-8"), object_pairs_hook=diagnostics._unique)
        _validate(data)
        return data
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


def project_history_metrics(run_id, generation, terminal, terminal_at, *,
                            quality_sample=None, diagnostic_sample=None):
    """Use validated same-run/generation pre-terminal wire samples.

    Invalid, absent, future or stale samples become unknown independently.
    Numeric ages are conservatively rounded up to milliseconds. Independent
    observation sequences are not compared with the terminal heartbeat.
    Caller must establish the accepted transition/time; this is not an
    authentication receipt. No generation token, alias, raw text or path
    is returned. No quantile pooling or final-quality assertion.
    """
    try:
        _identifier(run_id)
        _identifier(generation)
        if (type(terminal) is not RunObservation or terminal.state not in _TERMINAL
                or type(terminal_at) not in (int, float) or not math.isfinite(terminal_at)):
            return None
    except (ValueError, TypeError, OverflowError):
        return None
    data = {"schema": 1, "scope": SCOPE, "run_id": run_id,
            "terminal_state": terminal.state, "terminal_sequence": terminal.sequence,
            "quality": None, "audit": None}
    try:
        packet, age = _sample(quality_sample, terminal_at, quality.MAX_AGE)
        rid, gen, sequence, observed = quality.decode_update(packet)
        if (rid, gen) == (run_id, generation) and observed["status"] == "observed":
            data["quality"] = {"sequence": sequence, "age_ms": age,
                               "observation": quality.methods_projection(observed)}
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        pass
    try:
        packet, age = _sample(diagnostic_sample, terminal_at, diagnostics.MAX_DIAGNOSTIC_AGE)
        rid, gen, observed = diagnostics.decode_update(packet)
        if ((rid, gen) == (run_id, generation) and observed.audit is not None
                and observed.audit[0] == "observed"):
            data["audit"] = {"sequence": observed.sequence, "age_ms": age,
                             "calls": observed.audit[1], "failures": observed.audit[2],
                             "performance": (None if observed.performance is None else
                                             performance.public(observed.performance))}
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        pass
    try:
        _validate(data)
        packet = json.dumps(data, ensure_ascii=True, allow_nan=False,
                            sort_keys=True, separators=(",", ":")).encode("ascii")
        return packet if len(packet) <= MAX_METRIC_RECORD_BYTES else None
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None

def aggregate_history_metrics(terminal_packet, metric_packets):
    """Aggregate one bounded selected terminal page, not all stored history.

    Exact Run ID, state and terminal sequence must match. Missing metric
    records are unknown; invalid/duplicate/unselected records reject the
    view. Return additive numerators/denominators and observation coverage,
    never average per-run quantiles or invent pooled distributions.
    """
    from .central_terminal_history import decode_terminal_history
    from .central_run_registry import DEFAULT_MAX_RUNS
    from .central_quality_reader import REPAIR_METHODS

    terminal = decode_terminal_history(terminal_packet)
    if (terminal is None or type(metric_packets) not in (tuple, list)
            or len(metric_packets) > DEFAULT_MAX_RUNS):
        return None
    selected = {row["run_id"]: row for row in terminal["records"]}
    observed = {}
    for packet in metric_packets:
        data = decode_history_metrics(packet)
        if data is None:
            return None
        rid = data["run_id"]
        row = selected.get(rid)
        if (row is None or rid in observed
                or data["terminal_state"] != row["state"]
                or data["terminal_sequence"] != row["sequence"]):
            return None
        observed[rid] = data
    result = {"schema": 1, "scope": "selected_terminal_page_pre_terminal_observed",
              "selected_runs": len(selected), "metric_record_runs": len(observed),
              "quality_runs": 0, "audit_runs": 0, "performance_runs": 0,
              "repair_method_runs": 0, "cache_runs": 0,
              "terminal_states": dict.fromkeys(sorted(_TERMINAL), 0),
              "quality_counts": None, "repair_methods": None,
              "repair_methods_covered_successes": None,
              "audit_counts": None, "cache_counts": None,
              "metric_coverage": {key: {"runs": 0, "samples": 0}
                                  for key in performance.METRICS}}
    for row in selected.values():
        result["terminal_states"][row["state"]] += 1

    def add_counts(section, counts):
        if result[section] is None:
            result[section] = dict.fromkeys(counts, 0)
        for key, value in counts.items():
            result[section][key] += value

    for data in observed.values():
        q = data["quality"]
        if q is not None:
            result["quality_runs"] += 1
            view = q["observation"]
            add_counts("quality_counts", view["counts"])
            if "repair_methods" in view:
                result["repair_method_runs"] += 1
                add_counts("repair_methods", {k: view["repair_methods"][k]
                                              for k in REPAIR_METHODS})
                result["repair_methods_covered_successes"] = (
                    (result["repair_methods_covered_successes"] or 0)
                    + view["counts"]["repair_succeeded"])
        audit = data["audit"]
        if audit is None:
            continue
        result["audit_runs"] += 1
        add_counts("audit_counts", {k: audit[k] for k in ("calls", "failures")})
        perf = audit["performance"]
        if perf is None:
            continue
        result["performance_runs"] += 1
        if perf["cache"] is not None:
            result["cache_runs"] += 1
            add_counts("cache_counts", perf["cache"])
        for key, value in perf["metrics"].items():
            if value is not None:
                result["metric_coverage"][key]["runs"] += 1
                result["metric_coverage"][key]["samples"] += value["count"]
    return result
