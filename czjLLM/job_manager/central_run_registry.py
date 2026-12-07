"""CENTRAL-01: bounded in-memory run registry; no IO, network or job control."""
from dataclasses import dataclass
import hmac
import json
import math
import re
import threading
import time

from czjLLM.job_manager.monitoring_core import MAX_COUNT
from czjLLM.job_manager.central_diagnostics import DiagnosticObservation, MAX_DIAGNOSTIC_AGE
from czjLLM.job_manager import central_audit_comparison as comparison
from czjLLM.job_manager import central_quality_protocol as quality
from czjLLM.job_manager import central_worker_activity as activity

_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})
_STATES = _TERMINAL | {"running"}
DEFAULT_MAX_RUNS = 256
DEFAULT_HEARTBEAT_TIMEOUT = 20
DEFAULT_IDLE_TIMEOUT = 7200


def _count(value):
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ValueError("invalid run counter")
    return value


def _identifier(value):
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("invalid run identity")
    return value


@dataclass(frozen=True)
class RunObservation:
    sequence: int
    total: int
    scheduled: int
    completed: int
    state: str = "running"

    def __post_init__(self):
        for value in (self.sequence, self.total, self.scheduled, self.completed):
            _count(value)
        if not isinstance(self.state, str) or self.state not in _STATES:
            raise ValueError("invalid run state")


@dataclass(frozen=True)
class _Entry:
    generation: str
    observation: RunObservation
    registered_at: float
    observed_at: float


class RunRegistry:
    """One service generation, thread-safe, trusted same-user callers only.

    Full snapshots are accepted monotonically. Lost contact is not terminal.
    No eviction: capacity refusal is explicit; durable retention/tombstones
    will be implemented separately. This is not a cross-process auth boundary.
    """
    def __init__(self, *, max_runs=DEFAULT_MAX_RUNS,
                 heartbeat_timeout=DEFAULT_HEARTBEAT_TIMEOUT,
                 idle_timeout=DEFAULT_IDLE_TIMEOUT, clock=time.monotonic):
        if type(max_runs) is not int or not 1 <= max_runs <= DEFAULT_MAX_RUNS:
            raise ValueError("invalid registry capacity")
        for value in (heartbeat_timeout, idle_timeout):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 86400:
                raise ValueError("invalid registry timeout")
        if heartbeat_timeout == 0:
            raise ValueError("heartbeat timeout must be positive")
        self._max_runs = max_runs
        self._heartbeat_timeout = heartbeat_timeout
        self._idle_timeout = idle_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._entries = {}
        self._diagnostics = {}
        self._comparisons = {}
        self._worker_activity = {}
        self._quality = {}
        self._last_time = None
        self._idle_since = self._now()

    def _now(self):
        now = self._clock()
        if (type(now) not in (int, float) or not math.isfinite(now)
                or (self._last_time is not None and now < self._last_time)):
            raise ValueError("invalid registry clock")
        self._last_time = now
        return now

    def publish(self, run_id, generation, observation, *, register=False):
        return self._publish(run_id, generation, observation, register=register)

    def publish_with_history(self, run_id, generation, observation, *, register=False):
        """Explicit opt-in: return (publish status, bounded metric packet or None).

        Only an accepted explicit terminal observation can carry a packet.
        References to the accepted samples and clock are captured under the
        registry lock; projection runs outside it. No IO, callback, queue or
        durable ACK. Normal publish and public live snapshots are unchanged.
        The caller must arrange any subsequent persistence; None is not zero.
        """
        from .central_history_metrics import project_history_metrics
        from .central_diagnostics import encode_update as encode_diagnostic

        captured = []
        status = self._publish(run_id, generation, observation, register=register,
                               capture=captured)
        if not captured:
            return status, None
        try:
            now, q, diag = captured[0]
            q_sample = d_sample = None
            if q is not None:
                try:
                    seq, packet, received = q
                    reply = quality.decode_reply(packet, run_id)
                    if reply is not None and reply["sequence"] == seq:
                        q_sample = (quality.encode_update(run_id, generation, seq,
                                    quality.methods_projection(reply["quality"])), received)
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                    pass
            if diag is not None:
                try:
                    observed, received = diag
                    d_sample = (encode_diagnostic(run_id, generation, observed), received)
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                    pass
            return status, project_history_metrics(run_id, generation, observation, now,
                                                   quality_sample=q_sample,
                                                   diagnostic_sample=d_sample)
        except Exception:
            # Admission already succeeded. Optional history projection failure
            # must not change the Registry status or cause a producer retry.
            return status, None

    def _publish(self, run_id, generation, observation, *, register=False, capture=None):
        """Accept new run only via explicit registration; no replay refresh.

        A reconnect may register a full current snapshot with nonzero sequence
        on a fresh service. Within this registry, identity and terminal status
        are immutable; subsequent snapshots require a strictly newer sequence.
        Returns fixed status strings; never includes generation in a response.
        """
        _identifier(run_id)
        _identifier(generation)
        if not isinstance(observation, RunObservation) or type(register) is not bool:
            raise ValueError("invalid registration observation")
        with self._lock:
            now = self._now()
            previous = self._entries.get(run_id)
            if previous is None:
                if not register:
                    return "not_registered"
                if len(self._entries) >= self._max_runs:
                    return "capacity_exceeded"
                registered_at = now
            else:
                if not hmac.compare_digest(previous.generation, generation):
                    return "identity_conflict"
                old = previous.observation
                if observation.sequence <= old.sequence:
                    return "duplicate" if observation == old else "out_of_order"
                if old.state in _TERMINAL:
                    return "terminal"
                if observation.scheduled < old.scheduled or observation.completed < old.completed:
                    return "counter_regression"
                registered_at = previous.registered_at
            self._entries[run_id] = _Entry(generation, observation, registered_at, now)
            if capture is not None and observation.state in _TERMINAL:
                # Same identity and accepted transition, immutable stored samples.
                # Registration of an already-terminal run has no prior samples.
                capture.append((now, self._quality.get(run_id) if previous else None,
                                self._diagnostics.get(run_id) if previous else None))
            if any(e.observation.state == "running" for e in self._entries.values()):
                self._idle_since = None
            elif self._idle_since is None:
                self._idle_since = now
            else:
                # A newly registered terminal snapshot is new activity.
                self._idle_since = now
            return "accepted"

    def publish_diagnostic(self, run_id, generation, observation):
        """Independent diagnostic sequence; never refresh heartbeat/idle."""
        _identifier(run_id)
        _identifier(generation)
        if type(observation) is not DiagnosticObservation:
            raise ValueError("invalid diagnostic observation")
        with self._lock:
            now = self._now()
            entry = self._entries.get(run_id)
            if entry is None:
                return "not_registered"
            if not hmac.compare_digest(entry.generation, generation):
                return "identity_conflict"
            if entry.observation.state in _TERMINAL:
                return "terminal"
            previous = self._diagnostics.get(run_id)
            if previous is not None and observation.sequence <= previous[0].sequence:
                return "duplicate" if observation == previous[0] else "out_of_order"
            self._diagnostics[run_id] = (observation, now)
            self._comparisons.pop(run_id, None)
            self._worker_activity.pop(run_id, None)
            return "accepted"

    def diagnostic_snapshot(self, run_id):
        _identifier(run_id)
        with self._lock:
            now = self._now()
            result = {"schema": 1, "run_id": run_id, "status": "not_observed",
                      "age_seconds": None, "observation": None}
            entry = self._entries.get(run_id)
            if entry is None:
                return result
            state = self._state(entry, now)
            if state in _TERMINAL:
                result["status"] = "terminal"
            elif state == "lost_contact":
                result["status"] = "lost_contact"
            else:
                previous = self._diagnostics.get(run_id)
                if previous is None:
                    result["status"] = "unreported"
                elif now - previous[1] >= MAX_DIAGNOSTIC_AGE:
                    result["status"] = "stale"
                else:
                    result.update(status="reported", age_seconds=round(now - previous[1], 3),
                                  observation=previous[0].public())
            return result

    def publish_comparison(self, run_id, generation, sequence, data):
        """Attach only to the exact accepted complete diagnostic sample."""
        _identifier(run_id)
        _identifier(generation)
        _count(sequence)
        # Validate and serialize before acquiring the shared lock. Store an
        # immutable copy, bounded by the full reply envelope (not just groups).
        packet = comparison.encode_reply({"schema": 1, "run_id": run_id,
            "status": "reported", "sequence": sequence, "comparison": data})
        frozen = json.loads(packet)["comparison"]
        failed = sum(row["failures"] for row in frozen["groups"])
        with self._lock:
            entry = self._entries.get(run_id)
            if entry is None:
                return "not_registered"
            if not hmac.compare_digest(entry.generation, generation):
                return "identity_conflict"
            if entry.observation.state in _TERMINAL:
                return "terminal"
            previous = self._diagnostics.get(run_id)
            if previous is None:
                return "not_registered"
            obs, observed_at = previous
            now = self._now()
            if (obs.sequence != sequence or now - observed_at >= MAX_DIAGNOSTIC_AGE
                    or obs.audit is None or obs.audit[0] != "observed"):
                return "out_of_order"
            if frozen["total_rows"] != obs.audit[1]:
                return "invalid_request"
            if not failed <= obs.audit[2] <= failed + frozen["unidentified_rows"] + frozen["omitted_rows"]:
                return "invalid_request"
            old = self._comparisons.get(run_id)
            if old is not None:
                return "duplicate" if old == packet or json.loads(old) == json.loads(packet) else "out_of_order"
            self._comparisons[run_id] = packet
            return "accepted"

    def comparison_snapshot(self, run_id):
        _identifier(run_id)
        with self._lock:
            result = {"schema": 1, "run_id": run_id, "status": "not_observed",
                      "sequence": None, "comparison": None}
            entry = self._entries.get(run_id)
            if entry is None:
                return result
            now = self._now()
            state = self._state(entry, now)
            previous = self._diagnostics.get(run_id)
            stored = self._comparisons.get(run_id)
            if state in _TERMINAL:
                result["status"] = "terminal"
            elif state == "lost_contact":
                result["status"] = "lost_contact"
            elif previous is None:
                result["status"] = "unreported"
            elif now - previous[1] >= MAX_DIAGNOSTIC_AGE:
                result["status"] = "stale"
            elif stored is None:
                result["status"] = "unreported"
            else:
                return json.loads(stored)
            return result

    def publish_worker_activity(self, run_id, generation, sequence, data):
        """Attach only to the exact accepted diagnostic sample and coverage."""
        _identifier(run_id)
        _identifier(generation)
        _count(sequence)
        packet = activity.encode_reply({"schema":1,"run_id":run_id,"status":"reported",
                                        "sequence":sequence,"activity":data})
        frozen = json.loads(packet)["activity"]
        fields = ("count","omitted","running_rows_without_observations")
        coverage = tuple(frozen[k] for k in fields)
        rows = len({call["row_alias"] for call in frozen["calls"]})
        with self._lock:
            entry = self._entries.get(run_id)
            if entry is None:
                return "not_registered"
            if not hmac.compare_digest(entry.generation, generation):
                return "identity_conflict"
            if entry.observation.state in _TERMINAL:
                return "terminal"
            previous = self._diagnostics.get(run_id)
            if previous is None:
                return "not_registered"
            obs, observed_at = previous
            if (obs.sequence != sequence or self._now() - observed_at >= MAX_DIAGNOSTIC_AGE
                    or obs.workers is None or obs.documents is None):
                return "out_of_order"
            visible = obs.documents[3] - obs.documents[4]
            if (coverage != obs.workers or visible > activity.PAGE_SIZE
                    or rows + coverage[2] > visible
                    or coverage[0] > (visible - coverage[2]) * activity.MAX_CALLS_PER_ROW):
                return "invalid_request"
            old = self._worker_activity.get(run_id)
            if old is not None:
                return "duplicate" if old == packet else "out_of_order"
            self._worker_activity[run_id] = packet
            return "accepted"

    def worker_activity_snapshot(self, run_id):
        _identifier(run_id)
        with self._lock:
            result = {"schema":1,"run_id":run_id,"status":"not_observed",
                      "sequence":None,"activity":None}
            entry = self._entries.get(run_id)
            if entry is None:
                return result
            now = self._now()
            state = self._state(entry, now)
            previous = self._diagnostics.get(run_id)
            stored = self._worker_activity.get(run_id)
            if state in _TERMINAL:
                result["status"] = "terminal"
            elif state == "lost_contact":
                result["status"] = "lost_contact"
            elif previous is None:
                result["status"] = "unreported"
            elif now - previous[1] >= MAX_DIAGNOSTIC_AGE:
                result["status"] = "stale"
            elif stored is None:
                result["status"] = "unreported"
            else:
                return json.loads(stored)
            return result

    def publish_quality(self, run_id, generation, sequence, data):
        _identifier(run_id)
        _identifier(generation)
        _count(sequence)
        # Immutable validated bytes, including full bounded reply envelope.
        packet = quality.encode_reply({"schema":1,"run_id":run_id,"status":"reported",
                                       "sequence":sequence,"age_seconds":0,"quality":data})
        with self._lock:
            now = self._now()
            entry = self._entries.get(run_id)
            if entry is None:
                return "not_registered"
            if not hmac.compare_digest(entry.generation, generation):
                return "identity_conflict"
            if entry.observation.state in _TERMINAL:
                return "terminal"
            previous = self._quality.get(run_id)
            if previous is not None and sequence <= previous[0]:
                return "duplicate" if packet == previous[1] else "out_of_order"
            self._quality[run_id] = (sequence, packet, now)
            return "accepted"

    def quality_snapshot(self, run_id):
        _identifier(run_id)
        with self._lock:
            now = self._now()
            result = {"schema":1,"run_id":run_id,"status":"not_observed",
                      "sequence":None,"age_seconds":None,"quality":None}
            entry = self._entries.get(run_id)
            if entry is None:
                return result
            state = self._state(entry, now)
            previous = self._quality.get(run_id)
            if state in _TERMINAL:
                result["status"] = "terminal"
            elif state == "lost_contact":
                result["status"] = "lost_contact"
            elif previous is None:
                result["status"] = "unreported"
            elif now - previous[2] >= quality.MAX_AGE:
                result["status"] = "stale"
            else:
                result = json.loads(previous[1])
                result["age_seconds"] = round(now - previous[2], 3)
            return result

    def _state(self, entry, now):
        state = entry.observation.state
        if state == "running" and now - entry.observed_at >= self._heartbeat_timeout:
            return "lost_contact"
        return state

    def snapshot(self):
        with self._lock:
            now = self._now()
            counts = {key: 0 for key in ("running", "lost_contact", "completed", "failed", "cancelled", "interrupted")}
            rows = []
            for run_id, entry in self._entries.items():
                state = self._state(entry, now)
                counts[state] += 1
                obs = entry.observation
                rows.append({"run_id": run_id, "state": state, "sequence": obs.sequence,
                             "total": obs.total, "scheduled": obs.scheduled,
                             "completed": obs.completed,
                             "observation_age_seconds": round(now - entry.observed_at, 3),
                             "sink_readback_verified": False})
            return {"schema": 1, "scope": "one_monitor_generation", "runs": rows,
                    "counts": counts, "capacity": self._max_runs,
                    "idle_seconds": (round(now - self._idle_since, 3)
                                     if self._idle_since is not None else None),
                    "shutdown_eligible": self._eligible(now)}

    def _eligible(self, now):
        return bool(self._idle_timeout and self._idle_since is not None
                    and now - self._idle_since >= self._idle_timeout)

    def shutdown_eligible(self):
        """Advisory only; daemon must serialize new registration with shutdown."""
        with self._lock:
            return self._eligible(self._now())
