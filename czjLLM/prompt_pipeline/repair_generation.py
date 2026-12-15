"""Opt-in, process-local evidence from actual fresh Producer prompt generation.

Source observation and repair scope are supplied by a future trusted caller.
This module checks their consistency; it does not authenticate an issuer,
reobserve ES/pipeline state, authorize dispatch or settle a repair.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import stat
from threading import Lock
from uuid import uuid4

from czjLLM.es_mode.quality_retry_slice_evidence import RepairEvidenceScope, MAX_SLICES
from czjLLM.es_mode.quality_retry_source_observation import SourceInputObservation

MAX_SOURCE_CHARS = 4_000_000
MAX_PROMPT_BYTES = 8_000_000


class RepairGenerationUnavailable(ValueError):
    """No private paths, text, or identity in the diagnostic."""


def _require(ok):
    if not ok:
        raise RepairGenerationUnavailable("repair generation unavailable")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _text_sha(text):
    return _sha(text.encode("utf-8"))


def _normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _identity(st):
    _require(stat.S_ISREG(st.st_mode) and st.st_ino > 0 and st.st_nlink == 1)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _safe(path):
    _require(not any(p.is_symlink() for p in (path, *path.parents)))


def _read_snapshot(path):
    _safe(path)
    before = _identity(path.lstat())
    _require(0 < before[2] <= MAX_PROMPT_BYTES)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as fp:
        opened = _identity(os.fstat(fp.fileno()))
        raw = fp.read(MAX_PROMPT_BYTES + 1)
        closed = _identity(os.fstat(fp.fileno()))
    after = _identity(path.lstat())
    _require(before == opened == closed == after and len(raw) == before[2])
    _safe(path)
    return before, raw


@dataclass(frozen=True)
class GeneratedRepairSlice:
    scope: RepairEvidenceScope = field(repr=False)
    generation_id: str = field(repr=False)
    slot: int
    basename: str = field(repr=False)
    file_identity: tuple[int, int, int, int] = field(repr=False)
    raw_sha256: str = field(repr=False)
    prompt_text_sha256: str = field(repr=False)


class RepairGenerationCapture:
    """Single-use capture, abandoned irreversibly on any incomplete generation.

    No raw source or rendered prompt is kept in the sealed receipts.
    A daemon that finishes after a timeout cannot revive a capture.
    """

    def __init__(self, scope, source, *, input_col, expected_input, task):
        try:
            _require(type(scope) is RepairEvidenceScope and type(source) is SourceInputObservation)
            _require(type(input_col) is str and 0 < len(input_col) <= 96)
            _require(type(expected_input) is str and 0 < len(expected_input) <= MAX_SOURCE_CHARS
                     and bool(expected_input.strip()) and type(task) is str and bool(task.strip()))
            encoded = json.dumps(["es-input-v1", [(input_col, expected_input)]],
                                 ensure_ascii=True, separators=(",", ":")).encode("ascii")
            _require(source.input_sha256 == _sha(encoded)
                     and source.scoped_document_revision() == scope.identity.source_document_id)
            self._source_sha = _text_sha(expected_input)
            self._task_sha = _text_sha(task)
        except Exception:
            raise RepairGenerationUnavailable("repair generation unavailable") from None
        self._scope = scope
        self._generation = uuid4().hex
        self._lock = Lock()
        self._state = "new"
        self._slots = ()
        self._records = {}
        self._todo = None

    @property
    def generation_id(self):
        return self._generation

    def start(self, text, task):
        with self._lock:
            _require(self._state == "new")
            _require(type(text) is str and type(task) is str
                     and _text_sha(text) == self._source_sha
                     and _text_sha(task) == self._task_sha)
            self._state = "started"

    def plan(self, raw_source, task, chunks):
        with self._lock:
            _require(self._state == "started" and type(raw_source) is str and type(task) is str
                     and _text_sha(raw_source) == self._source_sha
                     and _text_sha(task) == self._task_sha)
            _require(type(chunks) in (list, tuple) and 1 <= len(chunks) <= MAX_SLICES
                     and all(type(part) is str and bool(part.strip()) for part in chunks))
            self._slots = tuple(_text_sha(part) for part in chunks)
            self._state = "planned"

    def record(self, slot, chunk, task, path, prompt, opened_identity):
        try:
            p = Path(path)
            ident, raw = _read_snapshot(p)
            # NTFS may finalize mtime at close. Require the same file/size
            # and exact bytes from this exclusive write, not just its name.
            _require(ident[:3] == opened_identity[:3])
            expected = prompt.replace("\n", os.linesep).encode("utf-8")
            _require(raw == expected)
            normalized = _normalize(raw.decode("utf-8"))
            with self._lock:
                _require(self._state == "planned" and type(slot) is int
                         and 0 <= slot < len(self._slots) and slot not in self._records
                         and _text_sha(chunk) == self._slots[slot]
                         and _text_sha(task) == self._task_sha)
                _require(p.parent.name == "TODO"
                         and p.name == f"{slot:0{len(str(len(self._slots)))}d}.txt"
                         and (self._todo is None or self._todo == p.parent))
                self._todo = p.parent
                self._records[slot] = GeneratedRepairSlice(
                    self._scope, self._generation, slot, p.name, ident,
                    _sha(raw), _text_sha(normalized))
        except Exception:
            self.abandon()
            raise RepairGenerationUnavailable("repair generation unavailable") from None

    def abandon(self):
        with self._lock:
            self._state = "abandoned"
            self._records.clear()
            self._slots = ()
            self._todo = None

    def seal(self, item_dir):
        try:
            root = Path(item_dir)
            with self._lock:
                _require(self._state == "planned" and self._todo == root / "TODO"
                         and set(self._records) == set(range(len(self._slots))))
                _safe(root)
                _safe(self._todo)
                receipts = {r.basename: r for r in self._records.values()}
                _require(set(p.name for p in self._todo.iterdir()) == set(receipts))
                for name, receipt in receipts.items():
                    ident, raw = _read_snapshot(self._todo / name)
                    _require(ident == receipt.file_identity and _sha(raw) == receipt.raw_sha256)
                for name in ("RUNNING", "Success"):
                    path = root / name
                    _require(not path.is_symlink())
                    if path.exists():
                        _require(path.is_dir() and not any(path.iterdir()))
                self._state = "sealed"
                self._records.clear()
                self._slots = ()
                self._todo = None
                return receipts
        except Exception:
            self.abandon()
            raise RepairGenerationUnavailable("repair generation unavailable") from None

@dataclass(frozen=True)
class ClaimedRepairSlice:
    """One local claim handoff, not authorization or a Worker result."""
    receipt: GeneratedRepairSlice = field(repr=False)
    registry_generation: str = field(repr=False)
    queue_claim_event_id: str = field(repr=False)


def _matches_generated_file(receipt, path):
    try:
        p = Path(path)
        _require(type(receipt) is GeneratedRepairSlice
                 and type(receipt.scope) is RepairEvidenceScope
                 and p.name == receipt.basename)
        identity, raw = _read_snapshot(p)
        return (identity == receipt.file_identity
                and _sha(raw) == receipt.raw_sha256
                and _text_sha(_normalize(raw.decode("utf-8"))) == receipt.prompt_text_sha256)
    except Exception:
        return False


def reserve_generated_repair_handoff(registry, item_dir, source):
    """Consume a fresh slot before the real move, even if validation fails."""
    from .runtime_support.load_meter import RepairReservation

    ticket = None
    try:
        p = Path(source)
        root = Path(item_dir)
        ticket = registry.reserve_repair_handoff(str(item_dir), p.name)
        if (type(ticket) is RepairReservation
                and ticket.item_dir == str(item_dir)
                and ticket.basename == p.name
                and p.parent == root / "TODO"
                and _matches_generated_file(ticket.receipt, p)):
            return ticket
    except Exception:
        pass
    retire_generated_repair_handoff(registry, ticket)
    return None


def retire_generated_repair_handoff(registry, ticket):
    # A successful bind already consumed the reservation; retirement is then
    # a no-op. A failed move or observation must not leave a usable ticket.
    if ticket is not None:
        try:
            registry.retire_repair_handoff(ticket)
        except Exception:
            pass


def bind_generated_repair_claim(registry, ticket, prompt_file, claim_id):
    """Bind only the explicit current Queue observation and original file."""
    from .runtime_support.queue_observation import verified_claim_observation
    from .runtime_support.load_meter import RepairReservation

    try:
        p = Path(prompt_file)
        if (type(ticket) is RepairReservation
                and p.parent == Path(ticket.item_dir) / "RUNNING"
                and p.name == ticket.basename
                and _matches_generated_file(ticket.receipt, p)
                and verified_claim_observation(p, claim_id) == claim_id
                and type(claim_id) is str and bool(claim_id)):
            return registry.bind_repair_claim(ticket, claim_id) is True
    except Exception:
        pass
    return False


def take_verified_repair_handoff(registry, item_dir, prompt_file, claim_id):
    """Consume once, verify current RUNNING bytes, never search for an ID.

    No post-take generation liveness, effective pipeline/ES reobservation,
    sent prompt or Worker result proof. A miss must never authorize repair
    settlement; future dispatch admission is a separate gate.
    """
    from .runtime_support.queue_observation import verified_claim_observation
    from .runtime_support.load_meter import RepairReservation

    try:
        p = Path(prompt_file)
        if p.parent != Path(item_dir) / "RUNNING":
            return None
        ticket = registry.take_claimed_repair_handoff(str(item_dir), p.name, claim_id)
        if (type(ticket) is RepairReservation
                and ticket.item_dir == str(item_dir) and ticket.basename == p.name
                and _matches_generated_file(ticket.receipt, p)
                and verified_claim_observation(p, claim_id) == claim_id
                and type(claim_id) is str and bool(claim_id)):
            return ClaimedRepairSlice(ticket.receipt, ticket.generation, claim_id)
    except Exception:
        pass
    return None
