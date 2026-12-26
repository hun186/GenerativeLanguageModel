"""Issue #562 acceptance through the CLI, real Worker/SDK and source sinks."""

from collections import Counter
import json
import multiprocessing
import os
import threading
from pathlib import Path
import runpy
import sqlite3
import sys
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from czjLLM.es_mode.adapters import elasticsearch_adapter
from czjLLM.es_mode.runtime.sinks import es_sink
from czjLLM.job_manager import job_config
from czjLLM.handlers import handle_txt_file
from czjLLM.prompt_pipeline import prompt_generator
from czjLLM.sql_mode.runtime import runtime_ui
from czjLLM.sql_mode.runtime.sinks import excel_sink
from utils_manager import utils_sync

from .fake_es import InMemoryES, bulk, scan

pytestmark = pytest.mark.e2e
MODULE = "czjLLM.czjLLM_TextProcessing"
INDEX = "czjllm-e2e-562"
ROWS = {
    "row-a": "ROW_ID=row-a ROUTE_FIN",
    "row-b": "ROW_ID=row-b ROUTE_LEGAL",
    "row-c": "ROW_ID=row-c ROUTE_LEGAL",
}


@pytest.fixture(name="tmp_path")
def short_workflow_root(tmp_path_factory):
    # The Windows run also exercises filesystem queue journals with fairly
    # long basenames. Keep the fixture root independent of pytest test names.
    return tmp_path_factory.mktemp("w")


def _write_yaml(path, config):
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return str(path)


def _source(backend, root, monkeypatch, blocked):
    if backend == "sql":
        db = root / "rows.sqlite"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE rows (id TEXT PRIMARY KEY, body TEXT)")
            conn.executemany("INSERT INTO rows VALUES (?, ?)", ROWS.items())
            if blocked.is_set():
                conn.execute(
                    "CREATE TRIGGER reject_row_b BEFORE UPDATE ON rows "
                    "WHEN NEW.id = 'row-b' BEGIN SELECT RAISE(ABORT, 'fixture rollback'); END"
                )

        def recover():
            with sqlite3.connect(db) as conn:
                conn.execute("DROP TRIGGER reject_row_b")
        profile = _write_yaml(root / "sql.yaml", {
            "server": str(db), "table_name": "rows", "primary_key": "id",
            "input_col": "body", "output_col": "analysis", "reset_output": False,
        })

        def read():
            with sqlite3.connect(db) as conn:
                return dict((key, (route, result)) for key, route, result in conn.execute(
                    "SELECT id, classification, analysis FROM rows"
                ))

        return {"sql_config_file": profile}, "id", read, recover

    if backend == "table":
        source, target = root / "source.xlsx", root / "result.xlsx"
        pd.DataFrame(ROWS.items(), columns=["id", "body"]).to_excel(source, index=False)

        replace = os.replace

        def fail_publish(src, dest, *args, **kwargs):
            if Path(dest) == target and Path(src).name.startswith(".writeback-") and blocked.is_set():
                staged = pd.read_excel(src, sheet_name="LLM_result").set_index("id")
                if pd.notna(staged.loc["row-b", "analysis"]):
                    raise PermissionError("fixture rejects completed workbook publication")
            return replace(src, dest, *args, **kwargs)

        monkeypatch.setattr(excel_sink.os, "replace", fail_publish)

        def read():
            result = pd.read_excel(target, sheet_name="LLM_result")
            return {row.id: (row.classification, row.analysis) for row in result.itertuples()}

        return ({"input_excel_file": str(source), "output_excel_file": str(target)},
                "id", read, blocked.clear)

    store = {INDEX: {key: {"body": value} for key, value in ROWS.items()}}
    client = InMemoryES(store)
    client.info = lambda: {}
    client.transport = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(elasticsearch_adapter, "Elasticsearch", lambda **_kw: client)
    monkeypatch.setattr(elasticsearch_adapter.helpers, "scan",
                        lambda *_args, **kw: scan(store, **kw))
    def bulk_response(_client, actions, **_kw):
        # Apply the classification action for row-b but omit the analysis
        # acknowledgement. A partially updated remote row must not count.
        actions = list(actions)
        if blocked.is_set():
            actions = [action for action in actions if not (
                action["_id"] == "row-b" and "analysis" in action["doc"]
            )]
        return bulk(store, actions)

    monkeypatch.setattr(es_sink.helpers, "bulk", bulk_response)
    profile = _write_yaml(root / "es.yaml", {
        "hosts": ["http://127.0.0.1:1"], "es_user": None, "es_pass": None,
        "es_index": INDEX, "input_col": "body", "output_col": "analysis",
        "reset_output": False,
    })

    def read():
        docs = InMemoryES(store).mget(index=INDEX, ids=list(ROWS))["docs"]
        return {doc["_id"]: (doc["_source"].get("classification"),
                             doc["_source"].get("analysis")) for doc in docs}

    return {"es_config_file": profile}, "_id", read, blocked.clear


def _prepare_cli(root, monkeypatch, fake_openai):
    # The checkout lacks the operator's shared TopicClassification tree.
    # Keep config loading and all runtime contexts in the production CLI.
    monkeypatch.setattr(utils_sync, "prepare_env",
                        lambda **_kw: (None, root, None, None))
    monkeypatch.setattr(sys, "argv", [MODULE, "--config", str(root / "task.yaml")])
    monkeypatch.setenv("GLM_UI_MODE", "off")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(handle_txt_file, "countdown_pause", lambda *_a, **_kw: None)
    base = dict(fake_openai.model_spec, n_process=4, num_ctx=1024,
                llm_max_retries=0, llm_read_timeout_sec=15,
                llm_round_timeout_sec=25, on_premises=False)
    monkeypatch.setattr(job_config, "modelSetting", {
        "fixture": base, "extract-fixture": dict(base, model_name="extract-model"),
    })
    monkeypatch.setitem(job_config.taskSetting, "fixture-summary", "E2E_SUMMARY previous route")


def _workflow_config(backend, root, source, primary_key):
    stages = [
        {"name": "route", "prompt": "Choose ROUTE_CLASSIFICATION", "input_from": "original",
         "input_col": "body", "persist_output": "always", "max_attempts": 3},
        {"name": "extract", "task_key": "fixture-summary", "input_from": "previous",
         "model_spec": "extract-fixture", "route_by": "route", "route_value_mode": "task",
         "route_map": {
             "FIN": {"task": "@taskSetting:fixture-summary", "input_from": "previous"},
             "LEGAL": {"task_key": "fixture-original", "input_from": "original",
                       "model_spec": "fixture"},
         },
         "retry_source_on_route_miss": True, "persist_output": "final", "max_attempts": 3},
    ]
    rules = [
        {"output_col": "classification", "source": "stage", "stage": "route"},
        {"output_col": "analysis", "source": "stage", "stage": "extract"},
    ]
    config = dict(source, mode=backend, model_spec="fixture", primary_key=primary_key,
                  input_col="body", output_col="analysis", merge_slices=False,
                  multistage_row_parallelism=2, slice_parallelism=2, record_update_time=False,
                  output_profile="none", flatten_json_output=False)
    if backend == "es":
        config.update(stage_cfg={"stages": stages}, es_writeback_rules=rules)
    elif backend == "table":
        _write_yaml(root / "stages.yaml", {"stages": stages})
        config.update(stage_config_file=str(root / "stages.yaml"), sql_writeback_rules=rules)
    else:
        config.update(stages=stages, sql_writeback_rules=rules)
    _write_yaml(root / "task.yaml", config)


def _has_running_prompt(root, request_prompt):
    # Another row may be retired while the HTTP handler is walking the
    # workspace. os.walk tolerates vanished directories; a sibling's
    # disappearing prompt cannot disrupt the simulated provider response.
    for directory, _, filenames in os.walk(root / "WorkPool_czjLLM"):
        if Path(directory).name != "RUNNING":
            continue
        for filename in filenames:
            try:
                queued = (Path(directory) / filename).read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue
            if queued and queued in request_prompt:
                return True
    return False


def _configure_responses(root, fake_openai, *, route_miss=False):
    observed_running = []
    answered = Counter()
    starting_children = {child.pid for child in multiprocessing.active_children()}
    worker_children = set()

    def respond(prompt):
        observed_running.append(_has_running_prompt(root, prompt))
        if "PART_TWO" in prompt:
            worker_children.update(child.pid for child in multiprocessing.active_children()
                                   if child.pid not in starting_children)
        if "ROUTE_CLASSIFICATION" in prompt:
            if "ROUTE_FIN" in prompt:
                answered["row-a"] += 1
                if route_miss and answered["row-a"] == 1:
                    return "UNMAPPED"
                return "FIN"
            return "LEGAL"
        if "E2E_SUMMARY previous route" in prompt:
            return "SUMMARY::previous-fin"
        if "E2E_SUMMARY original source" in prompt:
            row = "row-b" if "row-b" in prompt else "row-c"
            part = "-2" if "PART_TWO" in prompt else ""
            return f"SUMMARY::{row}{part}"
        return None

    fake_openai.response_for_prompt = respond
    return observed_running, worker_children


def _verify_released(ctx):
    assert ctx._execution_budget.snapshot().in_use == 0
    assert not ctx._consumer_thread.is_alive()
    assert not list(Path(ctx.prompt_dir).rglob("RUNNING/*.txt"))


@pytest.mark.parametrize("backend", ["es", "sql", "table"], ids=["es", "sqlite", "excel"])
def test_legacy_routed_stages_reach_persisted_writeback(backend, fake_openai, monkeypatch, tmp_path):
    source, primary_key, read, _ = _source(backend, tmp_path, monkeypatch, threading.Event())
    _prepare_cli(tmp_path, monkeypatch, fake_openai)
    monkeypatch.setitem(job_config.taskSetting, "fixture-original", "E2E_SUMMARY original source")
    _workflow_config(backend, tmp_path, source, primary_key)

    tokenize = prompt_generator.TokenizerWrapper.tokenize

    def cut_one_row(self, text, *args, **kwargs):
        if text.strip() == ROWS["row-c"]:
            return {"ctxCut": [ROWS["row-c"], ROWS["row-c"] + " PART_TWO"]}
        return tokenize(self, text, *args, **kwargs)

    monkeypatch.setattr(prompt_generator.TokenizerWrapper, "tokenize", cut_one_row)
    observed_running, worker_children = _configure_responses(
        tmp_path, fake_openai, route_miss=True,
    )
    fake_openai.fail_first("ROW_ID=row-b", status=500)
    first_pair = threading.Event()
    arrivals = []
    arrival_lock = threading.Lock()

    def note_arrival():
        with arrival_lock:
            arrivals.append(1)
            if len(arrivals) == 2:
                first_pair.set()

    fake_openai.request_started = SimpleNamespace(set=note_arrival)
    fake_openai.release_response = first_pair

    ctx = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert ctx.run_status == "completed"
    assert ctx.writeback_progress == {"candidate": 3, "completed": 3, "failed": 0, "skipped": 0}
    successful = [
        ("\n".join(message["content"] for message in request["body"]["messages"]), request["model"])
        for request in fake_openai.requests if request["status"] == 200
    ]
    assert Counter(request["status"] for request in fake_openai.requests) == {200: 9, 500: 1}
    assert len(observed_running) == 9 and all(observed_running)
    assert fake_openai.peak_active_requests >= 2
    # The actual multi-slice responses must run without forking from the
    # row scheduler's producer threads.
    assert worker_children == set()
    assert Counter("route" if "ROUTE_CLASSIFICATION" in prompt else "extract"
                   for prompt, _model in successful) == {"route": 5, "extract": 4}
    previous = [(prompt, model) for prompt, model in successful if "E2E_SUMMARY previous route" in prompt]
    assert len(previous) == 1
    prompt, model = previous[0]
    assert "FIN" in prompt and "ROW_ID=" not in prompt and model == "extract-model"
    assert all(model == "e2e-model" for prompt, model in successful if "original source" in prompt)
    assert sum("PART_TWO" in prompt for prompt, _ in successful) == 2
    assert read() == {
        "row-a": ("FIN", "SUMMARY::previous-fin"),
        "row-b": ("LEGAL", "SUMMARY::row-b"),
        "row-c": ("LEGAL\nLEGAL", "SUMMARY::row-c\nSUMMARY::row-c-2"),
    }
    manifests = list(Path(ctx.llm_source_finished_dir).rglob("manifest.json"))
    assert len(manifests) == 3
    for path in manifests:
        entries = json.loads(path.read_text(encoding="utf-8"))["stages"]
        pieces = 2 if "row-c" in path.parent.name else 1
        assert [(stage["name"], stage["pieces"]) for stage in entries] == [
            ("route", pieces), ("extract", pieces),
        ]
        assert all((path.parent / stage["merged_file"]).read_text(encoding="utf-8")
                   for stage in entries)
    _verify_released(ctx)


@pytest.mark.parametrize("backend", ["es", "sql", "table"], ids=["es", "sqlite", "excel"])
def test_legacy_workflow_counts_only_confirmed_writeback_and_resumes(
    backend, fake_openai, monkeypatch, tmp_path,
):
    blocked = threading.Event()
    blocked.set()
    source, primary_key, read, recover = _source(backend, tmp_path, monkeypatch, blocked)
    _prepare_cli(tmp_path, monkeypatch, fake_openai)
    monkeypatch.setitem(job_config.taskSetting, "fixture-original", "E2E_SUMMARY original source")
    _workflow_config(backend, tmp_path, source, primary_key)
    _configure_responses(tmp_path, fake_openai)
    # Observe the same increment sent to the Windows Desktop GUI client.
    # Hosted runners need no actual interactive desktop for this assertion.
    gui_completed = []
    monkeypatch.setenv("GLM_UI_MODE", "desktop")
    monkeypatch.setattr(runtime_ui, "try_start_gui", lambda **_kwargs: SimpleNamespace(
        inc_done=gui_completed.append, cancellation_requested=lambda: False,
    ))

    first = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert first.run_status == "failed"
    assert first.writeback_progress == {"candidate": 3, "completed": 2, "failed": 1, "skipped": 0}
    assert gui_completed == [1, 1]
    first_read = read()
    assert first_read["row-a"] == ("FIN", "SUMMARY::previous-fin")
    assert first_read["row-c"] == ("LEGAL", "SUMMARY::row-c")
    assert pd.isna(first_read["row-b"][1])
    assert len(fake_openai.requests) == 6
    assert list(Path(first.prompt_dir).rglob("Success/*.txt")), "Retain failed row's stage evidence"
    _verify_released(first)

    recover()
    resumed = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert resumed.run_status == "completed"
    assert resumed.writeback_progress == {"candidate": 1, "completed": 1, "failed": 0, "skipped": 0}
    assert gui_completed == [1, 1, 1]
    assert len(fake_openai.requests) == 8
    assert read() == {**first_read, "row-b": ("LEGAL", "SUMMARY::row-b")}
    _verify_released(resumed)


@pytest.mark.parametrize("filename,field", [
    ("es_json_multistage_langroute_config.yaml", "stage_cfg"),
    ("sqlite_json_multistage_config.yaml", "stages"),
    ("excel_json_multistage_config_with_score_route.yaml", "stages"),
])
def test_checked_in_poc_stage_definitions_resolve(filename, field):
    from czjLLM.prompt_pipeline.stage_orchestrator import resolve_pipeline_stages

    path = Path(job_config.__file__).resolve().parents[1] / "yaml" / filename
    config = job_config.load_config_from_file(config_path=str(path))
    definitions = resolve_pipeline_stages(SimpleNamespace(
        stages=config[field], taskSetting=job_config.taskSetting,
    ))
    assert len(definitions) >= 2
    assert any(stage.route_by and stage.route_map for stage in definitions)


def _prepare_txt_workflow(tmp_path, monkeypatch, fake_openai):
    from czjLLM.utilities.path_utils import llm_channel_dir

    _prepare_cli(tmp_path, monkeypatch, fake_openai)
    monkeypatch.setitem(job_config.taskSetting, "fixture-original", "E2E_SUMMARY original source")
    _workflow_config("txt", tmp_path, {"channel": "fixture"}, "id")
    source_dir = llm_channel_dir(tmp_path, "fixture")
    source_dir.mkdir(parents=True)
    source = source_dir / "fixture.txt"
    source.write_text(ROWS["row-a"], encoding="utf-8")
    return source


def test_txt_resume_reuses_route_retry_after_ordinary_failure(fake_openai, monkeypatch, tmp_path):
    source = _prepare_txt_workflow(tmp_path, monkeypatch, fake_openai)
    _configure_responses(tmp_path, fake_openai, route_miss=True)
    fake_openai.fail_first("ROUTE_CLASSIFICATION", count=2, status=500)
    fake_openai.fail_first("E2E_SUMMARY previous route", count=4, status=500)

    with pytest.raises(RuntimeError, match="MULTISTAGE_INCOMPLETE: extract"):
        runpy.run_module(MODULE, run_name="__main__")
    assert source.is_file()
    assert Counter(request["status"] for request in fake_openai.requests) == {200: 2, 500: 6}
    assert not list(tmp_path.rglob("manifest.json"))

    resumed = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    manifests = list(Path(resumed.llm_source_finished_dir).rglob("manifest.json"))
    assert len(manifests) == 1
    outputs = list(Path(resumed.llm_source_finished_dir).rglob("fixture_route_fixture.txt"))
    assert len(outputs) == 1
    assert outputs[0].read_text(encoding="utf-8").strip() == "SUMMARY::previous-fin"
    assert len(fake_openai.requests) == 9
    assert fake_openai.requests[-1]["status"] == 200
    assert "E2E_SUMMARY previous route" in str(fake_openai.requests[-1]["body"])
    assert not source.exists()
    assert resumed._execution_budget.snapshot().in_use == 0


def test_txt_resume_revalidates_a_new_worker_task_with_identical_prompts(
    fake_openai, monkeypatch, tmp_path,
):
    source = _prepare_txt_workflow(tmp_path, monkeypatch, fake_openai)
    _configure_responses(tmp_path, fake_openai)
    fake_openai.fail_first("E2E_SUMMARY previous route", count=6, status=500)

    for name in ("fixture-classify-a", "fixture-classify-b"):
        monkeypatch.setitem(job_config.taskSetting, name, {
            "CT_name": "Fixture classifier",
            "template": lambda content: f"Choose ROUTE_CLASSIFICATION\n\n{content}",
            "InputCutLen": 512,
        })
    path = tmp_path / "task.yaml"
    config = job_config.load_config_from_file(config_path=str(path))
    config["stages"][0]["task_key"] = "fixture-classify-a"
    _write_yaml(path, config)
    with pytest.raises(RuntimeError, match="MULTISTAGE_INCOMPLETE: extract"):
        runpy.run_module(MODULE, run_name="__main__")
    assert source.is_file()

    config["stages"][0]["task_key"] = "fixture-classify-b"
    _write_yaml(path, config)
    resumed = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    classified = [request["body"]["messages"] for request in fake_openai.requests
                  if "ROUTE_CLASSIFICATION" in str(request["body"])]
    assert len(classified) == 2 and classified[0] == classified[1]
    assert len(fake_openai.requests) == 9
    assert not source.exists()
    assert resumed._execution_budget.snapshot().in_use == 0
