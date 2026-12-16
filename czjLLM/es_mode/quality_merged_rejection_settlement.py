"""Disposable rejection-only settlement of the actual merged artifact.

No live caller, production ledger, provider/sink authentication or write.
The existing v2 SQLite CAS and local rejection receipt remain the only
persistent side effects. No accepted/no-result/uncertain reconciliation
is inferred from a structural verdict or failure to observe.
"""
from __future__ import annotations

from .quality_merged_candidate_observation import observe_merged_candidate
from .quality_retry_budget_inspection import _inspect
from .quality_retry_contract import Phase, QualityResult, RetryPolicy
from .quality_retry_disposable_claim import (
    DisposableClaim, DisposableRejection, _REJECTION_CODES,
)
from .quality_retry_sqlite_proof import DisposableQualityLedger


class MergedSettlementUnavailable(ValueError):
    """A failed return does not prove the local transaction did not commit."""


def _require(ok):
    if not ok:
        raise MergedSettlementUnavailable("disposable merged rejection unavailable")


def settle_disposable_merged_rejection(
        sink, adapter, ledger, policy, *, claim, merge, logical_id,
        expected_input, expected_stage_inputs, output_col):
    """Explicit fixture-only rejection CAS on observed merged bytes.

    Re-observe the existing source/rules/fingerprint and candidate around the
    ledger read, then require exact original identity, attempt and revision.
    Only a v2 receipt-enabled disposable ledger is supported. No caller-
    supplied payload or verdict. An exception after commit requires existing
    per-attempt receipt inspection, never an automatic retry.
    """
    try:
        _require(type(ledger) is DisposableQualityLedger and ledger.receipt_history_enabled
                 and type(claim) is DisposableClaim
                 and type(policy) is RetryPolicy and policy.enabled
                 and claim.policy == policy
                 and type(claim.revision) is int and claim.revision >= 2
                 and type(claim.failed_repairs) is int
                 and 0 <= claim.failed_repairs < policy.max_failed_repairs)
        candidate, state, _ = _inspect(
            sink, adapter, ledger, policy, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col,
            observe=lambda: observe_merged_candidate(sink, adapter, merge, output_col),
            version_of=lambda observed: observed.quality_rule_version)
        scope = candidate.scope
        _require(scope.identity == state.identity == claim.identity
                 and scope.attempt_id == state.active_attempt_id == claim.attempt_id
                 and scope.claim_revision == state.revision == claim.revision
                 and state.phase is Phase.IN_FLIGHT
                 and state.failed_repairs == claim.failed_repairs)
        code = _REJECTION_CODES.get(candidate.outcome)
        _require(code is not None)
        settled = ledger.transition(
            state.identity, expected_revision=state.revision, operation="finalize",
            policy=policy, verified_attempt_id=claim.attempt_id,
            result=QualityResult.REJECTED, failure_code=code)
        expected_phase = (Phase.NEEDS_REVIEW
                          if state.failed_repairs + 1 >= policy.max_failed_repairs
                          else Phase.READY)
        _require(settled.identity == state.identity
                 and settled.revision == state.revision + 1
                 and settled.phase is expected_phase
                 and settled.failed_repairs == state.failed_repairs + 1
                 and settled.active_attempt_id is None
                 and settled.last_quality_failure_code == code
                 and settled.manual_reset_generation == state.manual_reset_generation
                 and settled.last_manual_reset_id == state.last_manual_reset_id)
        receipt = ledger.read_rejection_receipt(
            state.identity, attempt_id=claim.attempt_id, claim_revision=claim.revision)
        _require(receipt is not None and receipt.claim_revision == claim.revision
                 and receipt.settled_revision == settled.revision
                 and receipt.failed_repairs == settled.failed_repairs
                 and receipt.phase is settled.phase and receipt.failure_code == code
                 and receipt.max_failed_repairs == policy.max_failed_repairs)
        return DisposableRejection(settled.revision, settled.failed_repairs,
                                   settled.phase, candidate.outcome)
    except MergedSettlementUnavailable:
        raise
    except Exception:
        raise MergedSettlementUnavailable("disposable merged rejection unavailable") from None
