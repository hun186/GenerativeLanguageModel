"""Issue #313: synthetic, pure state-machine regression; no real ES/LLM/Queue."""
from dataclasses import FrozenInstanceError, replace
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from czjLLM.es_mode.quality_retry_contract import (
    NextAction, Phase, QualityResult, RetryIdentity, RetryPolicy, RetryState,
    StaleRevision, StateTransitionError, authorized_manual_reset,
    claim_quality_repair, finalize_quality_repair, next_action,
    observe_initial, reconcile_uncertain, normalize_policy_exhaustion,
)

ATTEMPT_A = "12345678-1234-4234-8234-1234567890a1"
ATTEMPT_B = "12345678-1234-4234-8234-1234567890a2"
OPERATOR_A = "12345678-1234-4234-8234-1234567890a3"
OPERATOR_B = "12345678-1234-4234-8234-1234567890a4"
ON = RetryPolicy(enabled=True)
OFF = RetryPolicy()


def new_state(**overrides):
    return RetryState(RetryIdentity(
        "PRIVATE_ACTUAL_ES_SOURCE_DOCUMENT_ID",
        "multidim_event_json",
        "a" * 64,
        "multidim_event_profile_v1",
    ), **overrides)


def rejected_initial():
    return observe_initial(
        new_state(), QualityResult.REJECTED,
        expected_revision=0, failure_code="SCHEMA_EVENT_REFERENCE",
    )


def take(state, token):
    return claim_quality_repair(
        state, ON, expected_revision=state.revision,
        verified_attempt_id=token,
    )


def settle(state, token, result=QualityResult.REJECTED,
           reason="SCHEMA_TIME_PRECISION"):
    return finalize_quality_repair(
        state, ON, expected_revision=state.revision,
        verified_attempt_id=token, result=result,
        failure_code=reason if result == QualityResult.REJECTED else None,
    )


def test_default_opt_in_off_does_not_schedule_or_consume_initial_reject():
    s = rejected_initial()
    assert s.failed_repairs == 0
    assert s.phase == Phase.READY
    assert next_action(s, OFF) == NextAction.DISABLED
    with pytest.raises(StateTransitionError):
        claim_quality_repair(
            s, OFF, expected_revision=1, verified_attempt_id=ATTEMPT_A
        )
    assert next_action(s, ON) == NextAction.ELIGIBLE_QUALITY_REPAIR


@pytest.mark.parametrize("result", [
    QualityResult.ACCEPTED, QualityResult.ACCEPTED_UNKNOWN_DATE,
])
def test_accepted_first_output_including_legitimate_unknown_never_repairs(result):
    s = observe_initial(new_state(), result, expected_revision=0)
    assert s.phase == Phase.COMPLETE
    assert s.failed_repairs == 0
    assert next_action(s, ON) == NextAction.COMPLETED_VALID
    with pytest.raises(StateTransitionError):
        take(s, ATTEMPT_A)


def test_two_completed_explicit_quality_failures_exhaust_not_fresh_completed():
    s = rejected_initial()
    for idx, token in enumerate((ATTEMPT_A, ATTEMPT_B), start=1):
        claimed = take(s, token)
        assert claimed.failed_repairs == idx - 1
        assert claimed.phase == Phase.IN_FLIGHT
        assert next_action(claimed, ON) == NextAction.IN_FLIGHT_UNVERIFIED
        s = settle(claimed, token)
        assert s.failed_repairs == idx
    assert s.phase == Phase.NEEDS_REVIEW
    assert next_action(s, ON) == NextAction.QUALITY_RETRY_EXHAUSTED
    assert s.last_quality_failure_code == "SCHEMA_TIME_PRECISION"
    with pytest.raises(StateTransitionError):
        take(s, ATTEMPT_A)


def test_first_repair_quality_success_is_complete_no_failure_charge():
    s = take(rejected_initial(), ATTEMPT_A)
    done = settle(s, ATTEMPT_A, result=QualityResult.ACCEPTED, reason=None)
    assert done.phase == Phase.COMPLETE
    assert done.failed_repairs == 0


def test_first_repair_valid_unknown_is_complete_not_forced_timeline():
    s = take(rejected_initial(), ATTEMPT_A)
    done = settle(
        s, ATTEMPT_A, result=QualityResult.ACCEPTED_UNKNOWN_DATE, reason=None
    )
    assert done.phase == Phase.COMPLETE
    assert done.failed_repairs == 0


def test_proven_no_result_transport_timeout_does_not_consume_attempt():
    s = take(rejected_initial(), ATTEMPT_A)
    cleared = settle(s, ATTEMPT_A, result=QualityResult.PROVEN_NO_RESULT,
                     reason=None)
    assert cleared.phase == Phase.READY
    assert cleared.failed_repairs == 0
    assert next_action(cleared, ON) == NextAction.ELIGIBLE_QUALITY_REPAIR
    again = take(cleared, ATTEMPT_B)
    assert again.failed_repairs == 0


def test_crash_or_sink_ack_uncertain_blocks_restart_until_verified_reconciliation():
    claimed = take(rejected_initial(), ATTEMPT_A)
    # Merely reconstructing a new in-memory object after process restart
    # never clears the outstanding claim. This is NOT durable persistence.
    restarted_snapshot = replace(claimed)
    assert next_action(restarted_snapshot, ON) == NextAction.IN_FLIGHT_UNVERIFIED
    with pytest.raises(StateTransitionError):
        take(restarted_snapshot, ATTEMPT_B)
    uncertain = settle(
        restarted_snapshot, ATTEMPT_A, result=QualityResult.UNCERTAIN,
        reason=None,
    )
    assert next_action(uncertain, ON) == NextAction.RECONCILIATION_REQUIRED
    with pytest.raises(StateTransitionError):
        take(uncertain, ATTEMPT_B)
    with pytest.raises(StateTransitionError):
        reconcile_uncertain(
            uncertain, ON, expected_revision=uncertain.revision,
            verified_attempt_id=ATTEMPT_A, verified_evidence=False,
            result=QualityResult.PROVEN_NO_RESULT,
        )
    reconciled = reconcile_uncertain(
        uncertain, ON, expected_revision=uncertain.revision,
        verified_attempt_id=ATTEMPT_A, verified_evidence=True,
        result=QualityResult.REJECTED,
        failure_code="SCHEMA_EVENT_REFERENCE",
    )
    assert reconciled.failed_repairs == 1
    assert reconciled.phase == Phase.READY
    assert next_action(reconciled, ON) == NextAction.ELIGIBLE_QUALITY_REPAIR


def test_verified_no_result_reconciliation_is_unbilled():
    s = settle(
        take(rejected_initial(), ATTEMPT_A), ATTEMPT_A,
        result=QualityResult.UNCERTAIN, reason=None,
    )
    restored = reconcile_uncertain(
        s, ON, expected_revision=s.revision,
        verified_attempt_id=ATTEMPT_A, verified_evidence=True,
        result=QualityResult.PROVEN_NO_RESULT,
    )
    assert restored.failed_repairs == 0
    assert restored.phase == Phase.READY


def test_duplicate_finalize_wrong_attempt_and_stale_revision_fail_closed():
    in_flight = take(rejected_initial(), ATTEMPT_A)
    with pytest.raises(StateTransitionError):
        settle(in_flight, ATTEMPT_B)
    settled = settle(in_flight, ATTEMPT_A)
    with pytest.raises(StaleRevision):
        finalize_quality_repair(
            settled, ON, expected_revision=in_flight.revision,
            verified_attempt_id=ATTEMPT_A, result=QualityResult.REJECTED,
            failure_code="SCHEMA_OTHER",
        )
    assert settled.failed_repairs == 1


def test_invalid_quality_code_never_consumes_budget():
    in_flight = take(rejected_initial(), ATTEMPT_A)
    with pytest.raises(StateTransitionError):
        settle(in_flight, ATTEMPT_A, reason="PRIVATE raw error string")
    assert in_flight.failed_repairs == 0


def test_explicit_authorized_manual_reset_requires_exhaustion_and_new_action():
    exhausted = settle(
        take(settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A), ATTEMPT_B),
        ATTEMPT_B,
    )
    assert exhausted.phase == Phase.NEEDS_REVIEW
    with pytest.raises(StateTransitionError):
        authorized_manual_reset(
            exhausted, expected_revision=exhausted.revision,
            operator_authorized=False, unique_operator_action_id=OPERATOR_A,
        )
    reset = authorized_manual_reset(
        exhausted, expected_revision=exhausted.revision,
        operator_authorized=True, unique_operator_action_id=OPERATOR_A,
    )
    assert reset.failed_repairs == 0
    assert reset.phase == Phase.READY
    assert reset.manual_reset_generation == 1
    assert reset.last_quality_failure_code == "SCHEMA_TIME_PRECISION"
    with pytest.raises(StateTransitionError):
        authorized_manual_reset(
            reset, expected_revision=reset.revision,
            operator_authorized=True, unique_operator_action_id=OPERATOR_A,
        )
    assert next_action(reset, OFF) == NextAction.DISABLED


def test_reset_cannot_requeue_crashed_inflight_or_uncertain():
    in_flight = take(rejected_initial(), ATTEMPT_A)
    for s in (
        in_flight,
        settle(in_flight, ATTEMPT_A, result=QualityResult.UNCERTAIN, reason=None),
    ):
        with pytest.raises(StateTransitionError):
            authorized_manual_reset(
                s, expected_revision=s.revision,
                operator_authorized=True, unique_operator_action_id=OPERATOR_B,
            )


def test_quality_identity_is_scoped_to_verified_pipeline_and_rules():
    first = rejected_initial()
    newer_pipeline = replace(
        first.identity, verified_pipeline_sha256="b" * 64,
    )
    newer_rule = replace(first.identity, quality_rule_version="rules_v2")
    assert first.identity != newer_pipeline
    assert first.identity != newer_rule
    assert RetryState(newer_pipeline).phase == Phase.UNASSESSED
    assert RetryState(newer_rule).phase == Phase.UNASSESSED
    assert first.failed_repairs == 0
    assert first.identity.output_col == "multidim_event_json"


@pytest.mark.parametrize("changes", [
    {"source_document_id": ""},
    {"output_col": "../private"},
    {"verified_pipeline_sha256": "not-sha"},
    {"quality_rule_version": "a/b"},
])
def test_bad_identity_is_rejected(changes):
    base = dict(
        source_document_id="PRIVATE_SOURCE",
        output_col="multidim_event_json",
        verified_pipeline_sha256="a" * 64,
        quality_rule_version="v1",
    )
    base.update(changes)
    with pytest.raises(StateTransitionError):
        RetryIdentity(**base)


def test_no_private_source_ids_or_attempt_tokens_in_repr_and_immutable_state():
    s = take(rejected_initial(), ATTEMPT_A)
    shown = repr(s)
    assert "PRIVATE_ACTUAL_ES_SOURCE_DOCUMENT_ID" not in shown
    assert ATTEMPT_A not in shown
    assert "a" * 64 not in shown
    with pytest.raises(FrozenInstanceError):
        s.failed_repairs = 99


def test_two_producer_proposals_require_external_atomic_cas_not_local_revision():
    initial = rejected_initial()
    # Both immutable branches *could* propose from the same revision.
    # Only a real durable CAS adapter can publish one; this local fixture
    # models the contract, and must not be sold as cross-machine safety.
    accepted = [initial]
    guard = threading.Lock()
    both_proposed = threading.Barrier(2)

    def try_claim(token):
        with guard:
            observed = accepted[0]
        proposal = claim_quality_repair(
            observed, ON, expected_revision=observed.revision,
            verified_attempt_id=token,
        )
        # Both producers plan against the same stale snapshot. The lock below
        # simulates a *durable* compare-and-swap, not a real ES/local ledger.
        both_proposed.wait()
        with guard:
            if accepted[0].revision != observed.revision:
                return False
            accepted[0] = proposal
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_claim, (ATTEMPT_A, ATTEMPT_B)))
    assert results.count(True) == 1
    assert results.count(False) == 1
    assert accepted[0].phase == Phase.IN_FLIGHT
    assert accepted[0].failed_repairs == 0


def test_opt_in_budget_cannot_exceed_two():
    with pytest.raises(StateTransitionError):
        RetryPolicy(enabled=True, max_failed_repairs=3)
    assert RetryPolicy().enabled is False


@pytest.mark.parametrize("case", [
    {"phase": Phase.IN_FLIGHT, "revision": 2,
     "failed_repairs": 2, "active_attempt_id": ATTEMPT_A,
     "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.UNCERTAIN, "revision": 3,
     "failed_repairs": 2, "active_attempt_id": ATTEMPT_A,
     "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.READY, "revision": 5,
     "failed_repairs": 2, "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.COMPLETE, "revision": 5,
     "failed_repairs": 2, "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.NEEDS_REVIEW, "revision": 3,
     "failed_repairs": 999, "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.NEEDS_REVIEW, "revision": 3,
     "failed_repairs": 0, "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.UNASSESSED, "revision": 0,
     "failed_repairs": 1, "last_quality_failure_code": "SCHEMA_OTHER"},
    {"phase": Phase.UNASSESSED, "revision": 1},
    {"phase": Phase.READY, "revision": 1},
    {"phase": Phase.IN_FLIGHT, "revision": 2,
     "active_attempt_id": ATTEMPT_A},
    {"phase": Phase.COMPLETE, "revision": 0},
    {"phase": Phase.READY, "revision": 1,
     "last_quality_failure_code": "SCHEMA_OTHER",
     "manual_reset_generation": 1},
    {"phase": Phase.READY, "revision": 1,
     "last_quality_failure_code": "SCHEMA_OTHER",
     "last_manual_reset_id": OPERATOR_A},
])
def test_constructed_unreachable_quality_snapshots_fail_closed(case):
    with pytest.raises(StateTransitionError):
        new_state(**case)


def test_replacement_cannot_reconstruct_exhausted_claim_or_success():
    exhausted = settle(
        take(settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A), ATTEMPT_B),
        ATTEMPT_B,
    )
    assert exhausted.phase == Phase.NEEDS_REVIEW
    assert exhausted.failed_repairs == 2
    for phase, extras in (
        (Phase.READY, {"active_attempt_id": None}),
        (Phase.IN_FLIGHT, {"active_attempt_id": ATTEMPT_B}),
        (Phase.UNCERTAIN, {"active_attempt_id": ATTEMPT_B}),
        (Phase.COMPLETE, {"active_attempt_id": None}),
    ):
        with pytest.raises(StateTransitionError):
            replace(exhausted, phase=phase, **extras)
    assert next_action(exhausted, ON) == NextAction.QUALITY_RETRY_EXHAUSTED
    assert exhausted.last_quality_failure_code == "SCHEMA_TIME_PRECISION"


def test_one_repair_budget_reaches_review_after_one_failed_completion():
    one = RetryPolicy(enabled=True, max_failed_repairs=1)
    started = rejected_initial()
    claimed = claim_quality_repair(
        started, one, expected_revision=started.revision,
        verified_attempt_id=ATTEMPT_A,
    )
    stopped = finalize_quality_repair(
        claimed, one, expected_revision=claimed.revision,
        verified_attempt_id=ATTEMPT_A,
        result=QualityResult.REJECTED,
        failure_code="SCHEMA_OTHER",
    )
    assert stopped.phase == Phase.NEEDS_REVIEW
    assert stopped.failed_repairs == 1
    assert next_action(stopped, one) == NextAction.QUALITY_RETRY_EXHAUSTED
    with pytest.raises(StateTransitionError):
        claim_quality_repair(
            stopped, one, expected_revision=stopped.revision,
            verified_attempt_id=ATTEMPT_B,
        )


def test_success_after_first_failure_is_a_valid_completed_state():
    once = settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A)
    done = settle(take(once, ATTEMPT_B), ATTEMPT_B,
                  result=QualityResult.ACCEPTED, reason=None)
    assert done.phase == Phase.COMPLETE
    assert done.failed_repairs == 1
    assert next_action(done, ON) == NextAction.COMPLETED_VALID
    assert replace(done).phase == Phase.COMPLETE


def test_authorized_reset_generation_remains_a_valid_reconstructed_state():
    exhausted = settle(
        take(settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A), ATTEMPT_B),
        ATTEMPT_B,
    )
    reset = authorized_manual_reset(
        exhausted, expected_revision=exhausted.revision,
        operator_authorized=True, unique_operator_action_id=OPERATOR_A,
    )
    assert replace(reset).phase == Phase.READY
    assert replace(reset).manual_reset_generation == 1


def test_policy_downgrade_transitions_settled_exhaustion_to_review_and_reset():
    # One failed repair under a two-repair policy remains READY.
    state = settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A)
    assert state.phase == Phase.READY
    assert state.failed_repairs == 1
    assert next_action(state, ON) == NextAction.ELIGIBLE_QUALITY_REPAIR
    one = RetryPolicy(enabled=True, max_failed_repairs=1)
    assert next_action(state, one) == NextAction.QUALITY_RETRY_EXHAUSTED
    # No direct reset of a READY snapshot, even if the new budget is consumed.
    with pytest.raises(StateTransitionError):
        authorized_manual_reset(
            state, expected_revision=state.revision,
            operator_authorized=True, unique_operator_action_id=OPERATOR_A,
        )
    reviewed = normalize_policy_exhaustion(
        state, one, expected_revision=state.revision,
    )
    assert reviewed.phase == Phase.NEEDS_REVIEW
    assert reviewed.failed_repairs == 1
    assert reviewed.last_quality_failure_code == "SCHEMA_TIME_PRECISION"
    assert reviewed.revision == state.revision + 1
    assert next_action(reviewed, one) == NextAction.QUALITY_RETRY_EXHAUSTED
    with pytest.raises(StaleRevision):
        normalize_policy_exhaustion(
            reviewed, one, expected_revision=state.revision,
        )
    with pytest.raises(StateTransitionError):
        normalize_policy_exhaustion(
            reviewed, one, expected_revision=reviewed.revision,
        )
    reset = authorized_manual_reset(
        reviewed, expected_revision=reviewed.revision,
        operator_authorized=True, unique_operator_action_id=OPERATOR_A,
    )
    assert reset.phase == Phase.READY
    assert reset.failed_repairs == 0
    assert reset.manual_reset_generation == 1
    assert next_action(reset, one) == NextAction.ELIGIBLE_QUALITY_REPAIR


def test_policy_exhaustion_normalization_rejects_inflight_uncertain_complete():
    one = RetryPolicy(enabled=True, max_failed_repairs=1)
    ready = settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A)
    flight = take(ready, ATTEMPT_B)  # permitted by the old max=2 policy
    uncertain = settle(flight, ATTEMPT_B, QualityResult.UNCERTAIN, None)
    completed = settle(flight, ATTEMPT_B, QualityResult.ACCEPTED, None)
    assert next_action(flight, one) == NextAction.IN_FLIGHT_UNVERIFIED
    assert next_action(uncertain, one) == NextAction.RECONCILIATION_REQUIRED
    assert next_action(completed, one) == NextAction.COMPLETED_VALID
    # A policy change must never revoke an already recorded valid completion.
    assert completed.failed_repairs == 1
    for state in (flight, uncertain, completed, rejected_initial(), new_state()):
        with pytest.raises(StateTransitionError):
            normalize_policy_exhaustion(
                state, one, expected_revision=state.revision,
            )
    # Cannot create a review state without exhausting the *chosen* policy.
    with pytest.raises(StateTransitionError):
        normalize_policy_exhaustion(
            ready, ON, expected_revision=ready.revision,
        )
    with pytest.raises(StateTransitionError):
        normalize_policy_exhaustion(
            ready, RetryPolicy(enabled=False, max_failed_repairs=1),
            expected_revision=ready.revision,
        )
    with pytest.raises(StaleRevision):
        normalize_policy_exhaustion(ready, one, expected_revision=0)


def test_policy_downgrade_with_inflight_must_reconcile_before_any_reset():
    one = RetryPolicy(enabled=True, max_failed_repairs=1)
    ready = settle(take(rejected_initial(), ATTEMPT_A), ATTEMPT_A)
    flight = take(ready, ATTEMPT_B)
    uncertain = settle(flight, ATTEMPT_B, QualityResult.UNCERTAIN, None)
    with pytest.raises(StateTransitionError):
        authorized_manual_reset(
            uncertain, expected_revision=uncertain.revision,
            operator_authorized=True, unique_operator_action_id=OPERATOR_A,
        )
    no_result = reconcile_uncertain(
        uncertain, one, expected_revision=uncertain.revision,
        verified_attempt_id=ATTEMPT_B, verified_evidence=True,
        result=QualityResult.PROVEN_NO_RESULT,
    )
    assert no_result.phase == Phase.READY
    assert no_result.failed_repairs == 1
    assert next_action(no_result, one) == NextAction.QUALITY_RETRY_EXHAUSTED
    review = normalize_policy_exhaustion(
        no_result, one, expected_revision=no_result.revision,
    )
    assert review.phase == Phase.NEEDS_REVIEW
    assert review.failed_repairs == 1



def _fingerprint_binding_fixture(mode, configured):
    from types import SimpleNamespace
    ctx = SimpleNamespace(
        mode=mode, task="summary",
        taskSetting={"summary": {"task": "PROMPT-A", "InputCutLen": 100}},
        model_spec_name="fixture", model_spec={"model_name": "m", "temperature": 0.1},
        max_tokens=1000, think_mode=True, reduction={"enabled": False},
        worker_parallelism=2, _execution_budget=SimpleNamespace(capacity=2),
    )
    ns = "rerun" if mode == "es" else "semantic_freshness"
    adapter = SimpleNamespace(cfg={ns: {"execution_fingerprint": configured}})
    return ctx, adapter, ns


@pytest.mark.parametrize("mode", ["es", "sql"])
def test_quality_identity_observation_distinguishes_auto_from_literal(mode):
    from czjLLM.reduction.persisted_freshness import (
        bind_persisted_execution_fingerprint, observed_computed_execution_fingerprint,
    )
    ctx, adapter, ns = _fingerprint_binding_fixture(mode, "auto")
    digest = bind_persisted_execution_fingerprint(ctx, adapter)
    assert observed_computed_execution_fingerprint(ctx) == digest
    assert len(digest) == 64 and adapter.cfg[ns]["execution_fingerprint"] == digest
    literal, literal_adapter, _ = _fingerprint_binding_fixture(mode, digest)
    assert bind_persisted_execution_fingerprint(literal, literal_adapter) == digest
    assert observed_computed_execution_fingerprint(literal) is None
    # Rebinding the now-resolved config must not promote its literal to auto.
    assert bind_persisted_execution_fingerprint(ctx, adapter) == digest
    assert observed_computed_execution_fingerprint(ctx) is None


def test_quality_identity_observation_rejects_changed_expected_and_disabled_bind():
    from czjLLM.reduction.persisted_freshness import (
        bind_persisted_execution_fingerprint, observed_computed_execution_fingerprint,
    )
    ctx, adapter, ns = _fingerprint_binding_fixture("es", "auto")
    digest = bind_persisted_execution_fingerprint(ctx, adapter)
    ctx.expected_execution_fingerprint = "b" * 64 if digest != "b" * 64 else "c" * 64
    assert observed_computed_execution_fingerprint(ctx) is None
    ctx.expected_execution_fingerprint = digest
    adapter.cfg[ns]["execution_fingerprint"] = None
    assert bind_persisted_execution_fingerprint(ctx, adapter) is None
    assert observed_computed_execution_fingerprint(ctx) is None


def test_quality_identity_observation_cleared_on_failed_auto_rebind():
    from czjLLM.reduction.persisted_freshness import (
        bind_persisted_execution_fingerprint, observed_computed_execution_fingerprint,
    )
    ctx, adapter, ns = _fingerprint_binding_fixture("es", "auto")
    bind_persisted_execution_fingerprint(ctx, adapter)
    assert observed_computed_execution_fingerprint(ctx) is not None
    adapter.cfg[ns]["execution_fingerprint"] = "auto"
    ctx.semantic_freshness_executable = object()
    with pytest.raises(TypeError, match="must implement Executable"):
        bind_persisted_execution_fingerprint(ctx, adapter)
    assert observed_computed_execution_fingerprint(ctx) is None



@pytest.mark.parametrize("legacy", [False, True])
def test_required_output_observation_binds_effective_check_and_shared_evaluator(legacy):
    from czjLLM.es_mode.adapters.pending_policy import ElasticsearchPendingPolicyMixin
    from czjLLM.es_mode.adapters.pending_policy_no_eventids import (
        ElasticsearchPendingPolicyMixin as LegacyPolicy,
    )
    base = LegacyPolicy if legacy else ElasticsearchPendingPolicyMixin
    class Policy(base):
        pass
    p = Policy()
    p.cfg = {"rerun": {"enable": True, "required_output_checks": [
        {"path": "date", "validator": "date"}]}}
    good = {"result": {"date": "2026-01-01"}}
    bad = {"result": {"date": "invalid"}}
    first = p.observe_quality_required_output(good, "result")
    rejected = p.observe_quality_required_output(bad, "result")
    assert first.passed and not rejected.passed
    assert first.rule_version == rejected.rule_version
    assert p._validate_required_output_checks(good, "result") == first.passed
    p.cfg["rerun"]["required_output_checks"] = [
        {"path": "result.date", "relative_to_output": False,
         "validator": "DATE", "format": "yyyy-MM-dd", "min_valid_count": 1}]
    assert p.observe_quality_required_output(good, "result") == first
    p.cfg["rerun"]["required_output_checks"][0]["min_valid_count"] = 2
    changed = p.observe_quality_required_output(good, "result")
    assert not changed.passed and changed.rule_version != first.rule_version
    # The generated component fits the existing retry identity contract.
    RetryIdentity("source", "result", "a" * 64, changed.rule_version)


@pytest.mark.parametrize("checks", [
    [], [{"path": "date", "validator": "unknown"}],
    [{"path": "date", "min_valid_count": True}],
    [{"path": "date", "validator": "date", "format": "unsupported"}],
    [{"path": "other.date", "relative_to_output": False}],
    [{"path": "date", "unexpected": "private"}], [None],
])
def test_required_output_observation_rejects_ambiguous_config(checks):
    from czjLLM.es_mode.adapters.pending_policy import ElasticsearchPendingPolicyMixin
    from czjLLM.es_mode.quality_required_output_observation import (
        RequiredOutputObservationUnavailable,
    )
    p = ElasticsearchPendingPolicyMixin()
    p.cfg = {"rerun": {"enable": True, "required_output_checks": checks}}
    with pytest.raises(RequiredOutputObservationUnavailable, match="^required output observation unavailable$"):
        p.observe_quality_required_output({"result": {"date": "private"}}, "result")


def test_required_output_observation_disabled_and_allow_empty_rule_change():
    from czjLLM.es_mode.adapters.pending_policy import ElasticsearchPendingPolicyMixin
    from czjLLM.es_mode.quality_required_output_observation import (
        RequiredOutputObservationUnavailable,
    )
    p = ElasticsearchPendingPolicyMixin()
    check = {"path": "result", "validator": "multidim_event_time"}
    p.cfg = {"rerun": {"enable": False, "required_output_checks": [check]}}
    with pytest.raises(RequiredOutputObservationUnavailable):
        p.observe_quality_required_output({}, "result")
    p.cfg["rerun"]["enable"] = True
    first = p.observe_quality_required_output({}, "result")
    check["allow_empty_events"] = True
    second = p.observe_quality_required_output({}, "result")
    assert not first.passed and not second.passed
    assert first.rule_version != second.rule_version


def _rehash_fixture(configured="auto"):
    from czjLLM.reduction.persisted_freshness import bind_persisted_execution_fingerprint
    ctx, adapter, ns = _fingerprint_binding_fixture("es", configured)
    ctx._es_adapter = adapter
    adapter.cfg[ns]["enable"] = True
    digest = bind_persisted_execution_fingerprint(ctx, adapter)
    return ctx, adapter, digest


def test_quality_execution_rehash_matches_real_auto_binder_without_rebinding():
    from czjLLM.reduction.persisted_freshness import (
        observed_computed_execution_fingerprint, reobserve_computed_es_execution_fingerprint,
    )
    ctx, adapter, digest = _rehash_fixture()
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) == digest
    ctx.worker_parallelism = 8
    ctx.model_spec["base_url"] = "https://private.example"
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) == digest
    ctx.taskSetting["summary"]["task"] = "PROMPT-B"
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) is None
    assert observed_computed_execution_fingerprint(ctx) == digest
    assert adapter.cfg["rerun"]["execution_fingerprint"] == digest


@pytest.mark.parametrize("case", ["literal", "model", "reduction", "adapter", "disabled",
                                   "cfg_fingerprint", "explicit", "mock", "invalid_semantics"])
def test_quality_execution_rehash_rejects_drift_and_unsupported_binding(case):
    from czjLLM.reduction.persisted_freshness import reobserve_computed_es_execution_fingerprint
    ctx, adapter, digest = _rehash_fixture()
    if case == "literal":
        ctx, adapter, _ = _rehash_fixture(digest)
    elif case == "model":
        ctx.model_spec["temperature"] = 0.9
    elif case == "reduction":
        ctx.reduction = {"enabled": True, "profile": "concat_text"}
    elif case == "adapter":
        ctx._es_adapter = object()
    elif case == "disabled":
        adapter.cfg["rerun"]["enable"] = False
    elif case == "cfg_fingerprint":
        adapter.cfg["rerun"]["execution_fingerprint"] = "b" * 64 if digest != "b" * 64 else "c" * 64
    elif case == "explicit":
        ctx.semantic_freshness_executable = object()
    elif case == "mock":
        ctx.mock_llm_mode = True
    elif case == "invalid_semantics":
        ctx.reduction = object()
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) is None


def test_quality_execution_rehash_detects_stage_drift():
    from czjLLM.reduction.persisted_freshness import (
        bind_persisted_execution_fingerprint, reobserve_computed_es_execution_fingerprint,
    )
    ctx, adapter, ns = _fingerprint_binding_fixture("es", "auto")
    ctx._es_adapter = adapter
    ctx.stages = [{"name": "one", "task": "summary"}]
    adapter.cfg[ns]["enable"] = True
    digest = bind_persisted_execution_fingerprint(ctx, adapter)
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) == digest
    ctx.stages[0]["task"] = "other"
    assert reobserve_computed_es_execution_fingerprint(ctx, adapter) is None


# A real separate Python process exits at the SQLite COMMIT boundary. The
# database and claim are synthetic; no ES SDK or model is invoked here.
import subprocess
import sys
from pathlib import Path
from czjLLM.es_mode.quality_retry_sqlite_proof import (
    DisposableQualityLedger, LedgerUnavailable, LocalSendReservation,
)

_SEND_CRASH_CHILD = r"""
import os
import sys
from pathlib import Path
from czjLLM.es_mode.quality_retry_contract import RetryIdentity, RetryPolicy
from czjLLM.es_mode.quality_retry_sqlite_proof import (
    DisposableQualityLedger, LedgerUnavailable, LocalSendReservation,
)

db, mode = sys.argv[1:]
identity = RetryIdentity("PRIVATE_ACTUAL_ES_SOURCE_DOCUMENT_ID",
                         "multidim_event_json", "a"*64, "multidim_event_profile_v1")
attempt = "12345678-1234-4234-8234-1234567890a1"
policy = RetryPolicy(enabled=True)
reservation = LocalSendReservation(2, "123456781234423482341234567890ab",
                                   "b"*64, "c"*64)
store = DisposableQualityLedger(Path(db), b"disposable-process-fixture"*3,
    receipt_history=True, accepted_receipt_history=True, send_reservation_history=True)

if mode in ("before_commit", "after_commit"):
    original = store._connect
    class Connection:
        def __init__(self, con):
            self.con = con
        def __getattr__(self, name):
            return getattr(self.con, name)
        def execute(self, sql, *args):
            if sql == "COMMIT":
                if mode == "before_commit":
                    os._exit(81)
                self.con.execute(sql, *args)
                os._exit(82)
            return self.con.execute(sql, *args)
    store._connect = lambda: Connection(original())

try:
    store.reserve_send(identity, attempt_id=attempt, expected_revision=2,
                       policy=policy, reservation=reservation)
except LedgerUnavailable:
    if mode == "duplicate":
        os._exit(84)
    raise
if mode == "after_return":
    os._exit(83)
# A duplicate must not return a new send reservation.
os._exit(85)
"""


@pytest.mark.parametrize("boundary,code,committed", [
    ("before_commit", 81, False),
    ("after_commit", 82, True),
    ("after_return", 83, True),
])
def test_v4_send_reservation_real_process_exit(tmp_path, boundary, code, committed):
    db = tmp_path / "process-hold.db"
    secret = b"disposable-process-fixture"*3
    options = dict(receipt_history=True, accepted_receipt_history=True,
                   send_reservation_history=True)
    store = DisposableQualityLedger(db, secret, create=True, **options)
    identity = new_state().identity
    store.transition(identity, expected_revision=0, operation="observe_initial",
                     result=QualityResult.REJECTED, failure_code="SCHEMA_EVENT_REFERENCE")
    state = store.transition(identity, expected_revision=1, operation="claim",
                             policy=ON, verified_attempt_id=ATTEMPT_A)

    def child(mode):
        return subprocess.run(
            [sys.executable, "-c", _SEND_CRASH_CHILD, str(db), mode],
            cwd=Path(__file__).resolve().parents[2], timeout=60,
            capture_output=True, text=True, check=False,
        )

    result = child(boundary)
    assert result.returncode == code, result.stderr
    reopened = DisposableQualityLedger(db, secret, **options)
    assert reopened.read(identity) == state
    hold = reopened.read_send_reservation(identity, attempt_id=ATTEMPT_A,
                                         claim_revision=state.revision)
    assert reopened.read_accepted_receipt(identity, attempt_id=ATTEMPT_A,
                                          claim_revision=state.revision) is None
    if not committed:
        # The instrumented child exited before COMMIT and before any send.
        # This proves local rollback, NOT general remote non-delivery.
        assert hold is None
        return
    assert hold == LocalSendReservation(
        state.revision, "123456781234423482341234567890ab", "b"*64, "c"*64)
    duplicate = child("duplicate")
    assert duplicate.returncode == 84, duplicate.stderr
    for outcome in (QualityResult.REJECTED, QualityResult.PROVEN_NO_RESULT,
                    QualityResult.UNCERTAIN):
        with pytest.raises(LedgerUnavailable):
            reopened.transition(identity, expected_revision=state.revision,
                operation="finalize", policy=ON, verified_attempt_id=ATTEMPT_A,
                result=outcome,
                failure_code="SCHEMA_TIME_PRECISION" if outcome is QualityResult.REJECTED else None)
    assert reopened.read(identity) == state
    assert reopened.read_send_reservation(identity, attempt_id=ATTEMPT_A,
                                          claim_revision=state.revision) == hold
    assert reopened.read_accepted_receipt(identity, attempt_id=ATTEMPT_A,
                                          claim_revision=state.revision) is None

# Recovery inspection does not use the normal read/write connection factory.
from czjLLM.es_mode.quality_retry_sqlite_proof import RecoveryObservation
import sqlite3


@pytest.mark.parametrize("case", ["no_hold", "held", "tampered", "wrong_attempt",
                                  "wrong_revision", "wrong_identity", "old_schema"])
def test_v4_recovery_snapshot_readonly(tmp_path, monkeypatch, case):
    db = tmp_path / "recovery.db"
    store = DisposableQualityLedger(db, b"disposable-recovery-fixture"*3,
        create=True, receipt_history=True, accepted_receipt_history=True,
        send_reservation_history=case != "old_schema")
    identity = new_state().identity
    store.transition(identity, expected_revision=0, operation="observe_initial",
                     result=QualityResult.REJECTED, failure_code="SCHEMA_EVENT_REFERENCE")
    state = store.transition(identity, expected_revision=1, operation="claim",
                             policy=ON, verified_attempt_id=ATTEMPT_A)
    if case not in ("no_hold", "old_schema"):
        store.reserve_send(identity, attempt_id=ATTEMPT_A, expected_revision=2, policy=ON,
            reservation=LocalSendReservation(2, "123456781234423482341234567890ab",
                                             "b"*64, "c"*64))
    if case == "tampered":
        with sqlite3.connect(db) as con:
            con.execute("UPDATE quality_send_reservations SET mac='invalid'")
    before = db.read_bytes()
    def forbidden():
        pytest.fail("read/write connection factory called by inspection")
    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", forbidden)
        args = dict(attempt_id=ATTEMPT_B if case == "wrong_attempt" else ATTEMPT_A,
                    claim_revision=3 if case == "wrong_revision" else 2)
        target = (replace(identity, source_document_id="different")
                  if case == "wrong_identity" else identity)
        if case in ("no_hold", "held"):
            snapshot = store.inspect_recovery(target, **args)
            assert snapshot.observation is (
                RecoveryObservation.NO_HOLD_UNVERIFIED if case == "no_hold"
                else RecoveryObservation.HOLD_REQUIRES_REVIEW)
            assert snapshot.phase is Phase.IN_FLIGHT
            assert snapshot.revision == 2 and snapshot.failed_repairs == 0
            assert "PRIVATE_ACTUAL" not in repr(snapshot)
        else:
            with pytest.raises(LedgerUnavailable):
                store.inspect_recovery(target, **args)
    assert db.read_bytes() == before
    assert store.read(identity) == state
