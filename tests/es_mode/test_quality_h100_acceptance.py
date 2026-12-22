"""Operator preflight is scoped and confidence never substitutes for ES ACK."""
import json
import secrets
import ssl

import httpx
import pytest
import yaml

from czjLLM.cli_tools import quality_h100_acceptance as acceptance
from czjLLM.model_configs import model_probe_utils as probes


@pytest.fixture
def isolated_profile(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    key = tmp_path / "private" / "key"
    key.parent.mkdir(mode=0o700)
    key.write_text(secrets.token_hex(32), encoding="ascii")
    key.chmod(0o600)
    cfg = {
        "revision": "a" * 40, "es_url": "https://es.fixture.invalid:9200",
        "es_index": "czjllm-e2e-fixture", "es_cluster_uuid": "isolated-cluster",
        "es_index_uuid": "isolated-index", "es_ca_file": "es-ca.pem",
        "model_url": "https://h100.fixture.invalid/v1", "model_name": "fixture-model",
        "model_ca_file": "model-ca.pem", "key_file": "private/key",
        "ledger_file": "private/managed.db",
    }
    profile.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(acceptance, "_command", lambda args, **kw: (
        cfg["revision"] if args[:2] == ["git", "rev-parse"] else
        "" if args[:2] == ["git", "status"] else "NVIDIA H100 PCIe, 550.54.15"
    ))
    monkeypatch.setattr(
        acceptance.ssl, "create_default_context",
        lambda **kw: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
    )
    monkeypatch.setenv("GLM_H100_ES_READ_USER", "fixture-reader")
    monkeypatch.setenv("GLM_H100_ES_READ_PASSWORD", "fixture-private-not-for-output")
    monkeypatch.setenv("GLM_H100_MODEL_BEARER", "fixture-model-auth-value")
    return profile, cfg, key.parent / "managed.db"


@pytest.fixture
def endpoints(monkeypatch, isolated_profile):
    _, cfg, _ = isolated_profile
    calls = []
    settings = {"cluster": cfg["es_cluster_uuid"], "index": cfg["es_index_uuid"], "listed": True}

    def respond(request):
        calls.append((request.method, request.url.host, request.url.path))
        if request.url.host == "es.fixture.invalid":
            assert request.method == "GET"
            assert request.headers["Authorization"].startswith("Basic ")
            if request.url.path == "/":
                return httpx.Response(200, json={"cluster_uuid": settings["cluster"],
                                                 "version": {"number": "7.17.0"}})
            assert request.url.path == "/czjllm-e2e-fixture/_settings/index.uuid"
            assert request.url.params["flat_settings"] == "true"
            return httpx.Response(200, json={cfg["es_index"]: {"settings": {"index.uuid": settings["index"]}}})
        assert request.url.host == "h100.fixture.invalid"
        assert request.headers["Authorization"] == "Bearer fixture-model-auth-value"
        if request.method == "GET":
            assert request.url.path == "/v1/models"
            return httpx.Response(200, json={"data": [{"id": cfg["model_name"]}] if settings["listed"] else []})
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content) == {
            "model": cfg["model_name"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1,
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": "fixture"}}]})

    real_client = httpx.Client

    def client(**kwargs):
        context = kwargs.pop("verify")
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return real_client(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(acceptance.httpx, "Client", client)
    return calls, settings


def test_one_entry_prepares_private_ledger_with_strict_read_only_es(
    isolated_profile, endpoints, capsys,
):
    profile, _, ledger = isolated_profile
    calls, _ = endpoints
    assert acceptance.main([str(profile), "--prepare-ledger", "--chat"]) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["h100_local_count"] == 1
    assert result["h100_drivers"] == ["550.54.15"]
    assert result["es_identity"] == "strict_tls_pin_match"
    assert result["completion"] == {"reason": "completion_validated", "http_status": 200}
    assert result["ledger_counts"] == {"review": 0, "send_uncertain": 0, "incomplete": 0, "failures": 0}
    assert result["isolated_writeback_ack"] == result["gpu_to_endpoint_binding"] == "not_verified"
    assert result["manual_release_authority"] == "blocked"
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET", "POST"]
    for value in ("fixture-private", "es.fixture.invalid", "fixture-model-auth-value", str(profile)):
        assert value not in raw
    previous = ledger.read_bytes()
    calls.clear()
    assert acceptance.main([str(profile)]) == 0
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET"]
    assert ledger.read_bytes() == previous


@pytest.mark.parametrize(("field", "value", "reason", "checks"), [
    ("es_index", "news_test", "isolated_index_required", 0),
    ("es_url", "http://es.fixture.invalid", "strict_https_required", 0),
    ("cluster", "mismatched-cluster", "es_cluster_mismatch", 1),
    ("index", "mismatched-index", "es_index_mismatch", 2),
])
def test_refusal_precedes_any_model_or_ledger_action(
    isolated_profile, endpoints, capsys, field, value, reason, checks,
):
    profile, cfg, ledger = isolated_profile
    calls, settings = endpoints
    if field in settings:
        settings[field] = value
    else:
        profile.write_text(json.dumps(dict(cfg, **{field: value})), encoding="utf-8")
    assert acceptance.main([str(profile), "--prepare-ledger", "--chat"]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "preflight_refused", "reason": reason}
    assert len(calls) == checks and all(method == "GET" and host == "es.fixture.invalid"
                                        for method, host, _ in calls)
    assert not ledger.exists()


def test_catalog_only_never_falls_back_to_a_model_post(isolated_profile, endpoints, capsys):
    profile, _, ledger = isolated_profile
    calls, settings = endpoints
    settings["listed"] = False
    assert acceptance.main([str(profile), "--prepare-ledger"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["completion"]["reason"] == "not_run"
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET"]
    assert not ledger.exists()


def test_model_probe_refuses_tls_context_without_hostname_check(endpoints):
    calls, _ = endpoints
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    report = probes.probe_model_endpoint("https://h100.fixture.invalid/v1", None, "fixture-model",
                                         force_chat=True, ssl_context=context)
    assert report.catalog.reason == "invalid_configuration"
    assert not report.eligible and not calls


def test_dirty_checkout_stops_before_contacting_either_endpoint(
    isolated_profile, endpoints, monkeypatch, capsys,
):
    profile, cfg, ledger = isolated_profile
    calls, _ = endpoints
    monkeypatch.setattr(acceptance, "_command", lambda args, **kw: (
        cfg["revision"] if args[:2] == ["git", "rev-parse"] else " M modified.py"
    ))
    assert acceptance.main([str(profile), "--prepare-ledger", "--chat"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "wrong_or_dirty_checkout"
    assert not calls and not ledger.exists()


@pytest.fixture
def isolated_task(tmp_path, isolated_profile, monkeypatch):
    _, cfg, ledger = isolated_profile
    monkeypatch.chdir(tmp_path)
    connection = tmp_path / "connection.yaml"
    connection.write_text(yaml.safe_dump({
        "hosts": [cfg["es_url"]], "es_index": cfg["es_index"],
        "es_verify_certs": True, "es_ssl_assert_hostname": None, "es_ca_certs": cfg["es_ca_file"],
    }), encoding="utf-8")
    task = tmp_path / "task.yaml"
    settings = {
        "mode": "es", "es_config_file": connection.name,
        "model_spec": "runtime-preset-label",
        "quality_retry": {"enabled": False, "ledger_file": cfg["ledger_file"], "key_file": cfg["key_file"]},
        "h100_acceptance": {
            "revision": cfg["revision"], "es_cluster_uuid": cfg["es_cluster_uuid"],
            "es_index_uuid": cfg["es_index_uuid"],
            "model": {"base_url": cfg["model_url"], "model_name": cfg["model_name"]},
        },
    }
    task.write_text(yaml.safe_dump(settings), encoding="utf-8")
    return task, settings, connection, ledger


def test_reuses_task_and_connection_without_duplicate_json(isolated_task, endpoints, capsys):
    task, _, _, ledger = isolated_task
    calls, _ = endpoints
    assert acceptance.main(["--config", str(task), "--prepare-ledger"]) == 0
    assert ledger.is_file()
    assert json.loads(capsys.readouterr().out)["completion"]["reason"] == "not_run"
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET"]
    calls.clear()
    assert acceptance.main(["--config", str(task)]) == 0
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET"]


def test_reuses_declarative_python_private_profile(isolated_task, endpoints, monkeypatch, capsys):
    task, settings, connection, ledger = isolated_task
    cfg = yaml.safe_load(connection.read_text(encoding="utf-8"))
    private = connection.with_suffix(".py")
    private.write_text(
        "import os\nes_host = os.environ['FIXTURE_H100_ES_URL']\n"
        f"es_index = {cfg['es_index']!r}\nes_ca_certs = {cfg['es_ca_certs']!r}\n"
        "es_ssl_assert_hostname = None\nes_pass = os.environ['IGNORED_RUNTIME_CREDENTIAL']\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FIXTURE_H100_ES_URL", cfg["hosts"][0])
    settings["es_config_file"] = private.name
    task.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert acceptance.main(["--config", str(task), "--prepare-ledger", "--chat"]) == 0
    assert ledger.is_file()
    assert json.loads(capsys.readouterr().out)["completion"]["reason"] == "completion_validated"


@pytest.mark.parametrize(("failure", "reason"), [
    ("missing_pins", "isolated_approval_required"),
    ("different_target", "isolated_index_required"),
    ("wrong_tls", "strict_https_required"),
    ("dynamic_python", "static_task_profile_unavailable"),
])
def test_task_reuse_refuses_unsafe_or_unverifiable_configuration(
    isolated_task, endpoints, capsys, failure, reason,
):
    task, settings, connection, ledger = isolated_task
    calls, _ = endpoints
    if failure == "missing_pins":
        del settings["h100_acceptance"]["es_index_uuid"]
    elif failure == "different_target":
        with connection.open("a", encoding="utf-8") as output:
            output.write("es_tgt_index: news_test\n")
    elif failure == "wrong_tls":
        cfg = yaml.safe_load(connection.read_text(encoding="utf-8"))
        connection.write_text(yaml.safe_dump(dict(cfg, es_ssl_assert_hostname=False)), encoding="utf-8")
    else:
        connection = connection.with_suffix(".py")
        connection.write_text("raise RuntimeError('fixture profile executed')\n", encoding="utf-8")
        settings["es_config_file"] = connection.name
    task.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert acceptance.main(["--config", str(task), "--prepare-ledger", "--chat"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert not calls and not ledger.exists()


def test_missing_approved_model_preserves_partial_evidence_no_ledger_provision(
    isolated_task, endpoints, capsys,
):
    task, settings, _, ledger = isolated_task
    calls, _ = endpoints
    del settings["h100_acceptance"]["model"]
    task.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert acceptance.main(["--config", str(task), "--prepare-ledger"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["catalog"]["reason"] == "not_configured"
    assert report["status"] == "review_required"
    assert [method for method, _, _ in calls] == ["GET", "GET"]
    assert not ledger.exists()
    calls.clear()
    assert acceptance.main(["--config", str(task), "--chat"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "approved_model_settings_required"
    assert not calls
