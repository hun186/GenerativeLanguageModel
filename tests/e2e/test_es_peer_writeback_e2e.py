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
            self.after_bulk(actions)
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
                result = {"_shards": {"total": 1, "successful": 1}, "hits": {
                    "hits": hits[:payload.get("size", len(hits))],
                }}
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
        patch.setattr(job_config, "modelSetting", {
            "peer-fixture": dict(base_url=[endpoint], model_name="e2e-model",
                                 api_key="e2e-dummy-key", n_process=3, num_ctx=1024,
                                 llm_max_retries=0, llm_read_timeout_sec=60,
                                 llm_round_timeout_sec=75, on_premises=False),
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
            return ctx

        patch.setattr(job_config, "initialize_config", initialize_isolated_queue)
        ctx = runpy.run_module(MODULE, run_name="__main__")["ctx"]
        (root / "result.json").write_text(json.dumps({
            "pid": os.getpid(), "status": ctx.run_status, "progress": ctx.writeback_progress,
        }), encoding="utf-8")


def _start_cli(stack, root, shared, es, model, index, *, key="_id", output="analysis"):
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
    process = subprocess.Popen([
        sys.executable, "-m", "tests.e2e.test_es_peer_writeback_e2e",
        str(shared), str(root), model.base_url,
    ], cwd=repo, env={**os.environ, "PYTHONPATH": paths, "PYTHONUTF8": "1"},
        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)

    def cleanup():
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    stack.callback(cleanup)
    return process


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


if __name__ == "__main__":
    _run_cli(*sys.argv[1:])
