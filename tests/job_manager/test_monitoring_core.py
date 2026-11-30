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
