"""Offline shape consistency for a complete repair slice set (Issue #313).

No authenticated origin, I/O, ledger transition or dispatch authority. All
inputs are caller-provided observations. Never infer a document repair result
from this check, a path hint, an audit OK flag, or a missing slice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from uuid import UUID

from .quality_retry_contract import RetryIdentity

MAX_SLICES = 256
_SHA256 = re.compile(r"[0-9a-f]{64}")


class SliceEvidenceUnavailable(ValueError):
    """Fixed diagnostic without source, prompt, result or identifier."""


def _require(condition):
    if not condition:
        raise SliceEvidenceUnavailable("repair slice evidence unavailable")


def _uuid(value, *, hex_form=False):
    _require(type(value) is str and len(value) == (32 if hex_form else 36))
    try:
        parsed = UUID(value)
    except ValueError:
        raise SliceEvidenceUnavailable("repair slice evidence unavailable") from None
    _require(parsed.version == 4 and
             value == (parsed.hex if hex_form else str(parsed)))


def _digest(value):
    _require(type(value) is str and _SHA256.fullmatch(value) is not None)


def _slot(value):
    _require(type(value) is int and 0 <= value < MAX_SLICES)


@dataclass(frozen=True)
class RepairEvidenceScope:
    identity: RetryIdentity = field(repr=False)
    attempt_id: str = field(repr=False)
    claim_revision: int

    def __post_init__(self):
        _require(type(self.identity) is RetryIdentity)
        _uuid(self.attempt_id)
        _require(type(self.claim_revision) is int and self.claim_revision >= 2)


@dataclass(frozen=True)
class ExpectedSlice:
    slot: int
    queue_claim_event_id: str = field(repr=False)
    prompt_sha256: str = field(repr=False)

    def __post_init__(self):
        _slot(self.slot)
        _uuid(self.queue_claim_event_id, hex_form=True)
        _digest(self.prompt_sha256)


@dataclass(frozen=True)
class SliceManifest:
    scope: RepairEvidenceScope = field(repr=False)
    slices: tuple[ExpectedSlice, ...] = field(repr=False)

    def __post_init__(self):
        _require(type(self.scope) is RepairEvidenceScope)
        _require(type(self.slices) is tuple and 1 <= len(self.slices) <= MAX_SLICES)
        _require(all(type(item) is ExpectedSlice for item in self.slices))
        _require(tuple(item.slot for item in self.slices) == tuple(range(len(self.slices))))
        _require(len({item.queue_claim_event_id for item in self.slices}) == len(self.slices))


@dataclass(frozen=True)
class LocalSliceObservation:
    scope: RepairEvidenceScope = field(repr=False)
    slot: int
    queue_claim_event_id: str = field(repr=False)
    worker_call_id: str = field(repr=False)
    prompt_sha256: str = field(repr=False)
    result_sha256: str = field(repr=False)

    def __post_init__(self):
        _require(type(self.scope) is RepairEvidenceScope)
        _slot(self.slot)
        _uuid(self.queue_claim_event_id, hex_form=True)
        _uuid(self.worker_call_id, hex_form=True)
        _digest(self.prompt_sha256)
        _digest(self.result_sha256)


class SliceSetShape(str, Enum):
    INCOMPLETE = "INCOMPLETE"
    COMPLETE_SHAPE_ONLY = "COMPLETE_SHAPE_ONLY"


@dataclass(frozen=True)
class SliceSetObservation:
    shape: SliceSetShape
    expected: int
    observed: int


def inspect_repair_slice_shape(manifest, observations) -> SliceSetObservation:
    """Compare a supplied single-stage manifest to supplied result observations.

    The manifest must eventually come from a trusted immutable dispatch
    boundary; this routine cannot establish that fact. A complete shape
    means one matching observation per expected slot, not actual execution,
    result authenticity, merged output provenance, quality or sink success.
    Duplicate, unexpected or conflicting observations fail closed. Missing
    observations never prove no work. Split/requeue/multi-stage lineage is
    deliberately unsupported by this first contract.
    """
    _require(type(manifest) is SliceManifest)
    _require(type(observations) is tuple and len(observations) <= MAX_SLICES)
    expected = {item.slot: item for item in manifest.slices}
    seen = set()
    calls = set()
    for item in observations:
        _require(type(item) is LocalSliceObservation and item.scope == manifest.scope)
        target = expected.get(item.slot)
        _require(target is not None and item.slot not in seen
                 and item.worker_call_id not in calls
                 and item.queue_claim_event_id == target.queue_claim_event_id
                 and item.prompt_sha256 == target.prompt_sha256)
        seen.add(item.slot)
        calls.add(item.worker_call_id)
    shape = (SliceSetShape.COMPLETE_SHAPE_ONLY if len(seen) == len(expected)
             else SliceSetShape.INCOMPLETE)
    return SliceSetObservation(shape, len(expected), len(seen))
