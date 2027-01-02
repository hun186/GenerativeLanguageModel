"""Headless portable monitoring projection regressions."""
import pytest

from czjLLM.job_manager.monitoring_core import MAX_COUNT, MonitorEvents, MonitorProjection
from czjLLM.job_manager.win_gui import _GuiEvents


def test_windows_vocabulary_remains_identical():
    assert _GuiEvents is MonitorEvents
    assert _GuiEvents.INC_SCHED == "inc_sched"
    assert _GuiEvents.RECOVERY_METER == "recovery_meter"


def test_observed_counters_and_elapsed_are_not_sink_readback():
    now = [10]
    monitor = MonitorProjection(12, clock=lambda: now[0])
    assert monitor.apply(MonitorEvents.INC_SCHED, 5)
    assert monitor.apply(MonitorEvents.INC_DONE, 3)
    assert monitor.apply(MonitorEvents.SET_TOTAL, 15)
    now[0] = 25
    view = monitor.snapshot()
    assert (view["scheduled"], view["completed"], view["total"]) == (5, 3, 15)
    assert view["elapsed_s"] == 15
    assert view["sink_readback_verified"] is False
    assert monitor.apply(MonitorEvents.CLOSE, None)
    assert not monitor.apply(MonitorEvents.INC_DONE, 1)
    assert monitor.snapshot()["completed"] == 3


@pytest.mark.parametrize("value", [True, -1, "5", 2.5, MAX_COUNT + 1])
def test_invalid_counters_are_rejected_atomically(value):
    monitor = MonitorProjection(10)
    assert not monitor.apply(MonitorEvents.INC_SCHED, value)
    assert monitor.snapshot()["scheduled"] == 0
    assert monitor.snapshot()["rejected_events"] == 1


def test_private_events_and_overflow_do_not_leak():
    monitor = MonitorProjection(10)
    for event in (MonitorEvents.LOG, MonitorEvents.AUDIT_PATH,
                  MonitorEvents.QUALITY_PATH, MonitorEvents.RECOVERY_METER,
                  MonitorEvents.RECHECK, MonitorEvents.REDUCTION, "unknown"):
        assert not monitor.apply(event, "PRIVATE_PAYLOAD")
    assert monitor.apply(MonitorEvents.INC_DONE, MAX_COUNT)
    assert not monitor.apply(MonitorEvents.INC_DONE, 1)
    view = monitor.snapshot()
    assert view["completed"] == MAX_COUNT
    assert "PRIVATE_PAYLOAD" not in repr(view)


def test_central_registry_multiple_runs_and_idle_after_last_terminal():
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    now = [0]
    registry = RunRegistry(clock=lambda: now[0], idle_timeout=120)
    a, b, gen_a, gen_b = ("1" * 32, "2" * 32, "a" * 32, "b" * 32)
    assert registry.publish(a, gen_a, RunObservation(0, 10, 0, 0), register=True) == "accepted"
    now[0] = 5
    assert registry.publish(b, gen_b, RunObservation(0, 20, 0, 0), register=True) == "accepted"
    assert registry.publish(a, gen_a, RunObservation(1, 10, 10, 10, "completed")) == "accepted"
    now[0] = 10
    assert registry.snapshot()["counts"]["running"] == 1
    assert not registry.shutdown_eligible()
    assert registry.publish(b, gen_b, RunObservation(1, 20, 3, 1, "failed")) == "accepted"
    now[0] = 129
    assert not registry.shutdown_eligible()
    now[0] = 130
    assert registry.shutdown_eligible()
    assert gen_a not in str(registry.snapshot())
    assert registry.snapshot()["runs"][0]["sink_readback_verified"] is False


def test_central_registry_lost_contact_replay_and_reconnect():
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    now = [0]
    registry = RunRegistry(clock=lambda: now[0], heartbeat_timeout=20, idle_timeout=30)
    run, gen = "1" * 32, "a" * 32
    observation = RunObservation(0, 10, 5, 2)
    assert registry.publish(run, gen, observation) == "not_registered"
    assert registry.publish(run, gen, observation, register=True) == "accepted"
    now[0] = 19
    assert registry.publish(run, gen, observation, register=True) == "duplicate"
    now[0] = 21
    assert registry.snapshot()["counts"]["lost_contact"] == 1
    now[0] = 1000
    assert not registry.shutdown_eligible()
    assert registry.publish(run, "b" * 32, RunObservation(1, 10, 6, 3)) == "identity_conflict"
    assert registry.publish(run, gen, RunObservation(1, 10, 4, 2)) == "counter_regression"
    assert registry.publish(run, gen, RunObservation(1, 10, 6, 3), register=True) == "accepted"
    assert registry.snapshot()["counts"]["running"] == 1
    assert registry.publish(run, gen, RunObservation(2, 10, 6, 3, "cancelled")) == "accepted"
    assert registry.publish(run, gen, RunObservation(3, 10, 7, 4)) == "terminal"
    restarted = RunRegistry(clock=lambda: now[0])
    assert restarted.publish(run, gen, RunObservation(2, 10, 6, 3, "cancelled"), register=True) == "accepted"
    assert restarted.snapshot()["counts"]["cancelled"] == 1


def test_central_registry_capacity_and_concurrent_registration():
    from concurrent.futures import ThreadPoolExecutor
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    import pytest
    registry = RunRegistry(max_runs=4, idle_timeout=0)
    def register(i):
        return registry.publish(format(i + 1, "032x"), "a" * 32,
                                RunObservation(0, 1, 0, 0), register=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(register, range(12)))
    assert results.count("accepted") == 4
    assert results.count("capacity_exceeded") == 8
    assert len(registry.snapshot()["runs"]) == 4
    assert not registry.shutdown_eligible()
    with pytest.raises(ValueError):
        RunObservation(True, 1, 0, 0)
    with pytest.raises(ValueError):
        registry.publish("private/path", "a" * 32, RunObservation(0, 1, 0, 0), register=True)


def test_central_singleton_real_cross_process_crash_recovery(tmp_path):
    import sys
    import subprocess
    import os
    import select
    from czjLLM.job_manager.central_singleton import SingletonLease, LOCK_NAME
    if sys.platform != "linux":
        pytest.skip("Linux flock and runtime permissions")
    runtime = tmp_path / "runtime"
    child = subprocess.Popen(
        [sys.executable, "-u", "-c",
         "import sys,time; from czjLLM.job_manager.central_singleton import SingletonLease; "
         "lease=SingletonLease.try_acquire(sys.argv[1]); "
         "print('owned' if lease else 'busy',flush=True); time.sleep(60)", str(runtime)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([child.stdout], [], [], 10)[0], "child did not report readiness"
        assert child.stdout.readline().strip() == "owned"
        inode = (runtime / LOCK_NAME).stat().st_ino
        assert SingletonLease.try_acquire(runtime) is None
    finally:
        child.kill()
        child.communicate(timeout=10)
    with SingletonLease.try_acquire(runtime):
        assert SingletonLease.try_acquire(runtime) is None
        assert (runtime / LOCK_NAME).stat().st_ino == inode
        assert (runtime / LOCK_NAME).stat().st_mode & 0o077 == 0
    assert (runtime / LOCK_NAME).exists()
    lease = SingletonLease.try_acquire(runtime)
    assert lease is not None
    lease.close()
    lease.close()


def test_central_singleton_rejects_unsafe_runtime_and_lock_paths(tmp_path):
    import sys
    import os
    from czjLLM.job_manager.central_singleton import SingletonLease, SingletonUnavailable, LOCK_NAME
    if sys.platform != "linux":
        pytest.skip("Linux filesystem permissions")
    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    directory.chmod(0o755)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(directory)
    directory.chmod(0o700)
    target = tmp_path / "target"
    target.write_text("untouched", encoding="utf-8")
    link = directory / LOCK_NAME
    link.symlink_to(target)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(directory)
    assert target.read_text(encoding="utf-8") == "untouched"
    link.unlink()
    os.mkfifo(link, 0o600)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(directory)
    link.unlink()
    link.write_text("", encoding="utf-8")
    link.chmod(0o644)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(directory)
    link.chmod(0o600)
    os.link(link, tmp_path / "hardlink")
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(directory)
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire(alias)
    with pytest.raises(SingletonUnavailable):
        SingletonLease.try_acquire("relative")


def test_central_singleton_simultaneous_contenders(tmp_path):
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from czjLLM.job_manager.central_singleton import SingletonLease
    if sys.platform != "linux":
        pytest.skip("Linux flock")
    directory = tmp_path / "runtime"
    with ThreadPoolExecutor(max_workers=12) as pool:
        leases = list(pool.map(lambda _: SingletonLease.try_acquire(directory), range(24)))
    acquired = [lease for lease in leases if lease is not None]
    try:
        assert len(acquired) == 1
    finally:
        for lease in acquired:
            lease.close()


def test_central_detached_candidate_survives_launcher_exit(tmp_path):
    import sys
    import subprocess
    import time
    from czjLLM.job_manager.central_daemon_candidate import probe_ready, SOCKET_NAME
    if sys.platform != "linux":
        pytest.skip("Linux private Unix socket and flock")
    # Short path: AF_UNIX has a platform limit, pytest paths can be long.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix="glm-central-") as root:
        runtime = Path(root) / "run"
        script = ("import sys; from czjLLM.job_manager.central_daemon_candidate "
                  "import ensure_candidate; "
                  "raise SystemExit(0 if ensure_candidate(sys.argv[1],idle_timeout=3) else 1)")
        result = subprocess.run([sys.executable, "-c", script, str(runtime)], timeout=12)
        assert result.returncode == 0
        assert probe_ready(runtime)
        inode = (runtime / SOCKET_NAME).stat().st_ino
        second = subprocess.run([sys.executable, "-c", script, str(runtime)], timeout=12)
        assert second.returncode == 0
        assert (runtime / SOCKET_NAME).stat().st_ino == inode
        deadline = time.monotonic() + 8
        while (runtime / SOCKET_NAME).exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not (runtime / SOCKET_NAME).exists()
        assert not probe_ready(runtime)


def test_central_candidate_does_not_replace_unrelated_file(tmp_path):
    import sys
    from czjLLM.job_manager.central_daemon_candidate import run_candidate, SOCKET_NAME
    if sys.platform != "linux":
        pytest.skip("Linux private Unix socket")
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix="glm-central-") as root:
        runtime = Path(root) / "run"
        runtime.mkdir(mode=0o700)
        path = runtime / SOCKET_NAME
        path.write_text("keep", encoding="ascii")
        assert run_candidate(runtime, idle_timeout=1) == 3
        assert path.read_text(encoding="ascii") == "keep"


def test_central_registration_packet_validation_and_no_mutation():
    import json
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_registration_ipc import (
        encode_registration, apply_packet, MAX_PACKET_BYTES)
    registry = RunRegistry()
    run, gen = "1" * 32, "a" * 32
    packet = encode_registration(run, gen, RunObservation(0, 10, 0, 0), register=True)
    data = json.loads(packet)
    invalid = [b"", b"not-json", bytes([255]), b"[" * 2048,
               b"x" * (MAX_PACKET_BYTES + 1),
               packet.replace(b'"schema":1', b'"schema":1,"schema":1')]
    for changed in ({"schema": True}, {"schema": 2}, {"op": "cancel"},
                    {"sequence": True}, {"total": -1}, {"completed": 2**53},
                    {"scheduled": 1.5}, {"state": "lost_contact"},
                    {"generation": "path"}, {"run_id": "unknown"},
                    {"path": "/private/file"}):
        invalid.append(json.dumps({**data, **changed}).encode())
    for item in invalid:
        assert apply_packet(registry, item) == "invalid_request"
    assert registry.snapshot()["runs"] == []
    assert apply_packet(registry, packet) == "accepted"
    assert apply_packet(registry, packet) == "duplicate"
    update = encode_registration(run, gen, RunObservation(1, 10, 2, 1))
    assert apply_packet(registry, update) == "accepted"
    assert registry.snapshot()["runs"][0]["completed"] == 1
    assert gen not in str(registry.snapshot())


def test_central_registration_real_unix_packets_and_truncation():
    import json
    import socket
    import sys
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_registration_ipc import (
        encode_registration, handle_registration, MAX_PACKET_BYTES)
    if sys.platform != "linux":
        pytest.skip("Linux Unix peer credentials")
    registry = RunRegistry()
    run, gen = "1" * 32, "a" * 32
    packet = encode_registration(run, gen, RunObservation(0, 3, 0, 0), register=True)
    def exchange(raw):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with left, right:
            left.settimeout(1)
            left.sendall(raw)
            assert handle_registration(right, registry)
            response = json.loads(left.recv(1024))
            assert response.keys() == {"schema", "status"}
            assert response["schema"] == 1
            return response["status"]
    # A valid packet with excess trailing whitespace is still rejected if
    # the transport truncated the original datagram.
    assert exchange(packet + b" " * MAX_PACKET_BYTES) == "invalid_request"
    assert registry.snapshot()["runs"] == []
    assert exchange(packet) == "accepted"
    assert exchange(packet) == "duplicate"
    assert exchange(encode_registration(run, "b" * 32, RunObservation(1, 3, 1, 0))) == "identity_conflict"
    assert exchange(encode_registration(run, gen, RunObservation(1, 3, 3, 3, "completed"))) == "accepted"
    assert registry.snapshot()["counts"]["completed"] == 1
    # Stream socket is not the accepted transport.
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        assert not handle_registration(right, registry)


def test_central_registry_explicit_interruption_never_inferred():
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    now = [0.]
    registry = RunRegistry(clock=lambda: now[0], heartbeat_timeout=1, idle_timeout=2)
    run, generation = "1" * 32, "a" * 32
    assert registry.publish(run, generation, RunObservation(0, 10, 8, 7),
                            register=True) == "accepted"
    now[0] = 10
    assert registry.snapshot()["counts"]["lost_contact"] == 1
    assert not registry.shutdown_eligible()
    assert registry.publish(run, generation,
                            RunObservation(1, 10, 8, 7, "interrupted")) == "accepted"
    snap = registry.snapshot()
    assert snap["counts"]["interrupted"] == 1
    assert snap["runs"][0]["completed"] == 7
    assert not snap["runs"][0]["sink_readback_verified"]
    now[0] = 12
    assert registry.shutdown_eligible()


def test_central_service_real_process_multiple_runs_and_idle():
    import subprocess
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import probe_service, publish_service, SOCKET_NAME
    if sys.platform != "linux":
        pytest.skip("Linux Unix socket and flock")
    with tempfile.TemporaryDirectory(prefix="glm-svc-") as root:
        runtime = Path(root) / "run"
        cmd = [sys.executable, "-m", "czjLLM.job_manager.central_service",
               str(runtime), "--idle-timeout", "2", "--heartbeat-timeout", "0.2"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 6
            while not probe_service(runtime):
                assert proc.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.02)
            inode = (runtime / SOCKET_NAME).stat().st_ino
            a, b, ga, gb = "1"*32, "2"*32, "a"*32, "b"*32
            def send(run, gen, seq, state, completed, register=False):
                return publish_service(runtime, run, gen,
                    RunObservation(seq, 10, 8, completed, state), register=register)
            assert send(a, ga, 0, "running", 0, True) == "accepted"
            assert send(b, gb, 0, "running", 0, True) == "accepted"
            assert send(a, ga, 1, "completed", 8) == "accepted"
            assert subprocess.run(cmd, timeout=5).returncode == 2
            # B has lost contact for longer than idle timeout. It must hold service.
            time.sleep(2.4)
            assert proc.poll() is None
            assert probe_service(runtime)
            assert (runtime / SOCKET_NAME).stat().st_ino == inode
            assert send(b, gb, 1, "interrupted", 7) == "accepted"
            assert proc.wait(timeout=6) == 0
            assert not (runtime / SOCKET_NAME).exists()
            assert publish_service(runtime, b, gb, RunObservation(2, 10, 8, 7)) is None
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


def test_central_service_preserves_non_socket(tmp_path):
    import sys
    import tempfile
    from pathlib import Path
    from czjLLM.job_manager.central_service import run_service, SOCKET_NAME
    from czjLLM.job_manager.central_singleton import SingletonUnavailable
    if sys.platform != "linux":
        pytest.skip("Linux Unix socket")
    with tempfile.TemporaryDirectory(prefix="glm-svc-") as root:
        runtime = Path(root) / "run"
        runtime.mkdir(mode=0o700)
        path = runtime / SOCKET_NAME
        path.write_text("preserve", encoding="ascii")
        with pytest.raises(SingletonUnavailable):
            run_service(runtime, idle_timeout=1)
        assert path.read_text(encoding="ascii") == "preserve"


def test_central_client_autostarts_actual_service_and_reuses_snapshot():
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import SOCKET_NAME, probe_service
    from czjLLM.job_manager.central_service_client import publish_reconnecting
    if sys.platform != "linux":
        pytest.skip("Linux private Unix service")
    with tempfile.TemporaryDirectory(prefix="glm-cli-") as root:
        runtime = Path(root) / "run"
        run, gen = "1"*32, "a"*32
        obs = RunObservation(8, 20, 12, 9, "interrupted")
        assert publish_reconnecting(runtime, run, gen, obs, idle_timeout=3) == "accepted"
        inode = (runtime / SOCKET_NAME).stat().st_ino
        assert publish_reconnecting(runtime, run, gen, obs, idle_timeout=3) == "duplicate"
        assert publish_reconnecting(runtime, run, "b"*32, obs, idle_timeout=3) == "identity_conflict"
        assert (runtime / SOCKET_NAME).stat().st_ino == inode
        deadline = time.monotonic() + 8
        while (runtime / SOCKET_NAME).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not probe_service(runtime)
        assert not (runtime / SOCKET_NAME).exists()


def test_central_client_reconnects_after_real_service_crash():
    import subprocess
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import probe_service, SOCKET_NAME
    from czjLLM.job_manager.central_service_client import publish_reconnecting
    if sys.platform != "linux":
        pytest.skip("Linux private Unix service")
    with tempfile.TemporaryDirectory(prefix="glm-crash-") as root:
        runtime = Path(root) / "run"
        proc = subprocess.Popen(
            [sys.executable, "-m", "czjLLM.job_manager.central_service", str(runtime)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run, gen = "2"*32, "c"*32
        try:
            deadline = time.monotonic() + 8
            while not probe_service(runtime):
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            assert publish_reconnecting(runtime, run, gen, RunObservation(2, 20, 10, 6)) == "accepted"
        finally:
            proc.kill()
            proc.wait(timeout=5)
        # The stale socket is removed by the new lease owner, not the client.
        assert not probe_service(runtime)
        latest = RunObservation(5, 20, 14, 9, "interrupted")
        assert publish_reconnecting(runtime, run, gen, latest, idle_timeout=3) == "accepted"
        assert publish_reconnecting(runtime, run, gen, latest, idle_timeout=3) == "duplicate"
        assert publish_reconnecting(runtime, run, gen, RunObservation(4, 20, 13, 8)) == "out_of_order"
        deadline = time.monotonic() + 8
        while (runtime / SOCKET_NAME).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not (runtime / SOCKET_NAME).exists()


def test_central_client_rejects_invalid_startup_and_preserves_unsafe_socket():
    import sys
    import tempfile
    from pathlib import Path
    from czjLLM.job_manager.central_service import SOCKET_NAME
    from czjLLM.job_manager.central_service_client import ensure_service
    if sys.platform != "linux":
        pytest.skip("Linux private Unix service")
    with tempfile.TemporaryDirectory(prefix="glm-unsafe-") as root:
        runtime = Path(root) / "run"
        runtime.mkdir(mode=0o700)
        path = runtime / SOCKET_NAME
        path.write_text("keep", encoding="ascii")
        assert not ensure_service(runtime, startup_timeout=float("nan"))
        assert not ensure_service(runtime, startup_timeout=0.5)
        assert path.read_text(encoding="ascii") == "keep"


def test_central_runtime_reporter_real_service_two_runs():
    import sys
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import probe_service, SOCKET_NAME
    from czjLLM.job_manager.central_service_client import publish_reconnecting
    if sys.platform != "linux":
        pytest.skip("Linux private Unix service")
    with tempfile.TemporaryDirectory(prefix="glm-runtime-") as root:
        runtime = Path(root) / "run"
        a = CentralRuntimeMonitor(runtime, interval=0.05, idle_timeout=3)
        b = CentralRuntimeMonitor(runtime, interval=0.05, idle_timeout=3)
        sched_a, done_a = SimpleNamespace(total=10, n=3), SimpleNamespace(n=1)
        sched_b, done_b = SimpleNamespace(total=20, n=7), SimpleNamespace(n=2)
        try:
            a.start(sched_a, done_a)
            b.start(sched_b, done_b)
            deadline = time.monotonic() + 10
            while a.last_status != "accepted" or b.last_status != "accepted":
                assert time.monotonic() < deadline
                time.sleep(0.02)
            assert a.run_id != b.run_id and a.generation != b.generation
            inode = (runtime / SOCKET_NAME).stat().st_ino
            sched_a.n, done_a.n = 5, 4
            a.finish("completed")
            assert a.last_status == "accepted"
            final = a.last_observation
            assert (final.total, final.scheduled, final.completed, final.state) == (10, 5, 4, "completed")
            assert publish_reconnecting(runtime, a.run_id, a.generation, final) == "duplicate"
            assert probe_service(runtime)
            assert (runtime / SOCKET_NAME).stat().st_ino == inode
            b.finish("failed")
            assert b.last_status == "accepted"
            assert b.last_observation.state == "failed"
            deadline = time.monotonic() + 8
            while (runtime / SOCKET_NAME).exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not (runtime / SOCKET_NAME).exists()
        finally:
            a.close()
            b.close()


def test_central_runtime_reporter_opt_in_and_nonblocking_unavailable(monkeypatch):
    import sys
    import threading
    from types import SimpleNamespace
    from czjLLM.job_manager import central_runtime_monitor as module
    monkeypatch.setenv("GLM_UI_MODE", "auto")
    assert module.CentralRuntimeMonitor.from_environment() is None
    monkeypatch.setenv("GLM_UI_MODE", "web")
    assert module.CentralRuntimeMonitor.from_environment() is None
    if sys.platform != "linux":
        return
    entered = threading.Event()
    release = threading.Event()
    def unavailable(*args, **kwargs):
        entered.set()
        release.wait(5)
        return None
    monkeypatch.setattr(module, "publish_reconnecting", unavailable)
    reporter = module.CentralRuntimeMonitor("/unused", interval=0.05)
    try:
        reporter.start(SimpleNamespace(total=10, n=3), SimpleNamespace(n=1))
        assert entered.wait(1)
        assert reporter._thread.is_alive()
        # Close is bounded even while transport is unavailable.
        reporter.close()
        assert reporter.last_observation.state == "running"
        assert reporter.last_status is None
    finally:
        release.set()
        reporter.close()
        reporter._thread.join(timeout=2)
    assert not reporter._thread.is_alive()


def test_central_runtime_first_terminal_freezes_observed_counters(monkeypatch):
    import threading
    from types import SimpleNamespace
    from czjLLM.job_manager import central_runtime_monitor as module
    entered, release = threading.Event(), threading.Event()
    observed = []
    def publish(*args, **kwargs):
        obs = args[3]
        observed.append(obs)
        if obs.state == "running":
            entered.set()
            assert release.wait(5)
        return "accepted"
    monkeypatch.setattr(module, "publish_reconnecting", publish)
    reporter = module.CentralRuntimeMonitor("/unused", interval=0.05)
    sched, done = SimpleNamespace(total=20, n=8), SimpleNamespace(n=7)
    try:
        reporter.start(sched, done)
        assert entered.wait(2)
        sched.n, done.n = 9, 8
        finished = threading.Thread(target=reporter.finish, args=("interrupted",))
        finished.start()
        assert reporter._wake.wait(1)
        # Later worker activity must not become the interruption snapshot.
        sched.n, done.n = 12, 11
        release.set()
        finished.join(timeout=3)
        assert not finished.is_alive()
        reporter.finish("completed")
        assert [o.state for o in observed] == ["running", "interrupted"]
        assert (observed[-1].total, observed[-1].scheduled, observed[-1].completed) == (20, 9, 8)
        assert reporter.last_status == "accepted"
    finally:
        release.set()
        reporter.close()


def test_central_runtime_wrapper_preserves_original_keyboard_interrupt(monkeypatch):
    from czjLLM.sql_mode.runtime import orchestrator
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    calls = []
    class Reporter:
        def finish(self, state):
            calls.append(state)
            raise RuntimeError("monitor unavailable")
        def close(self):
            calls.append("close")
    monkeypatch.setattr(CentralRuntimeMonitor, "from_environment", lambda **_: Reporter())
    def interrupted(*args):
        raise KeyboardInterrupt("original")
    monkeypatch.setattr(orchestrator, "_run_pipeline", interrupted)
    with pytest.raises(KeyboardInterrupt, match="original"):
        orchestrator.run_pipeline(object(), [], False)
    assert calls == ["interrupted", "close"]


def test_central_runtime_real_sigint_preserves_other_run():
    import json
    import signal
    import subprocess
    import sys
    import tempfile
    import time
    import textwrap
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import probe_service, publish_service, SOCKET_NAME
    if sys.platform != "linux":
        pytest.skip("Linux Unix service and SIGINT")
    with tempfile.TemporaryDirectory(prefix="glm-int-") as root:
        runtime = Path(root) / "run"
        ready, result = Path(root) / "ready", Path(root) / "result"
        phase = Path(root) / "phase"
        service = subprocess.Popen(
            [sys.executable, "-m", "czjLLM.job_manager.central_service", str(runtime),
             "--idle-timeout", "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child = None
        try:
            deadline = time.monotonic() + 10
            while not probe_service(runtime):
                assert service.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            inode = (runtime / SOCKET_NAME).stat().st_ino
            other, gen = "1"*32, "2"*32
            assert publish_service(runtime, other, gen, RunObservation(0, 20, 3, 1), register=True) == "accepted"
            script = textwrap.dedent("""
                import json, sys, time
                from pathlib import Path
                from types import SimpleNamespace
                from dataclasses import asdict
                Path(sys.argv[4]).write_text('importing', encoding='ascii')
                from czjLLM.sql_mode.runtime import orchestrator
                from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
                Path(sys.argv[4]).write_text('imported', encoding='ascii')
                reporter = CentralRuntimeMonitor(sys.argv[1], interval=0.05)
                CentralRuntimeMonitor.from_environment = staticmethod(lambda **_: reporter)
                def work(ctx, pending, sqlite, sink, central):
                    sched, done = SimpleNamespace(total=20128, n=80), SimpleNamespace(n=71)
                    Path(sys.argv[4]).write_text('registering', encoding='ascii')
                    central.start(sched, done)
                    deadline = time.monotonic() + 10
                    while central.last_status != "accepted":
                        if time.monotonic() >= deadline:
                            raise RuntimeError("registration timeout")
                        time.sleep(0.02)
                    Path(sys.argv[2]).touch()
                    while True:
                        time.sleep(0.1)
                orchestrator._run_pipeline = work
                try:
                    orchestrator.run_pipeline(object(), [], False)
                except KeyboardInterrupt:
                    Path(sys.argv[3]).write_text(json.dumps({
                        "run": reporter.run_id, "generation": reporter.generation,
                        "observation": asdict(reporter.last_observation),
                        "status": reporter.last_status}), encoding="utf-8")
                    raise SystemExit(130)
            """)
            child = subprocess.Popen([sys.executable, "-c", script, str(runtime), str(ready), str(result), str(phase)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 90
            while not ready.exists():
                stage = phase.read_text(encoding='ascii') if phase.exists() else 'starting'
                assert child.poll() is None, f'child exited during {stage}: {child.returncode}'
                assert time.monotonic() < deadline, f'child readiness timeout during {stage}'
                time.sleep(0.05)
            child.send_signal(signal.SIGINT)
            assert child.wait(timeout=10) == 130
            report = json.loads(result.read_text(encoding="utf-8"))
            obs = RunObservation(**report["observation"])
            assert report["status"] == "accepted"
            assert (obs.total, obs.scheduled, obs.completed, obs.state) == (20128, 80, 71, "interrupted")
            assert publish_service(runtime, report["run"], report["generation"], obs) == "duplicate"
            assert publish_service(runtime, other, gen, RunObservation(1, 20, 4, 2)) == "accepted"
            assert (runtime / SOCKET_NAME).stat().st_ino == inode
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            if service.poll() is None:
                service.terminate()
                service.wait(timeout=5)


def test_central_snapshot_read_only_no_idle_refresh_and_strict_schema():
    import json
    import socket
    import sys
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_registration_ipc import handle_registration
    from czjLLM.job_manager.central_snapshot import (
        SNAPSHOT_REQUEST, MAX_SNAPSHOT_BYTES, decode_snapshot, encode_snapshot)
    if sys.platform != "linux":
        pytest.skip("Linux peer credentials")
    now = [0.]
    registry = RunRegistry(clock=lambda: now[0], idle_timeout=10, heartbeat_timeout=2)
    run, gen = "a"*32, "b"*32
    assert registry.publish(run, gen, RunObservation(1, 20, 8, 7), register=True) == "accepted"

    def read():
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with left, right:
            left.settimeout(1)
            left.sendall(SNAPSHOT_REQUEST)
            assert handle_registration(right, registry, allow_snapshot=True)
            packet, _, flags, _ = left.recvmsg(MAX_SNAPSHOT_BYTES)
            assert not flags & socket.MSG_TRUNC
            assert gen.encode() not in packet
            return decode_snapshot(packet)

    assert read()["counts"]["running"] == 1
    now[0] = 3
    assert read()["counts"]["lost_contact"] == 1
    assert read()["runs"][0]["observation_age_seconds"] == 3
    assert not registry.shutdown_eligible()
    assert registry.publish(run, gen, RunObservation(2, 20, 8, 7, "interrupted")) == "accepted"
    now[0] = 9
    snap = read()
    assert snap["counts"]["interrupted"] == 1 and snap["idle_seconds"] == 6
    now[0] = 13
    assert read()["shutdown_eligible"]
    assert registry.shutdown_eligible()
    for invalid in (
        b"", b'{"schema":1,"schema":1}', b"x" * (MAX_SNAPSHOT_BYTES + 1),
        json.dumps({**snap, "capacity": True}).encode(),
        json.dumps({**snap, "counts": {**snap["counts"], "interrupted": 0}}).encode(),
        json.dumps({**snap, "runs": [{**snap["runs"][0], "generation": gen}]}).encode(),
        json.dumps({**snap, "runs": [{**snap["runs"][0], "sink_readback_verified": True}]}).encode(),
        json.dumps({**snap, "runs": [{**snap["runs"][0], "observation_age_seconds": float("nan")}]}).encode(),
    ):
        assert decode_snapshot(invalid) is None
    full = RunRegistry()
    for i in range(256):
        assert full.publish(format(i, "032x"), gen, RunObservation(2**31-1, 2**31-1, 2**31-1, 2**31-1, "completed"), register=True) == "accepted"
    encoded = encode_snapshot(full)
    assert len(encoded) <= MAX_SNAPSHOT_BYTES
    assert len(decode_snapshot(encoded)["runs"]) == 256


def test_central_snapshot_actual_service_read_does_not_start_or_keep_alive():
    import subprocess
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import (
        query_service_snapshot, probe_service, publish_service, SOCKET_NAME)
    if sys.platform != "linux":
        pytest.skip("Linux private Unix service")
    with tempfile.TemporaryDirectory(prefix="glm-read-") as root:
        runtime = Path(root) / "run"
        assert query_service_snapshot(runtime) is None
        assert not runtime.exists()
        proc = subprocess.Popen(
            [sys.executable, "-m", "czjLLM.job_manager.central_service",
             str(runtime), "--idle-timeout", "3"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while not probe_service(runtime):
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            assert query_service_snapshot(runtime)["runs"] == []
            gen = "b"*32
            for i, state in enumerate(("completed", "interrupted")):
                assert publish_service(runtime, format(i, "032x"), gen,
                    RunObservation(2, 20, 8, 7, state), register=True) == "accepted"
            snap = query_service_snapshot(runtime)
            assert snap["counts"]["completed"] == snap["counts"]["interrupted"] == 1
            assert all(row["completed"] == 7 for row in snap["runs"])
            deadline = time.monotonic() + 8
            while proc.poll() is None:
                assert time.monotonic() < deadline, "read polling prolonged service lifetime"
                query_service_snapshot(runtime)
                time.sleep(0.05)
            assert proc.returncode == 0
            assert not (runtime / SOCKET_NAME).exists()
            assert query_service_snapshot(runtime) is None
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

def test_central_dashboard_actual_http_service_and_security():
    import http.client
    import json
    import subprocess
    import sys
    import tempfile
    import threading
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import probe_service, publish_service
    if sys.platform != "linux":
        pytest.skip("Linux local service")
    with tempfile.TemporaryDirectory(prefix="glm-dash-") as root:
        runtime = Path(root) / "run"
        with DashboardServer(runtime, 0) as dashboard:
            assert dashboard.server_address[0] == "127.0.0.1"
            auth = {"Authorization": "Bearer " + dashboard.access}
            thread = threading.Thread(target=dashboard.serve_forever, daemon=True)
            thread.start()
            service = None
            def request(path="/api/runs", headers=None, method="GET"):
                conn = http.client.HTTPConnection("127.0.0.1", dashboard.server_port, timeout=4)
                try:
                    conn.request(method, path, headers=headers or {})
                    reply = conn.getresponse()
                    return reply.status, dict(reply.getheaders()), reply.read()
                finally:
                    conn.close()
            try:
                assert request()[0] == 401
                assert request(headers={"Authorization": "Bearer invalid"})[0] == 401
                assert request(headers={**auth, "Host": "untrusted.invalid"})[0] == 403
                assert request(headers={**auth, "Origin": "http://untrusted.invalid"})[0] == 403
                assert request(headers={**auth, "Sec-Fetch-Site": "cross-site"})[0] == 403
                assert request(headers=auth, method="POST")[0] == 405
                assert request("/api/runs?path=/etc/passwd", auth)[0] == 404
                status, headers, body = request("/", {})
                assert status == 200 and b"GLM Central Monitor" in body
                assert dashboard.access.encode() not in body
                assert headers["Cache-Control"] == "no-store"
                assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
                assert request("/dashboard.js")[0] == 200
                assert request("/dashboard.css")[0] == 200
                status, _, body = request(headers=auth)
                assert status == 503 and json.loads(body) == {"status": "unavailable"}
                assert not runtime.exists()
                service = subprocess.Popen(
                    [sys.executable, "-m", "czjLLM.job_manager.central_service",
                     str(runtime), "--idle-timeout", "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                deadline = time.monotonic() + 10
                while not probe_service(runtime):
                    assert service.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
                gen = "b"*32
                for i, state in enumerate(("running", "interrupted")):
                    assert publish_service(runtime, format(i, "032x"), gen,
                        RunObservation(1, 20, 8, 7, state), register=True) == "accepted"
                deadline = time.monotonic() + 5
                while True:
                    status, _, body = request(headers=auth)
                    if status == 200:
                        data = json.loads(body)
                        if len(data["runs"]) == 2:
                            break
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
                assert data["counts"]["running"] == data["counts"]["interrupted"] == 1
                assert all(row["completed"] == 7 for row in data["runs"])
                assert gen.encode() not in body and dashboard.access.encode() not in body
                service.terminate()
                service.wait(timeout=5)
                deadline = time.monotonic() + 5
                while request(headers=auth)[0] != 503:
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
            finally:
                if service is not None and service.poll() is None:
                    service.terminate()
                    service.wait(timeout=5)
                dashboard.shutdown()
                thread.join(timeout=3)
            assert not thread.is_alive()

def test_managed_central_dashboard_lifetime_and_link():
    import http.client
    import json
    import socket
    import sys
    import tempfile
    import time
    from pathlib import Path
    from urllib.parse import urlsplit
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import (
        query_dashboard_link, query_service_snapshot, publish_service)
    from czjLLM.job_manager.central_service_client import publish_reconnecting
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    with tempfile.TemporaryDirectory(prefix="glm-managed-") as root:
        runtime = Path(root) / "run"
        assert query_dashboard_link(runtime) is None
        assert not runtime.exists()
        a, b, gen = "1"*32, "2"*32, "a"*32
        assert publish_reconnecting(runtime, a, gen, RunObservation(1, 20, 8, 7),
                                   idle_timeout=3, dashboard_port=0) == "accepted"
        link = query_dashboard_link(runtime)
        assert link is not None
        url = urlsplit(link)
        assert url.hostname == "127.0.0.1" and len(url.fragment) == 43
        assert publish_reconnecting(runtime, b, gen, RunObservation(1, 30, 5, 3),
                                   idle_timeout=3, dashboard_port=0) == "accepted"
        assert query_dashboard_link(runtime) == link

        def read():
            conn = http.client.HTTPConnection(url.hostname, url.port, timeout=2)
            try:
                conn.request("GET", "/api/runs", headers={"Authorization": "Bearer " + url.fragment})
                response = conn.getresponse()
                assert response.status == 200
                return json.loads(response.read())
            finally:
                conn.close()

        assert len(read()["runs"]) == 2
        assert publish_service(runtime, a, gen, RunObservation(2, 20, 8, 7, "interrupted")) == "accepted"
        assert publish_service(runtime, b, gen, RunObservation(2, 30, 5, 3, "completed")) == "accepted"
        deadline = time.monotonic() + 8
        with socket.create_connection((url.hostname, url.port), timeout=0.5) as slow:
            slow.sendall(b"GET /")
            while query_service_snapshot(runtime) is not None:
                assert time.monotonic() < deadline
                query_dashboard_link(runtime)
                time.sleep(0.1)
        while query_dashboard_link(runtime) is not None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        while True:
            try:
                conn = socket.create_connection((url.hostname, url.port), timeout=0.2)
                conn.close()
            except OSError:
                break
            assert time.monotonic() < deadline
            time.sleep(0.05)


def test_managed_central_dashboard_port_conflict_is_fail_open():
    import socket
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import query_dashboard_link, query_service_snapshot
    from czjLLM.job_manager.central_service_client import publish_reconnecting
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    with tempfile.TemporaryDirectory(prefix="glm-conflict-") as root, socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        runtime = Path(root) / "run"
        assert publish_reconnecting(runtime, "1"*32, "2"*32,
            RunObservation(1, 5, 2, 1, "completed"), idle_timeout=2,
            dashboard_port=occupied.getsockname()[1]) == "accepted"
        assert query_dashboard_link(runtime) is None
        assert query_service_snapshot(runtime)["counts"]["completed"] == 1
        assert occupied.getsockname()[1] > 0
        deadline = time.monotonic() + 7
        while query_service_snapshot(runtime) is not None:
            assert time.monotonic() < deadline
            time.sleep(0.05)


def test_central_runtime_dashboard_env_fail_open(monkeypatch):
    import sys
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    if sys.platform != "linux":
        pytest.skip("Linux central mode")
    monkeypatch.setenv("GLM_UI_MODE", "central")
    monkeypatch.setenv("GLM_WEB_HOST", "127.0.0.1")
    monkeypatch.setenv("GLM_WEB_PORT", "9011")
    reporter = CentralRuntimeMonitor.from_environment()
    assert reporter is not None and reporter.dashboard_port == 9011
    monkeypatch.setenv("GLM_WEB_PORT", "bad")
    assert CentralRuntimeMonitor.from_environment().dashboard_port is None
    monkeypatch.setenv("GLM_WEB_PORT", "9011")
    monkeypatch.setenv("GLM_WEB_HOST", "0.0.0.0")
    assert CentralRuntimeMonitor.from_environment().dashboard_port is None

def test_central_dashboard_run_detail_isolated_and_unavailable():
    import http.client
    import json
    import sys
    import threading
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    if sys.platform != "linux":
        pytest.skip("Linux local dashboard")
    registry = RunRegistry()
    a, b, gen = "1"*32, "2"*32, "a"*32
    assert registry.publish(a, gen, RunObservation(3, 20, 8, 7, "interrupted"), register=True) == "accepted"
    assert registry.publish(b, gen, RunObservation(9, 70, 41, 22), register=True) == "accepted"
    live = [registry]
    with DashboardServer("/unused", 0,
                         snapshot_provider=lambda: live[0].snapshot() if live[0] is not None else None) as server:
        auth = {"Authorization": "Bearer " + server.access}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def read(path, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("GET", path, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()
        try:
            path = "/api/runs/" + a
            assert read(path)[0] == 401
            assert read(path, {**auth, "Origin": "http://untrusted.invalid"})[0] == 403
            status, body = read(path, auth)
            assert status == 200
            data = json.loads(body)
            assert data.keys() == {"schema", "scope", "run"}
            assert data["schema"] == 1
            assert data["run"]["run_id"] == a
            assert data["run"]["state"] == "interrupted"
            assert data["run"]["completed"] == 7
            assert data["run"]["sink_readback_verified"] is False
            assert b.encode() not in body and gen.encode() not in body
            status, body = read("/api/runs/" + b, auth)
            assert status == 200 and json.loads(body)["run"]["completed"] == 22
            assert read("/api/runs/" + "f"*32, auth) == (404, b'{"status":"not_observed"}')
            for invalid in ("../", a.upper()+"x", a+"?other="+b, a+"/", "%31"*32):
                assert read("/api/runs/"+invalid, auth)[0] == 404
            # Missing snapshot is not the same as a valid snapshot without this ID.
            import time
            live[0] = None
            deadline = time.monotonic() + 4
            while True:
                code, body = read(path, auth)
                if code == 503:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert body == b'{"status":"unavailable"}'
            assert read("/api/runs/" + "f"*32, auth)[0] == 503
        finally:
            server.shutdown()
            thread.join(timeout=3)
        assert not thread.is_alive()


def test_central_dashboard_run_selection_contract():
    from czjLLM.job_manager.central_dashboard_assets import HTML, JS
    assert 'id="run-select"' in HTML and 'id="detail"' in HTML and 'id="back"' in HTML
    assert 'latest.runs.find(row=>row.run_id===selected)' in JS
    assert 'latest=null' in JS and 'detail.replaceChildren()' in JS
    assert 'select.value=selected' in JS
    assert '目前中控未觀察到所選 Run' in JS
    assert 'qualityRequest.abort()' in JS and '/quality' in JS
    assert 'ratio(c.documents_schema_pending,c.documents_decided)' in JS
    assert '不適用（無樣本）' in JS
    assert 'data.sequence!==sequence' in JS
    assert 'data.run_id!==id' in JS and 'diagnosticRequest.abort()' in JS
    assert 'innerHTML' not in JS

def test_central_diagnostics_identity_sequence_and_freshness():
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_diagnostics import (
        DiagnosticObservation, encode_update, decode_update, decode_reply, encode_reply)
    now = [0.]
    reg = RunRegistry(clock=lambda: now[0], heartbeat_timeout=20, idle_timeout=10)
    a, b, gen = "1"*32, "2"*32, "a"*32
    obs = DiagnosticObservation(1, (12, 3, 1, 5, 1), (2, 0, 1))
    assert decode_update(encode_update(a, gen, obs)) == (a, gen, obs)
    assert reg.publish_diagnostic(a, gen, obs) == "not_registered"
    assert reg.publish(a, gen, RunObservation(1, 20, 8, 7), register=True) == "accepted"
    assert reg.publish(b, gen, RunObservation(1, 50, 8, 7), register=True) == "accepted"
    assert reg.diagnostic_snapshot(a)["status"] == "unreported"
    assert reg.publish_diagnostic(a, "b"*32, obs) == "identity_conflict"
    assert reg.publish_diagnostic(a, gen, obs) == "accepted"
    assert reg.diagnostic_snapshot(b)["status"] == "unreported"
    reply = reg.diagnostic_snapshot(a)
    assert decode_reply(encode_reply(reply), a) == reply
    assert decode_reply(encode_reply(reply), b) is None
    assert reply["observation"]["workers"]["count"] == 2
    now[0] = 7
    assert reg.publish_diagnostic(a, gen, obs) == "duplicate"
    assert reg.publish_diagnostic(a, gen, DiagnosticObservation(0)) == "out_of_order"
    now[0] = 8
    assert reg.diagnostic_snapshot(a)["status"] == "stale"
    assert reg.diagnostic_snapshot(a)["observation"] is None
    now[0] = 19
    assert reg.publish_diagnostic(a, gen, DiagnosticObservation(2)) == "accepted"
    assert reg.diagnostic_snapshot(a)["observation"]["documents"] is None
    now[0] = 20
    assert reg.diagnostic_snapshot(a)["status"] == "lost_contact"
    assert reg.snapshot()["counts"]["lost_contact"] == 2
    assert not reg.shutdown_eligible()
    assert reg.publish(a, gen, RunObservation(2, 20, 8, 7, "interrupted")) == "accepted"
    assert reg.publish_diagnostic(a, gen, DiagnosticObservation(3)) == "terminal"
    assert reg.diagnostic_snapshot(a)["status"] == "terminal"
    assert reg.diagnostic_snapshot(a)["observation"] is None
    for invalid in [(True, None, None), (1, (1, 2, 0, 1, 0), None),
                    (1, None, (1, 0, 0)), (1, (5, 1, 0, 2, 1), (2, 0, 2))]:
        with pytest.raises(ValueError):
            DiagnosticObservation(*invalid)


def test_central_diagnostics_real_service_transport():
    import subprocess
    import sys
    import tempfile
    import time
    from pathlib import Path
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
    from czjLLM.job_manager.central_run_registry import RunObservation
    from czjLLM.job_manager.central_service import (
        query_diagnostic, publish_diagnostic, publish_service, probe_service, _exchange)
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    with tempfile.TemporaryDirectory(prefix="glm-diag-") as root:
        runtime = Path(root) / "run"
        a, b, gen = "1"*32, "2"*32, "a"*32
        assert query_diagnostic(runtime, a) is None
        assert not runtime.exists()
        proc = subprocess.Popen(
            [sys.executable, "-m", "czjLLM.job_manager.central_service",
             str(runtime), "--idle-timeout", "0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while not probe_service(runtime):
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            for rid in (a, b):
                assert publish_service(runtime, rid, gen, RunObservation(1, 20, 8, 7), register=True) == "accepted"
            assert publish_diagnostic(runtime, a, gen, DiagnosticObservation(2, (12, 3, 1, 5, 1), (2, 0, 1))) == "accepted"
            assert query_diagnostic(runtime, a)["observation"]["workers"]["count"] == 2
            assert query_diagnostic(runtime, b)["status"] == "unreported"
            assert query_diagnostic(runtime, "f"*32)["status"] == "not_observed"
            assert publish_diagnostic(runtime, b, "b"*32, DiagnosticObservation(1)) == "identity_conflict"
            assert b'invalid_request' in _exchange(runtime, b'diagnostics-update-v1:{"schema":1,"schema":1}')
            assert b'invalid_request' in _exchange(runtime, b'diagnostics-update-v1:' + b'x'*2048)
            assert b'invalid_request' in _exchange(runtime, b'diagnostics-v1:../')
            assert gen not in str(query_diagnostic(runtime, a))
            assert query_diagnostic(runtime, a)["observation"]["sequence"] == 2
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

def test_central_document_reporter_real_meter_worker_and_http(tmp_path):
    import http.client
    import json
    import sys
    import time
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from uuid import uuid4
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import query_dashboard_link, query_diagnostic, query_worker_activity
    from czjLLM.job_manager.worker_dispatch_observation import write_worker_dispatch_observation
    if sys.platform != "linux":
        pytest.skip("Linux local service")
    # Short socket path even on hosted CI with long tmp_path.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix="glm-docs-") as root:
        runtime = Path(root) / "run"
        reporters = []
        for n in (1, 2):
            item = tmp_path / ("PRIVATE_ITEM_" + str(n))
            item.mkdir()
            audit = tmp_path / ("llm_call_audit_20261102-" + str(n) + ".csv")
            audit.write_text("prompt_file,model,base_url,ok,error\n", encoding="utf-8")
            meter = tmp_path / ("meter_" + str(n) + ".json")
            meter.write_text(json.dumps({"rows": {"PRIVATE_ROW": {
                "status": "in_progress", "total": 3, "done": 0, "queue_running": n,
                "item_dir": str(item), "temp_txt": "PRIVATE_NAME"}}}), encoding="utf-8")
            for _ in range(n):
                write_worker_dispatch_observation(
                    audit_path=str(audit), item_dir=str(item), prompt_file=str(item / "chunk.txt"),
                    worker_call_id=uuid4().hex, model_spec={"model_name": "PRIVATE_MODEL",
                    "base_url": "http://127.0.0.1:11434"}, status="calling")
            reporter = CentralRuntimeMonitor(runtime, interval=0.1, idle_timeout=2, dashboard_port=0)
            reporter.configure_documents(meter, audit)
            reporters.append((reporter, meter))
        try:
            for reporter, _ in reporters:
                reporter.start(SimpleNamespace(total=20,n=8), SimpleNamespace(n=7))
            deadline = time.monotonic() + 20
            for n, (reporter, _) in enumerate(reporters, 1):
                while True:
                    data = query_diagnostic(runtime, reporter.run_id)
                    if data and data["status"] == "reported" and data["observation"]["workers"] is not None:
                        break
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
                assert data["observation"]["documents"]["active"] == 1
                assert data["observation"]["workers"]["count"] == n
                while True:
                    activity = query_worker_activity(runtime, reporter.run_id)
                    if activity and activity["status"] == "reported":
                        break
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
                assert len(activity["activity"]["calls"]) == n
                assert activity["activity"]["count"] == n
                assert "PRIVATE" not in str(activity)
            link = urlsplit(query_dashboard_link(runtime))
            def read(rid, authorized=True, endpoint="diagnostics"):
                conn = http.client.HTTPConnection(link.hostname, link.port, timeout=3)
                try:
                    headers = {"Authorization": "Bearer " + link.fragment} if authorized else {}
                    conn.request("GET", "/api/runs/" + rid + "/" + endpoint, headers=headers)
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()
            first, meter = reporters[0]
            assert read(first.run_id, False)[0] == 401
            assert read(first.run_id, False, "worker-activity")[0] == 401
            assert read("f"*32, True, "worker-activity")[0] == 404
            for n, (reporter, _) in enumerate(reporters, 1):
                while True:
                    code, raw = read(reporter.run_id, True, "worker-activity")
                    assert code == 200
                    activity = json.loads(raw)
                    if activity["status"] == "reported":
                        break
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
                assert activity["activity"]["count"] == n
                assert b"PRIVATE" not in raw and reporter.generation.encode() not in raw
            for n, (reporter, _) in enumerate(reporters, 1):
                code, raw = read(reporter.run_id)
                assert code == 200 and json.loads(raw)["observation"]["workers"]["count"] == n
                assert b"PRIVATE" not in raw and reporter.generation.encode() not in raw
            meter.write_text("{", encoding="utf-8")
            deadline = time.monotonic() + 12
            while True:
                code, raw = read(first.run_id)
                data = json.loads(raw)
                if code == 200 and data["status"] == "reported" and data["observation"]["documents"] is None:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.1)
            assert json.loads(read(reporters[1][0].run_id)[1])["observation"]["workers"]["count"] == 2
        finally:
            for reporter, _ in reporters:
                reporter.finish("interrupted")
                reporter.close()


def test_central_document_coverage_unknown_is_not_zero():
    from czjLLM.job_manager.central_document_reporter import coverage_observation
    assert coverage_observation(1, {"status": "stale"}).documents is None
    view = {"status":"observed", "all":0,"active":0,"errors":0,"matching":0,"omitted":0,
            "workers":{"status":"waiting_for_audit"}}
    obs = coverage_observation(2,view)
    assert obs.documents == (0,0,0,0,0) and obs.workers is None

def test_central_audit_projection_strict_legacy_and_new_shapes():
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation, encode_update, decode_update
    from czjLLM.job_manager.central_document_reporter import audit_observation
    run, gen = "1"*32, "2"*32
    old = DiagnosticObservation(1)
    assert "audit" not in old.public()
    assert decode_update(encode_update(run, gen, old)) == (run, gen, old)
    complete = audit_observation({"status":"observed","calls":5,"failures":1,"model":"PRIVATE"})
    assert complete == ("observed",5,1,None,None)
    sample = DiagnosticObservation(2, audit=complete)
    assert decode_update(encode_update(run, gen, sample)) == (run, gen, sample)
    assert b"PRIVATE" not in encode_update(run, gen, sample)
    assert audit_observation({"status":"catching_up","scanned_bytes":10,"total_bytes":20}) == ("catching_up",None,None,10,20)
    for bad in [("observed",True,0,None,None), ("observed",1,2,None,None),
                ("catching_up",1,0,1,2), ("catching_up",None,None,3,2),
                ("stale",1,0,None,None), ("observed",200001,0,None,None)]:
        with pytest.raises(ValueError):
            DiagnosticObservation(3, audit=bad)
    assert audit_observation({"status":"observed","calls":0,"failures":0})[1:3] == (0,0)


def test_central_audit_real_incremental_files_and_http(tmp_path):
    import http.client
    import json
    import sys
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import query_dashboard_link, query_diagnostic
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    with tempfile.TemporaryDirectory(prefix="glm-audit-") as root:
        runtime = Path(root) / "run"
        header = "ok,prompt_file,token_usage_source,input_tokens,output_tokens,elapsed_seconds\n"
        good = "YES,PRIVATE_FILE,llm_api_usage,100,20,2\n"
        bad = "NO,PRIVATE_FILE,llm_api_usage,100,20,2\n"
        reporters = []
        for n in (1, 2):
            audit = tmp_path / ("llm_call_audit_20261102-" + str(n) + ".csv")
            audit.write_text(header + good*n + bad*(n-1), encoding="utf-8")
            reporter = CentralRuntimeMonitor(runtime, interval=0.2, idle_timeout=2, dashboard_port=0)
            reporter.configure_documents("", audit)
            reporters.append((reporter, audit))
        def wait(reporter, state, calls=None):
            deadline = time.monotonic() + 20
            while True:
                data = query_diagnostic(runtime, reporter.run_id)
                if data and data["status"] == "reported":
                    audit = data["observation"].get("audit")
                    if audit and audit["status"] == state and (calls is None or audit["calls"] == calls):
                        return audit
                assert time.monotonic() < deadline
                time.sleep(0.1)
        try:
            for reporter, _ in reporters:
                reporter.start(SimpleNamespace(total=10,n=5), SimpleNamespace(n=2))
            a, audit = reporters[0]
            b, _ = reporters[1]
            assert wait(a,"observed",1)["failures"] == 0
            assert wait(b,"observed",3)["failures"] == 1
            with audit.open("a", encoding="utf-8") as fp:
                fp.write(bad)
            assert wait(a,"observed",2)["failures"] == 1
            assert wait(b,"observed",3)["failures"] == 1
            link = urlsplit(query_dashboard_link(runtime))
            conn = http.client.HTTPConnection(link.hostname, link.port, timeout=3)
            try:
                conn.request("GET", "/api/runs/"+a.run_id+"/diagnostics",
                             headers={"Authorization":"Bearer "+link.fragment})
                response = conn.getresponse()
                raw = response.read()
                assert response.status == 200
                assert json.loads(raw)["observation"]["audit"]["calls"] == 2
                performance = json.loads(raw)["observation"]["performance"]
                assert performance["metrics"]["elapsed_seconds"] == {"count":2,"p50":2.0,"p95":2.0,"max":2.0}
                assert performance["metrics"]["stream_ttft_seconds"]["p50"] is None
                assert performance["cache"]["observed_rows"] == 0
                assert b"PRIVATE" not in raw and b.run_id.encode() not in raw
            finally:
                conn.close()
            audit.write_text(header + "MAYBE,PRIVATE_FILE,llm_api_usage,100,20,2\n", encoding="utf-8")
            assert wait(a,"unavailable_or_over_budget")["calls"] is None
            assert wait(b,"observed",3)["calls"] == 3
        finally:
            for reporter, _ in reporters:
                reporter.finish("interrupted")
                reporter.close()


def test_central_audit_old_daemon_fallback_only_explicit_rejection(monkeypatch):
    from czjLLM.job_manager import central_document_reporter as module
    for status in ("invalid_request", None, "accepted"):
        reporter = module.CentralDocumentReporter("/unused","1"*32,"2"*32,"","")
        observations = []
        def publish(_runtime, _run, _gen, obs):
            observations.append(obs)
            if len(observations) == 2:
                reporter._stop.set()
            return status
        monkeypatch.setattr(module,"publish_diagnostic",publish)
        # Stop at next wait, without suppressing fallback inside this iteration.
        monkeypatch.setattr(reporter._stop,"wait",lambda _: reporter._stop.set())
        reporter._run()
        assert observations[0].audit is not None
        assert len(observations) == (2 if status == "invalid_request" else 1)
        if len(observations) == 2:
            assert observations[1].audit is None
            assert observations[1].sequence == observations[0].sequence

def test_central_performance_contract_and_packet_budget():
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation, encode_update, decode_update, encode_reply, decode_reply
    from czjLLM.job_manager.central_audit_performance import METRICS, public, project
    from czjLLM.job_manager.monitoring_core import MAX_COUNT
    run, gen = "1"*32, "2"*32
    # Worst-width ordinary float quantiles, all bounded fields and maximum counters.
    value = ((200000, 1.1234567890123456e99, 2.1234567890123456e99, 3.1234567890123456e99),)*len(METRICS)
    perf = (value, (200000,200000,MAX_COUNT,MAX_COUNT),
            (200000,0,0,0), (100000,100000))
    obs = DiagnosticObservation(MAX_COUNT, (MAX_COUNT,MAX_COUNT,0,MAX_COUNT,0),
        (MAX_COUNT,0,MAX_COUNT), ("observed",200000,200000,None,None), perf)
    packet = encode_update(run,gen,obs)
    assert len(packet) <= 2048 and decode_update(packet) == (run,gen,obs)
    reply = {"schema":1,"run_id":run,"status":"reported","age_seconds":7.999,"observation":obs.public()}
    assert decode_reply(encode_reply(reply),run) == reply
    with pytest.raises(ValueError):
        DiagnosticObservation(1, performance=perf)
    with pytest.raises(ValueError):
        DiagnosticObservation(1, audit=("catching_up",None,None,1,2), performance=perf)
    with pytest.raises(ValueError):
        DiagnosticObservation(1,audit=("observed",1,0,None,None),performance=perf)
    view = {"status":"observed","metrics":{"input_tokens":{"count":1,"p50":0,"p95":0,"max":0},
         "output_tokens":{"count":1,"p50":float("nan"),"p95":1,"max":2}},
         "provider_cache":{"eligible_rows":1,"observed_rows":1,"observed_input_tokens":MAX_COUNT+1,"observed_cached_tokens":0}}
    projected = public(project(view,1))
    assert projected["metrics"]["input_tokens"]["p50"] == 0
    assert projected["metrics"]["output_tokens"] is None
    assert projected["cache"] is None
    assert project({"status":"catching_up"},1) is None


def test_central_performance_provider_cache_and_sse_real_audit(tmp_path):
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    from czjLLM.job_manager.central_audit_performance import project, public
    path = tmp_path / "llm_call_audit_20261102-1.csv"
    path.write_text("ok,prompt_file,token_usage_source,input_tokens,output_tokens,elapsed_seconds,cached_input_tokens,cached_input_token_source,stream_timing_source,stream_ttft_seconds,stream_first_thinking_seconds,stream_first_content_seconds,stream_chunks\n"
        "YES,PRIVATE,llm_api_usage,100,20,2,50,provider_usage,client_monotonic_completed_sse,0,,0,2\n"
        "NO,PRIVATE,llm_api_usage,200,40,4,100,provider_usage,,,,,\n",encoding="utf-8")
    view = IncrementalAuditReader().read(str(path))
    assert view["status"] == "observed" and view["calls"] == 2
    p = public(project(view,2))
    assert p["metrics"]["input_tokens"]["p50"] == 150
    assert p["metrics"]["elapsed_seconds"]["p95"] == pytest.approx(3.9)
    assert p["metrics"]["total_tok_per_s"]["p50"] == 60
    assert p["metrics"]["stream_ttft_seconds"] == {"count":1,"p50":0.0,"p95":0.0,"max":0.0}
    assert p["stream"] == {"observed_rows":1,"unreported_rows":1,"invalid_rows":0,"no_text_rows":0}
    assert p["cache"]["observed_cached_tokens"] == 150
    assert p["cache"]["observed_input_tokens"] == 300
    assert p["effective"]["effective_provider_rows"] == 2

def test_central_performance_equal_real_samples_rounding(tmp_path):
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    from czjLLM.job_manager.central_audit_performance import project, public, _metric
    path = tmp_path / "llm_call_audit_20261102-1.csv"
    path.write_text("ok,prompt_file,token_usage_source,input_tokens,output_tokens,elapsed_seconds\n"
                    "YES,PRIVATE,llm_api_usage,100,20,1.3\n"
                    "YES,PRIVATE,llm_api_usage,100,20,1.3\n", encoding="utf-8")
    view = IncrementalAuditReader().read(str(path))
    assert view["status"] == "observed"
    elapsed = public(project(view,2))["metrics"]["elapsed_seconds"]
    assert elapsed == {"count":2,"p50":1.3,"p95":1.3,"max":1.3}
    _metric((2,1.3,1.2999999999999998,1.3),2)
    for invalid in [(2,1.3,1.29,1.3), (2,1.3,1.31,1.3),
                    (2,1e-20,0.0,1e-20), (2,1.3,1.3,1.29)]:
        with pytest.raises(ValueError):
            _metric(invalid,2)

def test_central_comparison_real_audit_projection_and_codec(tmp_path):
    from copy import deepcopy
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    from czjLLM.job_manager import central_audit_comparison as c
    path = tmp_path / "llm_call_audit_20261102-1.csv"
    path.write_text("ok,prompt_file,token_usage_source,model,base_url,context_limit_tokens,context_limit_source,input_tokens,output_tokens,elapsed_seconds\n"
        "YES,PRIVATE,llm_api_usage,PRIVATE_M,PRIVATE_E,4096,model_spec,100,20,1.3\n"
        "NO,PRIVATE,llm_api_usage,PRIVATE_M,PRIVATE_E,4096,model_spec,100,20,1.3\n"
        "YES,PRIVATE,llm_api_usage,PRIVATE_M,PRIVATE_E,8192,model_spec,100,20,2\n"
        "YES,PRIVATE,llm_api_usage,,,,,100,20,2\n",encoding="utf-8")
    view = IncrementalAuditReader().read(str(path))
    groups = c.project(view)
    assert groups["total_rows"] == 4 and groups["unidentified_rows"] == 1
    assert len(groups["groups"]) == 2 and groups["grouped_rows"] == 3
    assert groups["groups"][0]["slice_time"]["p95"] == 1.3
    a,b,g = "1"*32,"2"*32,"a"*32
    packet = c.encode_update(a,g,1,groups)
    assert b"PRIVATE" not in packet and c.decode_update(packet) == (a,g,1,groups)
    assert c.decode_read(c.encode_read(a)) == a
    reply = {"schema":1,"run_id":a,"status":"reported","sequence":1,"comparison":groups}
    assert c.decode_reply(c.encode_reply(reply),a) == reply
    assert c.decode_reply(c.encode_reply(reply),b) is None
    for invalid in (b"", packet+b"x"*32768, packet.replace(b'"schema":1', b'"schema":1,"schema":1')):
        with pytest.raises(ValueError):
            c.decode_update(invalid)
    for key, value in (("total_rows",5), ("grouped_rows",4), ("omitted_rows",1)):
        bad = deepcopy(groups)
        bad[key] = value
        with pytest.raises(ValueError):
            c.encode_update(a,g,1,bad)
    bad = deepcopy(groups)
    bad["groups"][0]["model_alias"] = "PRIVATE_MODEL"
    with pytest.raises(ValueError):
        c.encode_update(a,g,1,bad)
    assert c.project({"status":"catching_up"}) is None
    view["failures"] = 4
    assert c.project(view) is None


def test_central_comparison_group_limit_and_packet_budget(tmp_path):
    from copy import deepcopy
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    from czjLLM.job_manager import central_audit_comparison as c
    path = tmp_path / "llm_call_audit_20261102-1.csv"
    path.write_text("ok,prompt_file,token_usage_source,model,base_url,input_tokens,output_tokens,elapsed_seconds\n"
        + "".join("YES,PRIVATE,llm_api_usage,PRIVATE_M"+str(i)+",PRIVATE_E,100,20,2\n"
                  for i in range(33)),encoding="utf-8")
    groups = c.project(IncrementalAuditReader().read(str(path)))
    assert groups["status"] == "limited"
    assert len(groups["groups"]) == 32 and groups["omitted_rows"] == 1
    assert groups["grouped_rows"] == 32 and groups["total_rows"] == 33
    assert len(c.encode_update("1"*32,"2"*32,1,groups)) <= 32768
    bad = deepcopy(groups)
    bad["groups"][1] = deepcopy(bad["groups"][0])
    with pytest.raises(ValueError):
        c.validate(bad)
    # Large valid group values remain bounded; actual codec rejects oversized
    # packets rather than silently truncating groups.
    for row in groups["groups"]:
        row["calls"] = 6249
        row["failures"] = 6249
        row["effective_provider_rows"] = 6249
        row["effective_heuristic_rows"] = 0
        row["context_limit_tokens"] = 9007199254740991
        row["context_limit_source"] = "model_spec"
        row["provider_cache"] = {"eligible_rows":6249,"observed_rows":6249,
            "observed_input_tokens":9007199254740991,"observed_cached_tokens":9007199254740991}
        for metric in c.GROUP_METRICS:
            row[metric] = {"count":6249,"p50":1.1234567890123456e99,
                "p95":2.1234567890123456e99,"max":3.1234567890123456e99}
    groups["grouped_rows"] = 32*6249
    groups["total_rows"] = groups["grouped_rows"]+1
    packet = c.encode_update("1"*32,"2"*32,9007199254740991,groups)
    assert len(packet) <= c.MAX_COMPARISON_PACKET
    assert c.decode_update(packet)[3] == groups
    assert c.decode_reply(c.encode_reply({"schema":1,"run_id":"1"*32,"status":"reported",
        "sequence":9007199254740991,"comparison":groups}),"1"*32)["comparison"] == groups

def test_central_comparison_registry_sample_identity_and_expiry(tmp_path):
    from copy import deepcopy
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    from czjLLM.job_manager import central_audit_comparison as c
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
    path = tmp_path / "llm_call_audit_20261102-1.csv"
    path.write_text("ok,prompt_file,token_usage_source,model,base_url,input_tokens,output_tokens,elapsed_seconds\n"
        "YES,PRIVATE,llm_api_usage,PRIVATE_M,PRIVATE_E,100,20,1.3\n"
        "NO,PRIVATE,llm_api_usage,PRIVATE_M,PRIVATE_E,100,20,1.3\n",encoding="utf-8")
    groups = c.project(IncrementalAuditReader().read(str(path)))
    a,b,g = "1"*32,"2"*32,"a"*32
    now = [0.]
    reg = RunRegistry(clock=lambda:now[0])
    for rid in (a,b):
        assert reg.publish(rid,g,RunObservation(1,20,5,4),register=True) == "accepted"
    assert reg.publish_comparison(a,g,1,groups) == "not_registered"
    obs = DiagnosticObservation(1,audit=("observed",2,1,None,None))
    assert reg.publish_diagnostic(a,g,obs) == "accepted"
    assert reg.publish_comparison(a,"b"*32,1,groups) == "identity_conflict"
    bad = deepcopy(groups)
    bad["groups"][0]["failures"] = 0
    assert reg.publish_comparison(a,g,1,bad) == "invalid_request"
    assert reg.publish_comparison(a,g,1,groups) == "accepted"
    assert reg.publish_comparison(a,g,1,groups) == "duplicate"
    assert reg.comparison_snapshot(b)["status"] == "unreported"
    reply = reg.comparison_snapshot(a)
    assert c.decode_reply(c.encode_reply(reply),a) == reply
    reply["comparison"]["groups"].clear()
    assert len(reg.comparison_snapshot(a)["comparison"]["groups"]) == 1
    assert reg.publish_diagnostic(a,g,DiagnosticObservation(2,audit=("observed",2,1,None,None))) == "accepted"
    assert reg.comparison_snapshot(a)["status"] == "unreported"
    assert reg.publish_comparison(a,g,1,groups) == "out_of_order"
    assert reg.publish_comparison(a,g,2,groups) == "accepted"
    now[0] = 8
    assert reg.comparison_snapshot(a)["status"] == "stale"
    assert reg.publish_comparison(a,g,2,groups) == "out_of_order"
    now[0] = 20
    assert reg.comparison_snapshot(a)["status"] == "lost_contact"


def test_central_comparison_actual_service_and_http(tmp_path):
    import http.client
    import json
    import sys
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import query_comparison, query_dashboard_link, _exchange
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    audit = tmp_path / "llm_call_audit_20261102-1.csv"
    audit.write_text("ok,prompt_file,token_usage_source,model,base_url,input_tokens,output_tokens,elapsed_seconds\n"
        + "".join("YES,PRIVATE,llm_api_usage,PRIVATE_M"+str(i)+",PRIVATE_E,100,20,2\n"
                  for i in range(33)), encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="glm-comp-") as root:
        runtime = Path(root) / "run"
        reporter = CentralRuntimeMonitor(runtime,interval=0.2,idle_timeout=2,dashboard_port=0)
        reporter.configure_documents("",audit)
        try:
            reporter.start(SimpleNamespace(total=40,n=35),SimpleNamespace(n=33))
            deadline = time.monotonic()+20
            while True:
                data = query_comparison(runtime,reporter.run_id)
                if data and data["status"] == "reported":
                    break
                assert time.monotonic()<deadline
                time.sleep(0.1)
            assert len(data["comparison"]["groups"]) == 32
            assert data["comparison"]["omitted_rows"] == 1
            link = urlsplit(query_dashboard_link(runtime))
            def read(rid, auth=True):
                conn = http.client.HTTPConnection(link.hostname,link.port,timeout=3)
                try:
                    conn.request("GET","/api/runs/"+rid+"/comparison",
                                 headers={"Authorization":"Bearer "+link.fragment} if auth else {})
                    res = conn.getresponse()
                    return res.status,res.read()
                finally:
                    conn.close()
            assert read(reporter.run_id,False)[0] == 401
            deadline = time.monotonic()+8
            while True:
                code,body = read(reporter.run_id)
                assert code == 200
                if json.loads(body)["status"] == "reported":
                    break
                assert time.monotonic()<deadline
                time.sleep(0.1)
            assert json.loads(body)["comparison"]["total_rows"] == 33
            assert b"PRIVATE" not in body and reporter.generation.encode() not in body
            assert read("f"*32)[0] == 404
            assert b"invalid_request" in _exchange(runtime,b"diagnostics-update-v1:"+b"x"*2048)
            assert b"invalid_request" in _exchange(runtime,b"comparison-update-v1:"+b"x"*32768)
        finally:
            reporter.finish("interrupted")
            reporter.close()

def test_central_quality_reader_real_events_and_units(tmp_path):
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader, validate_public
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path
    audit = str(tmp_path / "llm_call_audit_20261202-quality.csv")
    reader = CentralQualityReader(audit)
    assert reader.read() == {"status":"not_initialized","counts":None,"incidents":None}
    def emit(event, code, scope, **extra):
        return emit_quality_event(audit, run_id="PRIVATE_RUN", event=event, code=code,
                                  scope=scope, outcome="observed", **extra)
    emit("slice_json_validation","JSON_SYNTAX_INVALID","slice",slice_id="PRIVATE_SLICE")
    emit("slice_json_repair","JSON_REPAIR_SUCCEEDED","slice",slice_id="PRIVATE_SLICE")
    emit("document_schema_rejected","SCHEMA_OTHER","document",document_id="PRIVATE_DOC")
    emit("document_writeback_confirmed","WRITEBACK_CONFIRMED","document",document_id="PRIVATE_DOC")
    emit("worker_phase_failure","WORKER_LLM_TIMEOUT_EXCEPTION","run")
    emit("queue_recovery","VERIFIED_EXISTING_TODO","run")
    emit("queue_recovery","OPERATOR_ACTION_REQUIRED","run")
    view = reader.read()
    validate_public(view)
    assert view["status"] == "observed"
    counts = view["counts"]
    assert counts["events"] == 7 and counts["slice_initial_invalid"] == 1
    assert counts["repair_succeeded"] == 1 and counts["documents_schema_pending"] == 0
    assert view["repair_methods"] == {"RULE_BASED":0,"LLM_BASED":0,"UNMARKED":1}
    assert counts["documents_decided"] == counts["documents_writeback_confirmed"] == 1
    assert counts["queue_recovered_events"] == counts["queue_operator_required_events"] == 1
    assert view["incidents"]["WORKER_LLM_TIMEOUT_EXCEPTION"] == 1
    assert "PRIVATE" not in str(view)
    path = quality_event_path(audit)
    record = path.read_bytes().splitlines(keepends=True)[0]
    with path.open("ab") as fp:
        fp.write(record)
    assert reader.read() == view
    with path.open("ab") as fp:
        fp.write(b'{"partial":')
    assert reader.read() == {"status":"incomplete_tail","counts":None,"incidents":None}
    with path.open("ab") as fp:
        fp.write(b'true}\n')
    assert reader.read() == {"status":"degraded_corrupt_lines","counts":None,"incidents":None}


def test_central_quality_reader_capacity_and_strict_io(tmp_path, monkeypatch):
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path, QualityTailReader
    audit = str(tmp_path / "llm_call_audit_20261202-bounded.csv")
    emit_quality_event(audit,event="worker_phase_failure",code="WORKER_RESPONSE_EXCEPTION",
                       scope="run",outcome="observed")
    path = quality_event_path(audit)
    reader = CentralQualityReader(audit,max_stream_bytes=1)
    assert reader.read()["status"] == "capacity_exceeded"
    reader = CentralQualityReader(audit)
    assert reader.read()["counts"]["events"] == 1
    def denied(_):
        raise OSError("private path")
    monkeypatch.setattr(QualityTailReader,"_open",denied)
    assert reader.read() == {"status":"unverified","counts":None,"incidents":None}
    # Legacy reader retains prior behavior on I/O errors.
    legacy = QualityTailReader(str(path))
    assert legacy.poll()[1]["events"] == 0


def test_central_quality_archive_and_run_isolation(tmp_path):
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path
    from czjLLM.utilities.processing_quality_rotation import rotate_quality_event_stream
    from czjLLM.utilities.processing_quality_manifest import initialize_quality_manifest
    a = str(tmp_path / "llm_call_audit_20261202-a.csv")
    b = str(tmp_path / "llm_call_audit_20261202-b.csv")
    for path in (a,b):
        emit_quality_event(path,event="queue_recovery",code="OPERATOR_ACTION_REQUIRED",scope="run",outcome="observed")
    reader = CentralQualityReader(a)
    assert reader.read()["counts"]["events"] == 1
    rotate_quality_event_stream(a)
    assert reader.read()["status"] == "unsealed_legacy"
    # Use the existing manifest API's explicit trust-on-first-use contract.
    # Sealed-history acceptance is exercised by existing GUI continuity tests.
    assert CentralQualityReader(b).read()["counts"]["events"] == 1
    emit_quality_event(b,event="worker_phase_failure",code="WORKER_RESPONSE_EXCEPTION",scope="run",outcome="observed")
    assert CentralQualityReader(b).read()["counts"]["events"] == 2
    assert reader.read()["counts"] is None

def test_central_quality_first_create_during_rebuild_then_append(tmp_path, monkeypatch):
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path, QualityTailReader
    from czjLLM.utilities.processing_quality_run_reader import QualityRunTailReader
    audit = str(tmp_path / "llm_call_audit_20261202-create-race.csv")
    def emit():
        emit_quality_event(audit,event="queue_recovery",code="OPERATOR_ACTION_REQUIRED",scope="run",outcome="observed")
    reader = CentralQualityReader(audit,max_stream_bytes=300)
    original = QualityRunTailReader._rebuild
    def rebuild(self,*args):
        emit()
        return original(self,*args)
    poll = QualityTailReader.poll
    def append(self):
        value = poll(self)
        emit()
        return value
    monkeypatch.setattr(QualityRunTailReader,"_rebuild",rebuild)
    monkeypatch.setattr(QualityTailReader,"poll",append)
    assert reader.read() == {"status":"capacity_exceeded","counts":None,"incidents":None}
    assert quality_event_path(audit).stat().st_size > 300


def test_central_quality_archive_hash_growth_rejected_before_read(tmp_path, monkeypatch):
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path
    from czjLLM.utilities.processing_quality_rotation import rotate_quality_event_stream, quality_stream_segments
    from czjLLM.utilities import processing_quality_manifest as manifest
    audit = str(tmp_path / "llm_call_audit_20261202-hash-race.csv")
    emit_quality_event(audit,event="queue_recovery",code="OPERATOR_ACTION_REQUIRED",scope="run",outcome="observed")
    active = quality_event_path(audit)
    rotate_quality_event_stream(audit)
    manifest.initialize_quality_manifest(audit)
    shard = quality_stream_segments(active)[0]
    cap = shard.stat().st_size
    original = manifest._regular_snapshot
    def grow(path, **kwargs):
        with path.open("ab") as fp:
            fp.write(b"x"*24000)
        return original(path, **kwargs)
    monkeypatch.setattr(manifest,"_regular_snapshot",grow)
    reader = CentralQualityReader(audit,max_stream_bytes=cap)
    assert reader.read() == {"status":"capacity_exceeded","counts":None,"incidents":None}

def test_central_quality_protocol_registry_independent_freshness():
    from czjLLM.job_manager import central_quality_protocol as q
    from czjLLM.job_manager.central_quality_reader import COUNTS, INCIDENT_CODES, unknown
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    a,b,g = "1"*32,"2"*32,"a"*32
    data = {"status":"observed","counts":dict.fromkeys(COUNTS,0),"incidents":dict.fromkeys(INCIDENT_CODES,0)}
    data["counts"]["events"] = 50000
    data["counts"]["slice_validation_attempts"] = 50000
    data["counts"]["slice_initial_invalid"] = 50000
    packet = q.encode_update(a,g,1,data)
    assert len(packet) <= 2048 and q.decode_update(packet) == (a,g,1,data)
    # Upper bound of serialized fields, including maximal individual counts.
    widest = {"schema":1,"run_id":a,"generation":g,"sequence":9007199254740991,
        "quality":{"status":"observed","counts":dict.fromkeys(COUNTS,50000),"incidents":dict.fromkeys(INCIDENT_CODES,50000)}}
    assert len(q._encode(widest,q.WRITE)) <= 2048
    widest["quality"]["repair_methods"] = dict.fromkeys(("RULE_BASED","LLM_BASED","UNMARKED"),50000)
    assert len(q._encode(widest,q.WRITE)) <= q.MAX_PACKET
    widest_reply = {"schema":1,"run_id":a,"status":"reported","sequence":9007199254740991,
                    "age_seconds":7.999,"quality":widest["quality"]}
    assert len(q._encode(widest_reply)) <= q.MAX_PACKET
    widest["quality"]["repair_analysis"] = {"classes":[50000]*5,"recent_classes":[50]*5,
        "recent_errors":[50]*5,"metrics":{"literal_pct":[50,10000,10000,10000,10000],
        "length_delta":[50,-100000000,-100000000,-100000000,-100000000],
        "key_delta":[50,-100000000,-100000000,-100000000,-100000000],
        "error_pos_pct":[50,10000,10000,10000,10000]}}
    assert len(q._encode(widest,q.WRITE)) <= q.MAX_PACKET
    assert len(q._encode(widest_reply)) <= q.MAX_PACKET
    now=[0.]
    reg=RunRegistry(clock=lambda:now[0])
    for rid in (a,b):
        assert reg.publish(rid,g,RunObservation(1,10,5,4),register=True) == "accepted"
    assert reg.publish_quality(a,"b"*32,1,data) == "identity_conflict"
    assert reg.publish_quality(a,g,1,data) == "accepted"
    assert reg.quality_snapshot(b)["status"] == "unreported"
    now[0]=7
    assert reg.publish_quality(a,g,1,data) == "duplicate"
    reply=reg.quality_snapshot(a)
    assert q.decode_reply(q.encode_reply(reply),a) == reply
    assert q.decode_reply(q.encode_reply(reply),b) is None
    now[0]=8
    assert reg.quality_snapshot(a)["status"] == "stale"
    assert reg.publish_quality(a,g,2,unknown("unverified")) == "accepted"
    assert reg.quality_snapshot(a)["quality"]["counts"] is None
    now[0]=20
    assert reg.quality_snapshot(a)["status"] == "lost_contact"
    assert reg.publish(a,g,RunObservation(2,10,5,4,"interrupted")) == "accepted"
    assert reg.quality_snapshot(a)["status"] == "terminal"
    assert reg.publish_quality(a,g,3,data) == "terminal"


def test_central_quality_real_producer_http_without_audit_csv(tmp_path):
    import http.client
    import json
    import sys
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import query_quality, query_dashboard_link
    from czjLLM.utilities.processing_quality import emit_quality_event, quality_event_path
    if sys.platform != "linux":
        pytest.skip("Linux private service")
    audit = str(tmp_path / "llm_call_audit_20261202-quality-live.csv")
    emit_quality_event(audit,event="queue_recovery",code="OPERATOR_ACTION_REQUIRED",
                       scope="run",outcome="observed",run_id="PRIVATE_RUN")
    from czjLLM.utilities.json_repair_analysis import analyze_json_repair
    try:
        json.loads('{"x":1')
    except json.JSONDecodeError as err:
        repair_class, detail = analyze_json_repair('{"x":1', '{"x":1}', err)
    for method in ("RULE_BASED", "LLM_BASED", None):
        extra = {"detail": {**detail, "repair_class": repair_class, "repair_method": method}} if method else {}
        emit_quality_event(audit,event="slice_json_repair",code="JSON_REPAIR_SUCCEEDED",
                           scope="slice",outcome="observed",slice_id="PRIVATE_SLICE",**extra)
    for event,code,doc_id in (("document_schema_rejected","SCHEMA_OTHER","PRIVATE_DOC_PENDING"),
                              ("document_schema_rejected","SCHEMA_OTHER","PRIVATE_DOC_RECOVERED"),
                              ("document_writeback_confirmed","WRITEBACK_CONFIRMED","PRIVATE_DOC_RECOVERED")):
        emit_quality_event(audit,event=event,code=code,scope="document",
                           outcome="observed",document_id=doc_id)
    with tempfile.TemporaryDirectory(prefix="glm-q-") as root:
        runtime=Path(root)/"run"
        reporter=CentralRuntimeMonitor(runtime,interval=0.2,idle_timeout=2,dashboard_port=0)
        reporter.configure_documents("",audit)
        try:
            reporter.start(SimpleNamespace(total=10,n=5),SimpleNamespace(n=2))
            deadline=time.monotonic()+20
            while True:
                data=query_quality(runtime,reporter.run_id)
                if data and data["status"]=="reported" and data["quality"]["status"]=="observed":
                    break
                assert time.monotonic()<deadline
                time.sleep(0.1)
            assert data["quality"]["counts"]["queue_operator_required_events"] == 1
            assert data["quality"]["repair_methods"] == {"RULE_BASED":1,"LLM_BASED":1,"UNMARKED":1}
            from czjLLM.job_manager import central_quality_protocol as q
            from czjLLM.job_manager.central_service import _exchange
            old_reply = q.decode_reply(_exchange(runtime,q.encode_read(reporter.run_id),
                                                max_reply=q.MAX_PACKET),reporter.run_id)
            assert "repair_methods" not in old_reply["quality"]
            assert "repair_analysis" not in old_reply["quality"]
            v2_reply = q.decode_reply(_exchange(runtime,q.encode_read(reporter.run_id,extended=True),
                                               max_reply=q.MAX_PACKET),reporter.run_id)
            assert v2_reply["quality"]["repair_methods"] == data["quality"]["repair_methods"]
            assert "repair_analysis" not in v2_reply["quality"]
            link=urlsplit(query_dashboard_link(runtime))
            def get(rid,auth=True):
                conn=http.client.HTTPConnection(link.hostname,link.port,timeout=3)
                try:
                    conn.request("GET","/api/runs/"+rid+"/quality",
                                 headers={"Authorization":"Bearer "+link.fragment} if auth else {})
                    response=conn.getresponse()
                    return response.status,response.read()
                finally:
                    conn.close()
            assert get(reporter.run_id,False)[0]==401
            code,body=get(reporter.run_id)
            assert code==200 and json.loads(body)["quality"]["counts"]["events"]==7
            counts=json.loads(body)["quality"]["counts"]
            assert counts["documents_decided"]==2
            assert counts["documents_schema_pending"]==counts["documents_writeback_confirmed"]==1
            assert json.loads(body)["quality"]["repair_methods"] == {"RULE_BASED":1,"LLM_BASED":1,"UNMARKED":1}
            analysis = json.loads(body)["quality"]["repair_analysis"]
            assert analysis["classes"] == [2,0,0,0,0]
            assert analysis["metrics"]["literal_pct"] == [2,10000,10000,10000,10000]
            assert b"PRIVATE" not in body and reporter.generation.encode() not in body
            assert get("f"*32)[0]==404
            with quality_event_path(audit).open("ab") as fp:
                fp.write(b'{"partial":')
            deadline=time.monotonic()+12
            while True:
                data=query_quality(runtime,reporter.run_id)
                if data and data["status"]=="reported" and data["quality"]["status"]=="incomplete_tail":
                    break
                assert time.monotonic()<deadline
                time.sleep(0.1)
            assert data["quality"]["counts"] is None
        finally:
            reporter.finish("interrupted")
            reporter.close()

def test_central_worker_activity_real_dispatch_and_legacy_shape(tmp_path):
    import json
    from uuid import uuid4
    from czjLLM.job_manager.web_document_monitor import DocumentMonitor
    from czjLLM.job_manager.worker_dispatch_observation import write_worker_dispatch_observation
    from czjLLM.job_manager import central_worker_activity as activity
    item=tmp_path/"PRIVATE_ITEM"
    item.mkdir()
    audit=tmp_path/"llm_call_audit_20261102-worker.csv"
    audit.write_text("prompt_file,model,base_url,ok,error\n", encoding="utf-8")
    meter=tmp_path/"meter.json"
    meter.write_text(json.dumps({"rows":{"PRIVATE_ROW":{
        "status":"in_progress","total":30,"done":0,"queue_running":25,
        "item_dir":str(item),"temp_txt":"PRIVATE_NAME"}}}),encoding="utf-8")
    for i in range(25):
        write_worker_dispatch_observation(audit_path=str(audit),item_dir=str(item),
            prompt_file=str(item/"chunk.txt"),worker_call_id=uuid4().hex,
            model_spec={"model_name":"PRIVATE_MODEL","base_url":"http://127.0.0.1:11434"},
            status="calling",stream_activity={"event":"received","elapsed_s":2.0,
                "last_chunk_elapsed_s":1.0,"chunks":1,"thinking_seen":True,"content_seen":False})
    legacy=DocumentMonitor()
    legacy.set_path(str(meter));legacy.set_audit_path(str(audit))
    legacy.refresh_once(include_audit=False)
    assert "model_alias" not in legacy.snapshot()["workers"]["calls"][0]
    assert activity.project(legacy.snapshot()) is None
    central=DocumentMonitor(central_activity=True)
    central.set_path(str(meter));central.set_audit_path(str(audit))
    central.refresh_once(include_audit=False)
    view=central.snapshot()
    data=activity.project(view)
    assert data["count"]==25 and data["omitted"]==1 and len(data["calls"])==24
    assert len({x["model_alias"] for x in data["calls"]})==1
    call=data["calls"][0]
    assert call["stream_event"]=="received" and call["thinking_seen"] is True
    assert call["stream_elapsed_seconds"]>=2 and call["last_chunk_gap_seconds"]>=1
    a,g="1"*32,"2"*32
    packet=activity.encode_update(a,g,3,data)
    assert len(packet)<=activity.MAX_PACKET and activity.decode_update(packet)==(a,g,3,data)
    assert b"PRIVATE" not in packet and b"127.0.0.1" not in packet
    reply={"schema":1,"run_id":a,"status":"reported","sequence":3,"activity":data}
    assert activity.decode_reply(activity.encode_reply(reply),a)==reply
    assert activity.decode_reply(activity.encode_reply(reply),g) is None
    from copy import deepcopy
    for key,value in (("model_alias","PRIVATE_MODEL"),("chunks",True),
                      ("stream_event","failed"),("last_chunk_gap_seconds",1e10)):
        bad=deepcopy(data);bad["calls"][0][key]=value
        with pytest.raises(ValueError):
            activity.validate(bad)
    bad=deepcopy(data);bad["omitted"]=0
    with pytest.raises(ValueError):
        activity.validate(bad)
    assert activity.project({"status":"stale"}) is None


def test_central_worker_activity_maximum_packet_and_strict_unknown():
    from czjLLM.job_manager import central_worker_activity as a
    call={"row_alias":"1"*20,"model_alias":"2"*20,"endpoint_alias":"3"*20,
          "status":"calling","stream_event":"received","chunks":65536,
          "thinking_seen":True,"content_seen":True,"observation_age_seconds":999999999.999,
          "stream_elapsed_seconds":1999999999.999,"last_chunk_gap_seconds":1999999999.999}
    data={"scope":a.SCOPE,"count":3072,"omitted":3048,
          "running_rows_without_observations":0,"calls":[dict(call) for _ in range(24)]}
    run,gen="a"*32,"b"*32
    packet=a.encode_update(run,gen,9007199254740991,data)
    assert len(packet)<=a.MAX_PACKET
    assert a.decode_update(packet)[3]==data
    assert a.decode_read(a.encode_read(run))==run
    with pytest.raises(ValueError):
        a.decode_update(packet+b"x"*a.MAX_PACKET)
    with pytest.raises(ValueError):
        a.decode_update(packet.replace(b'"schema":1',b'"schema":1,"schema":1'))
    with pytest.raises(ValueError):
        a.encode_reply({"schema":1,"run_id":run,"status":"stale","sequence":1,"activity":data})

def test_central_worker_activity_rejects_impossible_row_capacity_and_clock():
    from copy import deepcopy
    from czjLLM.job_manager import central_worker_activity as a
    call={"row_alias":"1"*20,"model_alias":"2"*20,"endpoint_alias":"3"*20,
          "status":"calling","stream_event":"received","chunks":1,
          "thinking_seen":True,"content_seen":False,"observation_age_seconds":10,
          "stream_elapsed_seconds":12,"last_chunk_gap_seconds":10}
    data={"scope":a.SCOPE,"count":256,"omitted":232,
          "running_rows_without_observations":11,"calls":[dict(call) for _ in range(24)]}
    a.validate(data)
    bad=deepcopy(data);bad.update(count=3072,omitted=3048)
    with pytest.raises(ValueError):
        a.encode_update("1"*32,"2"*32,1,bad)
    bad=deepcopy(data);bad["calls"][0]["last_chunk_gap_seconds"]=1
    with pytest.raises(ValueError):
        a.validate(bad)
    data["running_rows_without_observations"]=0
    view={"status":"observed","matching":1,"omitted":0,"rows":[{"alias":"1"*20}],
          "workers":{"status":"observed",**data}}
    assert a.project(view)==data
    view["workers"].update(count=3072,omitted=3048)
    assert a.project(view) is None

def test_central_worker_registry_exact_coverage_and_expiry():
    from copy import deepcopy
    from czjLLM.job_manager import central_worker_activity as a
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
    now=[0.]
    reg=RunRegistry(clock=lambda:now[0])
    run,other,gen="1"*32,"2"*32,"3"*32
    for rid in (run,other):
        assert reg.publish(rid,gen,RunObservation(1,10,5,4),register=True)=="accepted"
    call={"row_alias":"a"*20,"model_alias":"b"*20,"endpoint_alias":None,
          "status":"assigned","stream_event":None,"chunks":None,
          "thinking_seen":None,"content_seen":None,"observation_age_seconds":None,
          "stream_elapsed_seconds":None,"last_chunk_gap_seconds":None}
    data={"scope":a.SCOPE,"count":1,"omitted":0,"running_rows_without_observations":0,"calls":[call]}
    assert reg.publish_worker_activity(run,gen,1,data)=="not_registered"
    obs=DiagnosticObservation(1,(1,1,0,1,0),(1,0,0))
    assert reg.publish_diagnostic(run,gen,obs)=="accepted"
    assert reg.publish_worker_activity(run,"4"*32,1,data)=="identity_conflict"
    bad=deepcopy(data);bad["calls"].append(dict(call));bad["count"]=2
    assert reg.publish_worker_activity(run,gen,1,bad)=="invalid_request"
    assert reg.publish_worker_activity(run,gen,1,data)=="accepted"
    assert reg.publish_worker_activity(run,gen,1,data)=="duplicate"
    assert reg.worker_activity_snapshot(other)["status"]=="unreported"
    reply=reg.worker_activity_snapshot(run)
    assert a.decode_reply(a.encode_reply(reply),run)==reply
    reply["activity"]["calls"].clear()
    assert len(reg.worker_activity_snapshot(run)["activity"]["calls"])==1
    assert reg.publish_diagnostic(run,gen,DiagnosticObservation(2,(1,1,0,1,0),(1,0,0)))=="accepted"
    assert reg.worker_activity_snapshot(run)["status"]=="unreported"
    assert reg.publish_worker_activity(run,gen,1,data)=="out_of_order"
    assert reg.publish_worker_activity(run,gen,2,data)=="accepted"
    now[0]=8
    assert reg.worker_activity_snapshot(run)["status"]=="stale"
    now[0]=20
    assert reg.worker_activity_snapshot(run)["status"]=="lost_contact"
    assert reg.publish(run,gen,RunObservation(2,10,5,4,"interrupted"))=="accepted"
    assert reg.worker_activity_snapshot(run)["status"]=="terminal"

def test_central_mtls_config_does_not_enable_managed_plaintext(monkeypatch):
    import sys
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.web_monitor_tls import tls_from_environ
    if sys.platform != "linux":
        pytest.skip("Linux central runtime")
    monkeypatch.setenv("GLM_UI_MODE","central")
    monkeypatch.setenv("GLM_WEB_HOST","127.0.0.1")
    monkeypatch.setenv("GLM_WEB_PORT","9010")
    monkeypatch.setenv("GLM_WEB_REMOTE","mtls")
    assert CentralRuntimeMonitor.from_environment().dashboard_port is None
    monkeypatch.setenv("GLM_WEB_REMOTE","unknown")
    assert CentralRuntimeMonitor.from_environment().dashboard_port is None
    monkeypatch.setenv("GLM_WEB_REMOTE","off")
    assert CentralRuntimeMonitor.from_environment().dashboard_port == 9010
    assert tls_from_environ({}) is None
    for host in ("0.0.0.0","8.8.8.8","::","localhost"):
        with pytest.raises(ValueError):
            tls_from_environ({"GLM_WEB_REMOTE":"mtls","GLM_WEB_HOST":host})


def test_central_standalone_real_mtls_and_bearer(tmp_path):
    import http.client
    import json
    import shutil
    import ssl
    import subprocess
    import sys
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
    from czjLLM.job_manager.web_monitor_tls import MonitorTLS
    if sys.platform != "linux":
        pytest.skip("Linux POSIX key ownership gate")
    openssl=shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl CLI required for disposable test PKI")
    def run(*args):
        subprocess.run([openssl,*args],cwd=tmp_path,check=True,timeout=30,
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    run("req","-x509","-newkey","rsa:2048","-nodes","-days","2",
        "-subj","/CN=Test Operator CA","-keyout","ca.key","-out","ca.pem",
        "-addext","basicConstraints=critical,CA:TRUE",
        "-addext","keyUsage=critical,keyCertSign,cRLSign")
    for name,extension in (("server","subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth"),
                           ("client","extendedKeyUsage=clientAuth")):
        run("req","-newkey","rsa:2048","-nodes","-subj","/CN="+name,
            "-keyout",name+".key","-out",name+".csr")
        (tmp_path/(name+".ext")).write_text(extension+"\n",encoding="ascii")
        run("x509","-req","-in",name+".csr","-CA","ca.pem","-CAkey","ca.key",
            "-CAcreateserial","-days","2","-out",name+".pem","-extfile",name+".ext")
    key=tmp_path/"server.key"
    tls=MonitorTLS("127.0.0.1",str(tmp_path/"server.pem"),str(key),str(tmp_path/"ca.pem"))
    key.chmod(0o644)
    with pytest.raises(ValueError):
        DashboardServer(tmp_path,0,tls=tls)
    key.chmod(0o600)
    registry=RunRegistry()
    rid,gen="1"*32,"2"*32
    assert registry.publish(rid,gen,RunObservation(1,10,4,3),register=True)=="accepted"
    with DashboardServer(tmp_path,0,tls=tls,snapshot_provider=registry.snapshot) as dashboard:
        dashboard.start_managed()
        context=ssl.create_default_context(cafile=str(tmp_path/"ca.pem"))
        context.verify_flags |= ssl.VERIFY_X509_STRICT
        def request(context,auth=True,method="GET",path="/api/runs",headers=None):
            conn=http.client.HTTPSConnection("127.0.0.1",dashboard.server_port,context=context,timeout=3)
            try:
                hdr={"Authorization":"Bearer "+dashboard.access} if auth else {}
                hdr.update(headers or {})
                conn.request(method,path,headers=hdr)
                response=conn.getresponse()
                return response.status,response.read()
            finally:
                conn.close()
        try:
            assert dashboard.operator_url.startswith("https://127.0.0.1:")
            with pytest.raises((OSError,http.client.HTTPException)):
                request(context)
            context.load_cert_chain(str(tmp_path/"client.pem"),str(tmp_path/"client.key"))
            assert request(context,False)[0]==401
            status,body=request(context)
            assert status==200 and json.loads(body)["runs"][0]["completed"]==3
            assert gen.encode() not in body
            assert request(context,path="/")[0]==200
            assert request(context,method="POST")[0]==405
            assert request(context,headers={"Host":"other.example"})[0]==403
            assert request(context,headers={"Origin":"https://other.example"})[0]==403
            plain=http.client.HTTPConnection("127.0.0.1",dashboard.server_port,timeout=3)
            try:
                with pytest.raises((OSError,http.client.HTTPException)):
                    plain.request("GET","/api/runs")
                    plain.getresponse()
            finally:
                plain.close()
            assert request(context)[0]==200
        finally:
            dashboard.close_managed()


def test_central_repair_methods_real_events_and_legacy_fallback(tmp_path, monkeypatch):
    from czjLLM.job_manager import central_quality_protocol as q, central_service as service
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader, validate_public
    from czjLLM.utilities.processing_quality import emit_quality_event
    from czjLLM.utilities.json_repair_analysis import analyze_json_repair
    import json
    audit = str(tmp_path / "llm_call_audit_methods.csv")
    original = '{"x":1'
    try:
        json.loads(original)
    except json.JSONDecodeError as err:
        repair_class, detail = analyze_json_repair(original, '{"x":1}', err)
    for method in ("RULE_BASED", "LLM_BASED", None):
        extra = {"detail": {**detail, "repair_class": repair_class, "repair_method": method}} if method else {}
        emit_quality_event(audit, event="slice_json_repair", code="JSON_REPAIR_SUCCEEDED",
                           scope="slice", outcome="observed", slice_id="PRIVATE_CASE", **extra)
    data = CentralQualityReader(audit).read()
    assert data["repair_methods"] == {"RULE_BASED":1,"LLM_BASED":1,"UNMARKED":1}
    assert data["counts"]["repair_succeeded"] == 3 and "PRIVATE" not in str(data)
    for bad in ({"RULE_BASED":2,"LLM_BASED":1,"UNMARKED":1},
                {"RULE_BASED":True,"LLM_BASED":1,"UNMARKED":1},
                {"RULE_BASED":1,"LLM_BASED":1,"PRIVATE":1}):
        broken = {**data, "repair_methods": bad}
        with pytest.raises(ValueError):
            validate_public(broken)
    validate_public(q.legacy_projection(data))
    data = q.methods_projection(data)  # exercise the v2 producer independently
    rid, gen, config = "1"*32, "2"*32, "a"*64
    sent = []
    def exchange(_runtime, packet, **kwargs):
        sent.append(packet)
        if len(sent) == 1:
            return b'{"schema":1,"status":"invalid_request"}'
        return b'{"schema":1,"status":"accepted"}'
    monkeypatch.setattr(service, "_exchange", exchange)
    assert service.publish_quality(tmp_path,rid,gen,1,data,expected_config=config) == "accepted"
    prefix = b"registry-detail-v1:" + config.encode("ascii") + b":"
    assert len(sent)==2 and all(packet.startswith(prefix) for packet in sent)
    assert q.decode_update(sent[0][len(prefix):])[3] == data
    assert q.decode_update(sent[1][len(prefix):])[3] == q.legacy_projection(data)
    for response in (None,b'{"schema":1,"status":"configuration_mismatch"}'):
        sent.clear()
        def reject(_runtime, packet, **kwargs):
            sent.append(packet)
            return response
        monkeypatch.setattr(service,"_exchange",reject)
        service.publish_quality(tmp_path,rid,gen,2,data,expected_config=config)
        assert len(sent)==1
    sent.clear()
    legacy_reply = {"schema":1,"run_id":rid,"status":"reported","sequence":1,
                    "age_seconds":0,"quality":q.legacy_projection(data)}
    def old_daemon(_runtime, packet, **kwargs):
        sent.append(packet)
        return (b'{"schema":1,"status":"invalid_request"}' if packet.startswith((q.READ_ANALYSIS,q.READ_EXTENDED))
                else q.encode_reply(legacy_reply))
    monkeypatch.setattr(service,"_exchange",old_daemon)
    assert service.query_quality(tmp_path,rid) == legacy_reply
    assert sent == [q.encode_read(rid,analysis=True),q.encode_read(rid,extended=True),q.encode_read(rid)]


def test_central_repair_analysis_bounded_recent_and_compatibility(tmp_path, monkeypatch):
    from copy import deepcopy
    from czjLLM.job_manager import central_quality_protocol as q, central_service as service
    from czjLLM.job_manager.central_quality_reader import CentralQualityReader, validate_public
    from czjLLM.job_manager.central_repair_analysis import CLASSES, project_analysis
    from czjLLM.utilities.processing_quality import emit_quality_event
    audit = str(tmp_path / "llm_call_audit_analysis.csv")
    for i in range(55):
        code = CLASSES[i % 5]
        detail = {"repair_class":code,"error_kind":"OTHER","original_chars":10,
                  "repaired_chars":8,"common_prefix_chars":0,"common_suffix_chars":0,
                  "same_literal_pct":0,"before_key_patterns":2,"after_key_patterns":1,
                  "error_pos_pct":i}
        emit_quality_event(audit,event="slice_json_repair",code="JSON_REPAIR_SUCCEEDED",
                           scope="slice",outcome="observed",slice_id="PRIVATE",detail=detail)
    data = CentralQualityReader(audit).read()
    a = data["repair_analysis"]
    assert a["classes"] == [11]*5 and a["recent_classes"] == [10]*5
    assert a["recent_errors"] == [0,0,0,0,50]
    assert a["metrics"]["literal_pct"] == [30,0,0,0,0]
    assert a["metrics"]["length_delta"] == [40,-200,-200,-200,-200]
    assert a["metrics"]["key_delta"] == [40,-100,-100,-100,-100]
    assert a["metrics"]["error_pos_pct"] == [50,500,2950,5155,5400]
    assert "PRIVATE" not in str(data)
    assert project_analysis({"repair_analysis_count":1,"repair_analysis_categories":{},
                             "repair_analysis_recent":[]}) is None
    for key,value in (("classes",[12]*5),("recent_classes",[11]*5),("recent_errors",[False]*5)):
        bad = deepcopy(data);bad["repair_analysis"][key] = value
        with pytest.raises(ValueError): validate_public(bad)
    for row in ([50,0,0,0,0],[30,0,1.0,0,0],[30,0,10100,0,0]):
        bad = deepcopy(data);bad["repair_analysis"]["metrics"]["literal_pct"] = row
        with pytest.raises(ValueError): validate_public(bad)
    rid,gen,config = "1"*32,"2"*32,"a"*64
    sent=[]
    def legacy(_runtime,packet,**kwargs):
        sent.append(packet)
        return b'{"schema":1,"status":"invalid_request"}' if len(sent)<3 else b'{"schema":1,"status":"accepted"}'
    monkeypatch.setattr(service,"_exchange",legacy)
    assert service.publish_quality(tmp_path,rid,gen,1,data,expected_config=config)=="accepted"
    prefix=b"registry-detail-v1:"+config.encode("ascii")+b":"
    assert len(sent)==3 and all(x.startswith(prefix) for x in sent)
    assert [q.decode_update(x[len(prefix):])[3] for x in sent] == [data,q.methods_projection(data),q.legacy_projection(data)]
    for status in (None,b'{"schema":1,"status":"configuration_mismatch"}'):
        sent.clear()
        def reject(_runtime,packet,**kwargs):
            sent.append(packet);return status
        monkeypatch.setattr(service,"_exchange",reject)
        service.publish_quality(tmp_path,rid,gen,2,data,expected_config=config)
        assert len(sent)==1
