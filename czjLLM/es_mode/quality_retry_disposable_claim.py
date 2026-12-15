"""Disposable-only integrated atomic claim/rejection proof for #313.

Never called by the runtime Consumer. Not dispatch authorization, authenticated
execution, source provenance or a production ledger.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum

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


class DisposableRecoveryUnavailable(ValueError):
    """Fixed diagnostic; a failed transition return does not prove no commit."""


class RecoveryObservation(str, Enum):
    SAME_IN_FLIGHT = "SAME_IN_FLIGHT"
    SAME_UNCERTAIN = "SAME_UNCERTAIN"
    STATE_ADVANCED_UNATTRIBUTED = "STATE_ADVANCED_UNATTRIBUTED"


@dataclass(frozen=True)
class DisposableRecovery:
    observation: RecoveryObservation
    phase: Phase
    revision: int
    failed_repairs: int


def _observe_claim_state(sink, adapter, ledger, policy, *, claim, logical_id,
                         expected_input, expected_stage_inputs, output_col):
    if (type(claim) is not DisposableClaim or type(policy) is not RetryPolicy
            or not policy.enabled or claim.policy != policy
            or type(claim.revision) is not int or claim.revision < 2
            or type(claim.failed_repairs) is not int
            or not 0 <= claim.failed_repairs < policy.max_failed_repairs):
        raise DisposableRecoveryUnavailable("disposable recovery unavailable")
    _, state, _ = _inspect(
        sink, adapter, ledger, policy, logical_id=logical_id,
        expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
        output_col=output_col,
        observe=lambda: observe_candidate_rule_version(sink, adapter, output_col),
        version_of=lambda version: version)
    if state.identity != claim.identity or state.revision < claim.revision:
        raise DisposableRecoveryUnavailable("disposable recovery unavailable")
    return state


def _classify_recovery(state, claim):
    if state.revision == claim.revision:
        if (state.phase is not Phase.IN_FLIGHT
                or state.active_attempt_id != claim.attempt_id
                or state.failed_repairs != claim.failed_repairs):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        observation = RecoveryObservation.SAME_IN_FLIGHT
    elif (state.revision == claim.revision + 1
          and state.phase is Phase.UNCERTAIN
          and state.active_attempt_id == claim.attempt_id
          and state.failed_repairs == claim.failed_repairs):
        observation = RecoveryObservation.SAME_UNCERTAIN
    else:
        # The ledger retains current state, not an authenticated per-attempt
        # terminal receipt. A later revision/count is not proof of this
        # particular attempt's completion, rejection or lack of side effects.
        observation = RecoveryObservation.STATE_ADVANCED_UNATTRIBUTED
    return DisposableRecovery(observation, state.phase, state.revision,
                              state.failed_repairs)


def inspect_disposable_claim_recovery(
        sink, adapter, ledger, policy, *, claim, logical_id, expected_input,
        expected_stage_inputs, output_col):
    """Read a local claim after lost ACK; no transition or dispatch authority.

    Even SAME_IN_FLIGHT does not prove no provider or sink side effect.
    Requires the original receipt and policy plus current scoped observation.
    A changed/unknown scope fails closed; not automatic startup discovery.
    """
    try:
        state = _observe_claim_state(
            sink, adapter, ledger, policy, claim=claim, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col)
        return _classify_recovery(state, claim)
    except DisposableRecoveryUnavailable:
        raise
    except Exception:
        raise DisposableRecoveryUnavailable("disposable recovery unavailable") from None


def mark_disposable_claim_uncertain(
        sink, adapter, ledger, policy, *, claim, logical_id, expected_input,
        expected_stage_inputs, output_col):
    """Explicit fixture quarantine of the exact outstanding claim.

    The existing CAS changes IN_FLIGHT to UNCERTAIN without debit or release.
    Never infer no-result/accepted/rejected, reset, retry or reconcile from
    timeout alone. A failed return requires the read-only inspection above.
    """
    try:
        state = _observe_claim_state(
            sink, adapter, ledger, policy, claim=claim, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col)
        if _classify_recovery(state, claim).observation is not RecoveryObservation.SAME_IN_FLIGHT:
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        quarantined = ledger.transition(
            state.identity, expected_revision=state.revision, operation="finalize",
            policy=policy, verified_attempt_id=claim.attempt_id,
            result=QualityResult.UNCERTAIN)
        if (quarantined.identity != state.identity
                or quarantined.revision != state.revision + 1
                or quarantined.phase is not Phase.UNCERTAIN
                or quarantined.active_attempt_id != state.active_attempt_id
                or quarantined.failed_repairs != state.failed_repairs
                or quarantined.last_quality_failure_code != state.last_quality_failure_code
                or quarantined.manual_reset_generation != state.manual_reset_generation
                or quarantined.last_manual_reset_id != state.last_manual_reset_id):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        return _classify_recovery(quarantined, claim)
    except DisposableRecoveryUnavailable:
        raise
    except Exception:
        raise DisposableRecoveryUnavailable("disposable recovery unavailable") from None


def inspect_disposable_rejection_receipt(
        sink, adapter, ledger, policy, *, claim, logical_id, expected_input,
        expected_stage_inputs, output_col):
    """Read a specific local rejection settlement, never infer one.

    v2 disposable ledger only. Missing receipt is not proof of no execution,
    and even a valid receipt cannot authenticate provider/sink completion.
    """
    try:
        state = _observe_claim_state(
            sink, adapter, ledger, policy, claim=claim, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col)
        receipt = ledger.read_rejection_receipt(
            state.identity, attempt_id=claim.attempt_id, claim_revision=claim.revision)
        if receipt is None:
            return None
        if (receipt.failed_repairs != claim.failed_repairs + 1
                or receipt.max_failed_repairs != policy.max_failed_repairs
                or receipt.failure_code not in _REJECTION_CODES.values()):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        return receipt
    except DisposableRecoveryUnavailable:
        raise
    except Exception:
        raise DisposableRecoveryUnavailable("disposable recovery unavailable") from None


def reconcile_disposable_fixture_rejection(
        sink, adapter, ledger, policy, *, claim, logical_id, expected_input,
        expected_stage_inputs, payload, output_col, fixture_evidence_confirmed):
    """Explicit synthetic-only reconciliation, not trusted external evidence.

    The caller's fixture assertion does not authenticate actual LLM execution
    or payload provenance. Revalidate the supplied candidate and same original
    claim, and settle only a definite rejection in an opt-in v2 local ledger.
    Never release from timeout, infer accepted/no-result, or auto-retry.
    """
    try:
        if (fixture_evidence_confirmed is not True
                or type(claim) is not DisposableClaim
                or type(policy) is not RetryPolicy or not policy.enabled
                or claim.policy != policy
                or type(claim.revision) is not int or claim.revision < 2
                or type(claim.failed_repairs) is not int
                or not 0 <= claim.failed_repairs < policy.max_failed_repairs):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        candidate_payload = deepcopy(payload)
        candidate, state, _ = _inspect(
            sink, adapter, ledger, policy, logical_id=logical_id,
            expected_input=expected_input, expected_stage_inputs=expected_stage_inputs,
            output_col=output_col,
            observe=lambda: observe_candidate(sink, adapter, candidate_payload, output_col),
            version_of=lambda observed: observed.quality_rule_version)
        if (not ledger.receipt_history_enabled or state.identity != claim.identity
                or _classify_recovery(state, claim).observation is not RecoveryObservation.SAME_UNCERTAIN):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        code = _REJECTION_CODES.get(candidate.outcome)
        if code is None:
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        settled = ledger.transition(
            state.identity, expected_revision=state.revision, operation="reconcile",
            policy=policy, verified_attempt_id=claim.attempt_id,
            verified_evidence=True, result=QualityResult.REJECTED, failure_code=code)
        expected_phase = (Phase.NEEDS_REVIEW
                          if state.failed_repairs + 1 >= policy.max_failed_repairs
                          else Phase.READY)
        if (settled.identity != state.identity
                or settled.revision != state.revision + 1
                or settled.phase is not expected_phase
                or settled.failed_repairs != state.failed_repairs + 1
                or settled.active_attempt_id is not None
                or settled.last_quality_failure_code != code
                or settled.manual_reset_generation != state.manual_reset_generation
                or settled.last_manual_reset_id != state.last_manual_reset_id):
            raise DisposableRecoveryUnavailable("disposable recovery unavailable")
        return DisposableRejection(settled.revision, settled.failed_repairs,
                                   settled.phase, candidate.outcome)
    except DisposableRecoveryUnavailable:
        raise
    except Exception:
        raise DisposableRecoveryUnavailable("disposable recovery unavailable") from None
