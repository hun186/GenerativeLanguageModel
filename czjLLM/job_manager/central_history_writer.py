"""CENTRAL-06C5: bounded disposable background history writer.

Explicit opt-in object, not a service integration. The existing offline
append owns all database operations. Queue admission is never a durable ACK.
"""
from collections import OrderedDict, deque
import json
import math
from pathlib import Path
import sys
import threading
import time

from .central_history_path import append_offline_history, append_offline_history_v2
from .central_terminal_history import decode_terminal_history, MAX_HISTORY_BATCH_BYTES
from .central_terminal_history_store import _paired_input
from .central_run_registry import DEFAULT_MAX_RUNS, _identifier
from .central_history_query import read_offline_history_view, MAX_HISTORY_VIEW_BYTES
from .central_history_metrics import MAX_METRIC_RECORD_BYTES

MAX_PENDING_BATCHES = 8
MAX_SUBMITTED_BATCHES = 4096
QUERY_TTL_SECONDS = 2.0
QUERY_INTERVAL_SECONDS = 1.0
MAX_QUERY_CACHE_PAGES = 4
MAX_QUERY_CACHE_BYTES = MAX_HISTORY_VIEW_BYTES
MAX_QUERY_COUNTER = (1 << 31) - 1
_QUERY_REASONS = ("invalid_request", "closed", "lock_contention", "write_priority",
                  "cache_hit", "cache_unavailable", "same_cursor_pending",
                  "other_cursor_busy", "rate_limited", "scheduled")
_QUERY_READ_RESULTS = ("ready", "unavailable", "invalidated")
_RESULTS = frozenset({"accepted", "duplicate", "identity_conflict",
                      "capacity_exceeded", "invalid_request"})


class DisposableHistoryWriter:
    """Single worker, bounded pending payloads including the in-flight batch.

    No disk operation under the condition lock; no auto-retry. An uncertain
    result stops admission and discards queued batches visibly, requiring
    explicit reconciliation. Aggregate counts describe batches, not runs.
    """

    def __init__(self, directory, *, capacity=MAX_PENDING_BATCHES, version=1,
                 enable_queries=False, _owner_lease=None):
        if sys.platform != "linux":
            raise ValueError("history writer requires Linux")
        if not isinstance(directory, (str, Path)):
            raise ValueError("invalid history directory")
        path = Path(directory)
        if not path.is_absolute() or ".." in path.parts or path == path.parent:
            raise ValueError("invalid history directory")
        if type(capacity) is not int or not 1 <= capacity <= MAX_PENDING_BATCHES:
            raise ValueError("invalid history queue capacity")
        if type(version) is not int or version not in (1, 2):
            raise ValueError("invalid history writer version")
        if type(enable_queries) is not bool or (enable_queries and version != 2):
            raise ValueError("queries require explicit v2 writer")
        if _owner_lease is not None:
            from .central_history_owner import HistoryOwnerLease
            if (type(_owner_lease) is not HistoryOwnerLease or version != 2
                    or not _owner_lease.matches(path)):
                raise ValueError("invalid history owner lease")
        self._owner_lease = _owner_lease
        self._queries = enable_queries
        self._query_pending = None
        self._query_active = None
        self._query_cache = OrderedDict()
        self._query_last_started = None
        # Separate tiny receipt lock; never taken by write submission.
        self._query_receipt_lock = threading.Lock()
        self._query_reasons = dict.fromkeys(_QUERY_REASONS, 0)
        self._query_read_results = dict.fromkeys(_QUERY_READ_RESULTS, 0)
        self._version = version
        self._results = _RESULTS | ({"unsupported_version", "storage_budget_exceeded"}
                                    if version == 2 else set())
        self._directory = path
        self._capacity = capacity
        self._condition = threading.Condition()
        self._queue = deque()
        self._in_flight = False
        self._closing = False
        self._halted = False
        self._submitted = 0
        self._counts = dict.fromkeys(sorted(self._results | {"uncertain", "discarded"}), 0)
        self._thread = threading.Thread(target=self._run_owned, daemon=True,
                                        name="central-disposable-history")
        self._thread.start()

    @property
    def version(self):
        return self._version

    def submit(self, packet, *, metric_packets=()):
        """Bounded validation and nonblocking admission, never disk I/O.

        V2 preserves the existing combined per-batch byte budget (128 KiB).
        Oversized pairs are refused, never silently stripped or split.
        """
        data = decode_terminal_history(packet)
        if data is None or not data["records"]:
            return "invalid_request"
        if type(metric_packets) not in (tuple, list) or len(metric_packets) > DEFAULT_MAX_RUNS:
            return "invalid_request"
        metrics = tuple(metric_packets[:DEFAULT_MAX_RUNS + 1])
        if self._version == 1:
            if metrics:
                return "invalid_request"
        else:
            if any(type(m) is not bytes or not 0 < len(m) <= MAX_METRIC_RECORD_BYTES
                   for m in metrics):
                return "invalid_request"
            if len(packet) + sum(map(len, metrics)) > MAX_HISTORY_BATCH_BYTES:
                return "batch_too_large"
            if _paired_input(packet, metrics) is None:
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
            self._queue.append((packet, metrics))
            self._submitted += 1
            self._query_cache.clear()
            self._condition.notify()
            return "queued"
        finally:
            self._condition.release()

    @property
    def queries_enabled(self):
        return self._queries

    def _query_count(self, counters, reason):
        with self._query_receipt_lock:
            counters[reason] = min(MAX_QUERY_COUNTER, counters[reason] + 1)

    def _query_reply(self, reason, status, payload=None):
        self._query_count(self._query_reasons, reason)
        return status, payload

    def request_history_page(self, *, after=None):
        """Nonblocking cache/poll admission; no database or serialization work.

        At most one outstanding cursor and four immutable cached responses.
        The combined payload budget is unchanged from the old single page.
        A ready page is a recent selected-page observation, not a live
        snapshot or a persistence receipt. Writes invalidate the cache.
        """
        if not self._queries:
            return "disabled", None
        if after is not None and (type(after) is not str or len(after) != 32):
            return self._query_reply("invalid_request", "invalid_request")
        if after is not None:
            try:
                _identifier(after)
            except ValueError:
                return self._query_reply("invalid_request", "invalid_request")
        if not self._condition.acquire(blocking=False):
            return self._query_reply("lock_contention", "busy")
        try:
            if self._closing or self._halted:
                return self._query_reply("closed", "closed")
            if self._queue or self._in_flight:
                return self._query_reply("write_priority", "busy")
            now = time.monotonic()
            self._expire_query_cache(now)
            if after in self._query_cache:
                payload, _ = self._query_cache[after]
                self._query_cache.move_to_end(after)
                return (self._query_reply("cache_hit", "ready", payload) if payload is not None
                        else self._query_reply("cache_unavailable", "unavailable"))
            outstanding = self._query_active or self._query_pending
            if outstanding is not None:
                return (self._query_reply("same_cursor_pending", "pending") if outstanding[0] == after
                        else self._query_reply("other_cursor_busy", "busy"))
            if (self._query_last_started is not None
                    and now - self._query_last_started < QUERY_INTERVAL_SECONDS):
                return self._query_reply("rate_limited", "busy")
            self._query_pending = (after,)
            self._condition.notify()
            return self._query_reply("scheduled", "pending")
        finally:
            self._condition.release()

    def _expire_query_cache(self, now):
        # Called under the condition lock; LRU order is not expiry order.
        for key, (_, completed) in tuple(self._query_cache.items()):
            if now - completed >= QUERY_TTL_SECONDS:
                del self._query_cache[key]

    def _store_query_cache(self, key, payload, now):
        # All payloads are immutable and independently size-checked by
        # _read_query. A negative result uses one entry, no payload bytes.
        self._expire_query_cache(now)
        self._query_cache.pop(key, None)
        if payload is not None and len(payload) > MAX_QUERY_CACHE_BYTES:
            return
        self._query_cache[key] = (payload, now)
        while (len(self._query_cache) > MAX_QUERY_CACHE_PAGES
               or sum(len(p) for p, _ in self._query_cache.values()
                      if p is not None) > MAX_QUERY_CACHE_BYTES):
            self._query_cache.popitem(last=False)

    def _owner_current(self):
        return self._owner_lease is None or self._owner_lease.matches(self._directory)

    def _read_query(self, after):
        try:
            if not self._owner_current():
                return None
            view = read_offline_history_view(self._directory, after=after)
            if not self._owner_current():
                return None
            if view is None or view["store_version"] != 2:
                return None
            payload = json.dumps(view, ensure_ascii=True, allow_nan=False,
                                 sort_keys=True, separators=(",", ":")).encode("ascii")
            return payload if len(payload) <= MAX_HISTORY_VIEW_BYTES else None
        except Exception:
            return None

    def _run_owned(self):
        try:
            self._run()
        finally:
            # The worker, not a timed-out join caller, releases ownership.
            # No further filesystem operations occur after this point.
            with self._condition:
                self._closing = True
                self._query_pending = None
                self._query_cache.clear()
                self._condition.notify_all()
            if self._owner_lease is not None:
                self._owner_lease.close()

    def _run(self):
        while True:
            query = None
            with self._condition:
                while not self._queue and self._query_pending is None and not self._closing:
                    self._condition.wait()
                if self._queue:
                    packet, metrics = self._queue.popleft()
                    self._in_flight = True
                elif self._closing:
                    return
                else:
                    query = self._query_pending
                    self._query_pending = None
                    self._query_active = query
                    self._query_last_started = time.monotonic()
                    revision = self._submitted
            if query is not None:
                payload = self._read_query(query[0])
                with self._condition:
                    self._query_active = None
                    if not self._closing and self._submitted == revision:
                        self._store_query_cache(query[0], payload, time.monotonic())
                        outcome = "ready" if payload is not None else "unavailable"
                    else:
                        outcome = "invalidated"
                    self._query_count(self._query_read_results, outcome)
                    self._condition.notify_all()
                continue
            try:
                result = None
                if self._owner_current():
                    result = (append_offline_history_v2(self._directory, packet, metrics)
                              if self._version == 2 else append_offline_history(self._directory, packet))
                if (not self._owner_current() or type(result) is not str
                        or result not in self._results):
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
                    self._query_pending = None
                    self._query_cache.clear()
                self._condition.notify_all()

    def snapshot(self):
        """Detached numeric receipt; queued/active never means persisted."""
        with self._condition:
            receipt = {"submitted": self._submitted, "queued": len(self._queue),
                       "in_flight": int(self._in_flight), "capacity": self._capacity,
                       "closing": self._closing, "halted": self._halted,
                       "results": dict(self._counts)}
        if self._queries:
            with self._query_receipt_lock:
                receipt["query"] = {"request_reasons": dict(self._query_reasons),
                                    "read_results": dict(self._query_read_results),
                                    "counter_limit": MAX_QUERY_COUNTER}
        return receipt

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
            self._query_pending = None
            self._query_cache.clear()
            self._condition.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive()
