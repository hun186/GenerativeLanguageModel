import importlib
import pytest
import sys
import types
from types import SimpleNamespace


def _load_es_sink_module(monkeypatch):
    try:
        has_elasticsearch = importlib.util.find_spec("elasticsearch") is not None
    except ValueError:
        has_elasticsearch = "elasticsearch" in sys.modules
    if not has_elasticsearch:
        fake_es = types.ModuleType("elasticsearch")
        fake_es.Elasticsearch = object
        fake_es.helpers = types.SimpleNamespace(bulk=lambda *args, **kwargs: (0, []))
        monkeypatch.setitem(sys.modules, "elasticsearch", fake_es)
    return importlib.import_module("czjLLM.es_mode.runtime.sinks.es_sink")


class DummyIndices:
    def exists(self, index):
        return True

    def refresh(self, index):
        return None


class DummyES:
    indices = DummyIndices()


def test_es_sink_multifield_writeback_uses_rule_indexes_and_meta(monkeypatch):
    mod = _load_es_sink_module(monkeypatch)
    ctx = SimpleNamespace(
        output_col="main_result",
        output_profile="json",
        record_update_time=True,
        es_refresh_after_flush=False,
        es_writeback_rules=[
            {"output_col": "route_result", "index": "audit-index", "write_meta": False},
            {"output_col": "main_result", "index": "main-index", "meta_field": "main_meta"},
        ],
        task="demo-task",
        channel="demo-channel",
        source="unit-test",
    )
    sink = mod.ESSink(ctx, DummyES(), index="default-index", output_col="main_result", flush_every=999)

    sink.write_main("doc-1", {"route_result": "zh", "main_result": '[{"x": 1}]'})

    assert len(sink._buffer) == 2
    by_index = {item["_index"]: item["doc"] for item in sink._buffer}
    assert by_index["audit-index"]["route_result"] == "zh"
    assert "route_result_meta" not in by_index["audit-index"]
    assert by_index["main-index"]["main_result"] == [{"x": 1}]
    assert by_index["main-index"]["main_meta"]["output_field"] == "main_result"
    sink._buffer.clear()


def test_es_sink_resolves_business_key_to_real_es_id_before_bulk(monkeypatch):
    captured = {}
    fake_es = types.ModuleType("elasticsearch")
    fake_es.Elasticsearch = object

    def fake_bulk(es, actions, **kwargs):
        captured["actions"] = list(actions)
        return len(captured["actions"]), []

    fake_es.helpers = types.SimpleNamespace(bulk=fake_bulk)
    monkeypatch.setitem(sys.modules, "elasticsearch", fake_es)
    sys.modules.pop("czjLLM.es_mode.runtime.sinks.es_sink", None)
    mod = importlib.import_module("czjLLM.es_mode.runtime.sinks.es_sink")

    class SearchES(DummyES):
        def search(self, index, body, request_timeout=None):
            captured["search"] = {"index": index, "body": body, "request_timeout": request_timeout}
            return {"hits": {"hits": [{"_id": "real-es-doc-id"}]}}

    adapter = SimpleNamespace(
        cfg={"id_col": "sha1", "pk_keyword_suffix": ".keyword"},
        get_field_mapping=lambda index, field: {"fields": {"keyword": {}}},
    )
    ctx = SimpleNamespace(
        output_col="main_result",
        output_profile="json",
        es_refresh_after_flush=False,
        es_request_timeout=12,
        _es_adapter=adapter,
    )
    sink = mod.ESSink(ctx, SearchES(), index="docs", output_col="main_result", flush_every=999)

    sink.write_main("business-key-1", {"ok": True})
    sink.flush_all()

    assert captured["search"]["body"]["query"] == {"term": {"sha1.keyword": "business-key-1"}}
    assert captured["actions"][0]["_id"] == "real-es-doc-id"
    assert captured["actions"][0]["doc"]["main_result"] == {"ok": True}
    assert captured["actions"][0]["doc"]["sha1"] == "business-key-1"


def test_es_sink_mapping_errors_are_terminal_and_removed_from_buffer(monkeypatch):
    fake_es = types.ModuleType("elasticsearch")
    fake_es.Elasticsearch = object

    def fake_bulk(es, actions, **kwargs):
        list(actions)
        return 0, [{"update": {
            "_index": "docs",
            "_id": "doc-1",
            "status": 400,
            "error": {"type": "document_parsing_exception", "reason": "Expected text but found START_OBJECT"},
        }}]

    fake_es.helpers = types.SimpleNamespace(bulk=fake_bulk)
    monkeypatch.setitem(sys.modules, "elasticsearch", fake_es)
    sys.modules.pop("czjLLM.es_mode.runtime.sinks.es_sink", None)
    mod = importlib.import_module("czjLLM.es_mode.runtime.sinks.es_sink")

    ctx = SimpleNamespace(output_col="main_result", output_profile="json", es_refresh_after_flush=False)
    sink = mod.ESSink(ctx, DummyES(), index="docs", output_col="main_result", flush_every=999)
    sink.write_main("doc-1", {"ok": True})

    try:
        sink.flush_all()
    except mod.OutputProfileValidationError as exc:
        assert "ES mapping rejected 1 update(s)" in str(exc)
        assert "Expected text but found START_OBJECT" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError for ES bulk errors")

    assert sink._buffer == []

def test_es_sink_explicit_ack_flushes_buffered_update(monkeypatch):
    """write_main enqueues; explicit confirmation must send the ES bulk."""
    mod = _load_es_sink_module(monkeypatch)
    captured = []

    def bulk(_es, actions, **_kwargs):
        captured.extend(actions)
        return len(captured), []

    monkeypatch.setattr(mod.helpers, "bulk", bulk)
    ctx = SimpleNamespace(
        output_col="multidim_event_json", output_profile="json",
        es_refresh_after_flush=False, es_flush_secs=3600,
    )
    sink = mod.ESSink(
        ctx, DummyES(), index="docs",
        output_col="multidim_event_json", flush_every=1000,
    )
    sink.write_main("doc-1", '{"ok": true}')
    assert len(sink._buffer) == 1
    assert not captured, "ES has not yet acknowledged any bulk write"
    sink.confirm_writeback()
    assert len(captured) == 1
    assert captured[0]["_id"] == "doc-1"
    assert captured[0]["doc"]["multidim_event_json"] == {"ok": True}
    assert sink._buffer == []

@pytest.mark.parametrize("error_type", [
    "strict_dynamic_mapping_exception", "illegal_argument_exception",
    "unrecognized_bad_request",
])
def test_es_ack_treats_all_bulk_400_as_terminal(monkeypatch, error_type):
    mod = _load_es_sink_module(monkeypatch)

    def bulk(_es, actions, **_kwargs):
        action = list(actions)[0]
        return 0, [{"update": {
            "_index": action["_index"], "_id": action["_id"],
            "status": 400, "error": {"type": error_type, "reason": "bad mapping"},
        }}]

    monkeypatch.setattr(mod.helpers, "bulk", bulk)
    ctx = SimpleNamespace(
        output_col="multidim_event_json", output_profile="json",
        es_refresh_after_flush=False, es_flush_secs=3600,
    )
    sink = mod.ESSink(ctx, DummyES(), index="docs", flush_every=1000)
    sink.write_main("doc-400", '{"ok": true}')
    with pytest.raises(mod.ESBulkRequestRejected, match="ES mapping rejected") as error:
        sink.confirm_writeback()
    assert isinstance(error.value, mod.OutputProfileValidationError)
    assert sink._buffer == [], "terminal 400 actions must not be retained"


def test_local_profile_rejection_is_not_es_bulk_rejection(monkeypatch):
    mod = _load_es_sink_module(monkeypatch)
    calls = []
    def unexpected_bulk(*args, **kwargs):
        calls.append(True)
        raise AssertionError("invalid local payload must not reach ES")
    monkeypatch.setattr(mod.helpers, "bulk", unexpected_bulk)
    ctx = SimpleNamespace(output_profile="multidim_event", es_refresh_after_flush=False)
    sink = mod.ESSink(ctx, DummyES(), index="docs",
                      output_col="multidim_event_json", flush_every=1000)
    with pytest.raises(mod.OutputProfileValidationError) as error:
        sink.write_main("doc-local", '[{"Event": [{"event_id": "e1", "unexpected_field": "x"}]}]')
    assert not isinstance(error.value, mod.ESBulkRequestRejected)
    assert not calls and not sink._buffer


def test_es_ack_429_is_retryable_and_failed_batch_can_be_discarded(monkeypatch):
    mod = _load_es_sink_module(monkeypatch)

    def bulk(_es, actions, **_kwargs):
        action = list(actions)[0]
        return 0, [{"update": {
            "_index": action["_index"], "_id": action["_id"],
            "status": 429,
            "error": {"type": "es_rejected_execution_exception", "reason": "busy"},
        }}]

    monkeypatch.setattr(mod.helpers, "bulk", bulk)
    ctx = SimpleNamespace(
        output_col="multidim_event_json", output_profile="json",
        es_refresh_after_flush=False, es_flush_secs=3600,
    )
    sink = mod.ESSink(ctx, DummyES(), index="docs", flush_every=1000)
    sink.write_main("doc-429", '{"ok": true}')
    with pytest.raises(RuntimeError, match="bulk update failed") as error:
        sink.confirm_writeback()
    assert not isinstance(error.value, mod.OutputProfileValidationError)
    assert len(sink._buffer) == 1
    sink.discard_unacknowledged_writeback()
    assert sink._buffer == [] and sink._buffer_bytes == 0



def _quality_profile_fixture():
    return [{
        "article_date_iso": None,
        "article_date_precision": "unknown",
        "Event": [{
            "event_id": "E1",
            "time_raw": "2026-09-19",
            "time_iso": "2026-09-19",
            "time_precision": "day",
            "consequence": None,
        }],
        "Person": [{"event_ids": ["E1"], "name": "Example"}],
    }]


def test_quality_profile_observes_actual_builtin_without_writeback(monkeypatch):
    import json
    from copy import deepcopy
    from czjLLM.es_mode.quality_output_profile_observation import ProfileOutcome
    mod = _load_es_sink_module(monkeypatch)
    sink = mod.ESSink(SimpleNamespace(output_profile="auto"), DummyES(),
                      index="docs", output_col="multidim_event_json", flush_every=999)
    def fail_bulk(*args, **kwargs):
        pytest.fail("read-only profile observation must not call bulk")
    monkeypatch.setattr(mod.helpers, "bulk", fail_bulk)
    payload = {"multidim_event_json": json.dumps(_quality_profile_fixture())}
    before = deepcopy(payload)
    accepted = sink.observe_quality_output_profile(payload, "multidim_event_json")
    assert accepted.outcome is ProfileOutcome.STRUCTURALLY_ACCEPTED
    assert payload == before and sink._buffer == []
    invalid = _quality_profile_fixture()
    invalid[0]["Person"][0]["event_ids"] = ["PRIVATE_MISSING"]
    rejected = sink.observe_quality_output_profile(invalid, "multidim_event_json")
    assert rejected.outcome is ProfileOutcome.STRUCTURALLY_REJECTED
    assert accepted.profile_version == rejected.profile_version
    assert "PRIVATE_MISSING" not in repr(rejected) and sink._buffer == []
    assert invalid[0]["Person"][0]["event_ids"] == ["PRIVATE_MISSING"]
    with pytest.raises(mod.OutputProfileValidationError):
        sink.write_main("doc-1", invalid)
    assert sink._buffer == []


@pytest.mark.parametrize("unsupported", [
    "passthrough", "plugins", "routes", "flatten", "disabled", "other_column",
    "registry_override", "empty",
])
def test_quality_profile_observation_rejects_unsupported_boundary(monkeypatch, unsupported):
    from czjLLM.es_mode.quality_output_profile_observation import (
        OutputProfileObservationUnavailable,
    )
    mod = _load_es_sink_module(monkeypatch)
    ctx = SimpleNamespace(output_profile="multidim_event")
    sink = mod.ESSink(ctx, DummyES(), index="docs", output_col="multidim_event_json")
    col = sink.output_col
    payload = _quality_profile_fixture()
    if unsupported == "passthrough":
        sink.output_profile = "json"
    elif unsupported == "plugins":
        ctx.output_profile_plugins = ["untrusted-plugin"]
    elif unsupported == "routes":
        ctx.es_writeback_rules = [{"output_col": col, "index": "other"}]
    elif unsupported == "flatten":
        sink.flatten_json = True
    elif unsupported == "disabled":
        sink.write_output = False
    elif unsupported == "other_column":
        col = "other"
    elif unsupported == "registry_override":
        monkeypatch.setitem(mod.get_default_registry()._transformers,
                            "multidim_event", lambda data, **kwargs: data)
    elif unsupported == "empty":
        payload = []
    with pytest.raises(OutputProfileObservationUnavailable,
                       match="^output profile observation unavailable$"):
        sink.observe_quality_output_profile(payload, col)
    assert sink._buffer == []


def _combined_candidate_fixture(monkeypatch):
    from czjLLM.es_mode.adapters.elasticsearch_adapter import ElasticsearchAdapter
    mod = _load_es_sink_module(monkeypatch)
    col = "multidim_event_json"
    adapter = ElasticsearchAdapter({
        "src_index": "docs", "tgt_index": "docs", "output_col": col,
        "rerun": {"enable": True, "required_output_checks": [
            {"path": col, "validator": "multidim_event_time"}]},
    })
    adapter.es = DummyES()
    ctx = SimpleNamespace(output_profile="auto", _es_adapter=adapter)
    sink = mod.ESSink(ctx, adapter.es, index="docs", output_col=col, flush_every=999)
    monkeypatch.setattr(mod.helpers, "bulk", lambda *a, **k: pytest.fail("no bulk"))
    return sink, adapter, col


def test_combined_candidate_binds_both_rules_and_one_normalized_payload(monkeypatch):
    import json
    from copy import deepcopy
    from czjLLM.es_mode.quality_candidate_observation import CandidateOutcome
    from czjLLM.es_mode.quality_retry_contract import RetryIdentity
    sink, adapter, col = _combined_candidate_fixture(monkeypatch)
    payload = {col: json.dumps(_quality_profile_fixture())}
    original = deepcopy(payload)
    accepted = sink.observe_quality_candidate(adapter, payload, col)
    assert accepted.outcome is CandidateOutcome.STRUCTURALLY_ACCEPTED
    assert payload == original and sink._buffer == []
    invalid = _quality_profile_fixture()
    invalid[0]["Person"][0]["event_ids"] = ["PRIVATE_INVALID"]
    rejected = sink.observe_quality_candidate(adapter, invalid, col)
    assert rejected.outcome is CandidateOutcome.PROFILE_REJECTED
    assert rejected.quality_rule_version == accepted.quality_rule_version
    assert "PRIVATE_INVALID" not in repr(rejected)
    adapter.cfg["rerun"]["required_output_checks"][0]["min_valid_count"] = 2
    required = sink.observe_quality_candidate(adapter, payload, col)
    assert required.outcome is CandidateOutcome.REQUIRED_OUTPUT_REJECTED
    assert required.quality_rule_version != accepted.quality_rule_version
    rejected_new_rule = sink.observe_quality_candidate(adapter, invalid, col)
    assert rejected_new_rule.quality_rule_version == required.quality_rule_version
    assert rejected_new_rule.outcome is CandidateOutcome.PROFILE_REJECTED
    RetryIdentity("private", col, "a" * 64, required.quality_rule_version)
    assert sink._buffer == []


@pytest.mark.parametrize("case", ["other_adapter", "other_index", "other_client",
                                   "multi_output", "conflicting_output", "timestamp",
                                   "disabled_rules", "outside_path", "empty_payload"])
def test_combined_candidate_unsupported_scope_is_unavailable(monkeypatch, case):
    from czjLLM.es_mode.quality_candidate_observation import CandidateObservationUnavailable
    sink, adapter, col = _combined_candidate_fixture(monkeypatch)
    payload = _quality_profile_fixture()
    if case == "other_adapter":
        sink.ctx._es_adapter = None
    elif case == "other_index":
        adapter.cfg["tgt_index"] = "other"
    elif case == "other_client":
        adapter.es = DummyES()
    elif case == "multi_output":
        adapter.cfg["output_cols"] = [col, "secondary"]
    elif case == "conflicting_output":
        adapter.cfg["output_col"] = "other"
        adapter.cfg["output_cols"] = [col]
    elif case == "timestamp":
        sink.ctx.update_time_inside_output = True
    elif case == "disabled_rules":
        adapter.cfg["rerun"]["enable"] = False
    elif case == "outside_path":
        adapter.cfg["rerun"]["required_output_checks"] = [
            {"path": "outside", "relative_to_output": False}]
    elif case == "empty_payload":
        payload = []
    with pytest.raises(CandidateObservationUnavailable,
                       match="^quality candidate observation unavailable$"):
        sink.observe_quality_candidate(adapter, payload, col)
    assert sink._buffer == []


def _integrated_quality_retry_fixture(monkeypatch, tmp_path, rejection_kind, *,
                                      receipt_history=False):
    from copy import deepcopy
    from czjLLM.reduction.persisted_freshness import bind_persisted_execution_fingerprint
    from czjLLM.es_mode.quality_candidate_observation import CandidateOutcome
    from czjLLM.es_mode.quality_retry_contract import RetryPolicy
    from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
    sink, adapter, col = _combined_candidate_fixture(monkeypatch)
    adapter.cfg.update(input_col="body", id_col="_id", stage_source_input_cols=["title"])
    adapter.cfg["rerun"]["execution_fingerprint"] = "auto"
    ctx = sink.ctx
    ctx.mode = "es"
    ctx.task = "summary"
    ctx.taskSetting = {"summary": {"task": "PROMPT-A", "InputCutLen": 100}}
    ctx.model_spec_name = "fixture"
    ctx.model_spec = {"model_name": "m", "temperature": 0.1}
    ctx.max_tokens = 1000
    ctx.think_mode = True
    ctx.reduction = {"enabled": False}
    ctx.worker_parallelism = 2
    ctx._execution_budget = SimpleNamespace(capacity=2)
    digest = bind_persisted_execution_fingerprint(ctx, adapter)
    doc = {"body": "private original", "title": "private title", col: "previous output"}
    adapter.es.info = lambda **_: {"cluster_uuid": "cluster-a"}
    adapter.es.indices = SimpleNamespace(get_settings=lambda **_: {
        "docs": {"settings": {"index": {"uuid": "index-a"}}}})
    def search(**kw):
        assert kw["body"]["query"] == {"ids": {"values": ["doc-1"]}}
        assert set(kw["body"]["_source"]) == {"body", "title"}
        return {"timed_out": False, "_shards": {"total": 1, "successful": 1, "failed": 0},
                "hits": {"total": {"value": 1, "relation": "eq"}, "hits": [
                    {"_index": "docs", "_id": "doc-1", "_source": deepcopy(doc)}]}}
    adapter.es.search = search
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3,
                                     create=True, receipt_history=receipt_history)
    policy = RetryPolicy(enabled=True)
    invalid = _quality_profile_fixture()
    if rejection_kind == "profile":
        invalid[0]["Person"][0]["event_ids"] = ["private-invalid"]
        expected_outcome = CandidateOutcome.PROFILE_REJECTED
    else:
        adapter.cfg["rerun"]["required_output_checks"][0]["min_valid_count"] = 2
        # The binder consumes the literal "auto" setting; explicitly request
        # a fresh computed observation rather than rebinding a literal digest.
        adapter.cfg["rerun"]["execution_fingerprint"] = "auto"
        digest = bind_persisted_execution_fingerprint(ctx, adapter)
        expected_outcome = CandidateOutcome.REQUIRED_OUTPUT_REJECTED
    return sink, adapter, col, ctx, digest, doc, ledger, policy, invalid, expected_outcome


@pytest.mark.parametrize("rejection_kind", ["profile", "required_output"])
@pytest.mark.parametrize("lose_settlement_ack", [False, True])
def test_integrated_disposable_candidate_budget_observes_actual_components(
        monkeypatch, tmp_path, rejection_kind, lose_settlement_ack):
    from contextlib import closing
    from copy import deepcopy
    import sqlite3
    from czjLLM.reduction.persisted_freshness import bind_persisted_execution_fingerprint
    from czjLLM.es_mode.quality_candidate_observation import CandidateOutcome
    from czjLLM.es_mode.quality_retry_budget_inspection import (
        BudgetInspectionUnavailable, inspect_disposable_candidate_budget,
        inspect_disposable_pre_dispatch_budget,
    )
    from czjLLM.es_mode.quality_retry_contract import (
        NextAction, Phase, QualityResult, RetryIdentity, RetryPolicy,
    )
    from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
    (sink, adapter, col, ctx, digest, doc, ledger, policy, invalid,
     expected_outcome) = _integrated_quality_retry_fixture(monkeypatch, tmp_path, rejection_kind)
    def inspect(body="private original"):
        return inspect_disposable_candidate_budget(
            sink, adapter, ledger, policy, logical_id="doc-1", expected_input=body,
            expected_stage_inputs={"title": "private title"}, payload=invalid, output_col=col)
    def pre(body="private original"):
        return inspect_disposable_pre_dispatch_budget(
            sink, adapter, ledger, policy, logical_id="doc-1", expected_input=body,
            expected_stage_inputs={"title": "private title"}, output_col=col)
    first = inspect()
    first_pre = pre()
    assert first_pre.quality_rule_version == first.candidate.quality_rule_version
    assert (first_pre.phase, first_pre.failed_repairs, first_pre.revision,
            first_pre.offline_next_action) == (
                first.phase, first.failed_repairs, first.revision, first.offline_next_action)
    assert first.phase is Phase.UNASSESSED
    assert first.candidate.outcome is expected_outcome
    assert "private original" not in repr(first) and "doc-1" not in repr(first)
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT count(*) FROM quality_states").fetchone() == (0,)
    from czjLLM.es_mode.quality_retry_disposable_claim import (
        DisposableClaimUnavailable, DisposableRejectionUnavailable,
        DisposableInitialRejectionUnavailable, observe_disposable_initial_rejection,
        claim_disposable_quality_repair, settle_disposable_rejected_quality_repair,
    )
    def claim(revision, attempt_id, selected_policy=policy, body="private original"):
        return claim_disposable_quality_repair(
            sink, adapter, ledger, selected_policy, logical_id="doc-1",
            expected_input=body, expected_stage_inputs={"title": "private title"},
            output_col=col, expected_revision=revision, attempt_id=attempt_id)
    first_token = "12345678-1234-4234-8234-1234567890a1"
    second_token = "12345678-1234-4234-8234-1234567890a2"
    with pytest.raises(DisposableClaimUnavailable):
        claim(0, first_token)
    # The initial failure now uses the same real composed observation and
    # scoped CAS as repairs, rather than a fixture-seeded state.
    source = adapter.observe_quality_retry_inputs(
        "doc-1", expected_input="private original", expected_stage_inputs={"title": "private title"})
    identity = RetryIdentity(source.scoped_document_revision(), col, digest,
                             first.candidate.quality_rule_version)
    def initial(payload=invalid, selected_policy=policy, body="private original", revision=0):
        return observe_disposable_initial_rejection(
            sink, adapter, ledger, selected_policy, logical_id="doc-1",
            expected_input=body, expected_stage_inputs={"title": "private title"},
            output_col=col, payload=payload, expected_revision=revision)
    unassessed = ledger.read(identity)
    for kwargs in ({"selected_policy": RetryPolicy()}, {"body": "wrong source"},
                   {"revision": 1}, {"revision": False}, {"payload": []}):
        with pytest.raises(DisposableInitialRejectionUnavailable,
                           match="^disposable initial rejection unavailable$"):
            initial(**kwargs)
    if rejection_kind == "profile":
        with pytest.raises(DisposableInitialRejectionUnavailable):
            initial(payload=_quality_profile_fixture())
    assert ledger.read(identity) == unassessed
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT count(*) FROM quality_states").fetchone() == (0,)
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    if lose_settlement_ack:
        original_initial_transition = DisposableQualityLedger.transition
        def lose_initial_ack(self, *args, **kwargs):
            assert kwargs["operation"] == "observe_initial"
            committed = original_initial_transition(self, *args, **kwargs)
            assert committed.phase is Phase.READY and committed.failed_repairs == 0
            raise OSError("PRIVATE_FIXTURE_INITIAL_ACK")
        with monkeypatch.context() as fault:
            fault.setattr(DisposableQualityLedger, "transition", lose_initial_ack)
            with pytest.raises(DisposableInitialRejectionUnavailable,
                               match="^disposable initial rejection unavailable$"):
                initial()
    else:
        initial_barrier = Barrier(2)
        def compete_initial(_):
            initial_barrier.wait(timeout=10)
            try:
                return initial()
            except DisposableInitialRejectionUnavailable:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            initial_results = list(pool.map(compete_initial, range(2)))
        initial_winners = [item for item in initial_results if item is not None]
        assert len(initial_winners) == 1
        assert initial_winners[0].outcome is expected_outcome
        assert initial_winners[0].phase is Phase.READY
        assert initial_winners[0].failed_repairs == 0
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
    state = ledger.read(identity)
    assert state.phase is Phase.READY and state.revision == 1
    assert state.failed_repairs == 0 and state.active_attempt_id is None
    assert state.last_quality_failure_code == expected_outcome.value
    assert pre().offline_next_action is NextAction.ELIGIBLE_QUALITY_REPAIR
    with pytest.raises(DisposableInitialRejectionUnavailable):
        initial()
    assert ledger.read(identity) == state
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT count(*) FROM quality_states").fetchone() == (1,)
    with pytest.raises(DisposableClaimUnavailable):
        claim(state.revision, first_token, RetryPolicy(enabled=False))
    with pytest.raises(DisposableClaimUnavailable):
        claim(state.revision, first_token, body="wrong source")
    with pytest.raises(DisposableClaimUnavailable):
        claim(state.revision, "invalid-attempt-id")
    assert ledger.read(identity) == state
    # Competing claims use the same scoped identity and expected revision.
    barrier = Barrier(2)
    revision = state.revision
    def compete(token):
        barrier.wait(timeout=10)
        try:
            return claim(revision, token)
        except DisposableClaimUnavailable:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(compete, (first_token, second_token)))
    winners = [receipt for receipt in receipts if receipt is not None]
    assert len(winners) == 1
    winner = winners[0]
    assert winner.identity == identity and winner.revision == revision + 1
    assert winner.failed_repairs == 0
    assert winner.attempt_id not in repr(winner) and "private original" not in repr(winner)
    assert pre().phase is Phase.IN_FLIGHT and pre().failed_repairs == 0
    with pytest.raises(DisposableClaimUnavailable):
        claim(revision, winner.attempt_id)
    with pytest.raises(DisposableClaimUnavailable):
        claim(winner.revision, winner.attempt_id)
    from dataclasses import replace
    def settle(receipt, payload=invalid, selected_policy=policy, body="private original"):
        return settle_disposable_rejected_quality_repair(
            sink, adapter, ledger, selected_policy, claim=receipt, logical_id="doc-1",
            expected_input=body, expected_stage_inputs={"title": "private title"},
            payload=payload, output_col=col)
    inflight = ledger.read(identity)
    other_token = second_token if winner.attempt_id == first_token else first_token
    for wrong in (replace(winner, attempt_id=other_token),
                  replace(winner, revision=winner.revision-1),
                  replace(winner, failed_repairs=1)):
        with pytest.raises(DisposableRejectionUnavailable, match="^disposable rejection unavailable$"):
            settle(wrong)
    for changed_policy in (RetryPolicy(), RetryPolicy(enabled=True, max_failed_repairs=1)):
        with pytest.raises(DisposableRejectionUnavailable):
            settle(winner, selected_policy=changed_policy)
    with pytest.raises(DisposableRejectionUnavailable):
        settle(winner, body="wrong source")
    with pytest.raises(DisposableRejectionUnavailable):
        settle(winner, payload=[])
    if rejection_kind == "profile":
        with pytest.raises(DisposableRejectionUnavailable):
            settle(winner, payload=_quality_profile_fixture())
    doc["body"] = "edited while claimed"
    with pytest.raises(DisposableRejectionUnavailable):
        settle(winner)
    doc["body"] = "private original"
    rule = adapter.cfg["rerun"]["required_output_checks"][0]
    saved_rule = dict(rule)
    rule["min_valid_count"] = 3
    with pytest.raises(DisposableRejectionUnavailable):
        settle(winner)
    rule.clear()
    rule.update(saved_rule)
    assert ledger.read(identity) == inflight
    # Two competing finalizations of one exact claim can debit only once.
    barrier = Barrier(2)
    def compete_settlement(_):
        barrier.wait(timeout=10)
        try:
            return settle(winner)
        except DisposableRejectionUnavailable:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete_settlement, range(2)))
    settled = [item for item in outcomes if item is not None]
    assert len(settled) == 1
    assert settled[0].outcome is expected_outcome
    assert settled[0].failed_repairs == 1 and settled[0].phase is Phase.READY
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
    state = ledger.read(identity)
    assert state.revision == winner.revision + 1
    assert state.failed_repairs == 1 and state.last_quality_failure_code == expected_outcome.value
    with pytest.raises(DisposableRejectionUnavailable):
        settle(winner)
    second = claim(state.revision, other_token)
    assert second.failed_repairs == 1
    if lose_settlement_ack:
        # Fault at the composed API boundary, not a mock SQLite success.
        # Before commit: failure must leave the exact claim unchanged.
        # After real COMMIT: the caller sees only sanitized unavailability.
        # Do not confuse the two or retry the latter blindly.
        original_transition = DisposableQualityLedger.transition
        calls = []
        def before_commit(self, *args, **kwargs):
            assert kwargs["operation"] == "finalize"
            calls.append("before")
            raise OSError("PRIVATE_FIXTURE_BEFORE_COMMIT")
        before = ledger.read(identity)
        with monkeypatch.context() as fault:
            fault.setattr(DisposableQualityLedger, "transition", before_commit)
            with pytest.raises(DisposableRejectionUnavailable,
                               match="^disposable rejection unavailable$"):
                settle(second)
        ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
        assert ledger.read(identity) == before
        assert pre().offline_next_action is NextAction.IN_FLIGHT_UNVERIFIED
        with pytest.raises(DisposableClaimUnavailable):
            claim(before.revision, winner.attempt_id)

        def after_commit(self, *args, **kwargs):
            assert kwargs["operation"] == "finalize"
            persisted = original_transition(self, *args, **kwargs)
            assert persisted.phase is Phase.NEEDS_REVIEW
            assert persisted.failed_repairs == 2
            calls.append("after")
            raise OSError("PRIVATE_FIXTURE_AFTER_COMMIT")
        # Explicit fault-injection continuation of this same fixture claim,
        # after independent proof that the preceding fault did not commit.
        with monkeypatch.context() as fault:
            fault.setattr(DisposableQualityLedger, "transition", after_commit)
            with pytest.raises(DisposableRejectionUnavailable,
                               match="^disposable rejection unavailable$"):
                settle(second)
        assert calls == ["before", "after"]
    else:
        exhausted_receipt = settle(second)
        assert exhausted_receipt.failed_repairs == 2 and exhausted_receipt.phase is Phase.NEEDS_REVIEW
        assert exhausted_receipt.outcome is expected_outcome
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
    state = ledger.read(identity)
    assert state.revision == second.revision + 1
    assert state.phase is Phase.NEEDS_REVIEW and state.failed_repairs == 2
    assert state.active_attempt_id is None
    assert state.last_quality_failure_code == expected_outcome.value
    with pytest.raises(DisposableRejectionUnavailable):
        settle(second)
    with pytest.raises(DisposableClaimUnavailable):
        claim(state.revision, first_token)
    exhausted = inspect()
    assert exhausted.phase is Phase.NEEDS_REVIEW and exhausted.failed_repairs == 2
    assert exhausted.offline_next_action is NextAction.QUALITY_RETRY_EXHAUSTED
    exhausted_pre = pre()
    assert (exhausted_pre.phase, exhausted_pre.failed_repairs, exhausted_pre.revision,
            exhausted_pre.offline_next_action) == (
                exhausted.phase, exhausted.failed_repairs, exhausted.revision,
                exhausted.offline_next_action)
    # The pre-candidate read must not invoke candidate normalization at all.
    with monkeypatch.context() as patch:
        patch.setattr(sink, "_maybe_parse_json",
                      lambda *a, **kw: pytest.fail("pre-dispatch parsed a payload"))
        assert pre() == exhausted_pre
    doc.update({col: "new output", col + "_meta": {"x": 1}, "update_time_ai": "new"})
    assert inspect() == exhausted and pre() == exhausted_pre and ledger.read(identity) == state
    doc["body"] = "edited source"
    with pytest.raises(BudgetInspectionUnavailable):
        inspect()
    with pytest.raises(BudgetInspectionUnavailable):
        pre()
    assert inspect("edited source").phase is Phase.UNASSESSED
    assert pre("edited source").phase is Phase.UNASSESSED
    doc["body"] = "private original"
    adapter.cfg["rerun"]["required_output_checks"][0]["min_valid_count"] = 3
    assert inspect().phase is Phase.UNASSESSED
    assert pre().phase is Phase.UNASSESSED
    assert pre().quality_rule_version == inspect().candidate.quality_rule_version
    ctx.taskSetting["summary"]["task"] = "PROMPT-B"
    with pytest.raises(BudgetInspectionUnavailable):
        inspect()
    with pytest.raises(BudgetInspectionUnavailable):
        pre()
    assert ledger.read(identity) == state
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT revision FROM quality_states").fetchall() == [(state.revision,)]
    assert sink._buffer == []


@pytest.mark.parametrize("rejection_kind", ["profile", "required_output"])
@pytest.mark.parametrize("boundary", ["compete", "lost_ack", "settled"])
def test_integrated_disposable_claim_recovery_is_fail_closed(
        monkeypatch, tmp_path, rejection_kind, boundary):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from dataclasses import replace
    import sqlite3
    from threading import Barrier
    from czjLLM.es_mode.quality_retry_contract import NextAction, Phase, RetryPolicy
    from czjLLM.es_mode.quality_retry_budget_inspection import inspect_disposable_pre_dispatch_budget
    from czjLLM.es_mode.quality_retry_disposable_claim import (
        DisposableClaimUnavailable, DisposableRecoveryUnavailable,
        DisposableRejectionUnavailable, RecoveryObservation,
        claim_disposable_quality_repair, inspect_disposable_claim_recovery,
        mark_disposable_claim_uncertain, observe_disposable_initial_rejection,
        settle_disposable_rejected_quality_repair,
    )
    from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
    (sink, adapter, col, ctx, digest, doc, ledger, policy, invalid,
     expected_outcome) = _integrated_quality_retry_fixture(monkeypatch, tmp_path, rejection_kind)
    scope = dict(logical_id="doc-1", expected_input="private original",
                 expected_stage_inputs={"title": "private title"}, output_col=col)
    initial = observe_disposable_initial_rejection(
        sink, adapter, ledger, policy, payload=invalid, expected_revision=0, **scope)
    first = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=initial.revision,
        attempt_id="12345678-1234-4234-8234-1234567890a1", **scope)
    settled = settle_disposable_rejected_quality_repair(
        sink, adapter, ledger, policy, claim=first, payload=invalid, **scope)
    claim = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=settled.revision,
        attempt_id="12345678-1234-4234-8234-1234567890a2", **scope)
    def inspect(receipt=claim, selected_policy=policy, **changes):
        return inspect_disposable_claim_recovery(
            sink, adapter, ledger, selected_policy, claim=receipt, **dict(scope, **changes))
    def mark(receipt=claim, selected_policy=policy, **changes):
        return mark_disposable_claim_uncertain(
            sink, adapter, ledger, selected_policy, claim=receipt, **dict(scope, **changes))
    before = ledger.read(claim.identity)
    observed = inspect()
    assert observed.observation is RecoveryObservation.SAME_IN_FLIGHT
    assert observed.failed_repairs == 1 and observed.revision == claim.revision
    assert inspect(first).observation is RecoveryObservation.STATE_ADVANCED_UNATTRIBUTED
    assert claim.attempt_id not in repr(observed) and "private original" not in repr(observed)
    for operation in (inspect, mark):
        for kwargs in ({"receipt": replace(claim, attempt_id=first.attempt_id)},
                       {"receipt": replace(claim, failed_repairs=0)},
                       {"receipt": replace(claim, revision=claim.revision+1)},
                       {"selected_policy": RetryPolicy()},
                       {"selected_policy": RetryPolicy(enabled=True, max_failed_repairs=1)},
                       {"expected_input": "wrong source"}):
            with pytest.raises(DisposableRecoveryUnavailable,
                               match="^disposable recovery unavailable$"):
                operation(**kwargs)
    assert ledger.read(claim.identity) == before
    if boundary == "settled":
        settle_disposable_rejected_quality_repair(
            sink, adapter, ledger, policy, claim=claim, payload=invalid, **scope)
        ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
        advanced = inspect()
        assert advanced.observation is RecoveryObservation.STATE_ADVANCED_UNATTRIBUTED
        assert advanced.phase is Phase.NEEDS_REVIEW and advanced.failed_repairs == 2
        with pytest.raises(DisposableRecoveryUnavailable):
            mark()
    else:
        if boundary == "lost_ack":
            original = DisposableQualityLedger.transition
            def before_commit(*args, **kwargs):
                raise OSError("PRIVATE_BEFORE_QUARANTINE")
            with monkeypatch.context() as fault:
                fault.setattr(DisposableQualityLedger, "transition", before_commit)
                with pytest.raises(DisposableRecoveryUnavailable):
                    mark()
            ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
            assert ledger.read(claim.identity) == before
            assert inspect() == observed
            def after_commit(self, *args, **kwargs):
                committed = original(self, *args, **kwargs)
                assert committed.phase is Phase.UNCERTAIN
                raise OSError("PRIVATE_AFTER_QUARANTINE")
            with monkeypatch.context() as fault:
                fault.setattr(DisposableQualityLedger, "transition", after_commit)
                with pytest.raises(DisposableRecoveryUnavailable,
                                   match="^disposable recovery unavailable$"):
                    mark()
        else:
            barrier = Barrier(2)
            def compete(_):
                barrier.wait(timeout=10)
                try:
                    return mark()
                except DisposableRecoveryUnavailable:
                    return None
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(compete, range(2)))
            assert sum(item is not None for item in results) == 1
        ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3)
        quarantined = inspect()
        assert quarantined.observation is RecoveryObservation.SAME_UNCERTAIN
        assert quarantined.phase is Phase.UNCERTAIN and quarantined.failed_repairs == 1
        assert quarantined.revision == claim.revision + 1
        state = ledger.read(claim.identity)
        assert state.active_attempt_id == claim.attempt_id
        assert state.last_quality_failure_code == before.last_quality_failure_code
        assert inspect_disposable_pre_dispatch_budget(
            sink, adapter, ledger, policy, **scope).offline_next_action is NextAction.RECONCILIATION_REQUIRED
        with pytest.raises(DisposableRecoveryUnavailable):
            mark()
        with pytest.raises(DisposableRejectionUnavailable):
            settle_disposable_rejected_quality_repair(
                sink, adapter, ledger, policy, claim=claim, payload=invalid, **scope)
    final = ledger.read(claim.identity)
    with pytest.raises(DisposableClaimUnavailable):
        claim_disposable_quality_repair(
            sink, adapter, ledger, policy, expected_revision=final.revision,
            attempt_id="12345678-1234-4234-8234-1234567890a3", **scope)
    doc["body"] = "edited source"
    for operation in (inspect, mark):
        with pytest.raises(DisposableRecoveryUnavailable):
            operation()
        with pytest.raises(DisposableRecoveryUnavailable):
            operation(expected_input="edited source")
    assert ledger.read(claim.identity) == final
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT revision FROM quality_states").fetchall() == [(final.revision,)]
    assert sink._buffer == []


@pytest.mark.parametrize("rejection_kind", ["profile", "required_output"])
def test_integrated_rejection_receipt_survives_lost_ack_and_later_claim(
        monkeypatch, tmp_path, rejection_kind):
    from contextlib import closing
    from dataclasses import replace
    import sqlite3
    from czjLLM.es_mode.quality_retry_contract import Phase
    from czjLLM.es_mode.quality_retry_disposable_claim import (
        DisposableRecoveryUnavailable, DisposableRejectionUnavailable,
        claim_disposable_quality_repair, inspect_disposable_rejection_receipt,
        mark_disposable_claim_uncertain, observe_disposable_initial_rejection,
        settle_disposable_rejected_quality_repair,
    )
    from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
    (sink, adapter, col, ctx, digest, doc, ledger, policy, invalid,
     expected_outcome) = _integrated_quality_retry_fixture(
        monkeypatch, tmp_path, rejection_kind, receipt_history=True)
    scope = dict(logical_id="doc-1", expected_input="private original",
                 expected_stage_inputs={"title": "private title"}, output_col=col)
    initial = observe_disposable_initial_rejection(
        sink, adapter, ledger, policy, payload=invalid, expected_revision=0, **scope)
    first = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=initial.revision,
        attempt_id="12345678-1234-4234-8234-1234567890a1", **scope)
    def receipt(claim=first):
        return inspect_disposable_rejection_receipt(
            sink, adapter, ledger, policy, claim=claim, **scope)
    def settle(claim):
        return settle_disposable_rejected_quality_repair(
            sink, adapter, ledger, policy, claim=claim, payload=invalid, **scope)
    assert receipt() is None
    original = DisposableQualityLedger.transition
    def lose_ack(self, *args, **kwargs):
        state = original(self, *args, **kwargs)
        assert state.phase is Phase.READY and state.failed_repairs == 1
        raise OSError("PRIVATE_RECEIPT_ACK_LOSS")
    with monkeypatch.context() as fault:
        fault.setattr(DisposableQualityLedger, "transition", lose_ack)
        with pytest.raises(DisposableRejectionUnavailable):
            settle(first)
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3,
                                     receipt_history=True)
    proof = receipt()
    assert proof.claim_revision == first.revision
    assert proof.settled_revision == first.revision + 1
    assert proof.failed_repairs == 1 and proof.failure_code == expected_outcome.value
    assert proof.phase is Phase.READY
    assert first.attempt_id not in repr(proof)
    with pytest.raises(DisposableRejectionUnavailable):
        settle(first)
    second = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=proof.settled_revision,
        attempt_id="12345678-1234-4234-8234-1234567890a2", **scope)
    assert receipt() == proof and receipt(second) is None
    assert receipt(replace(first, attempt_id=second.attempt_id)) is None
    mark_disposable_claim_uncertain(sink, adapter, ledger, policy, claim=second, **scope)
    assert receipt() == proof and receipt(second) is None
    doc["body"] = "edited source"
    with pytest.raises(DisposableRecoveryUnavailable):
        receipt()
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        rows = con.execute("SELECT receipt_key,payload,mac FROM quality_rejection_receipts").fetchall()
        assert len(rows) == 1
        assert first.attempt_id not in str(rows) and "doc-1" not in str(rows)
    assert sink._buffer == []


@pytest.mark.parametrize("rejection_kind", ["profile", "required_output"])
@pytest.mark.parametrize("boundary", ["compete", "lost_ack", "legacy"])
def test_integrated_fixture_reconcile_requires_exact_uncertain_claim(
        monkeypatch, tmp_path, rejection_kind, boundary):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from dataclasses import replace
    import sqlite3
    from threading import Barrier
    from czjLLM.es_mode.quality_retry_contract import NextAction, Phase, RetryPolicy
    from czjLLM.es_mode.quality_retry_budget_inspection import inspect_disposable_pre_dispatch_budget
    from czjLLM.es_mode.quality_retry_disposable_claim import (
        DisposableClaimUnavailable, DisposableRecoveryUnavailable,
        claim_disposable_quality_repair, inspect_disposable_rejection_receipt,
        mark_disposable_claim_uncertain, observe_disposable_initial_rejection,
        reconcile_disposable_fixture_rejection, settle_disposable_rejected_quality_repair,
    )
    from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
    (sink, adapter, col, ctx, digest, doc, ledger, policy, invalid,
     expected_outcome) = _integrated_quality_retry_fixture(
        monkeypatch, tmp_path, rejection_kind, receipt_history=boundary != "legacy")
    scope = dict(logical_id="doc-1", expected_input="private original",
                 expected_stage_inputs={"title": "private title"}, output_col=col)
    initial = observe_disposable_initial_rejection(
        sink, adapter, ledger, policy, payload=invalid, expected_revision=0, **scope)
    first = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=initial.revision,
        attempt_id="12345678-1234-4234-8234-1234567890a1", **scope)
    first_result = settle_disposable_rejected_quality_repair(
        sink, adapter, ledger, policy, claim=first, payload=invalid, **scope)
    second = claim_disposable_quality_repair(
        sink, adapter, ledger, policy, expected_revision=first_result.revision,
        attempt_id="12345678-1234-4234-8234-1234567890a2", **scope)
    def reconcile(claim=second, evidence=True, payload=invalid, selected_policy=policy, **changes):
        return reconcile_disposable_fixture_rejection(
            sink, adapter, ledger, selected_policy, claim=claim, payload=payload,
            fixture_evidence_confirmed=evidence, **dict(scope, **changes))
    def receipt(claim=second):
        return inspect_disposable_rejection_receipt(
            sink, adapter, ledger, policy, claim=claim, **scope)
    with pytest.raises(DisposableRecoveryUnavailable):
        reconcile()
    mark_disposable_claim_uncertain(sink, adapter, ledger, policy, claim=second, **scope)
    before = ledger.read(second.identity)
    assert before.phase is Phase.UNCERTAIN and before.failed_repairs == 1
    if boundary == "legacy":
        with pytest.raises(DisposableRecoveryUnavailable):
            reconcile()
        assert ledger.read(second.identity) == before
        assert sink._buffer == []
        return
    first_proof = receipt(first)
    assert first_proof.settled_revision == first.revision + 1
    assert receipt() is None
    for kwargs in ({"evidence": False}, {"evidence": 1}, {"payload": []},
                   {"claim": first},
                   {"claim": replace(second, failed_repairs=0)},
                   {"claim": replace(second, attempt_id=first.attempt_id)},
                   {"selected_policy": RetryPolicy()},
                   {"expected_input": "wrong source"}):
        with pytest.raises(DisposableRecoveryUnavailable,
                           match="^disposable recovery unavailable$"):
            reconcile(**kwargs)
    if rejection_kind == "profile":
        with pytest.raises(DisposableRecoveryUnavailable):
            reconcile(payload=_quality_profile_fixture())
    assert ledger.read(second.identity) == before and receipt() is None
    assert inspect_disposable_pre_dispatch_budget(
        sink, adapter, ledger, policy, **scope).offline_next_action is NextAction.RECONCILIATION_REQUIRED
    if boundary == "lost_ack":
        # Abort the real SQLite receipt insert: the state must roll back too.
        with closing(sqlite3.connect(tmp_path / "ledger.db")) as con, con:
            con.execute("CREATE TRIGGER reject_reconcile_receipt BEFORE INSERT ON quality_rejection_receipts "
                        "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with pytest.raises(DisposableRecoveryUnavailable):
            reconcile()
        assert ledger.read(second.identity) == before and receipt() is None
        with closing(sqlite3.connect(tmp_path / "ledger.db")) as con, con:
            con.execute("DROP TRIGGER reject_reconcile_receipt")
        original = DisposableQualityLedger.transition
        def lose_ack(self, *args, **kwargs):
            assert kwargs["operation"] == "reconcile"
            committed = original(self, *args, **kwargs)
            assert committed.phase is Phase.NEEDS_REVIEW
            raise OSError("PRIVATE_RECONCILIATION_ACK")
        with monkeypatch.context() as fault:
            fault.setattr(DisposableQualityLedger, "transition", lose_ack)
            with pytest.raises(DisposableRecoveryUnavailable):
                reconcile()
    else:
        barrier = Barrier(2)
        def compete(_):
            barrier.wait(timeout=10)
            try:
                return reconcile()
            except DisposableRecoveryUnavailable:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, range(2)))
        assert sum(item is not None for item in results) == 1
    ledger = DisposableQualityLedger(tmp_path / "ledger.db", b"fixture-only-key" * 3,
                                     receipt_history=True)
    final = ledger.read(second.identity)
    proof = receipt()
    assert final.phase is Phase.NEEDS_REVIEW and final.failed_repairs == 2
    assert final.active_attempt_id is None and final.revision == second.revision + 2
    assert proof.claim_revision == second.revision and proof.settled_revision == final.revision
    assert proof.failed_repairs == 2 and proof.failure_code == expected_outcome.value
    assert proof.phase is Phase.NEEDS_REVIEW and receipt(first) == first_proof
    with pytest.raises(DisposableRecoveryUnavailable):
        reconcile()
    with pytest.raises(DisposableClaimUnavailable):
        claim_disposable_quality_repair(
            sink, adapter, ledger, policy, expected_revision=final.revision,
            attempt_id="12345678-1234-4234-8234-1234567890a3", **scope)
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as con:
        assert con.execute("SELECT count(*) FROM quality_rejection_receipts").fetchone() == (2,)
    assert ledger.read(second.identity) == final and sink._buffer == []
