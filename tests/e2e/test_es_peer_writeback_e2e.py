"""Cross-process legacy ES tests using the production CLI and HTTP clients."""

from contextlib import contextmanager, ExitStack
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import yaml

from .fake_es import InMemoryES, extract, merge
from .test_endpoint_capacity_multiprocess_e2e import _finish, _log_tail, _wait_for

pytestmark = pytest.mark.e2e
MODULE = "czjLLM.czjLLM_TextProcessing"


class ESService:
    """Isolated ES HTTP fixture, with separate search and realtime views."""

    def __init__(self, store):
        self.store = store
        self.search_store = deepcopy(store)
        self.lock = RLock()
        self.bulk_calls = []
        self.before_bulk = lambda _actions: None
        self.after_bulk = lambda _actions: None
        self.incomplete_key_search = None

    def read(self, index, ids):
        from elasticsearch import Elasticsearch
        client = Elasticsearch([self.url])
        try:
            docs = client.mget(index=index, body={"ids": ids})["docs"]
            return {doc["_id"]: doc.get("_source", {}) for doc in docs}
        finally:
            client.transport.close()

    def dispatch(self, method, path, body):
        url = urlsplit(path)
        parts = url.path.strip("/").split("/")
        if url.path == "/":
            return 200, {"version": {"number": "7.17.0"}, "tagline": "You Know, for Search"}
        if parts == ["_bulk"]:
            lines = [json.loads(line) for line in body.splitlines()]
            actions = [(entry["update"], change["doc"]) for entry, change in zip(lines[::2], lines[1::2])]
            self.before_bulk(actions)
            with self.lock:
                self.bulk_calls.append(deepcopy(actions))
                for meta, change in actions:
                    merge(self.store[meta["_index"]].setdefault(meta["_id"], {}), change)
            if self.after_bulk(actions) is False:
                return None, None
            return 200, {"errors": False, "items": [
                {"update": {**meta, "status": 200, "result": "updated"}} for meta, _ in actions
            ]}
        payload = json.loads(body) if body else {}
        with self.lock:
            if parts == ["_search", "scroll"]:
                return 200, {"_scroll_id": payload["scroll_id"], "_shards": {"total": 1, "successful": 1}, "hits": {"hits": []}}
            index = parts[0]
            if method == "HEAD" and len(parts) == 1:
                return (200 if index in self.store else 404), {}
            if len(parts) == 1 and method == "PUT":
                self.store.setdefault(index, {})
                self.search_store.setdefault(index, {})
                return 200, {"acknowledged": True}
            if "_mapping" in parts:
                return 200, {index: {"mappings": {"properties": {"key": {"type": "keyword"}}}}}
            if parts[1:] == ["_mget"]:
                return 200, InMemoryES(self.store).mget(index, body=payload)
            if parts[1:] == ["_search"]:
                rows = self.search_store[index].items()
                query = payload.get("query", {})
                filters = query.get("term") or query.get("terms")
                if filters:
                    (field, wanted), = filters.items()
                    values = wanted if isinstance(wanted, list) else [wanted]
                    rows = ((doc_id, row) for doc_id, row in rows
                            if extract(row, field.removesuffix(".keyword")) in values)
                hits = [{"_id": doc_id, "_source": row} for doc_id, row in rows]
                result = {"timed_out": False, "_shards": {"total": 1, "successful": 1, "failed": 0}, "hits": {
                    "hits": hits[:payload.get("size", len(hits))],
                }}
                if self.incomplete_key_search and "term" in query and payload.get("_source") is False:
                    result["hits"]["hits"] = []
                    if self.incomplete_key_search == "timed_out":
                        result["timed_out"] = True
                    else:
                        result["_shards"].update(successful=0, failed=1)
                if "scroll" in parse_qs(url.query):
                    result["_scroll_id"] = uuid4().hex
                return 200, result
        raise AssertionError(f"Unexpected ES fixture request {method} {url.path}")


@contextmanager
def _es_service(store):
    service = ESService(store)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status, payload = service.dispatch(self.command, self.path, body)
            if status is None:
                self.close_connection = True
                return
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Elastic-Product", "Elasticsearch")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        service.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield service
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _run_cli(shared, root, endpoint):
    from tests.e2e import conftest  # noqa: F401
    from czjLLM.job_manager import job_config
    from utils_manager import utils_sync

    shared, root = Path(shared), Path(root)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(utils_sync, "prepare_env", lambda **_kw: (None, shared, None, None))
        patch.setattr(sys, "argv", [MODULE, "--config", str(root / "task.yaml")])
        patch.setenv("GLM_UI_MODE", "off")
        patch.setenv("HF_HUB_OFFLINE", "1")
        patch.setenv("NO_PROXY", "127.0.0.1,localhost")
        model_read_timeout = int(os.environ.get("GLM_TEST_ES_MODEL_READ", "60"))
        patch.setattr(job_config, "modelSetting", {
            "peer-fixture": dict(base_url=[endpoint], model_name="e2e-model",
                                 api_key="dummy-es-peer-fixture", n_process=3, num_ctx=1024,
                                 llm_max_retries=0, llm_read_timeout_sec=model_read_timeout,
                                 llm_round_timeout_sec=model_read_timeout + 15, on_premises=False),
        })
        patch.setitem(job_config.taskSetting, "peer-fixture", {
            "CT_name": "Synthetic peer fixture",
            "template": lambda content: f"Return the synthetic row marker.\n{content}",
            "InputCutLen": 512,
        })
        initialize = job_config.initialize_config

        def initialize_isolated_queue(*args, **kwargs):
            ctx = initialize(*args, **kwargs)
            ctx.prompt_dir = str(root / "Prompt")
            ctx.llm_source_dir = str(root / "Source")
            ctx.llm_source_backup_dir = str(root / "Backup")
            ctx.llm_source_finished_dir = str(root / "Finished")
            ctx.pending_running_all_deferred_wait_seconds = float(
                os.environ.get("GLM_TEST_ES_PEER_WAIT", "8"),
            )
            return ctx

        patch.setattr(job_config, "initialize_config", initialize_isolated_queue)
        ctx = runpy.run_module(MODULE, run_name="__main__")["ctx"]
        (root / "result.json").write_text(json.dumps({
            "pid": os.getpid(), "status": ctx.run_status, "progress": ctx.writeback_progress,
        }), encoding="utf-8")


def _start_cli(stack, root, shared, es, model, index, *, key="_id", output="analysis",
               wait=None, model_read_timeout=None):
    root.mkdir(exist_ok=True)
    profile = root / "es.yaml"
    profile.write_text(yaml.safe_dump({
        "hosts": [es.url], "es_index": index, "es_user": None, "es_pass": None,
        "id_col": key, "input_col": "body", "output_col": output, "reset_output": False,
    }), encoding="utf-8")
    (root / "task.yaml").write_text(yaml.safe_dump({
        "mode": "es", "model_spec": "peer-fixture", "task": "peer-fixture",
        "es_config_file": str(profile), "primary_key": key, "input_col": "body",
        "output_col": output, "merge_slices": False, "record_update_time": False,
        "flatten_json_output": False, "output_profile": "none", "es_flush_every": 1000,
    }), encoding="utf-8")
    repo = Path(__file__).resolve().parents[2]
    paths = os.pathsep.join(filter(None, (str(repo), str(repo.parent), os.environ.get("PYTHONPATH", ""))))
    log = stack.enter_context((root / "cli.log").open("wb"))
    env = {**os.environ, "PYTHONPATH": paths, "PYTHONUTF8": "1"}
    if wait is not None:
        env["GLM_TEST_ES_PEER_WAIT"] = str(wait)
    if model_read_timeout is not None:
        env["GLM_TEST_ES_MODEL_READ"] = str(model_read_timeout)
    process = subprocess.Popen([
        sys.executable, "-m", "tests.e2e.test_es_peer_writeback_e2e",
        str(shared), str(root), model.base_url,
    ], cwd=repo, env=env,
        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)

    def cleanup():
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    stack.callback(cleanup)
    return process


@pytest.fixture(name="tmp_path")
def short_run_root(tmp_path_factory):
    return tmp_path_factory.mktemp("w")


def test_fast_es_rows_reach_sink_while_an_unrelated_worker_is_blocked(tmp_path, fake_openai):
    shared = tmp_path / "run"
    shared.mkdir()
    root_a, root_b = tmp_path / "a", tmp_path / "b"
    slow, release_slow = Event(), Event()
    keys = ("slow", "fast-a", "fast-b")

    def reply(prompt):
        if "ROW_ID=slow" in prompt:
            slow.set()
            release_slow.wait(timeout=45)
        return "synthetic-result"

    fake_openai.response_for_prompt = reply
    store = {"peer-a": {k: {"body": f"ROW_ID={k}"} for k in keys},
             "peer-b": {"other": {"body": "ROW_ID=other"}}}
    with _es_service(store) as es, ExitStack() as stack:
        a = _start_cli(stack, root_a, shared, es, fake_openai, "peer-a")
        stack.callback(release_slow.set)
        b = _start_cli(stack, root_b, shared, es, fake_openai, "peer-b")
        assert slow.wait(timeout=20), _log_tail(root_a)
        assert _finish(root_b, b)["progress"]["completed"] == 1
        _wait_for(root_a, lambda: sum(request.get("response_content") == "synthetic-result"
                                     for request in fake_openai.requests) >= 3)
        _wait_for(root_a, lambda: all(doc.get("analysis") for doc in
                  es.read("peer-a", ["fast-a", "fast-b"]).values()), timeout=6)
        assert "analysis" not in es.read("peer-a", ["slow"])["slow"]
        assert not release_slow.is_set()
        release_slow.set()
        assert _finish(root_a, a)["progress"]["completed"] == 3
        assert a.pid != b.pid
        assert all(doc["analysis"].strip() == "synthetic-result"
                   for doc in es.read("peer-a", keys).values())
        assert len(es.bulk_calls) == 4
        assert all(len(actions) == 1 for actions in es.bulk_calls)
        meter_path, = (shared / "logs").glob(f"loadmeter_*_{a.pid}_*.json")
        rows = json.loads(meter_path.read_text(encoding="utf-8"))["rows"]
        assert max(rows[key]["es_sink_ack_at"] for key in ("fast-a", "fast-b")) < rows["slow"]["queue_worker_ack_at"]
        assert all(rows[key]["queue_worker_ack_at"] <= rows[key]["es_sink_ack_at"] for key in keys)


@pytest.mark.parametrize("key", ["_id", "key"])
def test_peer_waits_for_sink_ack_then_rechecks_realtime(tmp_path, fake_openai, key):
    shared = tmp_path / "run"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    writing, release = Event(), Event()
    fake_openai.response_for_prompt = lambda _prompt: "peer-result"
    with _es_service({"records": {"physical": {"key": "logical", "body": "ROW_ID=one"}}}) as es, ExitStack() as stack:
        def before_bulk(_actions):
            writing.set()
            release.wait(timeout=35)

        es.before_bulk = before_bulk
        a = _start_cli(stack, first, shared, es, fake_openai, "records", key=key)
        stack.callback(release.set)
        assert writing.wait(timeout=20), _log_tail(first)
        b = _start_cli(stack, second, shared, es, fake_openai, "records", key=key)
        _wait_for(second, lambda: "ES_DOCUMENT_DEFER_RUNNING" in _log_tail(second))
        assert len(fake_openai.requests) == 1
        assert "analysis" not in es.read("records", ["physical"])["physical"]
        release.set()
        assert _finish(first, a)["progress"]["completed"] == 1
        peer = _finish(second, b)
        assert peer["status"] == "completed"
        assert peer["progress"]["completed"] == 0
        assert peer["progress"]["skipped"] == 1
        assert es.read("records", ["physical"])["physical"]["analysis"].strip() == "peer-result"
        assert len(fake_openai.requests) == len(es.bulk_calls) == 1
        assert "analysis" not in es.search_store["records"]["physical"]


def test_active_claim_is_not_bypassed_at_fallback_deadline(tmp_path, fake_openai):
    shared = tmp_path / "run"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    running, release = Event(), Event()
    budget = float(os.environ.get("GLM_TEST_ES_FALLBACK_EVIDENCE_SECONDS", "0.8"))

    def reply(_prompt):
        running.set()
        release.wait(timeout=budget + 35)
        return "peer-result"

    fake_openai.response_for_prompt = reply
    with _es_service({"records": {"shared": {"body": "ROW_ID=one"}}}) as es, ExitStack() as stack:
        a = _start_cli(stack, first, shared, es, fake_openai, "records",
                       model_read_timeout=int(budget) + 45)
        stack.callback(release.set)
        assert running.wait(timeout=20), _log_tail(first)
        started = time.monotonic()
        b = _start_cli(stack, second, shared, es, fake_openai, "records", wait=budget)
        assert b.wait(timeout=budget + 25) == 0, _log_tail(second)
        peer = _finish(second, b)
        assert time.monotonic() - started >= budget
        assert peer["status"] == "failed"
        assert peer["progress"]["completed"] == peer["progress"]["skipped"] == 0
        assert len(fake_openai.requests) == 1
        assert "ES_DOCUMENT_DEFERRED_PENDING" in _log_tail(second)
        release.set()
        assert _finish(first, a)["progress"]["completed"] == 1
        c = _start_cli(stack, second, shared, es, fake_openai, "records")
        assert _finish(second, c)["progress"]["skipped"] == 1
        assert es.read("records", ["shared"])["shared"]["analysis"].strip() == "peer-result"
        assert len(fake_openai.requests) == len(es.bulk_calls) == 1


@pytest.mark.parametrize("incomplete", ["timed_out", "failed_shard"])
def test_partial_business_key_search_cannot_authorize_redispatch(tmp_path, fake_openai, incomplete):
    shared = tmp_path / "run"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    fake_openai.response_for_prompt = lambda _prompt: "peer-result"
    with _es_service({"records": {"physical": {"key": "logical", "body": "ROW_ID=one"}}}) as es, ExitStack() as stack:
        a = _start_cli(stack, first, shared, es, fake_openai, "records", key="key")
        assert _finish(first, a)["progress"]["completed"] == 1
        es.incomplete_key_search = incomplete
        b = _start_cli(stack, second, shared, es, fake_openai, "records", key="key")
        peer = _finish(second, b)
        assert peer["status"] == "failed"
        assert peer["progress"]["completed"] == peer["progress"]["skipped"] == 0
        assert "ES_DOCUMENT_RECHECK_UNAVAILABLE" in _log_tail(second)
        doc = es.read("records", ["physical", "logical"])
        assert doc["physical"]["analysis"].strip() == "peer-result"
        assert doc["logical"] == {}
        assert len(fake_openai.requests) == len(es.bulk_calls) == 1


def test_lost_bulk_ack_keeps_unconfirmed_claim_across_process_exit(tmp_path, fake_openai):
    shared = tmp_path / "run"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    fake_openai.response_for_prompt = lambda _prompt: "applied-but-unconfirmed"
    with _es_service({"records": {"shared": {"body": "ROW_ID=one"}}}) as es, ExitStack() as stack:
        es.after_bulk = lambda _actions: False
        a = _start_cli(stack, first, shared, es, fake_openai, "records")
        result = _finish(first, a)
        assert result["status"] == "failed"
        assert result["progress"]["completed"] == 0
        retained, = (first / "Finished").rglob("*.txt")
        assert retained.read_text(encoding="utf-8").strip() == "applied-but-unconfirmed"
        assert list((first / "Source").rglob("*.txt"))
        assert es.read("records", ["shared"])["shared"]["analysis"].strip() == "applied-but-unconfirmed"
        assert "analysis" not in es.search_store["records"]["shared"]
        es.after_bulk = lambda _actions: None
        b = _start_cli(stack, second, shared, es, fake_openai, "records")
        restarted = _finish(second, b)
        assert restarted["status"] == "failed"
        assert restarted["progress"]["completed"] == restarted["progress"]["skipped"] == 0
        assert "ES_DOCUMENT_CLAIM_UNCONFIRMED" in _log_tail(second)
        assert len(fake_openai.requests) == 1


def test_distinct_output_claim_does_not_wait_for_other_field(tmp_path, fake_openai):
    shared = tmp_path / "run"
    shared.mkdir()
    first, second = tmp_path / "a", tmp_path / "b"
    writing, release = Event(), Event()
    fake_openai.response_for_prompt = lambda _prompt: "peer-result"
    with _es_service({"records": {"shared": {"body": "ROW_ID=one"}}}) as es, ExitStack() as stack:
        def before_bulk(actions):
            if "analysis" in actions[0][1]:
                writing.set()
                release.wait(timeout=35)

        es.before_bulk = before_bulk
        a = _start_cli(stack, first, shared, es, fake_openai, "records")
        stack.callback(release.set)
        assert writing.wait(timeout=20), _log_tail(first)
        b = _start_cli(stack, second, shared, es, fake_openai, "records", output="other_analysis")
        assert _finish(second, b)["progress"]["completed"] == 1
        assert "analysis" not in es.read("records", ["shared"])["shared"]
        release.set()
        assert _finish(first, a)["progress"]["completed"] == 1
        doc = es.read("records", ["shared"])["shared"]
        assert doc["analysis"] == doc["other_analysis"]
        assert len(fake_openai.requests) == len(es.bulk_calls) == 2


if __name__ == "__main__":
    _run_cli(*sys.argv[1:])
