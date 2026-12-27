"""Configured table workflows use real workers, Row Merger and published sinks."""

import csv
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook
import pytest
import yaml

from czjLLM.job_manager import job_config
from czjLLM.sql_mode.runtime import row_merger_generic, runtime_ui
from czjLLM.sql_mode.runtime.sinks.excel_sink import ExcelSink
from czjLLM.tabular_mode.runtime.sinks.csv_sink import CSVSink
from czjLLM.utilities import atomic_io

from .test_legacy_multistage_workflow_e2e import (
    MODULE, ROWS, _prepare_cli, _verify_released, _workflow_config, short_workflow_root,
)


pytestmark = pytest.mark.e2e
DETAIL_SHEETS = ("LLM_result_analysis_flattened", "LLM_result_secondary_flattened")


def _seed(path, rows, *, keep=False):
    values = [("id", "body"), *rows.items()]
    if path.suffix == ".csv":
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(values)
    else:
        workbook = Workbook()
        workbook.active.title = "LLM_result"
        for row in values:
            workbook.active.append(row)
        if keep:
            workbook.create_sheet("KeepMe").append(("retain existing workbook sheet",))
        workbook.save(path)


def _read(path, sheet="LLM_result"):
    if path.suffix == ".csv":
        if sheet != "LLM_result":
            path = path.with_name(f"{path.stem}_{sheet}.csv")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook[sheet].values
        columns = next(rows)
        return [dict(zip(columns, row)) for row in rows]
    finally:
        workbook.close()


def _results(path):
    return {row["id"]: row["analysis"] for row in _read(path) if row.get("analysis")}


def _details(path):
    return [
        sorted((row["id"], int(row["seq"]), row["label"]) for row in _read(path, sheet))
        for sheet in DETAIL_SHEETS
    ]


def _configure(root, fmt, fake_openai, monkeypatch, *, count=3, batch_rows=3, wait=4):
    source, target = root / f"source.{fmt}", root / f"result.{fmt}"
    keys = dict(list(ROWS.items())[:count])
    _seed(source, keys)
    _seed(target, keys, keep=True)
    _prepare_cli(root, monkeypatch, fake_openai)
    monkeypatch.setitem(job_config.taskSetting, "fixture-original", "E2E_SUMMARY original source")
    _workflow_config(
        "table", root,
        {"current_input_path": str(source), "current_output_path": str(target)}, "id",
    )
    config_file = root / "task.yaml"
    config = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    config.update(
        flatten_json_output=True, allowed_output_fields=["label"],
        save_raw_input_when_flatten=False, multistage_row_parallelism=3,
        table_writeback_batch_rows=batch_rows, table_writeback_max_wait_seconds=wait,
        sql_flatten_writeback_rules=[
            {"writeback_rule": 1, "allowed_output_fields": ["label"]},
            {"writeback_rule": 2, "allowed_output_fields": ["label"]},
        ],
    )
    config["sql_writeback_rules"].append({"output_col": "secondary", "source": "stage", "stage": "extract"})
    config_file.write_text(yaml.safe_dump(config), encoding="utf-8")

    def respond(prompt):
        if "ROUTE_CLASSIFICATION" in prompt:
            return "FIN" if "ROUTE_FIN" in prompt else "LEGAL"
        if "E2E_SUMMARY previous route" in prompt:
            return json.dumps([{"label": "row-a"}])
        if "E2E_SUMMARY original source" in prompt:
            key = "row-b" if "row-b" in prompt else "row-c"
            return json.dumps([{"label": key}])
        return None

    fake_openai.response_for_prompt = respond
    gui_completed = []
    monkeypatch.setenv("GLM_UI_MODE", "desktop")

    class Gui:
        inc_done = gui_completed.append

        def cancellation_requested(self):
            return False

    monkeypatch.setattr(runtime_ui, "try_start_gui", lambda **_kwargs: Gui())
    return target, gui_completed


@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
def test_production_batch_failure_preserves_pending_and_recovers_details(
    fmt, fake_openai, monkeypatch, tmp_path,
):
    target, gui_completed = _configure(tmp_path, fmt, fake_openai, monkeypatch)
    blocked = threading.Event()
    blocked.set()
    proposals = []
    csv_partial = []
    original_replace = os.replace

    def reject_row_b(src, dst, *args, **kwargs):
        if Path(dst) == target and Path(src).name.startswith(".writeback-"):
            # A staged XLSX is a complete workbook. A staged CSV is the main file.
            staged = set(_results(Path(src)))
            proposals.append(staged.difference(_results(target)))
            if blocked.is_set() and "row-b" in staged:
                assert "row-b" not in _results(target)
                assert len(gui_completed) <= len(_results(target))
                if fmt == "csv":
                    csv_partial.append(all(("row-b", 1, "row-b") in detail for detail in _details(target)))
                raise PermissionError("fixture denies main publication for row-b")
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(atomic_io.os, "replace", reject_row_b)
    first = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert first.run_status == "failed"
    assert first.writeback_progress == {"candidate": 3, "completed": 2, "failed": 1, "skipped": 0}
    assert gui_completed == [1, 1]
    assert proposals[0] == set(ROWS), "the first real publication must be a three-row batch"
    assert set(_results(target)) == {"row-a", "row-c"}
    assert list(Path(first.prompt_dir).rglob("Success/*.txt")), "keep unacknowledged worker evidence"
    assert not list(tmp_path.glob(".writeback-*"))
    if fmt == "csv":
        assert csv_partial and all(csv_partial)
    else:
        assert all(("row-b", 1, "row-b") not in detail for detail in _details(target))
    _verify_released(first)

    blocked.clear()
    resumed = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert resumed.run_status == "completed"
    assert resumed.writeback_progress == {"candidate": 1, "completed": 1, "failed": 0, "skipped": 0}
    assert gui_completed == [1, 1, 1]
    assert len(fake_openai.requests) == 8
    assert {key: json.loads(value) for key, value in _results(target).items()} == {
        key: [{"label": key}] for key in ROWS
    }
    expected = sorted((key, 1, key) for key in ROWS)
    assert _details(target) == [expected, expected]
    assert all(row["analysis"] == row["secondary"] for row in _read(target))
    if fmt == "xlsx":
        workbook = load_workbook(target, read_only=True)
        try:
            assert workbook["KeepMe"]["A1"].value == "retain existing workbook sheet"
        finally:
            workbook.close()
    _verify_released(resumed)


@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
@pytest.mark.parametrize("wait", [0.1, 0.5])
def test_production_flushes_tail_without_filling_batch(fmt, wait, fake_openai, monkeypatch, tmp_path):
    target, gui_completed = _configure(
        tmp_path, fmt, fake_openai, monkeypatch, count=1, batch_rows=25, wait=wait,
    )

    ready_at, begin_at = [], []
    resolve = row_merger_generic._resolve_flatten_targets
    sink_class = ExcelSink if fmt == "xlsx" else CSVSink
    begin = sink_class.begin_writeback

    def observe_ready(*args, **kwargs):
        targets = resolve(*args, **kwargs)
        ready_at.append(time.monotonic())
        return targets

    def observe_begin(sink):
        begin_at.append(time.monotonic())
        return begin(sink)

    monkeypatch.setattr(row_merger_generic, "_resolve_flatten_targets", observe_ready)
    monkeypatch.setattr(sink_class, "begin_writeback", observe_begin)
    ctx = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    assert len(ready_at) == len(begin_at) == 1
    assert wait - 0.02 <= begin_at[0] - ready_at[0] < wait + 1.9
    assert ctx.run_status == "completed"
    assert ctx.writeback_progress == {"candidate": 1, "completed": 1, "failed": 0, "skipped": 0}
    assert gui_completed == [1]
    assert set(_results(target)) == {"row-a"}
    assert _details(target) == [[("row-a", 1, "row-a")], [("row-a", 1, "row-a")]]
    _verify_released(ctx)


def _exit_during_publication(root, target, model_spec, phase):
    """Execute a new CLI process and abandon its memory at the real rename."""
    with pytest.MonkeyPatch.context() as patch:
        _prepare_cli(Path(root), patch, SimpleNamespace(model_spec=json.loads(model_spec)))
        patch.setitem(job_config.taskSetting, "fixture-original", "E2E_SUMMARY original source")
        real_replace = os.replace

        def exit_at_boundary(src, dst, *args, **kwargs):
            if str(Path(dst)) == target and Path(src).name.startswith(".writeback-"):
                if phase == "after":
                    real_replace(src, dst, *args, **kwargs)
                os._exit(86)
            return real_replace(src, dst, *args, **kwargs)

        patch.setattr(atomic_io.os, "replace", exit_at_boundary)
        runpy.run_module(MODULE, run_name="__main__")


@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
@pytest.mark.parametrize("phase", ["before", "after"])
def test_restart_after_process_exit_at_main_publication(
    fmt, phase, fake_openai, monkeypatch, tmp_path,
):
    target, gui_completed = _configure(
        tmp_path, fmt, fake_openai, monkeypatch, count=2, batch_rows=2,
    )
    # pytest establishes the package import root in the parent process.
    # The standalone Python invocation needs the checkout's parent as well.
    repo = Path(__file__).resolve().parents[2]
    python_path = os.pathsep.join(filter(None, (
        str(repo), str(repo.parent), os.environ.get("PYTHONPATH", ""),
    )))
    result = subprocess.run(
        [
            sys.executable, "-c",
            # Apply the existing offline startup guard before importing the CLI.
            "import tests.e2e.conftest; "
            "from tests.e2e.test_table_writeback_batch_e2e import _exit_during_publication; "
            "import sys; _exit_during_publication(*sys.argv[1:])",
            str(tmp_path), str(target), json.dumps(fake_openai.model_spec), phase,
        ],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONPATH": python_path, "PYTHONUTF8": "1", "GLM_UI_MODE": "off"},
        timeout=65,
    )
    assert result.returncode == 86, result.stderr[-6000:] + result.stdout[-6000:]
    keys = {"row-a", "row-b"}
    expected = sorted((key, 1, key) for key in keys)
    assert set(_results(target)) == (keys if phase == "after" else set())
    if fmt == "csv" or phase == "after":
        assert _details(target) == [expected, expected]
    previous_requests = len(fake_openai.requests)
    assert previous_requests == 4

    restarted = runpy.run_module(MODULE, run_name="__main__")["ctx"]

    expected_completions = 0 if phase == "after" else 2
    assert restarted.run_status == "completed"
    assert restarted.writeback_progress == {
        "candidate": expected_completions, "completed": expected_completions,
        "failed": 0, "skipped": 0,
    }
    assert gui_completed == [1] * expected_completions
    if phase == "after":
        assert len(fake_openai.requests) == previous_requests
    assert set(_results(target)) == keys
    assert _details(target) == [expected, expected]
