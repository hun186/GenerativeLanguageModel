"""CENTRAL-04D5A: read one producer-selected Quality stream; public counts only.

No worker/sink control, no payload, no HTTP access to a path. All counters are
suppressed unless the entire observed stream has a complete verified view.
"""
from czjLLM.utilities.processing_quality import (
    QualityCapacityExceeded, quality_event_path, RUN_INCIDENT_CODES,
)
from czjLLM.utilities.processing_quality_run_reader import QualityRunTailReader
from .central_repair_analysis import project_analysis, validate_analysis

MAX_QUALITY_BYTES = 64 * 1024 * 1024
MAX_EVENTS = QualityRunTailReader.DEFAULT_MAX_EVENTS
COUNTS = (
    "events", "slice_validation_attempts", "slice_initial_invalid",
    "repair_attempts", "repair_succeeded", "repair_analysis_count",
    "documents_decided", "documents_schema_pending", "documents_writeback_confirmed",
    "consumer_orchestration_failure_events", "row_merger_retryable_failure_events",
    "producer_operational_failure_events", "stage_orchestration_failure_events",
    "worker_phase_failure_events", "queue_recovered_events", "queue_operator_required_events",
)
INCIDENT_CODES = tuple(sorted(set().union(
    *(codes for event, codes in RUN_INCIDENT_CODES.items() if event != "queue_recovery")
)))
REPAIR_METHODS = ("RULE_BASED", "LLM_BASED", "UNMARKED")
STATUSES = ("observed", "not_initialized", "incomplete_tail", "degraded_corrupt_lines",
            "unsealed_legacy", "capacity_exceeded", "unverified", "stale")


def unknown(status):
    if status not in STATUSES or status == "observed":
        status = "unverified"
    return {"status": status, "counts": None, "incidents": None}


def _count(value):
    if type(value) is not int or not 0 <= value <= MAX_EVENTS:
        raise ValueError("invalid quality event count")
    return value


def validate_public(data):
    base_keys = {"status", "counts", "incidents"}
    if (type(data) is not dict or not base_keys.issubset(data)
            or set(data) - base_keys - {"repair_methods", "repair_analysis"}):
        raise ValueError("invalid quality projection")
    status, counts, incidents = data["status"], data["counts"], data["incidents"]
    if status not in STATUSES:
        raise ValueError("invalid quality status")
    if status != "observed":
        if counts is not None or incidents is not None or set(data) != base_keys:
            raise ValueError("unknown quality cannot carry counts")
        return
    if type(counts) is not dict or counts.keys() != set(COUNTS):
        raise ValueError("invalid quality counts")
    if type(incidents) is not dict or incidents.keys() != set(INCIDENT_CODES):
        raise ValueError("invalid incident counts")
    for value in (*counts.values(), *incidents.values()):
        _count(value)
        if value > counts["events"]:
            raise ValueError("count exceeds event coverage")
    if (counts["slice_initial_invalid"] > counts["slice_validation_attempts"]
            or counts["repair_succeeded"] > counts["repair_attempts"]
            or counts["repair_analysis_count"] > counts["repair_succeeded"]
            or counts["documents_schema_pending"] + counts["documents_writeback_confirmed"] != counts["documents_decided"]):
        raise ValueError("invalid quality denominator")
    if "repair_methods" in data:
        methods = data["repair_methods"]
        if type(methods) is not dict or set(methods) != set(REPAIR_METHODS):
            raise ValueError("invalid repair method counts")
        if sum(_count(methods[key]) for key in REPAIR_METHODS) != counts["repair_succeeded"]:
            raise ValueError("inconsistent repair method coverage")
    if "repair_analysis" in data:
        validate_analysis(data["repair_analysis"], counts["repair_analysis_count"])
    for event, codes in RUN_INCIDENT_CODES.items():
        if event != "queue_recovery":
            if sum(incidents[code] for code in codes) != counts[event + "_events"]:
                raise ValueError("incident coverage mismatch")
    # Distinct document decisions are a lower bound on their event counts.
    minimum = (counts["slice_validation_attempts"] + counts["repair_attempts"]
               + counts["documents_decided"] + sum(incidents.values())
               + counts["queue_recovered_events"] + counts["queue_operator_required_events"])
    if minimum > counts["events"]:
        raise ValueError("inconsistent quality event coverage")


def project(stats):
    if type(stats) is not dict:
        return unknown("unverified")
    status = stats.get("quality_stream_status")
    if status != "observed":
        return unknown(status)
    try:
        codes = stats["error_codes"]
        if type(codes) is not dict:
            return unknown("unverified")
        data = {"status": "observed",
                "counts": {key: stats[key] for key in COUNTS},
                "incidents": {key: codes.get(key, 0) for key in INCIDENT_CODES}}
        if "repair_success_methods" in stats:
            methods = stats["repair_success_methods"]
            if type(methods) is not dict or not set(methods).issubset(REPAIR_METHODS):
                return unknown("unverified")
            data["repair_methods"] = {key: methods.get(key, 0) for key in REPAIR_METHODS}
        analysis = project_analysis(stats)
        if analysis is not None:
            data["repair_analysis"] = analysis
        validate_public(data)
        return data
    except (KeyError, ValueError, TypeError):
        return unknown("unverified")


class CentralQualityReader:
    """Reuse archive-aware reader with central-only strict byte/IO limits."""

    def __init__(self, audit_path, *, max_stream_bytes=MAX_QUALITY_BYTES):
        path = quality_event_path(str(audit_path) if audit_path else "")
        self._reader = QualityRunTailReader(
            str(path) if path is not None else "",
            strict_stream_bytes=max_stream_bytes, include_queue_recovery=True)

    def read(self):
        try:
            _, stats = self._reader.poll()
            return project(stats)
        except QualityCapacityExceeded:
            return unknown("capacity_exceeded")
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            return unknown("unverified")
