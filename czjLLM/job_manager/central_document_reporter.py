"""CENTRAL-04D2 producer-owned document coverage, isolated from heartbeats."""
import threading
from dataclasses import replace

from czjLLM.job_manager.central_diagnostics import (
    DiagnosticObservation, DOC_FIELDS, WORKER_FIELDS, AUDIT_FIELDS,
)
from czjLLM.job_manager.central_service import publish_diagnostic, publish_comparison, publish_worker_activity
from czjLLM.job_manager.central_worker_activity import project as project_activity
from czjLLM.job_manager.central_audit_comparison import project as project_comparison
from czjLLM.job_manager.central_audit_performance import project as project_performance
from czjLLM.job_manager.web_document_monitor import DocumentMonitor, REFRESH_SECONDS


def coverage_observation(sequence, view):
    """Reuse the public projection; unavailable is null, not numeric zero."""
    if not isinstance(view, dict) or view.get("status") != "observed":
        return DiagnosticObservation(sequence)
    try:
        docs = tuple(view[key] for key in DOC_FIELDS)
        # Independently validate documents even if worker evidence is unusable.
        base = DiagnosticObservation(sequence, docs)
    except (KeyError, ValueError, TypeError):
        return DiagnosticObservation(sequence)
    workers = view.get("workers")
    if (not isinstance(workers, dict) or workers.get("status") != "observed"
            or workers.get("scope") != "visible_page_last_observed"):
        return base
    try:
        return DiagnosticObservation(sequence, docs, tuple(workers[k] for k in WORKER_FIELDS))
    except (KeyError, ValueError, TypeError):
        return base


def audit_observation(view):
    """Keep full-snapshot counts separate from incomplete scan byte progress."""
    unknown = ("unavailable_or_over_budget", None, None, None, None)
    if not isinstance(view, dict):
        return unknown
    state = view.get("status")
    if state not in ("observed", "catching_up", "waiting_for_audit",
                     "unavailable_or_over_budget", "stale"):
        return unknown
    value = tuple(view.get(key) for key in AUDIT_FIELDS)
    try:
        return DiagnosticObservation(0, audit=value).audit
    except (TypeError, ValueError):
        return unknown


class CentralDocumentReporter:
    """One reader/sequence per run; no file reads on coordinator or heartbeat."""

    def __init__(self, runtime_dir, run_id, generation, meter_path, audit_path, *,
                 interval=REFRESH_SECONDS, expected_config=None):
        self._runtime_dir = runtime_dir
        self._run_id = run_id
        self._generation = generation
        self._monitor = DocumentMonitor(central_activity=True)
        self._monitor.set_path(str(meter_path) if meter_path else "")
        self._monitor.set_audit_path(str(audit_path) if audit_path else "")
        self._interval = interval
        self._binding = ({"expected_config": expected_config} if expected_config is not None else {})
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="glm-central-documents", daemon=True)
            self._thread.start()

    def _run(self):
        sequence = 0
        while not self._stop.is_set():
            groups = None
            workers = None
            try:
                self._monitor.refresh_once()
                document_view = self._monitor.snapshot()
                obs = coverage_observation(sequence, document_view)
                if obs.workers is not None:
                    workers = project_activity(document_view)
                audit_view = self._monitor.audit_snapshot()
                audit = audit_observation(audit_view)
                obs = replace(obs, audit=audit)
                if audit[0] == "observed":
                    groups = project_comparison(audit_view)
                    try:
                        obs = replace(obs, performance=project_performance(audit_view, audit[1]))
                    except (ValueError, TypeError, OverflowError):
                        pass
            except Exception:
                groups = None
                workers = None
                obs = DiagnosticObservation(sequence, audit=audit_observation(None))
            if self._stop.is_set():
                break
            sequence += 1
            try:
                # No daemon launch, and no dependency on acknowledgement.
                # Next full sample naturally repairs a not-yet-registered run.
                status = publish_diagnostic(self._runtime_dir, self._run_id, self._generation, obs, **self._binding)
                if status == "invalid_request" and obs.performance is not None and not self._stop.is_set():
                    obs = replace(obs, performance=None)
                    status = publish_diagnostic(self._runtime_dir, self._run_id, self._generation, obs, **self._binding)
                if status == "invalid_request" and obs.audit is not None and not self._stop.is_set():
                    # Old daemon accepts the strict legacy coverage shape.
                    # Only explicit rejection permits fallback; ambiguous replies
                    # must not overwrite a potentially accepted observation.
                    obs = replace(obs, audit=None)
                    status = publish_diagnostic(self._runtime_dir, self._run_id, self._generation, obs, **self._binding)
                if status in ("accepted", "duplicate") and not self._stop.is_set():
                    if workers is not None:
                        try:
                            publish_worker_activity(self._runtime_dir,self._run_id,self._generation,obs.sequence,workers, **self._binding)
                        except Exception:
                            pass
                    if obs.audit is not None and groups is not None and not self._stop.is_set():
                        publish_comparison(self._runtime_dir,self._run_id,self._generation,obs.sequence,groups, **self._binding)
            except Exception:
                pass
            self._stop.wait(self._interval)

    def close(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.1)
