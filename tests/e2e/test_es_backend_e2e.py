from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from czjLLM.es_mode.adapters.elasticsearch_adapter import ElasticsearchAdapter
from czjLLM.handlers import handle_data_mode as data_handler
from czjLLM.job_manager.job_config import LLMJobConfig
from czjLLM.prompt_pipeline.dispatch_parallelism import attach_execution_budget
from .fake_es import InMemoryES, bulk, scan


pytestmark = pytest.mark.e2e


class RecordingElasticsearchAdapter(ElasticsearchAdapter):
    def __init__(self, cfg, store):
        super().__init__(cfg)
        self.es = InMemoryES(store)
        self.selected = []

    def select_pending_rows(self, **kwargs):
        for row in super().select_pending_rows(**kwargs):
            self.selected.append(str(row[0]))
            yield row

    def connect(self):
        return self


def test_handle_data_mode_es_backend_runs_production_scheduler(
    fake_openai, monkeypatch, tmp_path
):
    import czjLLM.es_mode.adapters.elasticsearch_adapter as adapter_module
    import czjLLM.es_mode.runtime.sinks.es_sink as sink_module

    store = {
        "czjllm-e2e-records": {
            "es-e2e-001": {"rawInfo": {"content": "ROW_ID=es-e2e-001"}},
            "es-e2e-002": {"rawInfo": {"content": "ROW_ID=es-e2e-002"}},
        }
    }
    monkeypatch.setattr(
        adapter_module, "helpers", SimpleNamespace(scan=lambda **kw: scan(store, **kw))
    )
    bulk_actions = []

    def recording_bulk(_client, actions, **_kwargs):
        materialized = list(actions)
        bulk_actions.extend(deepcopy(materialized))
        return bulk(store, materialized)

    monkeypatch.setattr(
        sink_module,
        "helpers",
        SimpleNamespace(bulk=recording_bulk),
    )
    cfg = {
        "src_index": "czjllm-e2e-records", "tgt_index": "czjllm-e2e-records",
        "id_col": "_id", "input_col": "rawInfo.content", "output_col": "analysis",
        "reset_output": False, "es_prefetch_buffer": 0, "rerun": {},
    }
    adapter = RecordingElasticsearchAdapter(cfg, store)
    monkeypatch.setattr(
        data_handler, "resolve_es_connection", lambda ctx, get_param, args: (adapter, cfg)
    )

    ctx = LLMJobConfig()
    ctx.mode = "es"
    ctx.task = "ROW_ID echo"
    ctx.model_spec = fake_openai.model_spec
    ctx.model_spec_name = "e2e-model"
    ctx.max_tokens = 64
    ctx.PGMSubDir = str(tmp_path)
    ctx.prompt_dir = str(tmp_path / "prompts")
    ctx.llm_source_dir = str(tmp_path / "work")
    ctx.llm_source_finished_dir = str(tmp_path / "finished")
    ctx.log_dir = str(tmp_path / "logs")
    ctx.n_process = 2
    ctx.slice_parallelism = 2
    ctx.schedule_todo_wait_seconds = 5
    ctx.pending_running_all_deferred_wait_seconds = 0
    ctx.output_profile = "none"
    ctx.es_flush_every = 1
    ctx.reduction = {"enabled": False, "profile": "concat_text"}
    for directory in (ctx.prompt_dir, ctx.llm_source_dir, ctx.llm_source_finished_dir, ctx.log_dir):
        Path(directory).mkdir(parents=True, exist_ok=True)
    attach_execution_budget(ctx)

    params = {
        "id_col": "_id", "input_col": "rawInfo.content", "output_col": "analysis",
        "record_update_time": False, "output_profile": "none",
    }
    get_param = lambda name, default=None: params.get(name, default)
    args = SimpleNamespace(
        config="offline-e2e", id_col=None, input_col=None, output_col=None,
        output_profile=None, flatten_json=False, reset_output=False,
    )
    data_handler.handle_data_mode(ctx, get_param, args)

    expected_llm_values = {
        "es-e2e-001": "RESULT::es-e2e-001",
        "es-e2e-002": "RESULT::es-e2e-002",
    }
    expected_combined_values = {
        key: value + "\n" for key, value in expected_llm_values.items()
    }
    expected = set(expected_llm_values)
    requested = {
        marker
        for request in fake_openai.requests
        for marker in expected
        if f"ROW_ID={marker}" in str(request["body"])
    }
    written = {key for key in expected if store["czjllm-e2e-records"][key].get("analysis")}
    assert set(adapter.selected) == requested == written == expected

    llm_responses = {
        marker: request.get("response_content")
        for request in fake_openai.requests
        for marker in expected
        if f"ROW_ID={marker}" in str(request["body"]) and request.get("status") == 200
    }
    assert llm_responses == expected_llm_values, (
        f"LLM boundary mismatch: {llm_responses!r}"
    )

    combined_values = {}
    finished_root = Path(ctx.llm_source_finished_dir)
    for marker in expected:
        matches = [
            path
            for path in finished_root.rglob("*.txt")
            if marker in path.name and path.name.endswith("_ROW_ID_echo.txt")
        ]
        assert len(matches) == 1, (
            f"combined artifact lookup for {marker!r}: "
            f"{[str(path) for path in matches]!r}"
        )
        combined_values[marker] = matches[0].read_text(encoding="utf-8")
    assert combined_values == expected_combined_values, (
        f"combine boundary mismatch: {combined_values!r}"
    )

    bulk_values = {
        str(action["_id"]): action["doc"].get("analysis")
        for action in bulk_actions
        if str(action.get("_id")) in expected
    }
    assert bulk_values == expected_combined_values, (
        f"ESSink bulk boundary mismatch: {bulk_values!r}"
    )

    stored_values = {
        marker: store["czjllm-e2e-records"][marker].get("analysis")
        for marker in expected
    }
    assert stored_values == expected_combined_values, (
        f"final ES store mismatch: {stored_values!r}"
    )
    assert ctx._execution_budget.snapshot().in_use == 0


class ManagedFakeES(InMemoryES):
    def __init__(self, store):
        super().__init__(store)
        self.indices.get_settings = lambda index, **kwargs: {
            index: {"settings": {"index": {"uuid": "local-fixture-index"}}}}
        self.sequence = {}
        self.updates = []
        self.lose_ack = False

    def info(self, **kwargs):
        return {"cluster_uuid": "local-fixture-cluster"}

    def search(self, index, body, **kwargs):
        ids = body.get("query", {}).get("ids", {}).get("values")
        if ids is None:
            return super().search(index, body, **kwargs)
        hits = [{"_index": index, "_id": key, "_source": deepcopy(self.store[index][key])}
                for key in ids if key in self.store[index]]
        return {"timed_out": False, "_shards": {"total": 1, "successful": 1, "failed": 0},
                "hits": {"total": {"value": len(hits), "relation": "eq"}, "hits": hits}}

    def get(self, index, id, params):
        assert params == {"realtime": True}
        seq = self.sequence.get(id, 0)
        return {"_index": index, "_id": id, "found": True, "_source": deepcopy(self.store[index][id]),
                "_seq_no": seq, "_primary_term": 1, "_version": seq + 1}

    def update(self, index, id, body, params):
        from .fake_es import merge

        seq = self.sequence.get(id, 0)
        assert params == {"if_seq_no": seq, "if_primary_term": 1, "retry_on_conflict": 0, "refresh": "false"}
        assert set(body) == {"doc", "doc_as_upsert"} and body["doc_as_upsert"] is False
        self.updates.append(id)
        merge(self.store[index][id], body["doc"])
        self.sequence[id] = seq + 1
        if self.lose_ack:
            raise TimeoutError("fixture applied the write before losing ACK")
        return {"_index": index, "_id": id, "result": "updated", "_seq_no": seq + 1,
                "_primary_term": 1, "_version": seq + 2,
                "_shards": {"total": 1, "successful": 1, "failed": 0}}


def test_managed_quality_enters_normal_product_pipeline_and_preserves_holds(fake_openai, monkeypatch, tmp_path):
    import json
    import secrets
    from czjLLM.es_mode.adapters import elasticsearch_adapter as adapter_module
    from czjLLM.es_mode.runtime.sinks import es_sink as sink_module
    from czjLLM.es_mode.quality_runtime import ManagedQualityUnavailable
    from czjLLM.es_mode.quality_runtime_store import QualityRuntimeStore
    from czjLLM.sql_mode.runtime import row_merger_generic

    confirmed = []
    def capture_quality_event(*args, **event):
        if event.get("event") == "document_writeback_confirmed":
            confirmed.append(event["document_id"])
    monkeypatch.setattr(row_merger_generic, "emit_quality_event", capture_quality_event)

    index = "fixture"
    output = "multidim_event_json"
    backing = {index: {name: {"body": f"ROW_ID={name}"}
                       for name in ("broken", "valid", "repairable")}}
    backing[index]["repairable"][output + "_meta"] = {"legacy_flag": "preserve"}
    es = ManagedFakeES(backing)
    monkeypatch.setattr(adapter_module, "helpers", SimpleNamespace(scan=lambda **kw: scan(backing, **kw)))
    monkeypatch.setattr(sink_module, "helpers", SimpleNamespace(
        bulk=lambda *a, **kw: pytest.fail("managed path passed a record to legacy bulk")))
    monkeypatch.setenv("GLM_UI_MODE", "off")
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    key_path = private / "key"
    key = secrets.token_bytes(32)
    key_path.write_text(key.hex(), encoding="ascii")
    key_path.chmod(0o600)
    db = private / "runtime.db"
    store = QualityRuntimeStore(db, key, create=True)
    settings = {"enabled": True, "ledger_file": str(db), "key_file": str(key_path)}
    call = 0
    reject_broken = True

    def reply(prompt):
        event = {"event_id": "E1", "time_raw": "undated", "time_iso": None, "time_precision": "unknown"}
        if ("ROW_ID=broken" in prompt and reject_broken) or ("ROW_ID=repairable" in prompt and call == 2):
            event.update(time_raw="broken", time_iso="2026-01-01T12:00:00Z", time_precision="day")
        return json.dumps({"article_title": "fixture title", "article_date_iso": None,
                           "article_date_precision": "unknown", "Event": [event]})

    fake_openai.response_override = reply
    fake_openai.fail_first("ROW_ID=valid", status=429)

    def run(*, active=settings, pipeline_hash="a", force_since=None):
        nonlocal call
        call += 1
        cfg = {"hosts": ["https://fixture.invalid"], "es_ca_certs": "fixture-only",
               "src_index": index, "tgt_index": index, "id_col": "_id", "input_col": "body",
               "output_col": output, "quality_retry": active, "reset_output": False,
               "rerun": {"enable": True, "execution_fingerprint": "auto", "pipeline_hash": pipeline_hash,
                         "required_output_checks": ["article_title"]}}
        if force_since is not None:
            cfg["rerun"]["force_since"] = force_since
        adapter = RecordingElasticsearchAdapter(cfg, backing)
        adapter.es = es
        adapter.open_quality_transport = lambda: SimpleNamespace(es=es, close=lambda: None)
        monkeypatch.setattr(data_handler, "resolve_es_connection", lambda *args: (adapter, cfg))
        ctx = LLMJobConfig()
        ctx.mode = "es"
        ctx.task = "fixture task to json format"
        ctx.model_spec = fake_openai.model_spec
        ctx.model_spec_name = "e2e-model"
        ctx.max_tokens = 256
        run_dir = tmp_path / f"run-{call}"
        ctx.PGMSubDir = str(run_dir)
        ctx.prompt_dir = str(run_dir / "prompt")
        ctx.llm_source_dir = str(run_dir / "source")
        ctx.llm_source_finished_dir = str(run_dir / "finished")
        ctx.llm_source_backup_dir = str(run_dir / "backup")
        ctx.log_dir = str(run_dir / "logs")
        ctx.n_process = 1
        ctx.schedule_todo_wait_seconds = 5
        ctx.pending_running_all_deferred_wait_seconds = 0
        ctx.output_profile = "multidim_event"
        ctx.reduction = {"enabled": False}
        for path in (ctx.prompt_dir, ctx.llm_source_dir, ctx.llm_source_finished_dir, ctx.log_dir):
            Path(path).mkdir(parents=True)
        attach_execution_budget(ctx)
        params = {"id_col": "_id", "input_col": "body", "output_col": output,
                  "record_update_time": False, "output_profile": "multidim_event"}
        args = SimpleNamespace(config="offline-e2e", id_col=None, input_col=None, output_col=None,
                               output_profile=None, flatten_json=False, reset_output=False)
        data_handler.handle_data_mode(ctx, params.get, args)
        return ctx.run_status

    with pytest.raises(ManagedQualityUnavailable):
        run()
    assert not fake_openai.requests and not es.updates
    monkeypatch.setenv("GLM_ES_MANAGED_QUALITY", "1")
    for remaining in (2, 1, 0):
        assert run() == "failed"
        rows = QualityRuntimeStore(db, key).snapshot()["rows"]
        broken = next(row for row in rows if row["phase"] == ("NEEDS_REVIEW" if remaining == 0 else "READY")
                      and row["remaining"] == remaining)
        assert broken["failure"] == "PROFILE_REJECTED"
        assert broken["detail"] == "SCHEMA_TIME_PRECISION"
    assert es.updates == ["valid", "repairable"]
    assert confirmed == ["valid", "repairable"]
    assert backing[index]["repairable"][output + "_meta"]["legacy_flag"] == "preserve"
    assert store.snapshot()["counts"]["send_uncertain"] == 0
    assert any(request["status"] == 429 for request in fake_openai.requests)
    assert backing[index]["valid"][output][0]["Event"][0]["time_iso"] is None
    requests = len(fake_openai.requests)
    assert run() == "failed"
    assert len(fake_openai.requests) == requests
    assert store.snapshot()["counts"]["review"] == 1

    # Real ES pending classification also drives explicit force_since. This
    # fixture seeds a previous valid result older than the requested cut-off.
    metadata = output + "_meta"
    backing[index]["broken"][output] = deepcopy(backing[index]["valid"][output])
    backing[index]["broken"][metadata] = deepcopy(backing[index]["valid"][metadata])
    backing[index]["broken"][metadata]["processed_at"] = "2000-01-01T00:00:00Z"
    for doc_id in ("valid", "repairable"):
        backing[index][doc_id][metadata]["processed_at"] = "2002-01-01T00:00:00Z"
    assert run(force_since="2001-01-01T00:00:00Z") == "failed"
    assert len(fake_openai.requests) == requests + 1
    assert run(force_since="2001-01-01T00:00:00Z") == "failed"
    assert len(fake_openai.requests) == requests + 1
    assert store.snapshot()["counts"]["review"] == 1

    # A version change selects a new budget, but a lost ES acknowledgement
    # must fence the destination against every version and later process.
    reject_broken = False
    es.lose_ack = True
    assert run(pipeline_hash="b") == "failed"
    written = list(es.updates)
    assert "broken" in written
    requests = len(fake_openai.requests)
    assert run(pipeline_hash="c") == "failed"
    assert len(fake_openai.requests) == requests
    assert es.updates == written
    assert confirmed == ["valid", "repairable"]
    assert store.snapshot()["counts"]["send_uncertain"] >= 1
    with pytest.raises(ManagedQualityUnavailable):
        run(active={**settings, "enabled": False})
