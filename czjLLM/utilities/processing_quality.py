# -*- coding: utf-8 -*-
"""Run-scoped, non-payload quality events for LLM/Row Merger observability.

Counters are intentionally separated by *slice attempts* and distinct document
IDs.  A repaired JSON response is not counted as a failed document.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime, timezone
import hashlib
import json
import os
import stat as stat_module
from pathlib import Path
import threading
from uuid import UUID, uuid4

from czjLLM.utilities.json_repair_analysis import validate_repair_detail
from czjLLM.utilities.quality_slice_lineage import quality_slice_location_hints

_WRITE_LOCK = threading.Lock()
_KNOWN_EVENTS = {
    "slice_json_validation", "slice_json_repair",
    "document_schema_rejected", "document_writeback_confirmed",
}
_EVENT_CODES = {
    "slice_json_validation": {"JSON_VALID", "JSON_SYNTAX_INVALID"},
    "slice_json_repair": {"JSON_REPAIR_SUCCEEDED", "JSON_REPAIR_FAILED"},
    "document_schema_rejected": {
        "SCHEMA_MISSING_FIELD", "SCHEMA_TIME_PRECISION",
        "SCHEMA_EVENT_REFERENCE", "SCHEMA_OTHER",
    },
    "document_writeback_confirmed": {"WRITEBACK_CONFIRMED"},
    "consumer_orchestration_failure": {
        "CONSUMER_ROUND_TIMEOUT", "CONSUMER_ROUND_EXCEPTION",
        "CONSUMER_TERMINATED",
    },
    "row_merger_retryable_failure": {
        "ROW_MERGER_PREPARE_RETRY", "ROW_MERGER_WRITEBACK_RETRY",
    },
    "producer_operational_failure": {
        "PRODUCER_SCHEDULE_EXCEPTION", "PRODUCER_BACKPRESSURE_EXCEPTION",
        "PRODUCER_FUTURE_EXCEPTION",
    },
    "stage_orchestration_failure": {
        "STAGE_PREPARE_EXCEPTION", "STAGE_RUNNER_EXCEPTION",
    },
    "queue_recovery": {"VERIFIED_EXISTING_TODO", "OPERATOR_ACTION_REQUIRED"},
    "worker_phase_failure": {
        "WORKER_PRECALL_EXCEPTION", "WORKER_LLM_CALL_EXCEPTION",
        "WORKER_RESPONSE_EXCEPTION", "WORKER_PERSIST_EXCEPTION",
        "WORKER_LLM_TIMEOUT_EXCEPTION", "WORKER_LLM_CONNECTION_EXCEPTION",
        "WORKER_LLM_RATE_LIMIT_EXCEPTION",
        "WORKER_LLM_HTTP_SERVER_EXCEPTION", "WORKER_LLM_HTTP_CLIENT_EXCEPTION",
        "WORKER_LLM_RESPONSE_VALIDATION_EXCEPTION",
    },
}
_KNOWN_CODES = set().union(*_EVENT_CODES.values())
_EVENT_SCOPES = {
    event: ("document" if event.startswith("document_") else
            "run" if event in {
                "consumer_orchestration_failure", "row_merger_retryable_failure",
                "producer_operational_failure", "stage_orchestration_failure",
                "worker_phase_failure", "queue_recovery",
            } else "slice")
    for event in _EVENT_CODES
}
# Single source of truth for run-only diagnostic allowlists. Never classify
# slice/document codes as operational incidents in report drilldowns.
RUN_INCIDENT_CODES = {
    event: frozenset(_EVENT_CODES[event])
    for event in _EVENT_CODES if _EVENT_SCOPES[event] == "run"
}


def quality_event_path(audit_path: str) -> Path | None:
    """Pair this log with one existing per-run LLM audit, never all runs."""
    if not audit_path:
        return None
    source = Path(audit_path)
    name = source.stem
    if name.startswith("llm_call_audit_"):
        name = name[len("llm_call_audit_"):]
    return source.with_name(f"processing_quality_events_{name}.jsonl")


def classify_schema_error(message: str) -> str:
    text = str(message or "").lower()
    if "requires a date-only time_iso" in text or ("precision=" in text and "time_iso" in text):
        return "SCHEMA_TIME_PRECISION"
    if "is required by the current schema" in text or "required field" in text:
        return "SCHEMA_MISSING_FIELD"
    if "event_ids" in text or "reference" in text:
        return "SCHEMA_EVENT_REFERENCE"
    return "SCHEMA_OTHER"


def _lock_stream(lock_fp):
    if os.name == "nt":
        import msvcrt
        lock_fp.seek(0)
        msvcrt.locking(lock_fp.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)


def _unlock_stream(lock_fp):
    if os.name == "nt":
        import msvcrt
        lock_fp.seek(0)
        msvcrt.locking(lock_fp.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def emit_quality_event(
    audit_path: str, *, run_id: str = "", event: str, code: str,
    scope: str, outcome: str, document_id: str = "", slice_id: str = "",
    detail: dict | None = None, event_id: str | None = None,
) -> Path | None:
    """Append a bounded, privacy-minimal record. Never include raw LLM output."""
    path = quality_event_path(audit_path)
    if path is None:
        return None
    if event not in _EVENT_CODES or code not in _EVENT_CODES[event]:
        raise ValueError("unknown or mismatched quality event/code")
    if scope != _EVENT_SCOPES[event]:
        raise ValueError("mismatched quality event scope")
    if detail is not None and not (
        event == "slice_json_repair" and code == "JSON_REPAIR_SUCCEEDED"
        and validate_repair_detail(detail) and "repair_class" in detail
    ):
        raise ValueError("invalid JSON repair analysis scalar detail")
    if scope == "run" and (
            document_id != "" or slice_id != ""):
        raise ValueError("run-scoped quality events cannot carry document or slice identities")
    if event_id is not None:
        if (not isinstance(event_id, str) or len(event_id) != 32
                or UUID(hex=event_id).version != 4
                or UUID(hex=event_id).hex != event_id):
            raise ValueError("invalid generated quality event id")
    data = {
        "schema_version": 1,
        "event_id": event_id if event_id is not None else uuid4().hex,
        "ts": datetime.now(timezone.utc).isoformat(),
        "run_id": str(run_id or "")[:96],
        "event": event,
        "scope": scope,
        "code": code,
        "outcome": str(outcome or "")[:32],
        "document_id": str(document_id or ""),
        "slice_id": Path(str(slice_id)).name[:160] if slice_id else "",
    }
    if scope == "slice":
        # Derive before the legacy basename-only privacy redaction below:
        # the item root is needed to disambiguate TODO/1.txt in other items.
        work_hint, slice_trace_hint = quality_slice_location_hints(slice_id)
        if work_hint and slice_trace_hint:
            data["work_item_hint"] = work_hint
            data["slice_trace_hint"] = slice_trace_hint
    # Long SQL/ES keys must retain distinct identities even with shared prefixes.
    # Store a stable bounded fingerprint instead of silently merging documents.
    if len(data["document_id"]) > 160:
        data["document_id"] = "sha256:" + hashlib.sha256(
            data["document_id"].encode("utf-8", errors="surrogatepass")
        ).hexdigest()
    if detail is not None:
        data["detail"] = dict(detail)  # strict allowlist, no prompt/output strings
    payload = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with _WRITE_LOCK:
        with lock_path.open("a+b") as lock_fp:
            if lock_fp.seek(0, os.SEEK_END) == 0:
                lock_fp.write(b"0")
                lock_fp.flush()
            _lock_stream(lock_fp)
            try:
                with path.open("ab") as fp:
                    fp.write(payload)
            finally:
                _unlock_stream(lock_fp)
    return path


class QualityCapacityExceeded(ValueError):
    """Exact run metrics cannot be safely retained within the GUI read budget."""


class QualityAccumulator:
    """Aggregate event attempts and distinct documents without mixing units.

    Optional GUI-only retention budgets fail closed; default unlimited mode
    preserves the original offline reporting contract and event semantics.
    """
    def __init__(self, *, max_events: int | None = None,
                 max_identity_chars: int | None = None,
                 include_queue_recovery: bool = False):
        for name, value in (("max_events", max_events),
                            ("max_identity_chars", max_identity_chars)):
            if value is not None and (type(value) is not int or value < 1):
                raise ValueError("invalid quality retention budget: " + name)
        if type(include_queue_recovery) is not bool:
            raise ValueError("invalid queue recovery projection option")
        self._include_queue_recovery = include_queue_recovery
        self._queue_recovered = 0
        self._queue_operator_required = 0
        self._max_events = max_events
        self._max_identity_chars = max_identity_chars
        self._retained_identity_chars = 0
        self._event_signatures = {}
        self._codes = Counter()
        self._json_valid = 0
        self._json_invalid = 0
        self._repair_success = 0
        self._repair_failure = 0
        self._repair_analysis_counts = Counter()
        self._repair_method_counts = Counter()
        # GUI displays the same bounded recent-50 metadata window as its
        # separately stored, session-only raw repair memory ring.
        self._repair_analysis_recent = deque(maxlen=50)
        self._consumer_failures = 0
        self._row_merger_retryable_failures = 0
        self._producer_operational_failures = 0
        self._stage_orchestration_failures = 0
        self._worker_phase_failures = 0
        self._schema_rejected = set()
        self._writeback_confirmed = set()

    def empty_copy(self) -> "QualityAccumulator":
        """Keep GUI safety budgets through a detected active-file reset."""
        return QualityAccumulator(
            max_events=self._max_events,
            max_identity_chars=self._max_identity_chars,
            include_queue_recovery=self._include_queue_recovery,
        )

    def add(self, record: dict) -> bool:
        if not isinstance(record, dict) or type(record.get("schema_version")) is not int:
            return False
        if record["schema_version"] != 1:
            return False
        event_id = record.get("event_id")
        event = record.get("event")
        code = record.get("code")
        if not isinstance(event_id, str) or not event_id.strip():
            return False
        if not isinstance(event, str) or event not in _EVENT_CODES:
            return False
        if not isinstance(code, str) or code not in _EVENT_CODES[event]:
            return False
        # Old fixtures may omit scope entirely; explicit null is invalid.
        if "scope" in record and record["scope"] != _EVENT_SCOPES[event]:
            return False
        if _EVENT_SCOPES[event] == "run" and (
                record.get("document_id", "") != "" or
                record.get("slice_id", "") != ""):
            # Defensive read boundary: reject preexisting/tampered JSONL identities.
            return False
        # Optional v1 diagnostic hints on new slice events only. Older
        # basename-only archives remain valid but must never be represented
        # as having verified item-level lineage.
        has_item = "work_item_hint" in record
        has_trace = "slice_trace_hint" in record
        if has_item != has_trace:
            return False
        if has_item:
            if _EVENT_SCOPES[event] != "slice":
                return False
            for hint in (record["work_item_hint"], record["slice_trace_hint"]):
                if (not isinstance(hint, str) or len(hint) != 24 or
                        any(c not in "0123456789abcdef" for c in hint)):
                    return False
        if "detail" in record and not (
            event == "slice_json_repair" and code == "JSON_REPAIR_SUCCEEDED"
            and validate_repair_detail(record["detail"])
            and "repair_class" in record["detail"]
        ):
            return False
        if event.startswith("document_") and not (
                isinstance(record.get("document_id"), str) and record["document_id"].strip()):
            return False
        if event_id in self._event_signatures:
            return False
        try:
            signature = hashlib.sha256(json.dumps(
                record, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")).digest()
        except (TypeError, ValueError, UnicodeError, RecursionError):
            # An in-process non-JSON record is not an auditable event.
            return False
        # Reject BEFORE mutating counters, signatures or document state.
        # Distinct event IDs and document identities are the two principal
        # retained-cardinality dimensions. The count is an *approximation*
        # of identity allocations, not a claim about exact Python RSS bytes.
        doc_id = record.get("document_id") if event.startswith("document_") else None
        new_doc = (
            isinstance(doc_id, str) and doc_id not in self._schema_rejected
            and doc_id not in self._writeback_confirmed
        )
        growth = len(event_id) + (len(doc_id) if new_doc else 0)
        if (self._max_events is not None and
                len(self._event_signatures) >= self._max_events):
            raise QualityCapacityExceeded("quality unique event budget exceeded")
        if (self._max_identity_chars is not None and
                self._retained_identity_chars + growth > self._max_identity_chars):
            raise QualityCapacityExceeded("quality identity budget exceeded")
        self._event_signatures[event_id] = signature
        self._retained_identity_chars += growth
        if event == "slice_json_validation":
            if code == "JSON_VALID":
                self._json_valid += 1
            elif code == "JSON_SYNTAX_INVALID":
                self._json_invalid += 1
                self._codes[code] += 1
        elif event == "slice_json_repair":
            if code == "JSON_REPAIR_SUCCEEDED":
                self._repair_success += 1
                # Older or detail-less success events cannot be attributed.
                method = record.get("detail", {}).get("repair_method", "UNMARKED")
                self._repair_method_counts[method] += 1
                # Optional evidence on the existing success event: no extra
                # event identity/memory-budget pressure on 35k+ slice runs.
                if "detail" in record:
                    analysis_code = record["detail"]["repair_class"]
                    self._repair_analysis_counts[analysis_code] += 1
                    raw_timestamp = record.get("ts", "")
                    timestamp = (
                        raw_timestamp[:19] if isinstance(raw_timestamp, str)
                        and len(raw_timestamp) >= 19
                        and raw_timestamp[4:5] == "-"
                        and raw_timestamp[10:11] == "T"
                        else ""
                    )
                    slice_id = record.get("slice_id", "")
                    trace = record.get("slice_trace_hint") or ""
                    work = record.get("work_item_hint") or ""
                    # For old archives only, preserve the basename-only
                    # short hash, but clearly flag that it can collide for
                    # every independent TODO/1.txt.
                    fallback = (
                        hashlib.sha256(slice_id.encode("utf-8")).hexdigest()[:16]
                        if isinstance(slice_id, str) and slice_id else ""
                    )
                    event_id = str(record.get("event_id") or "")
                    run_id = record.get("run_id")
                    self._repair_analysis_recent.append({
                        "code": analysis_code, "ts": timestamp,
                        "work_item_hint": work,
                        "slice_hint": trace or fallback,
                        "lineage_status": (
                            "ITEM_PATH_DERIVED" if trace else "BASENAME_ONLY"
                        ),
                        "event_id": event_id,
                        "event_hint": event_id[:12],
                        "run_id": run_id[:96] if isinstance(run_id, str) else "",
                        "detail": dict(record["detail"]),
                    })
            elif code == "JSON_REPAIR_FAILED":
                self._repair_failure += 1
                self._codes[code] += 1
        elif event == "document_schema_rejected":
            doc = record.get("document_id")
            if isinstance(doc, str) and doc:
                self._schema_rejected.add(doc)
                self._codes[code] += 1
        elif event == "document_writeback_confirmed":
            doc = record.get("document_id")
            if isinstance(doc, str) and doc:
                self._writeback_confirmed.add(doc)
        elif event == "consumer_orchestration_failure":
            # Retry observations are not failed calls, slices, or documents.
            self._consumer_failures += 1
            self._codes[code] += 1
        elif event == "row_merger_retryable_failure":
            # Throttled run-scoped retry observations, never document decisions.
            self._row_merger_retryable_failures += 1
            self._codes[code] += 1
        elif event == "producer_operational_failure":
            # Producer catch-site incidents, not failed slices or documents.
            self._producer_operational_failures += 1
            self._codes[code] += 1
        elif event == "stage_orchestration_failure":
            # Stage control-plane exceptions, not provider or document rates.
            self._stage_orchestration_failures += 1
            self._codes[code] += 1
        elif event == "queue_recovery":
            if code == "VERIFIED_EXISTING_TODO":
                self._queue_recovered += 1
            elif code == "OPERATOR_ACTION_REQUIRED":
                self._queue_operator_required += 1
        elif event == "worker_phase_failure":
            # Captured leaf Worker phase exceptions, not failed API requests.
            self._worker_phase_failures += 1
            self._codes[code] += 1
        return True

    def is_identical_accepted_event(self, record: object) -> bool:
        """Only exact logical replays are duplicates; reused IDs with edits degrade."""
        if not isinstance(record, dict):
            return False
        event_id = record.get("event_id")
        if not isinstance(event_id, str) or event_id not in self._event_signatures:
            return False
        try:
            signature = hashlib.sha256(json.dumps(
                record, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")).digest()
        except (TypeError, ValueError, UnicodeError, RecursionError):
            return False
        return signature == self._event_signatures[event_id]

    def snapshot(self) -> dict:
        validations = self._json_valid + self._json_invalid
        repairs = self._repair_success + self._repair_failure
        # Successful re-write can recover a previously rejected document.
        failed_docs = self._schema_rejected - self._writeback_confirmed
        decided = failed_docs | self._writeback_confirmed
        result = {
            "events": len(self._event_signatures),
            "slice_validation_attempts": validations,
            "slice_initial_invalid": self._json_invalid,
            "slice_initial_invalid_pct": round(100 * self._json_invalid / validations, 2) if validations else None,
            "repair_attempts": repairs,
            "repair_succeeded": self._repair_success,
            "repair_success_methods": dict(self._repair_method_counts),
            "consumer_orchestration_failure_events": self._consumer_failures,
            "row_merger_retryable_failure_events": self._row_merger_retryable_failures,
            "producer_operational_failure_events": self._producer_operational_failures,
            "stage_orchestration_failure_events": self._stage_orchestration_failures,
            "worker_phase_failure_events": self._worker_phase_failures,
            "repair_success_pct": round(100 * self._repair_success / repairs, 2) if repairs else None,
            "repair_analysis_count": sum(self._repair_analysis_counts.values()),
            "repair_analysis_categories": dict(self._repair_analysis_counts),
            "repair_analysis_recent": list(reversed(self._repair_analysis_recent)),
            "documents_decided": len(decided),
            "documents_schema_pending": len(failed_docs),
            "documents_writeback_confirmed": len(self._writeback_confirmed),
            "document_schema_reject_pct": round(100 * len(failed_docs) / len(decided), 2) if decided else None,
            "error_codes": dict(self._codes.most_common()),
        }
        if self._include_queue_recovery:
            result.update(queue_recovered_events=self._queue_recovered,
                          queue_operator_required_events=self._queue_operator_required)
        return result


def _reject_nonstandard_json_constant(value: str):
    """Strict JSON excludes NaN, Infinity and -Infinity (Python accepts by default)."""
    raise ValueError("non-standard JSON constant")


class QualityTailReader:
    """Incrementally parse complete JSONL lines; never block the Tk UI thread.

    A same-path file may be rotated/replaced between polls. Besides its size and
    inode, check bounded fingerprints of previously consumed head/tail bytes.
    This detects in-place truncate+rewrite even after it regrows past offset,
    without rereading a potentially large historical stream each GUI tick.
    """
    _FINGERPRINT_BYTES = 512

    def __init__(self, path: str = "", *, accumulator: QualityAccumulator | None = None,
                 max_line_bytes: int | None = None,
                 strict_file_bytes: int | None = None):
        if max_line_bytes is not None and (
                type(max_line_bytes) is not int or max_line_bytes < 1):
            raise ValueError("invalid quality JSONL line budget")
        if strict_file_bytes is not None and (type(strict_file_bytes) is not int or strict_file_bytes < 0):
            raise ValueError("invalid strict quality file budget")
        self._strict_file_bytes = strict_file_bytes
        self._max_line_bytes = max_line_bytes
        self.path = str(path or "")
        self.offset = 0
        # Offline multi-segment replay shares one accumulator so event IDs and
        # distinct document decisions keep their original per-run semantics.
        self.accumulator = accumulator if accumulator is not None else QualityAccumulator()
        self.skipped_corrupt_lines = 0
        self._file_identity = None
        self._committed_head = b""
        self._committed_tail = b""

    def _reset(self) -> None:
        self.offset = 0
        self.accumulator = self.accumulator.empty_copy()
        self.skipped_corrupt_lines = 0
        self._file_identity = None
        self._committed_head = b""
        self._committed_tail = b""

    def _fingerprints(self, fp, offset: int) -> tuple[bytes, bytes]:
        if offset <= 0:
            return b"", b""
        span = min(offset, self._FINGERPRINT_BYTES)
        fp.seek(0)
        head = fp.read(span)
        fp.seek(offset - span)
        tail = fp.read(span)
        return head, tail

    def _open(self):
        if self._strict_file_bytes is None:
            return open(self.path, "rb")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(self.path, flags)
        try:
            info = os.fstat(fd)
            if not stat_module.S_ISREG(info.st_mode):
                raise ValueError("unsafe quality source")
            if info.st_size > self._strict_file_bytes:
                raise QualityCapacityExceeded("quality file byte budget exceeded")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def poll(self) -> tuple[bool, dict]:
        if not self.path:
            return False, self.accumulator.snapshot()
        try:
            with self._open() as fp:
                stat = os.fstat(fp.fileno())
                identity = (stat.st_dev, stat.st_ino)
                size = stat.st_size
                if self._strict_file_bytes is not None and size > self._strict_file_bytes:
                    raise QualityCapacityExceeded("quality file byte budget exceeded")
                reset = False
                if self._file_identity is not None:
                    if (identity != self._file_identity or size < self.offset
                            or self._fingerprints(fp, self.offset) != (
                                self._committed_head, self._committed_tail)):
                        # Existing offset no longer points into the same input
                        # generation; a size-only check misses fast rewrites.
                        self._reset()
                        reset = True
                if size == self.offset:
                    self._file_identity = identity
                    return reset, self.accumulator.snapshot()
                changed = reset
                fp.seek(self.offset)
                while True:
                    # Limit the bytes of a single attacker-controlled line
                    # before decoding / allocating a huge JSON object. The
                    # final newline counts against this bound. An oversized
                    # line is NOT a corrupt event to skip: exact totals are
                    # unavailable until a separate offline inspection.
                    limit = self._max_line_bytes + 1 if self._max_line_bytes is not None else -1
                    if self._strict_file_bytes is not None:
                        remaining = size - fp.tell()
                        if remaining <= 0:
                            break
                        limit = remaining if limit < 0 else min(remaining, limit)
                    line = fp.readline(limit)
                    if not line:
                        break
                    if (self._max_line_bytes is not None and
                            len(line) > self._max_line_bytes):
                        raise QualityCapacityExceeded("quality JSONL line budget exceeded")
                    if not line.endswith(b"\n"):
                        # In-progress writer; retry the entire line next poll.
                        break
                    # Commit byte offsets only *after* the record has been
                    # consumed. An over-budget event raises before mutating
                    # metrics and must be retried/fail-closed on future polls,
                    # never skipped as though it were accepted.
                    next_offset = fp.tell()
                    try:
                        parsed = json.loads(
                            line.decode("utf-8"),
                            parse_constant=_reject_nonstandard_json_constant,
                        )
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        # A deeply nested complete line is corrupt input, not
                        # a reason to abort polling or lose all later events.
                        self.skipped_corrupt_lines += 1
                        self.offset = next_offset
                        continue
                    if self.accumulator.add(parsed):
                        changed = True
                    elif not self.accumulator.is_identical_accepted_event(parsed):
                        # Syntactically valid JSON can still be unsupported
                        # as a quality event (schema, missing ID, bad code).
                        self.skipped_corrupt_lines += 1
                    self.offset = next_offset
                self._file_identity = identity
                self._committed_head, self._committed_tail = self._fingerprints(
                    fp, self.offset)
                return changed, self.accumulator.snapshot()
        except OSError:
            if self._strict_file_bytes is not None:
                raise
            return False, self.accumulator.snapshot()
