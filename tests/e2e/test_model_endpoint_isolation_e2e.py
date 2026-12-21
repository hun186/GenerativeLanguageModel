"""Loopback-only compatibility, registry, dispatch and operator evidence (#558)."""
import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from czjLLM.cli_tools.model_endpoint_diagnostic import main as diagnose
from czjLLM.handlers import handle_txt_file
from czjLLM.job_manager import job_config
from czjLLM.job_manager.document_model_endpoint import observed_model_endpoint_pairs
from czjLLM.job_manager.end_point_manager import select_model
from czjLLM.model_configs.model_probe_utils import filter_available_models, probe_model_endpoint
from czjLLM.prompt_pipeline import pipeline_controller as pipeline
from czjLLM.prompt_pipeline.dispatch_parallelism import attach_execution_budget

pytestmark = pytest.mark.e2e


@contextmanager
def model_server(flavor="ollama", catalog=(200, {"data": [{"id": "A"}]}), special=None):
    requests = []
    special = special or {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            requests.append((self.command, self.path, None, None))
            if self.path.endswith("/api/tags"):
                self.reply(200, {"models": [{"name": "gpt-oss:120b-32k"}]})
            elif self.path.endswith("/v1/models"):
                self.reply(*catalog)
            else:
                self.reply(404, "route not found")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model = body["model"]
            requests.append((self.command, self.path, model, body["messages"][-1]["content"]))
            if model in special:
                self.reply(*special[model])
            elif model == "A":
                self.reply(201, {
                    "id": "completion-fixture", "model": model, "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "A replied"},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
                })
            else:
                missing = ({"error": f"model '{model}' not found"} if flavor == "ollama"
                           else {"error": {"code": "model_not_found", "message": "fixture provider echo"}})
                self.reply(404, missing)

        def reply(self, status, body, delay=0):
            if delay:
                time.sleep(delay)
            raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/private-redirect/v1/chat/completions")
            self.send_header("Content-Type", "text/plain" if isinstance(body, str) else "application/json")
            self.send_header("Content-Length", str(len(raw)))
            try:
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/private-prefix/v1",
                                  requests=requests)
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("flavor", ["ollama", "openai"])
def test_catalog_and_inference_are_separate_and_b_does_not_enter_a_pool(flavor, capsys):
    with model_server(flavor) as server:
        report_a = probe_model_endpoint(server.url, None, "A")
        report_b = probe_model_endpoint(server.url, None, "B")
        assert report_a.listed is True and report_a.existence == "present"
        assert report_a.catalog.reason == "catalog_readable" and report_a.inference is None
        assert report_a.eligible
        assert report_b.listed is False and report_b.existence == "not_found"
        assert report_b.inference.http_status == 404
        assert report_b.inference.reason == "model_not_found" and not report_b.eligible
        assert [(method, model, prompt) for method, _, model, prompt in server.requests] == [
            ("GET", None, None), ("GET", None, None), ("POST", "B", "ping"),
        ]
        server.requests.clear()
        settings = {name: {"base_url": [server.url, server.url], "model_name": name,
                           "api_key": "fixture-bearer-value"} for name in ("A", "B")}
        admitted = filter_available_models(settings, verbose=True)
        assert list(admitted) == ["A"]
        assert admitted["A"]["base_url"] == [server.url]
        assert [(model, prompt) for method, _, model, prompt in server.requests if method == "POST"] == [
            ("B", "ping"),
        ]
        assert settings["A"]["base_url"] == [server.url, server.url]
    logs = capsys.readouterr().out
    assert '"phase": "catalog_probe"' in logs and '"reason": "not_run"' in logs
    assert '"phase": "completion_probe"' in logs and '"http_status": 404' in logs
    for private in ("fixture-bearer-value", "private-prefix", "fixture provider echo"):
        assert private not in logs


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, {"error": {"code": "model_not_found"}}, "invalid_response"),
    (200, {"choices": []}, "invalid_response"),
    (200, "<html>unexpected success page</html>", "invalid_response"),
    (204, "", "invalid_response"),
    (302, {"choices": [{"message": {"content": "redirect"}}]}, "redirect"),
    (401, {"error": {"message": "ignored"}}, "authentication_required"),
    (403, {"error": "denied"}, "permission_denied"),
    (404, "<html>proxy route absent</html>", "route_or_resource_not_found"),
    (404, {"error": "unrelated login route not found"}, "route_or_resource_not_found"),
    (429, "please retry", "rate_limited"),
    (500, {"error": "generic service error"}, "service_error"),
    (503, {"error": {"code": "model_loading"}}, "model_loading"),
    (503, {"error": "model is loading"}, "model_loading"),
    (503, "unavailable", "service_error"),
])
def test_chat_status_and_malformed_responses(status, body, expected):
    with model_server(special={"A": (status, body)}) as server:
        result = probe_model_endpoint(server.url, None, "A", force_chat=True)
        assert result.listed is True and result.catalog.http_status == 200
        assert result.existence == "present" and not result.eligible
        assert result.inference.reason == expected and result.inference.http_status == status
        assert len(server.requests) == 2


def test_startup_keeps_cold_listed_model_and_diagnostics_observe_timeout():
    with model_server(special={"A": (200, {"choices": []}, 0.3)}) as server:
        assert filter_available_models({"A": {"base_url": server.url, "model": "A"}})
        assert len(server.requests) == 1
        report = probe_model_endpoint(server.url, None, "A", force_chat=True, chat_timeout=0.06)
        assert report.inference.reason == "timeout" and report.inference.http_status is None
        assert not report.eligible


def test_catalog_route_fallback_validates_completion_and_refuses_non_2xx_catalog():
    with model_server(catalog=(404, {"data": [{"id": "B"}]})) as server:
        report = probe_model_endpoint(server.url, None, "A")
        assert report.listed is None and report.existence == "present" and report.eligible
        assert report.inference.reason == "completion_validated" and report.inference.http_status == 201
        assert not probe_model_endpoint(server.url, None, "B").eligible
    with model_server(catalog=(401, {"data": [{"id": "A"}]}),
                      special={"A": (401, {"error": "unauthorized"})}) as server:
        report = probe_model_endpoint(server.url, None, "A")
        assert report.catalog.reason == "authentication_required"
        assert report.inference.reason == "authentication_required"
        assert report.listed is None and not report.eligible
        assert len(server.requests) == 2
    with model_server(catalog=(403, "listing not allowed")) as server:
        report = probe_model_endpoint(server.url, None, "A")
        assert report.catalog.reason == "permission_denied"
        assert report.listed is None and report.eligible
    with model_server(catalog=(429, "rate limited")) as server:
        report = probe_model_endpoint(server.url, None, "A")
        assert report.catalog.reason == "rate_limited" and not report.eligible
        assert len(server.requests) == 1


def test_exact_model_discovery_never_substitutes_default_and_never_sends_unbound_credentials(tmp_path):
    config = tmp_path / "endpoints.json"
    wrong_catalog = (200, {"data": [{"id": "B"}]})
    wrong_reply = {"A": (404, {"error": "model 'A' not found"})}
    with model_server(catalog=wrong_catalog, special=wrong_reply) as wrong, model_server() as exact:
        pools = [wrong.url, exact.url]
        config.write_text(json.dumps({"on_premises_end_points": pools}), encoding="utf-8")
        wrong_url_count = len(wrong.requests)
        with pytest.raises(ValueError, match="REQUESTED_MODEL_ENDPOINT_UNAVAILABLE"):
            select_model({"model_name": "A", "api_key": "fixture-unbound-value"}, config)
        assert wrong_url_count == len(wrong.requests)
        assert select_model({"model_name": "A"}, config) == {"base_url": exact.url, "model_name": "A"}
        assert [model for method, _, model, _ in wrong.requests if method == "POST"] == ["A"]
        assert all(path.endswith(("/models", "/chat/completions")) for _, path, _, _ in wrong.requests)
        with pytest.raises(ValueError, match="REQUESTED_MODEL_ENDPOINT_UNAVAILABLE"):
            select_model({"model_name": "absent"}, config)


def test_txt_dispatch_respects_exact_preset_and_separates_gui_observation(tmp_path, monkeypatch, capsys):
    with model_server() as server:
        settings = {
            name: {"base_url": server.url, "model_name": name, "num_ctx": 128, "n_process": 1,
                   "api_key": "fixture-bearer-value"}
            for name in ("A", "B")
        }
        monkeypatch.setattr(job_config, "modelSetting", filter_available_models(settings, verbose=True))
        with pytest.raises(ValueError, match="找不到模型設定"):
            job_config.initialize_config(str(tmp_path), model_spec_name="B")
        monkeypatch.setattr("builtins.input", lambda _question: "1")
        assert job_config.set_model_spec() == "A"
        assert "清單已列出，推論未驗證" in capsys.readouterr().out

        task = "E2E_SUMMARY"
        ctx = job_config.initialize_config(str(tmp_path), mode="txt", channel="fixture",
                                           model_spec_name="A", task_name=task)
        source = tmp_path / "source" / "example.txt"
        source.parent.mkdir()
        source.write_text("fixture confidential document content", encoding="utf-8")
        ctx.llm_source_dir = str(source.parent)
        for name, subdir in (("llm_source_backup_dir", "backup"), ("prompt_dir", "prompts"),
                             ("llm_source_finished_dir", "finished"), ("temp_txt_finished_dir", "finished")):
            path = tmp_path / subdir
            path.mkdir(exist_ok=True)
            setattr(ctx, name, str(path))
        ctx.reduction = {"enabled": False, "profile": "concat_text"}
        ctx.mp_for_all_call = True
        ctx.mp_debug = False
        attach_execution_budget(ctx)

        monkeypatch.setattr(handle_txt_file, "countdown_pause", lambda _seconds: None)
        monkeypatch.setattr(handle_txt_file, "showTemplate", lambda **_kwargs: None)
        output = handle_txt_file.handle_single_input_file(
            str(source), ctx=ctx, adjust=True, pause_seconds=0,
        )
        assert Path(output).read_text(encoding="utf-8").strip() == "A replied"
        posted = [(model, prompt) for method, _, model, prompt in server.requests if method == "POST"]
        assert posted[0] == ("B", "ping") and len(posted) > 1
        assert all(model == "A" and prompt != "ping" for model, prompt in posted[1:])

        # Exercise the same actual Worker audit used by the document monitor.
        # Its audit projection can show A, while the probe alone cannot create a GUI row.
        item_dir = tmp_path / "visual-evidence"
        item_dir.mkdir()
        prompt = item_dir / "diagnostic.txt"
        prompt.write_text("fixture confidential document content", encoding="utf-8")
        audit = tmp_path / "llm_call_audit_fixture.csv"
        assert not audit.exists()
        result = pipeline.PromptAPIPipeline(
            task="plain task", promptFile=str(prompt), model_spec={**ctx.model_spec, "llm_max_retries": 0},
            PGMSubDir=str(tmp_path), audit_path=str(audit), audit_run_id="fixture",
        ).proc()
        assert result["ok"]
        evidence = observed_model_endpoint_pairs(
            audit, {"real": str(item_dir), "probe-only": str(tmp_path / "probe")},
        )
        assert evidence["real"]["latest"].startswith("A · 127.0.0.1:")
        assert evidence["probe-only"]["latest"] == ""
    logs = capsys.readouterr().out
    assert '"phase": "inference"' in logs and '"http_status": 201' in logs
    for private in ("fixture-bearer-value", "private-prefix", "fixture confidential document content"):
        assert private not in "\n".join(line for line in logs.splitlines() if "[ModelEndpoint]" in line)


def test_real_worker_404_and_catalog_probe_have_distinct_diagnostic_phases(tmp_path, capsys):
    with model_server(special={"A": (404, {"error": "private provider echo"})}) as server:
        assert diagnose(["--base-url", server.url, "--model", "A"]) == 0
        assert len(server.requests) == 1
        assert diagnose(["--base-url", server.url, "--model", "A", "--chat"]) == 1
        audit = tmp_path / "llm_call_audit_fixture.csv"
        worker = pipeline.PromptAPIPipeline(
            task="plain task", content="fixture confidential document content",
            model_spec={"base_url": server.url, "model_name": "A", "llm_max_retries": 0,
                        "api_key": "fixture-bearer-value"},
            PGMSubDir=str(tmp_path), audit_path=str(audit), audit_run_id="fixture",
        )
        result = worker.proc()
        assert not result["ok"] and "route or resource not found (HTTP 404)" in result["error"]
        assert "private provider echo" not in audit.read_text(encoding="utf-8")
        assert "fixture confidential document content" not in audit.read_text(encoding="utf-8")
        assert [(model, prompt) for method, _, model, prompt in server.requests if method == "POST"] == [
            ("A", "ping"), ("A", "fixture confidential document content"),
        ]
    logs = capsys.readouterr().out
    assert '"phase": "completion_probe"' in logs and '"phase": "inference"' in logs
    for private in ("fixture-bearer-value", "private-prefix", "private provider echo",
                    "fixture confidential document content"):
        assert private not in logs
