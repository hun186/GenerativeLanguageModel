"""Load-meter and item-registry helpers for prompt pipeline execution."""

import errno
import os
import threading
import time
import uuid
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path

from czjLLM.utilities.atomic_io import atomic_write_json, robust_json_read


def _oswalk_files(root):
    for path in Path(root).rglob("*"):
        if path.is_file():
            yield str(path)


def _normalized_parent_path(filename):
    return str(Path(filename).parent).replace(os.sep, "/")


MAX_REPAIR_REGISTRY_SLOTS = 256


@dataclass(frozen=True, eq=False)
class RepairReservation:
    """Opaque process-local ticket; possession is not repair authorization."""
    item_dir: str = field(repr=False)
    basename: str = field(repr=False)
    generation: str = field(repr=False)
    receipt: object = field(repr=False)


def _valid_repair_claim_id(value):
    if type(value) is not str or len(value) != 32:
        return False
    try:
        parsed = uuid.UUID(hex=value)
    except ValueError:
        return False
    return parsed.hex == value and parsed.version == 4


def _repair_registration(handoffs):
    """Only freeze bounded caller-supplied receipt references, not their origin.

    A future trusted Producer must provide immutable scope/file receipts.
    The Registry must not infer provenance from a basename, payload or count.
    """
    if handoffs is None:
        return None
    if type(handoffs) is not dict or not 1 <= len(handoffs) <= MAX_REPAIR_REGISTRY_SLOTS:
        raise ValueError("invalid repair registration")
    if any(type(name) is not str or not name.endswith(".txt")
           or len(name) > 255 or name in (".txt", "..txt")
           or any(ch in name for ch in ("/", "\\", "\x00", ":"))
           or value is None for name, value in handoffs.items()):
        raise ValueError("invalid repair registration")
    return {"generation": uuid.uuid4().hex, "pending": dict(handoffs),
            "expected": tuple(sorted(handoffs.items())),
            "reserved": {}, "bound": {}, "taken": {}, "used_claims": set()}


class ItemsRegistry:
    """
    執行緒安全：註冊「每列」的 item 目錄（含 TODO/Success）與對應 pk、暫存 txt。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self._source_handoffs = {}
        self._claimed_source_handoffs = {}
        self._repair_registrations = {}
        self._items = {}  # item_dir -> {"pk":..., "temp_txt":...}

    def add(self, item_dir, pk, temp_txt, comb_back_fn, *, source_handoffs=None,
            repair_handoffs=None):
        # Optional, process-local evidence path; no new caller is enabled.
        # Validate before replacing an existing row.
        repair = _repair_registration(repair_handoffs)
        with self.lock:
            self._repair_registrations.pop(item_dir, None)
            if repair is not None:
                self._repair_registrations[item_dir] = repair
            self._items[item_dir] = {
                "pk": pk,
                "temp_txt": temp_txt,
                "CombBackFN": comb_back_fn,
            }
            self._source_handoffs.pop(item_dir, None)
            self._claimed_source_handoffs.pop(item_dir, None)
            if source_handoffs:
                self._source_handoffs[item_dir] = dict(source_handoffs)

    def take_source_handoff(self, item_dir, basename):
        """Retire any previous claim and consume the pending fresh receipt."""
        with self.lock:
            claimed = self._claimed_source_handoffs.get(item_dir)
            if claimed is not None:
                claimed.pop(basename, None)
                if not claimed:
                    self._claimed_source_handoffs.pop(item_dir, None)
            records = self._source_handoffs.get(item_dir)
            if records is None:
                return None
            record = records.pop(basename, None)
            if not records:
                self._source_handoffs.pop(item_dir, None)
            return record

    def bind_source_claim(self, item_dir, basename, claim_id, record):
        """Bind only the receipt consumed at the actual first claim attempt."""
        with self.lock:
            if item_dir not in self._items or not claim_id or record is None:
                return
            self._claimed_source_handoffs.setdefault(item_dir, {})[basename] = (claim_id, record)

    def take_claimed_source_handoff(self, item_dir, basename, claim_id):
        """Consume once and only for the exact current claim."""
        with self.lock:
            records = self._claimed_source_handoffs.get(item_dir)
            if records is None:
                return None
            bound = records.pop(basename, None)
            if not records:
                self._claimed_source_handoffs.pop(item_dir, None)
            return bound[1] if bound is not None and bound[0] == claim_id else None

    def reserve_repair_handoff(self, item_dir, basename):
        """Consume fresh registration slot before an explicit claim attempt.

        A subsequent attempt for this slot retires older reserved/bound
        evidence, even if it has no fresh receipt. Never infer a generation
        from the current filename. Legacy source handoffs are independent.
        """
        with self.lock:
            row = self._repair_registrations.get(item_dir)
            if row is None:
                return None
            row["reserved"].pop(basename, None)
            row["bound"].pop(basename, None)
            row["taken"].pop(basename, None)
            if basename not in row["pending"]:
                return None
            ticket = RepairReservation(item_dir, basename, row["generation"],
                                       row["pending"].pop(basename))
            row["reserved"][basename] = ticket
            return ticket

    def bind_repair_claim(self, ticket, claim_id):
        """Bind a current exact ticket once. Caller verifies actual Queue I/O."""
        if type(ticket) is not RepairReservation or not _valid_repair_claim_id(claim_id):
            return False
        with self.lock:
            row = self._repair_registrations.get(ticket.item_dir)
            if (row is None or row["generation"] != ticket.generation
                    or row["reserved"].get(ticket.basename) is not ticket
                    or claim_id in row["used_claims"]):
                return False
            row["reserved"].pop(ticket.basename)
            row["bound"][ticket.basename] = (claim_id, ticket)
            # Keep IDs after take, bounded by the original manifest size.
            row["used_claims"].add(claim_id)
            return True

    def retire_repair_handoff(self, ticket):
        """Failed/abandoned claim cannot retry with the same reservation."""
        if type(ticket) is not RepairReservation:
            return False
        with self.lock:
            row = self._repair_registrations.get(ticket.item_dir)
            if (row is None or row["generation"] != ticket.generation
                    or row["reserved"].get(ticket.basename) is not ticket):
                return False
            row["reserved"].pop(ticket.basename)
            return True

    def take_claimed_repair_handoff(self, item_dir, basename, claim_id):
        """Return the exact one-shot ticket, not an authenticated result.

        A mismatched lookup does not consume another claim. The caller must
        independently verify raw file identity/bytes and explicit Queue
        receipt, and must not use a taken ticket to authorize settlement.
        """
        if not _valid_repair_claim_id(claim_id):
            return None
        with self.lock:
            row = self._repair_registrations.get(item_dir)
            bound = row["bound"].get(basename) if row else None
            if bound is None or bound[0] != claim_id:
                return None
            claim, ticket = row["bound"].pop(basename)
            row["taken"][basename] = (claim, ticket)
            return ticket

    def repair_dispatch_snapshot(self, item_dir):
        """Bounded process-local original slots and current consumed claims.

        Not a durable or authenticated dispatch manifest. Receipt objects are
        supplied by the caller; consumers must require immutable typed values.
        Re-reserving a slot, replacement or removal retires prior associations.
        """
        with self.lock:
            row = self._repair_registrations.get(item_dir)
            if row is None:
                return None
            return (row["generation"], row["expected"],
                    tuple(sorted(row["taken"].items())))

    def list_items(self):
        with self.lock:
            return dict(self._items)

    def get(self, item_dir):
        with self.lock:
            return self._items.get(item_dir)

    def update(self, item_dir, **fields):
        with self.lock:
            if item_dir in self._items:
                self._items[item_dir].update(fields)

    def remove(self, item_dir):
        with self.lock:
            self._items.pop(item_dir, None)
            self._repair_registrations.pop(item_dir, None)
            self._source_handoffs.pop(item_dir, None)
            self._claimed_source_handoffs.pop(item_dir, None)


def meter_path_init(ctx):
    """
    建議：檔名含 session 起始時間、pid 與短 UUID，避免不同主程序互蓋。

    Watchdog 的「多久沒有分片完成」判斷只應觀察本主程序自己的
    meter。若自動排程在同一秒啟動多個主程序，單靠秒級 timestamp
    可能產生相同檔名，導致 completed/pending/running 互相污染並誤判。
    """
    if not hasattr(ctx, "session_start_ts"):
        ctx.session_start_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if not hasattr(ctx, "session_run_id"):
        ctx.session_run_id = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
    base_dir = getattr(ctx, "meter_dir", getattr(ctx, "PGMSubDir", "."))
    base_dir = os.path.join(base_dir, "logs")
    os.makedirs(base_dir, exist_ok=True)
    fn = os.path.join(base_dir, f"loadmeter_{ctx.session_start_ts}_{ctx.session_run_id}.json")
    init = {"rows": {}, "queue": {"pending": 0, "running": 0}}
    atomic_write_json(fn, init)
    return fn


def meter_init(meter_fn, ctx, low=None, high=None):
    low = low if low is not None else getattr(ctx, "n_process", 4) * 2
    high = high if high is not None else getattr(ctx, "n_process", 4) * 3
    data = {
        "session_id": getattr(ctx, "session_start_ts", ""),
        "session_run_id": getattr(ctx, "session_run_id", ""),
        # The run mode is a fixed non-payload enum for incident diagnostics.
        "run_mode": (str(getattr(ctx, "mode", "")).lower()
                     if str(getattr(ctx, "mode", "")).lower() in {
                         "sql", "table", "es", "csv", "excel", "txt", "text",
                         "sqlite", "file",
                     } else "unknown"),
        "pid": os.getpid(),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "thresholds": {"low": low, "high": high},
        "workers": {"n_process": getattr(ctx, "n_process", 4)},
        "queue": {"pending": 0, "running": 0, "completed": 0},
        "rows": {},
    }
    atomic_write_json(meter_fn, data)
    return data


def meter_read(meter_fn):
    # 讀取時容忍 PermissionError/半寫入狀態
    return robust_json_read(
        meter_fn,
        default_factory=lambda: {"rows": {}, "queue": {"pending": 0, "running": 0}},
        retries=20,
        delay=0.05,
    )


def meter_update(meter_fn: str, mutator):
    lock = _lock_path(meter_fn)
    fd = _acquire_file_lock(lock)
    try:
        if fd is None:
            time.sleep(0.05)
            fd = _acquire_file_lock(lock)
            if fd is None:
                return meter_read(meter_fn)

        d = meter_read(meter_fn)
        if not isinstance(d, dict):
            d = {"rows": {}, "queue": {"pending": 0, "running": 0}}
        mutator(d)
        atomic_write_json(meter_fn, d)
        return d
    finally:
        if fd is not None:
            _release_file_lock(fd, lock)


def _lock_path(meter_fn: str) -> str:
    return meter_fn + ".lck"


def _acquire_file_lock(lock_path: str, timeout: float = 10.0, stale: float = 120.0):
    """用 O_CREAT|O_EXCL 建 .lck；逾時或過期自動清除。回傳 fd 或 None。"""
    start = time.time()
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}:{threading.get_ident()}:{time.time()}".encode())
            return fd
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > stale:
                    os.remove(lock_path)
                    continue
            except FileNotFoundError:
                pass
            if time.time() - start > timeout:
                return None
            time.sleep(0.03)


def _release_file_lock(fd, lock_path: str):
    if fd is None:
        return
    try:
        os.close(fd)
    finally:
        try:
            os.remove(lock_path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def safe_unlink(path: str, retries: int = 5, delay: float = 0.1) -> None:
    for _ in range(retries):
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(delay)
        except OSError as e:
            if e.errno in (errno.EBUSY, errno.ETXTBSY):
                time.sleep(delay)
            else:
                return


def find_item_dir_for(ctx, main_file_name: str) -> str:
    """
    從 ctx.prompt_dir 掃描出對應的 item 目錄（父級，底下有 TODO/Success）。
    """
    candidates = []
    for f in _oswalk_files(ctx.prompt_dir):
        parts = _normalized_parent_path(f).split("/")
        if parts[-1] in ["TODO", "Success"]:
            parent = "/".join(parts[:-1])
            parent_name = Path(parent).name
            if parent_name == main_file_name or parent_name.startswith(f"{main_file_name}_"):
                candidates.append(parent)
    uniq = list(set(candidates))
    if not uniq:
        raise RuntimeError(f"找不到 item 目錄：{main_file_name}")
    return uniq[0]
