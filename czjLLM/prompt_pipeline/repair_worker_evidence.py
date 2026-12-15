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
