"""Standalone Arena CLI with real Worker and SDK against isolated endpoints."""

from contextlib import ExitStack, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest

from .fake_openai_server import FakeOpenAIServer


pytestmark = pytest.mark.e2e
REPO = Path(__file__).resolve().parents[2]
ALIASES = ("arena-alpha", "arena-beta", "arena-gamma")


@pytest.fixture(name="tmp_path")
def arena_short_path(tmp_path_factory):
    return tmp_path_factory.mktemp("ar")


def _catalog(root, servers, **overrides):
    source = root / "catalog-fixture.json"
    entries = {}
    for index, (alias, server) in enumerate(zip(ALIASES, servers)):
        entries[alias] = {
            "base_url": server.base_url,
            "model_name": ("arena-service-one", "qwen3-arena-two", "arena-service-three")[index],
            "api_key": "dummy-arena-fixture-key",
            "num_ctx": 4096, "max_concurrent_per_endpoint": 1,
            "llm_read_timeout_sec": 25, **overrides,
        }
    source.write_text(json.dumps(entries), encoding="utf-8")
    return source


def _paths(root):
    source = root / "samples.jsonl"
    source.write_text('{"text":"ROW_ID=a orchard"}\n{"text":"ROW_ID=b river"}\n'
                      '{"text":"ROW_ID=c station"}\n', encoding="utf-8")
    task = root / "benchmark.yaml"
    task.write_text('prompt: "Summarize the text.\\n{content}"\nrubric: ["Factual completeness"]\n',
                    encoding="utf-8")
    return source, task, root / "private-run"


def _start(catalog, *args, direct=False, fixture_lease=None):
    module = "czjLLM.cli_tools.task_benchmark_arena" if direct else "tests.e2e.test_task_benchmark_arena_e2e"
    env = {**os.environ, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1",
           "CZJLLM_MODEL_ENDPOINT_PROBES": "off",
           "PYTHONPATH": str(REPO)}
    if fixture_lease is not None:
        env["ARENA_FIXTURE_LEASE_SECONDS"] = str(fixture_lease)
    return subprocess.Popen(
        [sys.executable, "-m", module, *([] if direct else [str(catalog)]), *map(str, args)],
        cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env,
    )


def _result(proc, *, expected=0, timeout=120):
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        pytest.fail("Benchmark CLI did not exit")
    assert proc.returncode == expected, (stdout, stderr)
    return json.loads(stdout) if expected == 0 else stderr


def _cli(catalog, *args, **options):
    return _result(_start(catalog, *args, direct=options.pop("direct", False),
                          fixture_lease=options.pop("fixture_lease", None)), **options)


def _prepare(catalog, root, *, model_names=ALIASES, repetitions=2):
    source, task, run = _paths(root)
    models = [arg for alias in model_names for arg in ("--model-spec", alias)]
    plan = _cli(catalog, "prepare", "--run-dir", run, "--dataset", source, "--task-yaml", task,
                "--confirm-private", "--repetitions", repetitions, "--max-output-tokens", 64, *models)
    return run, source, plan


def _read_bundle(path):
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        for item in archive.infolist():
            assert item.filename == Path(item.filename).name
            assert stat.S_ISREG(item.external_attr >> 16)
        manifest = json.loads(archive.read("manifest.json"))
        assert set(archive.namelist()) == set(manifest["files"]) | {"manifest.json"}
        for name, info in manifest["files"].items():
            content = archive.read(name)
            assert info == {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
        results = [json.loads(line) for line in archive.read("results.jsonl").splitlines()]
        requests = {row["request_sha256"]: row for row in map(
            json.loads, archive.read("requests.jsonl").splitlines())}
    return manifest, results, requests


def test_real_sdk_matrix_cancellation_resume_and_safe_exports(tmp_path):
    with ExitStack() as stack:
        servers = [FakeOpenAIServer().start() for _ in ALIASES]
        for server in servers:
            stack.callback(server.close)
        first = servers[0]
        saw_call, release = Event(), Event()
        stack.callback(release.set)
        first.request_started, first.release_response = saw_call, release
        first.release_wait_timeout = 30
        first.response_for_prompt = lambda _prompt: "<think>local thought</think>alpha result"
        servers[1].fail_first("ROW_ID=b", status=500)
        servers[2].omit_usage_for_prompt = lambda prompt: "ROW_ID=b" in prompt
        servers[2].finish_reason_for_request = lambda body: (
            "length" if "ROW_ID=c" in body["messages"][-1]["content"] else "stop"
        )
        catalog = _catalog(tmp_path, servers)
        run, source, preview = _prepare(catalog, tmp_path)
        original = source.read_bytes()
        assert preview["maximum_model_requests"] == 18 and preview["estimated_cost"] is None
        assert all(not server.requests for server in servers)
        _cli(catalog, "run", "--run-dir", run, expected=2, direct=True)
        active = _start(catalog, "run", "--run-dir", run, "--confirm-run")
        try:
            assert saw_call.wait(45)
            assert _cli(catalog, "status", "--run-dir", run, direct=True)["counts"]["running"] == 1
            assert _cli(catalog, "cancel", "--run-dir", run, direct=True) == {"cancel_requested": True}
        finally:
            release.set()
            suspended = _result(active)
        assert suspended["counts"] == {"completed": 1, "pending": 17}
        assert sum(len(s.requests) for s in servers) == 1
        assert source.read_bytes() == original
        # Resume must use the stored inputs even if the original is changed.
        source.write_bytes(b"source edited after prepare")
        completed = _cli(catalog, "run", "--run-dir", run, "--confirm-run")
        assert completed["counts"] == {"completed": 15, "failed": 1, "truncated": 2}
        assert [len(s.requests) for s in servers] == [6, 6, 6]
        assert all(s.peak_active_requests == 1 for s in servers)
        assert _cli(catalog, "run", "--run-dir", run, "--confirm-run") == completed
        assert [len(s.requests) for s in servers] == [6, 6, 6]
        assert source.read_bytes() == b"source edited after prepare"

        destination = run / "named.zip"
        contents = _cli(catalog, "export", "--run-dir", run, "--preview", direct=True)
        assert contents["case_count"] == 3 and not destination.exists()
        _cli(catalog, "export", "--run-dir", run, "--output", destination, expected=2, direct=True)
        _cli(catalog, "export", "--run-dir", run, "--output", destination, "--confirm-private", direct=True)
        manifest, rows, requests = _read_bundle(destination)
        assert manifest["case_count"] == manifest["model_count"] == 3
        assert len({(r["case_id"], r["model_id"], r["repetition"]) for r in rows}) == 18
        first_row = next(row for row in rows if row["model_id"] == ALIASES[0])
        assert first_row["raw_output"].startswith("<think>")
        assert first_row["processed_output"] == "alpha result"
        assert first_row["metrics"]["input_tokens"] == 10
        missing_usage = [row for row in rows if row["case_id"] == "case-0002" and row["model_id"] == ALIASES[2]]
        assert len(missing_usage) == 2
        assert all(row["status"] == "completed" and not row["metrics"] and row["raw_output"]
                   for row in missing_usage)
        assert all(row.get("metrics", {}).get("ttft_seconds") is None for row in rows)
        for server in servers:
            for request in server.requests:
                assert any(record["messages"] == request["body"]["messages"] for record in requests.values())
        assert any(row["status"] == "truncated" and row["raw_output"] for row in rows)
        assert all(row["input_slices"] == 1 and not row["input_truncated"] for row in rows)
        _cli(catalog, "export", "--run-dir", run, "--output", destination, "--confirm-private",
             expected=2, direct=True)

        blind, again = run / "blind.zip", run / "again.zip"
        for path in (blind, again):
            _cli(catalog, "export", "--run-dir", run, "--output", path, "--blind",
                 "--confirm-private", "--first-case", 2, "--case-count", 1, direct=True)
        assert blind.read_bytes() == again.read_bytes()
        blind_manifest, blind_rows, _ = _read_bundle(blind)
        assert blind_manifest["case_count"] == 1 and len(blind_rows) == 6
        with ZipFile(blind) as archive:
            payload = b"".join(archive.read(name) for name in archive.namelist())
            assert all(alias.encode() not in payload for alias in ALIASES)
            assert b"qwen3-arena-two" not in payload and b"dummy-arena-fixture-key" not in payload
            assert b"127.0.0.1" not in payload and b"arena.sqlite3" not in payload
            assert b"/no_think" not in archive.read("requests.jsonl")
            assert not any("mapping" in file for file in archive.namelist())
            assert b"ROW_ID=b river" in archive.read("dataset.jsonl")
        assert source.read_bytes() == b"source edited after prepare"


def test_interrupted_request_is_held_and_remaining_cases_resume(tmp_path):
    with ExitStack() as stack:
        server = FakeOpenAIServer().start()
        stack.callback(server.close)
        started, release = Event(), Event()
        server.request_started, server.release_response = started, release
        catalog = _catalog(tmp_path, [server])
        run, _, _ = _prepare(catalog, tmp_path, model_names=ALIASES[:1], repetitions=1)
        # Let the real isolated lease expire safely after the fake provider
        # is released. Never delete or bypass its outstanding owned lease.
        child = _start(catalog, "run", "--run-dir", run, "--confirm-run", fixture_lease=5)
        try:
            assert started.wait(45)
            child.kill()
            child.communicate(timeout=10)
        finally:
            release.set()
        phase = _cli(catalog, "status", "--run-dir", run, direct=True)
        assert not phase["driver_active"] and phase["counts"]["running"] == 1
        outcome = _cli(catalog, "run", "--run-dir", run, "--confirm-run", fixture_lease=5)
        assert outcome["counts"] == {"completed": 2, "uncertain": 1}
        prompts = [record["body"]["messages"][-1]["content"] for record in server.requests]
        assert len(prompts) == 3 and sum("ROW_ID=a" in prompt for prompt in prompts) == 1
        target = run / "incomplete.zip"
        _cli(catalog, "export", "--run-dir", run, "--output", target, "--confirm-private", direct=True)
        _, rows, _ = _read_bundle(target)
        assert rows[0]["status"] == "uncertain"


def test_uncapped_endpoint_wait_cancels_without_sdk_dispatch(tmp_path):
    from czjLLM.benchmark_arena import storage
    from czjLLM.cli_tools.task_benchmark_arena import main
    from czjLLM.infrastructure import ollama_lb

    server = FakeOpenAIServer().start()
    try:
        catalog = _catalog(tmp_path, [server])
        profiles = json.loads(catalog.read_text(encoding="utf-8"))
        del profiles[ALIASES[0]]["max_concurrent_per_endpoint"]
        catalog.write_text(json.dumps(profiles), encoding="utf-8")
        run, _, _ = _prepare(catalog, tmp_path, model_names=ALIASES[:1], repetitions=1)
        load_file = str(run / "logs" / "base_url_load.json")
        lock_file = ollama_lb._lock_path(load_file)
        held = ollama_lb._acquire_file_lock(lock_file)
        child = _start(catalog, "run", "--run-dir", run, "--confirm-run")
        try:
            deadline = monotonic() + 20
            with storage.connect(run, read_only=True) as db:
                while storage.status(db)["counts"].get("running") != 1:
                    assert monotonic() < deadline, "Benchmark cell never reached the pre-call phase"
                    sleep(0.05)
            output = io.StringIO()
            with redirect_stdout(output):
                assert main(["cancel", "--run-dir", str(run)]) == 0
            assert json.loads(output.getvalue()) == {"cancel_requested": True}
            # Keep the real ledger lock held until the Worker exits. The
            # uncapped lock-timeout fallback must not dispatch after cancel.
            result = _result(child, timeout=15)
        finally:
            ollama_lb._release_file_lock(held, lock_file)
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)
        assert result["counts"] == {"pending": 3}
        assert not server.requests
        assert not Path(load_file).exists()
        assert _cli(catalog, "run", "--run-dir", run, "--confirm-run")["counts"] == {"completed": 3}
        assert len(server.requests) == 3
    finally:
        server.close()


def test_export_refuses_provider_echo_of_private_configuration(tmp_path):
    server = FakeOpenAIServer().start()
    try:
        server.response_for_prompt = lambda _: "Echo: dummy-arena-fixture-key"
        catalog = _catalog(tmp_path, [server])
        run, _, _ = _prepare(catalog, tmp_path, model_names=ALIASES[:1], repetitions=1)
        assert _cli(catalog, "run", "--run-dir", run, "--confirm-run")["counts"] == {"completed": 3}
        output = run / "unsafe.zip"
        for flag in ([], ["--blind"]):
            error = _cli(catalog, "export", "--run-dir", run, "--output", output, "--confirm-private",
                         *flag, expected=2, direct=True)
            assert "restricted export" in error and "dummy-arena-fixture-key" not in error
        assert not output.exists()
    finally:
        server.close()


def test_non_numeric_loopback_requires_live_approval_and_shared_lease(tmp_path):
    server = FakeOpenAIServer().start()
    try:
        catalog = _catalog(tmp_path, [server], base_url=server.base_url.replace("127.0.0.1", "localhost"))
        run, _, _ = _prepare(catalog, tmp_path, model_names=ALIASES[:1], repetitions=1)
        run_args = ("run", "--run-dir", run, "--confirm-run")
        assert "--allow-live-inference" in _cli(catalog, *run_args, expected=2)
        assert "--lease-root" in _cli(catalog, *run_args, "--allow-live-inference", expected=2)
        assert not server.requests
        assert _cli(catalog, "status", "--run-dir", run, direct=True)["counts"] == {"pending": 3}
    finally:
        server.close()


if __name__ == "__main__":
    # Replace only the external named profiles with loopback fixtures. Keep
    # the real entry point, renderer, Worker, leases, SDK, audit and export.
    from czjLLM.cli_tools.task_benchmark_arena import bind_checkout, main

    with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet):
        bind_checkout()
        from czjLLM.job_manager import job_config
    from czjLLM.infrastructure import ollama_lb

    job_config.modelSetting = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if os.environ.get("ARENA_FIXTURE_LEASE_SECONDS"):
        ollama_lb.LEASE_SECS = int(os.environ["ARENA_FIXTURE_LEASE_SECONDS"])
    raise SystemExit(main(sys.argv[2:]))
