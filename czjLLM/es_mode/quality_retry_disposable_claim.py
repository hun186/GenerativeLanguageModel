"""Disposable-only integrated atomic claim/rejection proof for #313.

Never called by the runtime Consumer. Not dispatch authorization, authenticated
execution, source provenance or a production ledger.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from .quality_candidate_observation import (
    CandidateOutcome, observe_candidate, observe_candidate_rule_version,
)
from .quality_retry_budget_inspection import _inspect
from .quality_retry_contract import (
    NextAction, Phase, QualityResult, RetryIdentity, RetryPolicy,
)


class DisposableClaimUnavailable(ValueError):
    """Fixed diagnostic; a failed return does not prove no commit."""


@dataclass(frozen=True)
class DisposableClaim:
    identity: RetryIdentity = field(repr=False)
    attempt_id: str = field(repr=False)
    revision: int
    failed_repairs: int
    policy: RetryPolicy = field(repr=False)


def claim_disposable_quality_repair(sink, adapter, ledger, policy, *,
                                    logical_id, expected_input, expected_stage_inputs,
                                    output_col, expected_revision, attempt_id):
    """Re-observe exact scope then CAS the existing disposable ledger.

    Only a READY record with a matching expected revision and enabled budget
    can be claimed. No provider, queue, sink write or automatic finalize.
    A lost/failed acknowledgement must be inspected, never retried blindly.
    The returned local receipt is not permission to execute a model.
    """
    try:
        if type(expected_revision) is not int or expected_revision < 1:
            raise DisposableClaimUnavailable("disposable claim unavailable")
        _, state, action = _inspect(
            sink, adapter, ledger, policy, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col,
            observe=lambda: observe_candidate_rule_version(sink, adapter, output_col),
            version_of=lambda version: version)
        if (state.revision != expected_revision
                or action is not NextAction.ELIGIBLE_QUALITY_REPAIR):
            raise DisposableClaimUnavailable("disposable claim unavailable")
        claimed = ledger.transition(
            state.identity, expected_revision=expected_revision, operation="claim",
            policy=policy, verified_attempt_id=attempt_id)
        if (claimed.identity != state.identity
                or claimed.phase is not Phase.IN_FLIGHT
                or claimed.active_attempt_id != attempt_id
                or claimed.revision != expected_revision + 1
                or claimed.failed_repairs != state.failed_repairs):
            raise DisposableClaimUnavailable("disposable claim unavailable")
        return DisposableClaim(claimed.identity, attempt_id, claimed.revision,
                               claimed.failed_repairs, policy)
    except DisposableClaimUnavailable:
        raise
    except Exception:
        raise DisposableClaimUnavailable("disposable claim unavailable") from None


_REJECTION_CODES = {
    CandidateOutcome.PROFILE_REJECTED: "PROFILE_REJECTED",
    CandidateOutcome.REQUIRED_OUTPUT_REJECTED: "REQUIRED_OUTPUT_REJECTED",
}


class DisposableInitialRejectionUnavailable(ValueError):
    """Fixed diagnostic; a failed return does not prove no commit."""


@dataclass(frozen=True)
class DisposableInitialRejection:
    revision: int
    failed_repairs: int
    phase: Phase
    outcome: CandidateOutcome


def observe_disposable_initial_rejection(
        sink, adapter, ledger, policy, *, logical_id, expected_input,
        expected_stage_inputs, payload, output_col, expected_revision):
    """Compose initial rejection observation and local CAS; no repair charge.

    Only an explicit enabled disposable fixture may establish READY from
    UNASSESSED. Accepted structure is not authenticated sink completion.
    Caller inputs are not execution receipts; this is never runtime wiring.
    A lost acknowledgement requires inspection, not blind re-observation.
    """
    try:
        if (type(policy) is not RetryPolicy or not policy.enabled
                or type(expected_revision) is not int or expected_revision != 0):
            raise DisposableInitialRejectionUnavailable("disposable initial rejection unavailable")
        candidate_payload = deepcopy(payload)
        candidate, state, action = _inspect(
            sink, adapter, ledger, policy, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col,
            observe=lambda: observe_candidate(sink, adapter, candidate_payload, output_col),
            version_of=lambda observed: observed.quality_rule_version)
        code = _REJECTION_CODES.get(candidate.outcome)
        if (code is None or state.phase is not Phase.UNASSESSED
                or state.revision != expected_revision
                or action is not NextAction.INITIAL_VALIDATION_NEEDED):
            raise DisposableInitialRejectionUnavailable("disposable initial rejection unavailable")
        observed = ledger.transition(
            state.identity, expected_revision=expected_revision,
            operation="observe_initial", result=QualityResult.REJECTED,
            failure_code=code)
        if (observed.identity != state.identity
                or observed.phase is not Phase.READY
                or observed.revision != expected_revision + 1
                or observed.failed_repairs != 0
                or observed.active_attempt_id is not None
                or observed.last_quality_failure_code != code):
            raise DisposableInitialRejectionUnavailable("disposable initial rejection unavailable")
        return DisposableInitialRejection(observed.revision, observed.failed_repairs,
                                          observed.phase, candidate.outcome)
    except DisposableInitialRejectionUnavailable:
        raise
    except Exception:
        raise DisposableInitialRejectionUnavailable("disposable initial rejection unavailable") from None


class DisposableRejectionUnavailable(ValueError):
    """Fixed diagnostic; failed return does not prove no commit."""


@dataclass(frozen=True)
class DisposableRejection:
    revision: int
    failed_repairs: int
    phase: Phase
    outcome: CandidateOutcome


def settle_disposable_rejected_quality_repair(
        sink, adapter, ledger, policy, *, claim, logical_id,
        expected_input, expected_stage_inputs, payload, output_col):
    """Explicit local fixture CAS for a rejected candidate, not runtime settlement.

    The claim and candidate are caller-provided, not authenticated execution
    receipts. Current source/rules/fingerprint are re-observed, but there is
    no cross-system transaction or proof of what a provider consumed/returned.
    A structurally accepted candidate cannot establish sink success here.
    No reset, uncertain reconciliation, provider call or ES/Queue write.
    """
    try:
        if (type(claim) is not DisposableClaim or type(policy) is not RetryPolicy
                or not policy.enabled or claim.policy != policy):
            raise DisposableRejectionUnavailable("disposable rejection unavailable")
        candidate_payload = deepcopy(payload)
        candidate, state, _ = _inspect(
            sink, adapter, ledger, policy, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col,
            observe=lambda: observe_candidate(sink, adapter, candidate_payload, output_col),
            version_of=lambda observed: observed.quality_rule_version)
        if (state.identity != claim.identity
                or state.phase is not Phase.IN_FLIGHT
                or state.revision != claim.revision
                or state.active_attempt_id != claim.attempt_id
                or state.failed_repairs != claim.failed_repairs):
            raise DisposableRejectionUnavailable("disposable rejection unavailable")
        code = _REJECTION_CODES.get(candidate.outcome)
        if code is None:
            raise DisposableRejectionUnavailable("disposable rejection unavailable")
        settled = ledger.transition(
            state.identity, expected_revision=state.revision, operation="finalize",
            policy=policy, verified_attempt_id=claim.attempt_id,
            result=QualityResult.REJECTED, failure_code=code)
        expected_phase = (Phase.NEEDS_REVIEW
                          if state.failed_repairs + 1 >= policy.max_failed_repairs
                          else Phase.READY)
        if (settled.identity != state.identity
                or settled.revision != state.revision + 1
                or settled.failed_repairs != state.failed_repairs + 1
                or settled.phase is not expected_phase
                or settled.active_attempt_id is not None
                or settled.last_quality_failure_code != code):
            raise DisposableRejectionUnavailable("disposable rejection unavailable")
        return DisposableRejection(settled.revision, settled.failed_repairs,
                                   settled.phase, candidate.outcome)
    except DisposableRejectionUnavailable:
        raise
    except Exception:
        raise DisposableRejectionUnavailable("disposable rejection unavailable") from None
