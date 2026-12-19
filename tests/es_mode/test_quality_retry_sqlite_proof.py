"""Disposable local SQLite CAS proof: synthetic only; no ES, LLM or runtime."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
import json
import multiprocessing
import os
import queue
import sqlite3
import subprocess
import sys
import threading
from uuid import uuid4

import pytest

from czjLLM.es_mode.quality_retry_contract import (
    RetryIdentity, RetryPolicy, Phase, QualityResult, StaleRevision,
)
from czjLLM.es_mode.quality_retry_manual_approval import ManualResetApproval, ResetReason
from czjLLM.es_mode.quality_retry_sqlite_proof import (
    DisposableQualityLedger, LedgerUnavailable, LocalSendReservation, _identity_key,
)

KEY = b"synthetic-disposable-unit-test-key-42b" * 2
A = "12345678-1234-4234-8234-1234567890a1"
B = "12345678-1234-4234-8234-1234567890a2"
RESET = "12345678-1234-4234-8234-1234567890a3"
ON = RetryPolicy(enabled=True)


def ident():
    return RetryIdentity(
        "PRIVATE_SOURCE_DOCUMENT_123", "multidim_event_json",
        "a" * 64, "multidim_event_profile_v1",
    )


def new_store(tmp_path, *, create=True):
    return DisposableQualityLedger(tmp_path / "ledger.db", KEY, create=create)


def reject_initial(store):
    return store.transition(
        ident(), expected_revision=0, operation="observe_initial",
        result=QualityResult.REJECTED, failure_code="SCHEMA_TIME_PRECISION",
    )


def test_store_needs_explicit_create_and_private_dir(tmp_path):
    with pytest.raises(LedgerUnavailable):
        new_store(tmp_path, create=False)
    created = new_store(tmp_path)
    assert created.read(ident()).phase == Phase.UNASSESSED
    with pytest.raises(LedgerUnavailable):
        new_store(tmp_path, create=True)
    with pytest.raises(LedgerUnavailable):
        DisposableQualityLedger(tmp_path / "another.db", b"short", create=True)


def test_two_connections_claim_once_then_resume_inflight_after_restart(tmp_path):
    store = new_store(tmp_path)
    state = reject_initial(store)
    assert state.revision == 1
    barrier = threading.Barrier(2)

    def worker(token):
        fixture = new_store(tmp_path, create=False)
        seen = fixture.read(ident())
        barrier.wait()
        try:
            return fixture.transition(
                ident(), expected_revision=seen.revision, operation="claim",
                policy=ON, verified_attempt_id=token,
            )
        except StaleRevision:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, (A, B)))
    assert sum(x is not None for x in results) == 1
    opened = new_store(tmp_path, create=False).read(ident())
    assert opened.phase == Phase.IN_FLIGHT
    assert opened.revision == 2
    assert opened.failed_repairs == 0
    with pytest.raises((StaleRevision, ValueError)):
        store.transition(
            ident(), expected_revision=1, operation="claim",
            policy=ON, verified_attempt_id=A,
        )


def _spawn_quality_claim(path, attempt_id, ready, start, outcomes):
    """Top-level spawn target: independent process; never touches ES/LLM."""
    try:
        store = DisposableQualityLedger(Path(path), KEY, create=False)
        state = store.read(ident())
        ready.put(state.revision)
        if not start.wait(timeout=25):
            outcomes.put("START_TIMEOUT")
            return
        try:
            claimed = store.transition(
                ident(), expected_revision=state.revision, operation="claim",
                policy=ON, verified_attempt_id=attempt_id,
            )
        except (StaleRevision, LedgerUnavailable):
            outcomes.put("BLOCKED")
        else:
            outcomes.put("WON" if claimed.phase == Phase.IN_FLIGHT else "BAD_PHASE")
    except Exception:
        # No raw paths, secrets, exception repr or identity exported.
        outcomes.put("UNEXPECTED_ERROR")


def test_independent_spawned_processes_can_never_claim_same_revision(tmp_path):
    store = new_store(tmp_path)
    assert reject_initial(store).revision == 1
    ctx = multiprocessing.get_context("spawn")
    start = ctx.Event()
    ready = ctx.Queue()
    outcomes = ctx.Queue()
    workers = [
        ctx.Process(target=_spawn_quality_claim, args=(
            str(tmp_path / "ledger.db"), token, ready, start, outcomes,
        ))
        for token in (A, B)
    ]
    try:
        for process in workers:
            process.start()
        assert [ready.get(timeout=25), ready.get(timeout=25)] == [1, 1]
        start.set()
        results = [outcomes.get(timeout=25), outcomes.get(timeout=25)]
        assert sorted(results) == ["BLOCKED", "WON"]
        for process in workers:
            process.join(timeout=25)
            assert process.exitcode == 0
        persisted = new_store(tmp_path, create=False).read(ident())
        assert persisted.phase == Phase.IN_FLIGHT
        assert persisted.revision == 2
        assert persisted.failed_repairs == 0
    finally:
        start.set()
        for process in workers:
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
        ready.close()
        outcomes.close()



def _terminate_sqlite_claim_after_update_before_commit(db_path):
    """Spawn-only fault injection in a disposable ledger, never a runtime hook."""
    store = DisposableQualityLedger(Path(db_path), KEY, create=False)
    original_connect = DisposableQualityLedger._connect

    def _connection_with_temporary_abort_trigger(self):
        con = original_connect(self)
        # TEMP trigger and callback exist only in this child connection. The
        # real transition performs its own BEGIN IMMEDIATE, signed UPDATE,
        # then would COMMIT; exit at the UPDATE/COMMIT boundary.
        con.create_function("abort_before_commit", 0, lambda: os._exit(86))
        con.execute(
            "CREATE TEMP TRIGGER fail_before_commit "
            "AFTER UPDATE ON main.quality_states "
            "BEGIN SELECT abort_before_commit(); END"
        )
        return con

    DisposableQualityLedger._connect = _connection_with_temporary_abort_trigger
    store.transition(
        ident(), expected_revision=1, operation="claim", policy=ON,
        verified_attempt_id=A,
    )
    # Must never be reached; distinct exit status makes false positives fail.
    os._exit(99)


def test_terminated_writer_before_commit_preserves_previous_claim_budget(tmp_path):
    """Real child-process exit after SQLite UPDATE must roll back the CAS."""
    store = new_store(tmp_path)
    before = reject_initial(store)
    assert before.phase == Phase.READY
    assert before.revision == 1 and before.failed_repairs == 0

    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(
        target=_terminate_sqlite_claim_after_update_before_commit,
        args=(str(tmp_path / "ledger.db"),),
    )
    try:
        process.start()
        process.join(timeout=25)
        assert process.exitcode == 86  # SQLite UPDATE trigger actually fired
        # A new independent connection must recover the hot rollback journal
        # and see the pre-crash signed state, not a phantom IN_FLIGHT claim.
        after = new_store(tmp_path, create=False).read(ident())
        assert after == before
        assert after.phase == Phase.READY and after.failed_repairs == 0
        assert after.active_attempt_id is None

        # No automatic replay is attempted. This explicitly authorized test
        # claim models a new dispatch decision after local state recovery.
        claimed = new_store(tmp_path, create=False).transition(
            ident(), expected_revision=after.revision, operation="claim",
            policy=ON, verified_attempt_id=B,
        )
        assert claimed.phase == Phase.IN_FLIGHT
        assert claimed.revision == 2 and claimed.failed_repairs == 0
        assert new_store(tmp_path, create=False).read(ident()) == claimed
    finally:
        if process.is_alive():
            process.terminate()
        if process.pid is not None:
            process.join(timeout=5)




def _terminate_sqlite_after_durable_commit_before_ack(db_path, operation):
    """Offline-only fault: exit the spawned child immediately after COMMIT."""
    store = DisposableQualityLedger(Path(db_path), KEY, create=False)
    native_connect = sqlite3.connect

    class _CrashAfterCommitConnection(sqlite3.Connection):
        def execute(self, statement, parameters=(), /):
            cursor = super().execute(statement, parameters)
            if statement == "COMMIT":
                # sqlite3 has completed the actual durable transition.
                # The caller must not report a successful ACK or retry blindly.
                os._exit(87)
            return cursor

    def _child_only_connect(*args, **kwargs):
        return native_connect(*args, factory=_CrashAfterCommitConnection, **kwargs)

    sqlite3.connect = _child_only_connect  # spawn child only; never runtime code
    if operation == "claim":
        store.transition(
            ident(), expected_revision=1, operation="claim", policy=ON,
            verified_attempt_id=A,
        )
    elif operation == "finalize":
        store.transition(
            ident(), expected_revision=2, operation="finalize", policy=ON,
            verified_attempt_id=A, result=QualityResult.REJECTED,
            failure_code="SCHEMA_EVENT_REFERENCE",
        )
    else:
        os._exit(98)
    os._exit(99)  # cannot report success; fail if COMMIT hook did not run


@pytest.mark.parametrize("operation", ["claim", "finalize"])
def test_process_death_after_commit_before_ack_preserves_single_cas(operation, tmp_path):
    """Unacknowledged COMMIT remains durable; stale retry cannot publish twice."""
    store = new_store(tmp_path)
    initial = reject_initial(store)
    assert initial.revision == 1 and initial.failed_repairs == 0
    if operation == "finalize":
        inflight = store.transition(
            ident(), expected_revision=1, operation="claim",
            policy=ON, verified_attempt_id=A,
        )
        assert inflight.phase == Phase.IN_FLIGHT and inflight.revision == 2

    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(
        target=_terminate_sqlite_after_durable_commit_before_ack,
        args=(str(tmp_path / "ledger.db"), operation),
    )
    try:
        process.start()
        process.join(timeout=25)
        assert process.exitcode == 87  # confirmed COMMIT, not a setup failure
        reopened = new_store(tmp_path, create=False)
        persisted = reopened.read(ident())
        if operation == "claim":
            assert persisted.phase == Phase.IN_FLIGHT
            assert persisted.revision == 2 and persisted.failed_repairs == 0
            assert persisted.active_attempt_id == A
            stale_revision = initial.revision
            stale_op = "claim"
            stale_kwargs = {"verified_attempt_id": B}
            # The caller did not observe its ACK. A restart must not silently
            # issue another repair until verified sink reconciliation.
            with pytest.raises(ValueError):
                reopened.transition(
                    ident(), expected_revision=persisted.revision,
                    operation="claim", policy=ON, verified_attempt_id=B,
                )
        else:
            assert persisted.phase == Phase.READY
            assert persisted.revision == 3 and persisted.failed_repairs == 1
            assert persisted.active_attempt_id is None
            assert persisted.last_quality_failure_code == "SCHEMA_EVENT_REFERENCE"
            stale_revision = 2
            stale_op = "finalize"
            stale_kwargs = {
                "verified_attempt_id": A,
                "result": QualityResult.REJECTED,
                "failure_code": "SCHEMA_EVENT_REFERENCE",
            }
            # Exactly one completed rejected quality repair is charged.
            assert reopened.read(ident()).failed_repairs == 1

        with pytest.raises(StaleRevision):
            reopened.transition(
                ident(), expected_revision=stale_revision,
                operation=stale_op, policy=ON, **stale_kwargs,
            )
        assert new_store(tmp_path, create=False).read(ident()) == persisted
    finally:
        if process.is_alive():
            process.terminate()
        if process.pid is not None:
            process.join(timeout=5)



def test_repair_exhaustion_survives_restart_without_another_claim(tmp_path):
    store = new_store(tmp_path)
    state = reject_initial(store)
    for token in (A, B):
        state = store.transition(
            ident(), expected_revision=state.revision, operation="claim",
            policy=ON, verified_attempt_id=token,
        )
        state = new_store(tmp_path, create=False).transition(
            ident(), expected_revision=state.revision, operation="finalize",
            policy=ON, verified_attempt_id=token,
            result=QualityResult.REJECTED,
            failure_code="SCHEMA_EVENT_REFERENCE",
        )
    assert state.failed_repairs == 2 and state.phase == Phase.NEEDS_REVIEW
    persisted = new_store(tmp_path, create=False).read(ident())
    assert persisted == state
    with pytest.raises(ValueError):
        store.transition(
            ident(), expected_revision=persisted.revision, operation="claim",
            policy=ON, verified_attempt_id=A,
        )
    reset = store.transition(
        ident(), expected_revision=persisted.revision,
        operation="manual_reset", operator_authorized=True,
        unique_operator_action_id=RESET,
    )
    assert reset.phase == Phase.READY and reset.failed_repairs == 0
    assert new_store(tmp_path, create=False).read(ident()) == reset



def test_durable_repair_budget_never_crosses_document_output_pipeline_rule(tmp_path):
    """One exhausted identity must not poison another scope after restart."""
    store = new_store(tmp_path)
    original = ident()
    variants = [
        replace(original, source_document_id="PRIVATE_SOURCE_DOCUMENT_124"),
        replace(original, output_col="multidim_event_json_secondary"),
        replace(original, verified_pipeline_sha256="b" * 64),
        replace(original, quality_rule_version="multidim_event_profile_v2"),
    ]
    assert len(set(variants + [original])) == 5

    state = reject_initial(store)
    for token in (A, B):
        state = store.transition(
            original, expected_revision=state.revision, operation="claim",
            policy=ON, verified_attempt_id=token,
        )
        state = store.transition(
            original, expected_revision=state.revision, operation="finalize",
            policy=ON, verified_attempt_id=token,
            result=QualityResult.REJECTED,
            failure_code="SCHEMA_EVENT_REFERENCE",
        )
    assert state.phase == Phase.NEEDS_REVIEW
    assert state.failed_repairs == 2 and state.revision == 5

    # Every single identity dimension is part of the authenticated HMAC key.
    # A new pipeline or rule must not be blocked by an old exhausted budget.
    reopened = new_store(tmp_path, create=False)
    for variant in variants:
        fresh = reopened.read(variant)
        assert fresh.phase == Phase.UNASSESSED
        assert fresh.revision == 0 and fresh.failed_repairs == 0
        observed = reopened.transition(
            variant, expected_revision=0, operation="observe_initial",
            result=QualityResult.REJECTED,
            failure_code="SCHEMA_TIME_PRECISION",
        )
        assert observed.phase == Phase.READY
        assert observed.revision == 1 and observed.failed_repairs == 0

    # Claiming one revised identity must leave every other identity unchanged.
    claimed = reopened.transition(
        variants[2], expected_revision=1, operation="claim",
        policy=ON, verified_attempt_id=A,
    )
    assert claimed.phase == Phase.IN_FLIGHT and claimed.revision == 2
    assert claimed.failed_repairs == 0
    restarted = new_store(tmp_path, create=False)
    assert restarted.read(original) == state
    assert restarted.read(variants[2]) == claimed
    for variant in (variants[0], variants[1], variants[3]):
        other = restarted.read(variant)
        assert other.phase == Phase.READY
        assert other.revision == 1 and other.failed_repairs == 0

    with sqlite3.connect(tmp_path / "ledger.db") as con:
        keys = [row[0] for row in con.execute(
            "SELECT identity_key FROM quality_states ORDER BY identity_key"
        )]
    assert len(keys) == len(set(keys)) == 5
    assert all(len(key) == 64 and all(c in "0123456789abcdef" for c in key)
               for key in keys)
    raw = (tmp_path / "ledger.db").read_bytes()
    for value in (
        b"PRIVATE_SOURCE_DOCUMENT_123",
        b"PRIVATE_SOURCE_DOCUMENT_124",
        b"multidim_event_json_secondary",
        b"multidim_event_profile_v2",
        KEY,
    ):
        assert value not in raw



def test_unknown_date_completion_never_enters_repair_queue(tmp_path):
    store = new_store(tmp_path)
    state = store.transition(
        ident(), expected_revision=0, operation="observe_initial",
        result=QualityResult.ACCEPTED_UNKNOWN_DATE,
    )
    assert state.phase == Phase.COMPLETE
    with pytest.raises(ValueError):
        store.transition(
            ident(), expected_revision=state.revision, operation="claim",
            policy=ON, verified_attempt_id=A,
        )


def test_tamper_or_wrong_hmac_key_fails_closed(tmp_path):
    store = new_store(tmp_path)
    reject_initial(store)
    with sqlite3.connect(tmp_path / "ledger.db") as con:
        con.execute(
            "UPDATE quality_states SET snapshot=?",
            ('{"phase":"COMPLETE","revision":1}',),
        )
    with pytest.raises(LedgerUnavailable, match="ledger snapshot invalid"):
        store.read(ident())
    with pytest.raises(LedgerUnavailable, match="ledger secret mismatch"):
        DisposableQualityLedger(
            tmp_path / "ledger.db", b"different-key-material-32bytes-more" * 2,
            create=False,
        )


def test_on_disk_does_not_include_plaintext_identifiers_or_secret(tmp_path):
    store = new_store(tmp_path)
    reject_initial(store)
    raw = (tmp_path / "ledger.db").read_bytes()
    for marker in (b"PRIVATE_SOURCE_DOCUMENT", b"multidim_event_json",
                   b"multidim_event_profile_v1", b"aaaaaa", KEY):
        assert marker not in raw



@pytest.mark.parametrize("damage", ["wrong_seal", "missing_seal", "wrong_schema"])
def test_already_opened_ledger_rechecks_seal_on_each_read_and_cas(tmp_path, damage):
    from contextlib import closing
    store = new_store(tmp_path)
    reject_initial(store)
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con, con:
        if damage == "wrong_seal":
            con.execute("UPDATE quality_seal SET check_hmac=?", ("0" * 64,))
        elif damage == "missing_seal":
            con.execute("DELETE FROM quality_seal")
        else:
            con.execute("PRAGMA user_version=99")
    # Existing object cannot treat an unknown key as a new budget, nor
    # update an existing state after the seal/schema no longer matches.
    with pytest.raises(LedgerUnavailable):
        store.read(replace(ident(), source_document_id="other"))
    with pytest.raises(LedgerUnavailable):
        store.transition(ident(), expected_revision=1, operation="claim",
                         policy=ON, verified_attempt_id=A)
    with pytest.raises(LedgerUnavailable):
        store.transition(replace(ident(), source_document_id="other"),
                         expected_revision=0, operation="observe_initial",
                         result=QualityResult.REJECTED, failure_code="SCHEMA_TIME_PRECISION")
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT revision FROM quality_states").fetchall() == [(1,)]


def test_already_opened_ledger_rejects_replacement_with_wrong_key(tmp_path):
    store = new_store(tmp_path)
    reject_initial(store)
    replacement = tmp_path / "replacement.db"
    DisposableQualityLedger(replacement, b"x" * 32, create=True)
    os.replace(replacement, tmp_path / "ledger.db")
    with pytest.raises(LedgerUnavailable, match="ledger secret mismatch"):
        store.read(ident())
    with pytest.raises(LedgerUnavailable, match="ledger secret mismatch"):
        reject_initial(store)


def test_explicit_receipt_schema_is_not_a_migration(tmp_path):
    legacy = new_store(tmp_path)
    reject_initial(legacy)
    with pytest.raises(LedgerUnavailable):
        DisposableQualityLedger(tmp_path / "ledger.db", KEY, receipt_history=True)
    with pytest.raises(LedgerUnavailable):
        legacy.read_rejection_receipt(ident(), attempt_id=A, claim_revision=2)
    path = tmp_path / "v2.db"
    current = DisposableQualityLedger(path, KEY, create=True, receipt_history=True)
    assert current.read(ident()).phase is Phase.UNASSESSED
    with pytest.raises(LedgerUnavailable):
        DisposableQualityLedger(path, KEY)
    with pytest.raises(LedgerUnavailable):
        DisposableQualityLedger(path, KEY, receipt_history=1)
    assert DisposableQualityLedger(path, KEY, receipt_history=True).read(ident()).revision == 0


def test_receipt_insert_failure_rolls_back_state_and_tamper_fails_closed(tmp_path):
    path = tmp_path / "v2.db"
    store = DisposableQualityLedger(path, KEY, create=True, receipt_history=True)
    initial = reject_initial(store)
    claim = store.transition(ident(), expected_revision=initial.revision,
                             operation="claim", policy=ON, verified_attempt_id=A)
    def settle():
        return store.transition(ident(), expected_revision=claim.revision,
                                operation="finalize", policy=ON, verified_attempt_id=A,
                                result=QualityResult.REJECTED, failure_code="PROFILE_REJECTED")
    with sqlite3.connect(path) as con:
        con.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON quality_rejection_receipts "
                    "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
    with pytest.raises(LedgerUnavailable):
        settle()
    assert store.read(ident()) == claim
    assert store.read_rejection_receipt(ident(), attempt_id=A, claim_revision=claim.revision) is None
    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER reject_receipt")
    settled = settle()
    receipt = store.read_rejection_receipt(ident(), attempt_id=A, claim_revision=claim.revision)
    assert receipt.settled_revision == settled.revision and receipt.failed_repairs == 1
    with sqlite3.connect(path) as con:
        con.execute("UPDATE quality_rejection_receipts SET mac=?", ("0"*64,))
    with pytest.raises(LedgerUnavailable):
        store.read_rejection_receipt(ident(), attempt_id=A, claim_revision=claim.revision)


def _audit_store(path, *, create=False, read_only=False):
    authority = b"synthetic offline fixture authority" * 2 if create else None
    return DisposableQualityLedger(
        path, KEY, create=create, read_only=read_only, receipt_history=True,
        accepted_receipt_history=True, send_reservation_history=True,
        manual_reset_audit=True, reset_authority_key=authority)


def _reject_to_review(store, identity, *, initial=False):
    policy = RetryPolicy(enabled=True, max_failed_repairs=1)
    if initial:
        store.transition(identity, expected_revision=0, operation="observe_initial",
                         result=QualityResult.REJECTED, failure_code="INITIAL_INVALID")
    revision = store.read(identity).revision
    attempt = str(uuid4())
    state = store.transition(identity, expected_revision=revision, operation="claim",
                             policy=policy, verified_attempt_id=attempt)
    return store.transition(identity, expected_revision=state.revision, operation="finalize",
                            policy=policy, verified_attempt_id=attempt,
                            result=QualityResult.REJECTED, failure_code="FIXTURE_INVALID")


def _approval(store, identity, *, action_id=RESET, authority=None):
    return ManualResetApproval.issue(
        store.manual_reset_target(identity), action_id=action_id, actor_id=B,
        reason=ResetReason.RESULT_REVIEWED,
        authority_key=authority or b"synthetic offline fixture authority" * 2)


def _reset(store, identity, approval, *, revision=None, authority=None):
    return store.transition(
        identity, operation="manual_reset",
        expected_revision=approval.target.revision if revision is None else revision,
        approval=approval, authority_key=authority or b"synthetic offline fixture authority" * 2)


def test_audited_manual_reset_retains_history_and_refuses_replays(tmp_path):
    path = tmp_path / "audit.db"
    store = _audit_store(path, create=True)
    identity = ident()
    before = _reject_to_review(store, identity, initial=True)
    assert before.phase is Phase.NEEDS_REVIEW
    assert store.inspect_status(identity).review_required
    first = _approval(store, identity)
    after = _reset(store, identity, first)
    assert (after.phase, after.failed_repairs, after.revision, after.manual_reset_generation) == (
        Phase.READY, 0, before.revision + 1, 1)
    assert after.last_quality_failure_code == before.last_quality_failure_code
    store = _audit_store(path)
    receipt = store.read_manual_reset_audit(identity, action_id=first.action_id)
    assert (receipt.actor_id, receipt.reason, receipt.previous_revision, receipt.reset_revision,
            receipt.generation, receipt.previous_failed_repairs, receipt.failure_code) == (
        B, ResetReason.RESULT_REVIEWED, before.revision, after.revision, 1, 1, "FIXTURE_INVALID")
    assert receipt.recorded_at_unix > 0
    with pytest.raises(StaleRevision):
        _reset(store, identity, first)
    _reject_to_review(store, identity)
    second = _approval(store, identity, action_id=str(uuid4()))
    _reset(store, identity, second)
    again = _reject_to_review(store, identity)
    with pytest.raises(StaleRevision):
        _reset(store, identity, first)
    with pytest.raises(LedgerUnavailable, match="already recorded"):
        _reset(store, identity, _approval(store, identity))
    assert _audit_store(path).read(identity) == again
    assert store.read_manual_reset_audit(identity, action_id=first.action_id) == receipt
    assert store.read_manual_reset_audit(identity, action_id=second.action_id).generation == 2


def test_audited_reset_binds_authority_ledger_scope_and_actor(tmp_path):
    path = tmp_path / "audit.db"
    with pytest.raises(LedgerUnavailable, match="independent authority key"):
        DisposableQualityLedger(
            path, KEY, create=True, receipt_history=True, accepted_receipt_history=True,
            send_reservation_history=True, manual_reset_audit=True, reset_authority_key=KEY)
    store = _audit_store(path, create=True)
    identity = ident()
    before = _reject_to_review(store, identity, initial=True)
    other_identity = replace(identity, source_document_id="other-source")
    _reject_to_review(store, other_identity, initial=True)
    other_store = _audit_store(tmp_path / "other.db", create=True)
    _reject_to_review(other_store, identity, initial=True)
    approval = _approval(store, identity)
    wrong_key = b"synthetic different authority" * 2
    for candidate_store, candidate_identity, candidate_approval, key in (
        (store, other_identity, approval, None),
        (other_store, identity, approval, None),
        (store, identity, _approval(store, identity, authority=wrong_key), wrong_key),
        (store, identity, replace(approval, actor_id=A), None),
        (store, identity, replace(approval, reason=ResetReason.SOURCE_REVIEWED), None),
    ):
        with pytest.raises(ValueError, match="manual reset approval invalid"):
            _reset(candidate_store, candidate_identity, candidate_approval, authority=key)
    with pytest.raises(LedgerUnavailable, match="audited manual reset approval required"):
        store.transition(identity, operation="manual_reset", expected_revision=before.revision,
                         operator_authorized=True, unique_operator_action_id=RESET)
    assert store.inspect_status(identity).review_required
    _reset(store, identity, approval)
    with pytest.raises(LedgerUnavailable, match="already recorded"):
        _reset(store, other_identity, _approval(store, other_identity))
    assert store.inspect_status(other_identity).review_required
    assert store.read_manual_reset_audit(other_identity, action_id=RESET) is None


@pytest.mark.parametrize("phase", [Phase.READY, Phase.IN_FLIGHT, Phase.UNCERTAIN, Phase.COMPLETE])
def test_audited_manual_reset_never_releases_non_review_states(tmp_path, phase):
    store = _audit_store(tmp_path / "audit.db", create=True)
    identity = ident()
    _reject_to_review(store, identity, initial=True)
    template = _approval(store, identity).target
    scope = replace(identity, source_document_id="second-source")
    initial = QualityResult.ACCEPTED_UNKNOWN_DATE if phase is Phase.COMPLETE else QualityResult.REJECTED
    state = store.transition(scope, expected_revision=0, operation="observe_initial",
                             result=initial, failure_code=None if phase is Phase.COMPLETE else "INVALID")
    if phase in (Phase.IN_FLIGHT, Phase.UNCERTAIN):
        state = store.transition(scope, expected_revision=state.revision, operation="claim",
                                 policy=ON, verified_attempt_id=A)
    if phase is Phase.UNCERTAIN:
        state = store.transition(scope, expected_revision=state.revision, operation="finalize",
                                 policy=ON, verified_attempt_id=A, result=QualityResult.UNCERTAIN)
    assert state.phase is phase
    if phase is Phase.IN_FLIGHT:
        store.reserve_send(scope, attempt_id=A, expected_revision=state.revision, policy=ON,
                           reservation=LocalSendReservation(state.revision, uuid4().hex,
                                                            "a" * 64, "b" * 64))
        assert store.inspect_status(scope).send_hold
    with pytest.raises(LedgerUnavailable):
        store.manual_reset_target(scope)
    target = replace(template, scope_key=store._reset_mac("scope", _identity_key(scope, KEY)),
                     revision=state.revision)
    signed = ManualResetApproval.issue(target, action_id=RESET, actor_id=B,
        reason=ResetReason.RESULT_REVIEWED, authority_key=b"synthetic offline fixture authority" * 2)
    with pytest.raises(ValueError, match="requires authorized review state|blocks settlement"):
        _reset(store, scope, signed)
    assert store.read(scope) == state


def _exit_at_manual_reset(path, boundary):
    store = _audit_store(path)
    approval = _approval(store, ident())
    original = store._connect
    if boundary == "audit_insert":
        def connect():
            con = original()
            con.create_function("exit_at_audit", 0, lambda: os._exit(86))
            con.execute("CREATE TEMP TRIGGER reset_exit AFTER INSERT ON main.quality_reset_audit "
                        "BEGIN SELECT exit_at_audit(); END")
            return con
    else:
        class Connection:
            def __init__(self, con):
                self.con = con

            def __getattr__(self, name):
                return getattr(self.con, name)

            def execute(self, sql, *args):
                result = self.con.execute(sql, *args)
                if sql == "COMMIT":
                    os._exit(87)
                return result

        def connect():
            return Connection(original())
    store._connect = connect
    _reset(store, ident(), approval)
    os._exit(99)


@pytest.mark.parametrize(("boundary", "exit_code"), [("audit_insert", 86), ("commit", 87)])
def test_process_exit_keeps_manual_reset_and_audit_atomic(tmp_path, boundary, exit_code):
    path = tmp_path / "audit.db"
    store = _audit_store(path, create=True)
    before = _reject_to_review(store, ident(), initial=True)
    process = multiprocessing.get_context("spawn").Process(
        target=_exit_at_manual_reset, args=(str(path), boundary))
    try:
        process.start()
        process.join(25)
        assert process.exitcode == exit_code
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
    store = _audit_store(path)
    state = store.read(ident())
    record = store.read_manual_reset_audit(ident(), action_id=RESET)
    if boundary == "audit_insert":
        assert state == before and record is None
        _reset(store, ident(), _approval(store, ident()))
    else:
        assert state.phase is Phase.READY and state.failed_repairs == 0
        assert record.reset_revision == state.revision == before.revision + 1


def test_racing_and_invalid_audit_insert_do_not_partially_reset(tmp_path):
    path = tmp_path / "audit.db"
    store = _audit_store(path, create=True)
    state = _reject_to_review(store, ident(), initial=True)
    approval = _approval(store, ident())
    with sqlite3.connect(path) as con:
        con.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON quality_reset_audit "
                    "BEGIN SELECT RAISE(ABORT, 'disposable audit fault'); END")
    with pytest.raises(LedgerUnavailable):
        _reset(store, ident(), approval)
    assert store.read(ident()) == state
    assert store.read_manual_reset_audit(ident(), action_id=RESET) is None
    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER fail_audit")
    barrier = threading.Barrier(2)

    def apply(action):
        reopened = _audit_store(path)
        barrier.wait(timeout=5)
        try:
            _reset(reopened, ident(), action)
        except StaleRevision:
            return False
        return True

    competing = _approval(store, ident(), action_id=str(uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(apply, [approval, competing])) == [False, True]
    assert store.read(ident()).manual_reset_generation == 1
    receipts = [store.read_manual_reset_audit(ident(), action_id=action.action_id)
                for action in (approval, competing)]
    assert sum(receipt is not None for receipt in receipts) == 1


def test_quality_status_cli_and_read_only_handle(tmp_path):
    path = tmp_path / "audit.db"
    store = _audit_store(path, create=True)
    state = _reject_to_review(store, ident(), initial=True)
    approval = _approval(store, ident())
    before = path.read_bytes()
    readonly = _audit_store(path, read_only=True)
    assert readonly.read(ident()) == state
    assert readonly.inspect_status(ident()).review_required
    with pytest.raises(LedgerUnavailable, match="read-only ledger"):
        _reset(readonly, ident(), approval)
    request = {"secret_hex": KEY.hex(), "identity": asdict(ident())}
    cmd = [sys.executable, "-m", "czjLLM.cli_tools.quality_retry_status", str(path), "--schema", "5"]
    result = subprocess.run(cmd, input=json.dumps(request), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0 and result.stderr == ""
    assert json.loads(result.stdout) == {
        "phase": "NEEDS_REVIEW", "revision": state.revision, "failed_repairs": 1,
        "reset_generation": 0, "last_failure_code": "FIXTURE_INVALID",
        "review_required": True, "outstanding_attempt": False, "send_hold": False}
    assert ident().source_document_id not in result.stdout and KEY.hex() not in result.stdout
    request["secret_hex"] = "ff" * 32
    result = subprocess.run(cmd, input=json.dumps(request), text=True, capture_output=True, timeout=20)
    assert result.returncode == 2 and not result.stdout
    assert result.stderr.strip() == "quality ledger status unavailable"
    assert path.read_bytes() == before
    assert not path.with_name(path.name + "-journal").exists()


def test_tampered_latest_reset_audit_fails_closed(tmp_path):
    path = tmp_path / "audit.db"
    store = _audit_store(path, create=True)
    _reject_to_review(store, ident(), initial=True)
    _reset(store, ident(), _approval(store, ident()))
    with sqlite3.connect(path) as con:
        con.execute("DELETE FROM quality_reset_audit")
    with pytest.raises(LedgerUnavailable):
        _audit_store(path).inspect_status(ident())
    with pytest.raises(LedgerUnavailable):
        store.read_manual_reset_audit(ident(), action_id=RESET)
