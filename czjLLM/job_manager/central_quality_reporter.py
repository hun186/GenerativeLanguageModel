"""Independent best-effort quality producer; no file IO on heartbeat thread."""
import threading
import time

from czjLLM.job_manager.central_quality_reader import CentralQualityReader, unknown
from czjLLM.job_manager.central_quality_protocol import MAX_AGE
from czjLLM.job_manager.central_service import publish_quality


class CentralQualityReporter:
    def __init__(self, runtime_dir, run_id, generation, audit_path, *, interval=2, expected_config=None):
        self._runtime_dir = runtime_dir
        self._run_id = run_id
        self._generation = generation
        self._reader = CentralQualityReader(audit_path)
        self._interval = interval
        self._binding = ({"expected_config": expected_config} if expected_config is not None else {})
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="glm-central-quality", daemon=True)
            self._thread.start()

    def _run(self):
        sequence = 0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                data = self._reader.read()
            except Exception:
                data = unknown("unverified")
            if self._stop.is_set():
                break
            if time.monotonic() - started >= MAX_AGE:
                data = unknown("stale")
            try:
                publish_quality(self._runtime_dir, self._run_id, self._generation, sequence, data, **self._binding)
            except Exception:
                pass
            sequence += 1
            self._stop.wait(self._interval)

    def close(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.1)
