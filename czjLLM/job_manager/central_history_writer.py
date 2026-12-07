"""CENTRAL-06C5: bounded disposable background history writer.

Explicit opt-in object, not a service integration. The existing offline
append owns all database operations. Queue admission is never a durable ACK.
"""
from collections import deque
import math
from pathlib import Path
import sys
import threading

from .central_history_path import append_offline_history
from .central_terminal_history import decode_terminal_history

MAX_PENDING_BATCHES = 8
MAX_SUBMITTED_BATCHES = 4096
_RESULTS = frozenset({"accepted", "duplicate", "identity_conflict",
                      "capacity_exceeded", "invalid_request"})


class DisposableHistoryWriter:
    """Single worker, bounded pending payloads including the in-flight batch.

    No disk operation under the condition lock; no auto-retry. An uncertain
    result stops admission and discards queued batches visibly, requiring
    explicit reconciliation. Aggregate counts describe batches, not runs.
    """

    def __init__(self, directory, *, capacity=MAX_PENDING_BATCHES):
        if sys.platform != "linux":
            raise ValueError("history writer requires Linux")
        if not isinstance(directory, (str, Path)):
            raise ValueError("invalid history directory")
        path = Path(directory)
        if not path.is_absolute() or ".." in path.parts or path == path.parent:
            raise ValueError("invalid history directory")
        if type(capacity) is not int or not 1 <= capacity <= MAX_PENDING_BATCHES:
            raise ValueError("invalid history queue capacity")
        self._directory = path
        self._capacity = capacity
        self._condition = threading.Condition()
        self._queue = deque()
        self._in_flight = False
        self._closing = False
        self._halted = False
        self._submitted = 0
        self._counts = dict.fromkeys(sorted(_RESULTS | {"uncertain", "discarded"}), 0)
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="central-disposable-history")
        self._thread.start()

    def submit(self, packet):
        """Bounded validation and nonblocking admission, never disk I/O."""
        data = decode_terminal_history(packet)
        if data is None or not data["records"]:
            return "invalid_request"
        if not self._condition.acquire(blocking=False):
            return "busy"
        try:
            if self._closing or self._halted:
                return "closed"
            if self._submitted >= MAX_SUBMITTED_BATCHES:
                return "submission_limit"
            if len(self._queue) + int(self._in_flight) >= self._capacity:
                return "queue_full"
            self._queue.append(packet)
            self._submitted += 1
            self._condition.notify()
            return "queued"
        finally:
            self._condition.release()

    def _run(self):
        while True:
            with self._condition:
                while not self._queue and not self._closing:
                    self._condition.wait()
                if not self._queue:
                    return
                packet = self._queue.popleft()
                self._in_flight = True
            try:
                result = append_offline_history(self._directory, packet)
                if type(result) is not str or result not in _RESULTS:
                    result = "uncertain"
            except Exception:
                # No raw path, exception or data retention.
                result = "uncertain"
            with self._condition:
                self._in_flight = False
                self._counts[result] += 1
                if result == "uncertain":
                    self._halted = self._closing = True
                    self._counts["discarded"] += len(self._queue)
                    self._queue.clear()
                self._condition.notify_all()

    def snapshot(self):
        """Detached numeric receipt; queued/active never means persisted."""
        with self._condition:
            return {"submitted": self._submitted, "queued": len(self._queue),
                    "in_flight": int(self._in_flight), "capacity": self._capacity,
                    "closing": self._closing, "halted": self._halted,
                    "results": dict(self._counts)}

    def close(self, *, timeout=0):
        """Stop admission, request drain, wait at most the supplied join budget.

        False means a worker is still alive, not a completed drain. A process
        exit may lose pending data. True does not imply persistence of all
        batches; inspect snapshot results. Never hold the lock across join.
        """
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 <= timeout <= 5):
            raise ValueError("invalid history drain timeout")
        with self._condition:
            self._closing = True
            self._condition.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive()
