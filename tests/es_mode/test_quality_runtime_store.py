import multiprocessing
import sqlite3
from uuid import uuid4

import pytest

from czjLLM.es_mode.quality_retry_contract import RetryIdentity
from czjLLM.es_mode.quality_retry_manual_approval import ManualResetApproval, ResetReason
from czjLLM.es_mode.quality_retry_source_observation import SourceObservation
from czjLLM.es_mode.quality_retry_sqlite_proof import LedgerUnavailable, LocalSendReservation
from czjLLM.es_mode.quality_runtime_store import QualityRuntimeStore
from czjLLM.job_manager.quality_review_gui import filter_quality_rows, quality_review_summary


def _competing_claim(path, secret, source, scope, basis, start, outcomes):
    reopened = QualityRuntimeStore(path, secret)
    if not start.wait(10):
        raise RuntimeError("fixture start unavailable")
    outcomes.put(reopened.start(source, scope, basis=basis))


def test_managed_store_fences_competitors_and_refuses_fixture_authority(tmp_path):
    path = tmp_path / "managed.db"
    secret = b"disposable store test key" * 2
    store = QualityRuntimeStore(path, secret, create=True)
    source = SourceObservation("fixture-cluster", "fixture-index", "fixture", "doc")
    scope = RetryIdentity("input-one", "output", "a" * 64, "v1")
    basis = (0, 1, 1)

    def claim(_):
        return QualityRuntimeStore(path, secret).start(source, scope, basis=basis)

    context = multiprocessing.get_context("spawn")
    start, outcomes = context.Event(), context.Queue()
    processes = [context.Process(
        target=_competing_claim, args=(path, secret, source, scope, basis, start, outcomes))
        for _ in range(2)]
    try:
        for process in processes:
            process.start()
        start.set()
        results = [outcomes.get(timeout=20) for _ in processes]
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)
        outcomes.close()
    ticket, = [ticket for ticket, _ in results if ticket is not None]
    assert (None, "ACTIVE") in results
    store.finish(ticket, code="PROFILE_REJECTED")
    for remaining in (1, 0):
        ticket, _ = claim(None)
        store.finish(ticket, code="REQUIRED_OUTPUT_REJECTED")
        assert store.snapshot()["rows"][0]["remaining"] == remaining
    assert claim(None) == (None, "NEEDS_REVIEW")
    snap = store.snapshot()
    assert "待審查 1" in quality_review_summary(snap)
    assert len(filter_quality_rows(snap, "REQUIRED", "待人工審查")) == 1
    assert not filter_quality_rows(snap, "REQUIRED", "寫回不確定")

    rogue = b"synthetic external authority" * 2
    approval = ManualResetApproval.issue(store.ledger.manual_reset_target(scope),
        action_id=str(uuid4()), actor_id=str(uuid4()), reason=ResetReason.RESULT_REVIEWED,
        authority_key=rogue)
    with pytest.raises(ValueError):
        store.ledger.transition(scope, expected_revision=approval.target.revision,
                                operation="manual_reset", approval=approval, authority_key=rogue)

    # Existing force_since remains an explicit bounded override, while the
    # stable destination guard also blocks alternative versions during a send.
    forced, _ = store.start(source, scope, basis=basis, force_epoch="epoch-one")
    assert forced.kind == "force"
    store.finish(forced, code="PROFILE_REJECTED")
    assert store.start(source, scope, basis=basis, force_epoch="epoch-one") == (None, "NEEDS_REVIEW")
    ticket, _ = store.start(source, scope, basis=basis, force_epoch="epoch-two")
    store.reserve_send(ticket, LocalSendReservation(ticket.claim_revision, uuid4().hex,
                                                   "a" * 64, "b" * 64))
    later = RetryIdentity("changed-input", "output", "b" * 64, "v2")
    assert QualityRuntimeStore(path, secret).start(source, later, basis=basis) == (None, "WRITE_UNCERTAIN")
    with pytest.raises(LedgerUnavailable):
        store.finish(ticket, no_result=True)
    snap = store.snapshot()
    assert snap["counts"]["send_uncertain"] == 1
    destination = snap["rows"][0]["id"]
    events = store.history(destination)["entries"]
    assert events[0]["code"] == "SEND_RESERVED"
    assert events[-1]["code"] == "CLAIM_INITIAL"
    assert [event["serial"] for event in reversed(events)] == list(range(1, len(events) + 1))
    with sqlite3.connect(path) as con:
        con.execute("DELETE FROM es_quality_runtime_history WHERE serial=1")
    with pytest.raises(LedgerUnavailable):
        store.history(destination)


def test_old_remote_revision_cannot_be_reported_as_complete(tmp_path):
    store = QualityRuntimeStore(tmp_path / "managed.db", b"disposable store test key" * 2, create=True)
    source = SourceObservation("fixture-cluster", "fixture-index", "fixture", "doc")
    scope = RetryIdentity("input-one", "output", "a" * 64, "v1")
    basis = (4, 1, 2)
    initial, _ = store.start(source, scope, basis=basis)
    store.finish(initial, code="PROFILE_REJECTED")
    repair, _ = store.start(source, scope, basis=basis)
    reservation = LocalSendReservation(repair.claim_revision, uuid4().hex, "a" * 64, "b" * 64)
    store.reserve_send(repair, reservation)
    store.finish(repair, ack={"action": reservation.action_sha256, "generation": reservation.generation_id,
        "artifact": reservation.result_sha256, "seq": 5, "term": 1, "version": 3})

    assert store.start(source, scope, basis=basis) == (None, "UNCERTAIN")
    receipt = store.ledger.read_accepted_receipt(scope, attempt_id=repair.attempt,
                                                 claim_revision=repair.claim_revision)
    assert receipt.seq_no == 5 and receipt.failed_repairs == 0
