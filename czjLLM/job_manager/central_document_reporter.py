"""CENTRAL-04D2 producer-owned document coverage, isolated from heartbeats."""
import threading

from czjLLM.job_manager.central_diagnostics import (
    DiagnosticObservation, DOC_FIELDS, WORKER_FIELDS,
)
from czjLLM.job_manager.central_service import publish_diagnostic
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


class CentralDocumentReporter:
    """One reader/sequence per run; no file reads on coordinator or heartbeat."""

    def __init__(self, runtime_dir, run_id, generation, meter_path, audit_path, *,
                 interval=REFRESH_SECONDS):
        self._runtime_dir = runtime_dir
        self._run_id = run_id
        self._generation = generation
        self._monitor = DocumentMonitor()
        self._monitor.set_path(str(meter_path) if meter_path else "")
        self._monitor.set_audit_path(str(audit_path) if audit_path else "")
        self._interval = interval
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="glm-central-documents", daemon=True)
            self._thread.start()

    def _run(self):
        sequence = 0
        while not self._stop.is_set():
            try:
                self._monitor.refresh_once(include_audit=False)
                obs = coverage_observation(sequence, self._monitor.snapshot())
            except Exception:
                obs = DiagnosticObservation(sequence)
            if self._stop.is_set():
                break
            sequence += 1
            try:
                # No daemon launch, and no dependency on acknowledgement.
                # Next full sample naturally repairs a not-yet-registered run.
                publish_diagnostic(self._runtime_dir, self._run_id, self._generation, obs)
            except Exception:
                pass
            self._stop.wait(self._interval)

    def close(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.1)
