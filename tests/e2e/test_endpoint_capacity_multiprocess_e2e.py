"""Two independent GLM CLI processes with an actual shared endpoint lease ledger."""

import csv
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace

import pytest
import yaml


pytestmark = pytest.mark.e2e
CLI_MODULE = "czjLLM.czjLLM_TextProcessing"


@pytest.fixture(name="tmp_path")
def short_run_root(tmp_path_factory):
    return tmp_path_factory.mktemp("w")


def _run_cli(shared, job, endpoint):
    # The existing E2E setup disables deployment catalog discovery.
    from tests.e2e import conftest  # noqa: F401
    from czjLLM.infrastructure.ollama_lb import EndpointCapacityUnavailable
    from czjLLM.job_manager import job_config
    from czjLLM.prompt_pipeline import pipeline_controller
    from czjLLM.sql_mode.runtime import runtime_ui
    from utils_manager import utils_sync

    shared, job = Path(shared), Path(job)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(utils_sync, "prepare_env", lambda **_kw: (None, shared, None, None))
        patch.setattr(sys, "argv", [CLI_MODULE, "--config", str(job / "task.yaml")])
        patch.setenv("GLM_UI_MODE", "desktop")
        patch.setenv("HF_HUB_OFFLINE", "1")
        patch.setenv("NO_PROXY", "127.0.0.1,localhost")
        patch.setattr(runtime_ui, "try_start_gui", lambda **_kw: SimpleNamespace(
            cancellation_requested=lambda: (job / "cancel").exists(),
        ))
        patch.setattr(job_config, "modelSetting", {
            "capacity-fixture": {
                "base_url": [endpoint],
                "model_name": "e2e-model",
                "api_key": "e2e-dummy-key",
                "n_process": 1,
                "num_ctx": 1024,
                "max_concurrent_per_endpoint": 1,
                "llm_max_retries": 0,
                "llm_read_timeout_sec": 35,
                "llm_round_timeout_sec": 50,
                "on_premises": False,
            },
        })
        patch.setitem(job_config.taskSetting, "capacity-fixture", {
            "CT_name": "Synthetic capacity fixture",
            "template": lambda content: f"Return the synthetic row marker.\n{content}",
            "InputCutLen": 512,
        })
        initialize = job_config.initialize_config

        def initialize_isolated_queue(*args, **kwargs):
            ctx = initialize(*args, **kwargs)
            # Both applications use the same PGMSubDir (and lease ledger).
            # Only their working rows, Queue directories and sinks differ.
            ctx.prompt_dir = str(job / "Prompt")
            ctx.llm_source_dir = str(job / "Source")
            ctx.llm_source_backup_dir = str(job / "Backup")
            ctx.llm_source_finished_dir = str(job / "Finished")
            return ctx

        patch.setattr(job_config, "initialize_config", initialize_isolated_queue)
        select = pipeline_controller.select_idle_ollama_url

        def short_real_admission(*args, **kwargs):
            try:
                return select(*args, admission_timeout_sec=0.3, **kwargs)
            except EndpointCapacityUnavailable:
                (job / "deadline").touch()
                raise

        # Alter only the fixture's clock budget. The real selector, lock,
        # Worker, SDK, Queue and file publication all run unchanged.
        patch.setattr(pipeline_controller, "select_idle_ollama_url", short_real_admission)
        ctx = runpy.run_module(CLI_MODULE, run_name="__main__")["ctx"]
        (job / "result.json").write_text(json.dumps({
            "pid": os.getpid(),
            "status": ctx.run_status,
            "progress": ctx.writeback_progress,
        }), encoding="utf-8")


def _start_job(stack, root, shared, fake_openai, *keys):
    root.mkdir()
    source, target = root / "source.csv", root / "output.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("id", "body"))
        writer.writerows((key, f"ROW_ID={key}") for key in keys)
    (root / "task.yaml").write_text(yaml.safe_dump({
        "mode": "table", "model_spec": "capacity-fixture", "task": "capacity-fixture",
        "current_input_path": str(source), "current_output_path": str(target),
        "primary_key": "id", "input_col": "body", "output_col": "analysis",
        "merge_slices": False, "record_update_time": False, "flatten_json_output": False,
        "reset_output": False, "output_profile": "none", "table_writeback_batch_rows": 1,
    }), encoding="utf-8")
    repo = Path(__file__).resolve().parents[2]
    python_path = os.pathsep.join(filter(None, (str(repo), str(repo.parent), os.environ.get("PYTHONPATH", ""))))
    output = stack.enter_context((root / "cli.log").open("wb"))
    process = subprocess.Popen([
        sys.executable, "-m", "tests.e2e.test_endpoint_capacity_multiprocess_e2e",
        str(shared), str(root), fake_openai.base_url,
    ], env={**os.environ, "PYTHONPATH": python_path, "PYTHONUTF8": "1"},
        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)

    def cleanup():
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    stack.callback(cleanup)
    return process


def _log_tail(root):
    with (root / "cli.log").open("rb") as log:
        log.seek(max(0, log.seek(0, os.SEEK_END) - 6500))
        return log.read().decode("utf-8", errors="replace")


def _wait_for(root, predicate, *, timeout=20):
    until = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= until:
            pytest.fail(_log_tail(root))
        time.sleep(0.05)


def _finish(root, process):
    try:
        assert process.wait(timeout=25) == 0
    except (AssertionError, subprocess.TimeoutExpired):
        pytest.fail(_log_tail(root))
    return json.loads((root / "result.json").read_text(encoding="utf-8"))


def _read_results(root):
    with (root / "output.csv").open(encoding="utf-8-sig", newline="") as stream:
        return {row["id"]: row["analysis"] for row in csv.DictReader(stream)}


def test_two_cli_runs_resume_after_shared_endpoint_deadline(tmp_path, fake_openai):
    shared = tmp_path / "runtime"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    in_flight, release = Event(), Event()

    def reply(prompt):
        if "holder" in prompt:
            in_flight.set()
            release.wait(timeout=28)
            return "holder-written"
        return "waiter-written"

    fake_openai.response_for_prompt = reply
    with ExitStack() as stack:
        a = _start_job(stack, first, shared, fake_openai, "holder")
        stack.callback(release.set)
        assert in_flight.wait(timeout=20), _log_tail(first)
        b = _start_job(stack, second, shared, fake_openai, "waiter")
        _wait_for(second, lambda: (second / "deadline").exists())
        assert fake_openai.peak_active_requests == 1
        assert len(fake_openai.requests) == 1
        release.set()
        results = [_finish(first, a), _finish(second, b)]

    assert results[0]["pid"] != results[1]["pid"]
    assert [r["status"] for r in results] == ["completed", "completed"], _log_tail(second)
    assert [r["progress"]["completed"] for r in results] == [1, 1]
    assert _read_results(first) == {"holder": "holder-written"}
    assert _read_results(second) == {"waiter": "waiter-written"}
    assert len(fake_openai.requests) == 2
    assert fake_openai.peak_active_requests == 1
    assert not list(tmp_path.rglob("RUNNING/*.txt"))
    ledger = json.loads((shared / "logs" / "base_url_load.json").read_text(encoding="utf-8"))
    assert all(not entry["leases"] for entry in ledger.values())


if __name__ == "__main__":
    _run_cli(*sys.argv[1:])
