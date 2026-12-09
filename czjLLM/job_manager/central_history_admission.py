"""Explicit disposable IPC admission adapter, not enabled by the service.

One trusted serial IPC owner and one Registry generation. The writer is
caller-owned and already initialized. No provisioning, runtime configuration,
external endpoint, automatic retry, or durable admission.
"""
from threading import Lock
from .central_run_registry import RunRegistry
from .central_history_writer import DisposableHistoryWriter
from .central_terminal_history import TERMINAL_STATES, project_terminal_observation

_ADMISSION_RESULTS = frozenset({"queued", "busy", "closed", "queue_full",
                                "submission_limit", "invalid_request",
                                "batch_too_large", "unavailable"})


class HistoryAdmission:
    """Keep live registration status independent from optional history."""

    def __init__(self, registry, writer):
        if type(registry) is not RunRegistry:
            raise ValueError("invalid history registry")
        if type(writer) is not DisposableHistoryWriter or writer.version != 2:
            raise ValueError("history admission requires explicit v2 writer")
        self._registry = registry
        self._writer = writer
        self._receipt_lock = Lock()
        self._counts = dict.fromkeys(sorted(_ADMISSION_RESULTS), 0)
        self._missing_metrics = 0

    def publish(self, registry, run_id, generation, observation, *, register=False):
        if registry is not self._registry:
            raise ValueError("history admission Registry mismatch")
        if observation.state not in TERMINAL_STATES:
            return registry.publish(run_id, generation, observation, register=register)
        status, metric = registry.publish_with_history(run_id, generation, observation,
                                                       register=register)
        if status != "accepted":
            return status
        try:
            packet = project_terminal_observation(run_id, observation)
            result = self._writer.submit(packet, metric_packets=() if metric is None else (metric,))
            if type(result) is not str or result not in _ADMISSION_RESULTS:
                result = "unavailable"
        except Exception:
            # The terminal transition is already accepted. Do not retry,
            # expose exception text, or turn a queue failure into a live NACK.
            result = "unavailable"
        with self._receipt_lock:
            self._counts[result] += 1
            if metric is None:
                self._missing_metrics += 1
        return status

    def snapshot(self):
        """Bounded detached counters; queued is not a persistence receipt.

        Under the serial caller contract one Registry can accept at most
        its configured maximum number of distinct terminal transitions.
        """
        with self._receipt_lock:
            return {"terminal_accepted": sum(self._counts.values()),
                    "missing_metrics": self._missing_metrics,
                    "admission": dict(self._counts)}
