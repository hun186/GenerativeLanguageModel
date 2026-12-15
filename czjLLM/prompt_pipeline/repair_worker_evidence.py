"""Local observations from the real wrapper and single-stage Worker boundary.

Not authenticated provider receipts, dispatch permission, sink ACK, or a
durable repair result. The future trusted Consumer must supply a current
one-shot Queue handoff and independently verify scope/pipeline/liveness.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from .repair_generation import (
    ClaimedRepairSlice, MAX_PROMPT_BYTES, _matches_generated_file,
    _read_snapshot, _sha, _text_sha,
)
from .runtime_support.queue_observation import verified_claim_observation


@dataclass(frozen=True)
class ReturnedRepairCall:
    input_text_sha256: str = field(repr=False)
    sent_text_sha256: str = field(repr=False)
    response_text_sha256: str = field(repr=False)


@dataclass(frozen=True)
class LocalWorkerRepairEvidence:
    claim: ClaimedRepairSlice = field(repr=False)
    worker_call_id: str = field(repr=False)
    call: ReturnedRepairCall = field(repr=False)
    result_file_sha256: str = field(repr=False)


def _bounded_text(value):
    return (type(value) is str and 0 < len(value) <= MAX_PROMPT_BYTES
            and len(value.encode("utf-8")) <= MAX_PROMPT_BYTES)


def observe_returned_repair_call(original, sent, response):
    """Observe only one complete, ordinary text choice; no raw text retained."""
    try:
        choices = response.choices
        if len(choices) != 1:
            return None
        choice = choices[0]
        msg = choice.message
        result = msg.content
        if (choice.finish_reason != "stop" or getattr(msg, "tool_calls", None)
                or getattr(msg, "function_call", None)
                or not all(_bounded_text(x) for x in (original, sent, result))):
            return None
        return ReturnedRepairCall(_text_sha(original), _text_sha(sent), _text_sha(result))
    except Exception:
        return None


def verified_worker_repair_claim(claim, item_dir, prompt_file, content, claim_id):
    """Recheck actual current local bytes and the explicitly handed-off claim."""
    try:
        p = Path(prompt_file)
        if (type(claim) is ClaimedRepairSlice and item_dir
                and p.parent == Path(item_dir) / "RUNNING"
                and claim.queue_claim_event_id == claim_id
                and type(claim_id) is str and bool(claim_id)
                and _bounded_text(content)
                and _text_sha(content) == claim.receipt.prompt_text_sha256
                and _matches_generated_file(claim.receipt, p)
                and verified_claim_observation(p, claim_id) == claim_id):
            return claim
    except Exception:
        pass
    return None


def observe_published_repair_result(claim, item_dir, prompt_file, content,
                                    claim_id, worker_call_id, call, output_file, result):
    """Observe the direct published Success only for unchanged returned text.

    The Worker calls this after its actual exclusive publication, before
    unlinking RUNNING. No nested repair/transformed result proof is inferred.
    """
    try:
        if (verified_worker_repair_claim(claim, item_dir, prompt_file, content, claim_id)
                is not claim or type(call) is not ReturnedRepairCall
                or type(worker_call_id) is not str):
            return None
        parsed = UUID(worker_call_id)
        if parsed.hex != worker_call_id or parsed.version != 4:
            return None
        if (call.input_text_sha256 != claim.receipt.prompt_text_sha256
                or not _bounded_text(result)
                or _text_sha(result) != call.response_text_sha256):
            return None
        p = Path(output_file)
        if p.parent != Path(item_dir) / "Success" or p.name != claim.receipt.basename:
            return None
        _, raw = _read_snapshot(p)
        if raw != result.encode("utf-8"):
            return None
        return LocalWorkerRepairEvidence(claim, worker_call_id, call, _sha(raw))
    except Exception:
        return None

class LocalRepairDocumentUnavailable(ValueError):
    """Fixed diagnostic for conflicting, stale or unsupported local evidence."""


def inspect_local_repair_document(registry, item_dir, results):
    """Check actual round-runner return envelopes against original slots.

    Counts are derived from the initial registered generation, not from
    the number of Worker results. This is only local shape/file consistency,
    not an authenticated result, merged document, quality or settlement proof.
    Call before Registry removal or Success cleanup. No runtime caller enabled.
    """
    from czjLLM.es_mode.quality_retry_slice_evidence import (
        MAX_SLICES, ExpectedSlice, LocalSliceObservation, SliceManifest,
        SliceSetObservation, SliceSetShape, inspect_repair_slice_shape,
    )
    from .repair_generation import GeneratedRepairSlice, _safe
    from .runtime_support.load_meter import RepairReservation

    def require(ok):
        if not ok:
            raise LocalRepairDocumentUnavailable("local repair document unavailable")

    try:
        snapshot = registry.repair_dispatch_snapshot(str(item_dir))
        require(snapshot is not None and type(results) is tuple and len(results) <= MAX_SLICES)
        generation, expected_pairs, taken_pairs = snapshot
        expected = dict(expected_pairs)
        require(1 <= len(expected) <= MAX_SLICES and len(expected) == len(expected_pairs)
                and all(type(value) is GeneratedRepairSlice and value.basename == name
                        for name, value in expected_pairs))
        ordered = sorted(expected.values(), key=lambda value: value.slot)
        scope = ordered[0].scope
        require(tuple(value.slot for value in ordered) == tuple(range(len(ordered)))
                and all(value.scope == scope and value.generation_id == ordered[0].generation_id
                        for value in ordered))
        root = Path(item_dir)
        _safe(root)
        taken = {}
        claim_ids = set()
        for name, pair in taken_pairs:
            claim_id, ticket = pair
            require(name in expected and name not in taken and type(ticket) is RepairReservation
                    and ticket.item_dir == str(item_dir) and ticket.basename == name
                    and ticket.generation == generation and ticket.receipt == expected[name]
                    and claim_id not in claim_ids)
            # Reuse the existing canonical Queue claim and digest contract.
            value = ExpectedSlice(expected[name].slot, claim_id, expected[name].prompt_text_sha256)
            claim_ids.add(claim_id)
            taken[name] = value
        observations = []
        seen = set()
        worker_ids = set()
        for result in results:
            require(type(result) is dict and result.get("ok") is True and result.get("error") == "")
            raw = result.get("raw")
            require(type(raw) is dict and raw.get("ok") is True and raw.get("error") == "")
            evidence = raw.get("local_repair_evidence")
            require(type(evidence) is LocalWorkerRepairEvidence
                    and type(evidence.claim) is ClaimedRepairSlice
                    and type(evidence.claim.receipt) is GeneratedRepairSlice
                    and type(evidence.call) is ReturnedRepairCall)
            name = evidence.claim.receipt.basename
            require(name in taken and name not in seen
                    and evidence.claim.receipt == expected[name]
                    and evidence.claim.registry_generation == generation
                    and evidence.claim.queue_claim_event_id == taken[name].queue_claim_event_id
                    and evidence.call.input_text_sha256 == expected[name].prompt_text_sha256
                    and evidence.worker_call_id not in worker_ids)
            running = root / "RUNNING" / name
            success = root / "Success" / name
            require(Path(result.get("prompt_file", "")) == running
                    and Path(raw.get("promptFile", "")) == running
                    and Path(raw.get("outputSaveFN", "")) == success
                    and not running.exists() and not running.is_symlink())
            todo = root / "TODO" / name
            require(not todo.exists() and not todo.is_symlink())
            output = raw.get("output")
            require(_bounded_text(output) and result.get("output") == output)
            _, data = _read_snapshot(success)
            require(data == output.encode("utf-8")
                    and _sha(data) == evidence.result_file_sha256
                    and evidence.call.response_text_sha256 == evidence.result_file_sha256)
            # This field represents actual finalized SDK content, distinct from
            # the original Queue prompt. Its hash is only a local observation.
            sent = evidence.call.sent_text_sha256
            require(type(sent) is str and len(sent) == 64
                    and all(ch in "0123456789abcdef" for ch in sent))
            observations.append(LocalSliceObservation(
                scope, expected[name].slot, taken[name].queue_claim_event_id,
                evidence.worker_call_id, evidence.call.input_text_sha256,
                evidence.result_file_sha256))
            seen.add(name)
            worker_ids.add(evidence.worker_call_id)
        require(registry.repair_dispatch_snapshot(str(item_dir)) == snapshot)
        if len(taken) != len(expected) or len(seen) != len(expected):
            return SliceSetObservation(SliceSetShape.INCOMPLETE, len(expected), len(seen))
        # Complete local shape additionally requires the exact current result
        # set, not merely a matching number of outputs.
        for folder in ("TODO", "RUNNING"):
            path = root / folder
            require(not path.is_symlink())
            if path.exists():
                require(path.is_dir() and not any(path.iterdir()))
        success = root / "Success"
        _safe(success)
        require(set(p.name for p in success.iterdir()) == set(expected))
        manifest = SliceManifest(scope, tuple(sorted(taken.values(), key=lambda value: value.slot)))
        observation = inspect_repair_slice_shape(manifest, tuple(observations))
        require(registry.repair_dispatch_snapshot(str(item_dir)) == snapshot)
        return observation
    except Exception:
        raise LocalRepairDocumentUnavailable("local repair document unavailable") from None
