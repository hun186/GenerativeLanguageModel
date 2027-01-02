"""Real GLM CLI, Worker, SDK and writeback with a private central singleton."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
from threading import Event
import time

import pytest

from .test_endpoint_capacity_multiprocess_e2e import (
    _finish, _read_results, _run_cli, _start_job, _wait_for,
)
from czjLLM.job_manager.central_service import query_service_snapshot


pytestmark = [pytest.mark.e2e, pytest.mark.skipif(sys.platform != "linux", reason="Linux singleton")]
MODULE = "tests.e2e.test_central_monitor_cli_e2e"


@pytest.fixture(name="tmp_path")
def short_root(tmp_path_factory):
    return tmp_path_factory.mktemp("c")


def _port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _control(root, *args, expected=0):
    result = subprocess.run([sys.executable, "-m", MODULE, "control", str(root), *map(str, args)],
                            capture_output=True, encoding="utf-8", timeout=20)
    assert result.returncode == expected, (result.stdout, result.stderr)
    return result.stdout


def _daemon_pid(root):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
        sock.connect(str(root / "r" / "central-service.sock"))
        pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        assert uid == os.geteuid() and pid > 1
        return pid


def _stop_daemon(root):
    try:
        os.kill(_daemon_pid(root), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


def _start(stack, job, shared, model, key):
    return _start_job(stack, job, shared, model, key, runner=MODULE)


def _ack(root, child, key):
    ctx = _finish(root, child)
    assert ctx["status"] == "completed" and ctx["progress"]["completed"] == 1
    assert _read_results(root) == {key: f"RESULT::{key}"}


def test_two_main_programs_bootstrap_reuse_and_recover(tmp_path, fake_openai):
    root = tmp_path
    port = _port()
    settings = root / ".glm-central.env"
    (root / ".env.local").write_text("UNRELATED_CONFIG=fixture-only\n", encoding="utf-8")
    assert "預覽" in _control(root, "setup", "local", "--port", port)
    assert not settings.exists()
    _control(root, "setup", "local", "--port", port, "--apply")
    assert settings.stat().st_mode & 0o077 == 0
    assert (root / ".env.local").read_text() == "UNRELATED_CONFIG=fixture-only\n"
    assert not (root / "r").exists()
    before = json.loads(_control(root, "status", "--json", expected=3))
    assert before["status"] == "registry_unavailable" and before["sources"]["GLM_UI_MODE"] == "setup"
    release = Event()

    def respond(prompt):
        release.wait(25)
        return None

    fake_openai.response_for_prompt = respond
    one, two, three = root / "a", root / "b", root / "d"
    with ExitStack() as stack:
        stack.callback(_stop_daemon, root)
        first = _start(stack, one, root, fake_openai, "first")
        stack.callback(release.set)
        _wait_for(one, lambda: query_service_snapshot(root / "r"), timeout=20)
        pid = _daemon_pid(root)
        second = _start(stack, two, root, fake_openai, "second")
        _wait_for(two, lambda: len((query_service_snapshot(root / "r") or {}).get("runs", [])) == 2)
        report = json.loads(_control(root, "doctor", "--json"))
        assert report["url"] == f"http://127.0.0.1:{port}/"
        assert report["listener"] == "verified" and report["configuration"] == "matched"
        run_id = query_service_snapshot(root / "r")["runs"][0]["run_id"]
        redacted = json.loads(_control(root, "doctor", "--json", "--run-id", run_id, "--redact-address"))
        assert redacted["registration"] == "confirmed"
        assert set(redacted).isdisjoint(("url", "host", "bind", "port"))
        assert _daemon_pid(root) == pid
        for job in (one, two):
            _wait_for(job, lambda: "本機已驗證 Web listener" in (job / "cli.log").read_text(errors="replace"))
        assert "已送出啟動請求" in (one / "cli.log").read_text(errors="replace")
        assert "已連上既有中央服務" in (two / "cli.log").read_text(errors="replace")
        release.set()
        _ack(one, first, "first")
        _ack(two, second, "second")
        _stop_daemon(root)
        _wait_for(one, lambda: query_service_snapshot(root / "r") is None)
        _ack(three, _start(stack, three, root, fake_openai, "third"), "third")
        assert _daemon_pid(root) != pid
    _control(root, "setup", "off", "--apply")
    assert json.loads(_control(root, "status", "--json"))["status"] == "disabled"


def test_setup_preserves_explicit_override_and_reports_source(tmp_path):
    root = tmp_path
    private = root / ".env.local"
    saved = "GLM_UI_MODE=off\nUNRELATED_CONFIG=fixture-only\n"
    private.write_text(saved, encoding="utf-8")
    _control(root, "setup", "local", "--apply", expected=2)
    assert not (root / ".glm-central.env").exists()
    assert private.read_text(encoding="utf-8") == saved
    report = _control(root, "status", "--json")
    assert json.loads(report)["sources"]["GLM_UI_MODE"] == "local"
    assert "fixture-only" not in report and "UNRELATED_CONFIG" not in report


@pytest.mark.parametrize("scenario", ["disabled", "invalid", "port", "bind", "mismatch", "bad_ca"])
def test_central_failures_preserve_cli_writeback(tmp_path, fake_openai, scenario):
    root, job = tmp_path, tmp_path / "j"
    port = _port()
    with ExitStack() as stack:
        stack.callback(_stop_daemon, root)
        expected = None
        if scenario == "disabled":
            expected = "disabled"
        elif scenario == "invalid":
            (root / ".env.local").write_text("GLM_UI_MODE=central\nGLM_WEB_PORT=bad\n")
            expected = "invalid_configuration"
        elif scenario in ("bind", "bad_ca"):
            pki = root / "pki"
            (root / ".env.local").write_text(
                f"GLM_UI_MODE=central\nGLM_WEB_REMOTE=lan\nGLM_WEB_HOST=192.168.254.254\n"
                f"GLM_WEB_BIND={'192.168.254.254' if scenario == 'bind' else '127.0.0.1'}\n"
                f"GLM_WEB_PORT={port}\nGLM_CENTRAL_LAN_PKI_DIR={pki}\n")
            expected = "namespace_bind_unavailable" if scenario == "bind" else "registry_unavailable"
            if scenario == "bad_ca":
                (pki / "identity-v1").mkdir(parents=True)
                (pki / "identity-v1" / "ca.pem").write_text("invalid fixture certificate\n")
        else:
            _control(root, "setup", "local", "--port", port, "--apply")
            if scenario == "port":
                occupied = stack.enter_context(socket.socket())
                occupied.bind(("127.0.0.1", port))
                occupied.listen()
                expected = "port_conflict"
            else:
                prior = root / "p"
                _ack(prior, _start(stack, prior, root, fake_openai, "prior"), "prior")
                same_daemon = _daemon_pid(root)
                _control(root, "setup", "local", "--port", _port(), "--apply")
                expected = "configuration_mismatch"
        _ack(job, _start(stack, job, root, fake_openai, "fallback"), "fallback")
        report = json.loads(_control(root, "doctor", "--json", expected=0 if scenario == "disabled" else 3))
        assert report["status"] == expected
        assert report["url"] is None
        if scenario == "mismatch":
            assert _daemon_pid(root) == same_daemon
            assert len(query_service_snapshot(root / "r")["runs"]) == 1


def test_approved_lan_cli_starts_trusted_local_https(tmp_path, fake_openai):
    root, job = tmp_path, tmp_path / "j"
    published = os.environ.get("GLM_CENTRAL_FIXTURE_PUBLISHED_PORT")
    port = int(published) if published else _port()
    bind = "0.0.0.0" if published else "127.0.0.1"
    pki = root / "pki"
    (root / ".env.local").write_text(f"GLM_CENTRAL_LAN_PKI_DIR={pki}\n")
    _control(root, "setup", "lan", "--port", port, "--topology", "bridge",
             "--host", "192.168.254.254", "--bind", bind, "--confirm-port-mapping", "--apply")
    release = Event()
    fake_openai.response_for_prompt = lambda prompt: None if release.wait(25) else "expired"
    with ExitStack() as stack:
        stack.callback(_stop_daemon, root)
        child = _start(stack, job, root, fake_openai, "lan")
        stack.callback(release.set)
        _wait_for(job, lambda: query_service_snapshot(root / "r"))
        report = json.loads(_control(root, "doctor", "--json"))
        assert report["url"] == f"https://192.168.254.254:{port}/"
        assert report["bind"] == bind and report["remote_reachability"] == "unverified"
        if published:
            exchange = Path(os.environ["GLM_CENTRAL_FIXTURE_EXCHANGE"])
            (exchange / "ca.pem").write_bytes((pki / "identity-v1" / "ca.pem").read_bytes())
            (exchange / "ready").touch()
            _wait_for(job, lambda: (exchange / "probe-ok").exists(), timeout=20)
        release.set()
        _ack(job, child, "lan")


def _isolate(patch, root):
    from czjLLM.job_manager import central_runtime_monitor, central_startup_status
    from czjLLM.utilities import env_overrides

    for key in tuple(os.environ):
        if key.startswith(("GLM_UI_", "GLM_WEB_", "GLM_CENTRAL_")) or key == "CZJLLM_ENV":
            patch.delenv(key, raising=False)
    patch.setattr(central_runtime_monitor, "runtime_directory", lambda: root / "r")
    patch.setattr(central_startup_status, "runtime_directory", lambda: root / "r")
    load = env_overrides.load_czjllm_env_files_once
    patch.setattr(env_overrides, "load_czjllm_env_files_once", lambda **_: load(str(root)))


if __name__ == "__main__":
    if sys.argv[1] == "control":
        from czjLLM.cli_tools import central_monitor

        control_root = Path(sys.argv[2])
        with pytest.MonkeyPatch.context() as isolated:
            _isolate(isolated, control_root)
            isolated.setattr(central_monitor, "PROJECT", control_root)
            isolated.setattr(central_monitor, "runtime_directory", lambda: control_root / "r")
            raise SystemExit(central_monitor.main(sys.argv[3:]))
    _run_cli(*sys.argv[1:], configure=_isolate)
