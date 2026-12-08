"""Internal disposable service fixture, not a production activation API.

A single serial owner supplies an already initialized, trusted dedicated
v2 database. No environment/CLI hook, provisioning, recovery, or live
history query. The caller must keep the fixture isolated until all writer
work has stopped and must reconcile any uncertain outcome.
"""
from pathlib import Path

from .central_history_path import read_offline_history_page_v2
from .central_history_writer import DisposableHistoryWriter
from .central_history_admission import HistoryAdmission
from .central_history_owner import HistoryOwnerLease


def _overlaps(left, right):
    return left == right or left in right.parents or right in left.parents


class DisposableHistorySession:
    """One-use fixture session; receipt is read only after service returns."""

    def __init__(self, directory, *, enable_queries=False):
        if not isinstance(directory, (str, Path)):
            raise ValueError("invalid fixture directory")
        if type(enable_queries) is not bool:
            raise ValueError("invalid fixture query option")
        self._enable_queries = enable_queries
        self._directory = Path(directory)
        if (not self._directory.is_absolute() or ".." in self._directory.parts
                or self._directory == self._directory.parent):
            raise ValueError("invalid fixture directory")
        self._status = "new"
        self._writer = None
        self._admission = None

    @property
    def is_new(self):
        return self._status == "new"

    def start(self, registry, runtime_dir, pki_dir=None):
        if not self.is_new:
            raise ValueError("fixture session already used")
        self._status = "unavailable"
        lease = None
        try:
            path = self._directory.resolve()
            excluded = [Path(runtime_dir).resolve(), Path(__file__).resolve().parents[2]]
            if pki_dir is not None:
                excluded.append(Path(pki_dir).resolve())
            if any(_overlaps(path, other) for other in excluded):
                return None
            lease = HistoryOwnerLease.try_acquire(self._directory)
            if lease is None:
                return None
            view = read_offline_history_page_v2(self._directory)
            if view is None or view["store_version"] != 2:
                return None
            self._writer = DisposableHistoryWriter(self._directory, version=2,
                                                   enable_queries=self._enable_queries,
                                                   _owner_lease=lease)
            lease = None  # worker now owns the lifetime lease
            self._admission = HistoryAdmission(registry, self._writer)
            self._status = "active"
            return self._admission
        except Exception:
            if self._writer is not None:
                self.finish()
            return None
        finally:
            if lease is not None:
                lease.close()

    def dashboard_writer(self):
        """Internal fixture wiring; never a runtime configuration or credential."""
        return self._writer if self._status == "active" and self._enable_queries else None

    def finish(self):
        """Bound the join; never equate a stopped thread with persistence."""
        if self._writer is None:
            return
        try:
            self._status = ("worker_stopped" if self._writer.close(timeout=5)
                            else "drain_incomplete")
        except Exception:
            self._status = "drain_incomplete"

    def receipt(self):
        """No paths, raw packets, credentials, or durable-success assertion."""
        return {"status": self._status,
                "admission": (None if self._admission is None
                              else self._admission.snapshot()),
                "writer": None if self._writer is None else self._writer.snapshot()}
