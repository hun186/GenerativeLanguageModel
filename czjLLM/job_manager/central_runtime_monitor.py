"""Opt-in Linux runtime reporter. All transport runs in one daemon thread."""
import os
import sys
import threading
import time
import uuid

from czjLLM.job_manager.central_run_registry import RunObservation
from czjLLM.job_manager.central_history_config import managed_config_digest
from czjLLM.job_manager.central_service_client import publish_reconnecting
from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
from czjLLM.job_manager.central_lan_startup import observe_lan_startup, emit_lan_notice, _write_notice_best_effort
from czjLLM.job_manager.central_startup_status import (
    COMMAND, MODE_LABELS, observe, requested_mode, runtime_directory, select_runtime, summary,
)


def _notice(message):
    _write_notice_best_effort(f"[GLM 中控臺] {message}\n".encode("utf-8"))


def _schedule_notice(message):
    try:
        threading.Thread(target=_notice, args=(message,), daemon=True).start()
    except RuntimeError:
        pass


def announce_mode(env):
    """One CLI notice, independent of tqdm, the registry writer and compute."""
    if sys.platform != "linux":
        return
    from czjLLM.utilities.env_overrides import czjllm_env_source
    mode = requested_mode(env)
    source = czjllm_env_source("GLM_UI_MODE")
    label = {"process": "程序環境", "setup": "一次性設定", "env": "環境設定檔",
             "environment": "指定環境設定檔", "local": "本機覆寫", "default": "預設"}.get(source, "預設")
    if mode in ("local", "lan", "mtls"):
        _schedule_notice(f"{MODE_LABELS[mode]}（{label}）。資料分析開始後將請求中央服務。")
    else:
        _schedule_notice(f"{MODE_LABELS[mode]}（{label}）。啟用或診斷：{COMMAND} --help")


class CentralRuntimeMonitor:
    """One identity per invocation; report observed console row counters only."""

    def __init__(self, runtime_dir, *, interval=5, idle_timeout=7200,
                 dashboard_port=None, operator_registry=None,
                 maintenance_days=None, maintenance_interval=3600, history_config=None,
                 startup_options=None, deferred=False):
        self.runtime_dir = runtime_dir
        self.interval = interval
        self.idle_timeout = idle_timeout
        self.dashboard_port = dashboard_port
        self.operator_registry = operator_registry
        self.history_config = history_config
        self.maintenance_days = maintenance_days
        self.maintenance_interval = maintenance_interval
        self.startup_options = startup_options
        self._deferred = deferred
        self._document_sources = None
        self._startup_receipt = {}
        self.run_id = uuid.uuid4().hex
        self.generation = uuid.uuid4().hex
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._terminal = None
        self._thread = None
        self._bars = None
        self._document_reporter = None
        self._quality_reporter = None
        self.last_status = None
        self.last_observation = None
        self._lan_notice_seen = set()
        self._lan_next_observation = 0.0
        self._lan_notice_wake = threading.Event()
        self._lan_notice_thread = None

    @classmethod
    def from_environment(cls, *, deferred=False):
        if sys.platform != "linux" or os.environ.get(
                "GLM_UI_MODE", "auto").strip().lower() != "central":
            return None
        if deferred:
            return cls(None, deferred=True)
        options = cls._read_options()
        if options is None:
            return None
        return cls(options.runtime, dashboard_port=options.port, operator_registry=options.transport,
                   maintenance_days=options.maintenance_days, maintenance_interval=options.maintenance_interval,
                   history_config=options.history, startup_options=options)

    @staticmethod
    def _read_options():
        try:
            options = select_runtime(os.environ, runtime_directory())
        except (OSError, ValueError, RuntimeError):
            options = None
        if options is None:
            _schedule_notice(f"中央設定無法套用。請執行 {COMMAND} doctor。")
        return options

    def _observe_startup(self):
        options = self.startup_options
        try:
            report = observe(options, registration_status=self.last_status or "unconfirmed")
            state = (report["status"], report["registration"], self._startup_receipt.get("admission"))
            if state in self._lan_notice_seen or self._stop.is_set():
                return False
            self._lan_notice_seen.add(state)
            action = {"reused": "已連上既有中央服務",
                      "launch_requested": "已送出啟動請求"}.get(state[2], "中央服務狀態")
            registration = "Registry 已確認本次註冊" if state[1] == "confirmed" else "本次註冊未確認"
            _notice(f"{action}。{registration}。{summary(report)} {COMMAND} doctor")
            return report["listener"] == "verified" and state[1] == "confirmed"
        except Exception:
            return False

    def _observe_lan_startup(self):
        if type(self.operator_registry) is not LanMonitorTLS:
            return
        now = time.monotonic()
        if "local_https_verified" in self._lan_notice_seen or now < self._lan_next_observation:
            return
        self._lan_next_observation = now + 30
        status = observe_lan_startup(self.runtime_dir, self.operator_registry,
                                     self.dashboard_port, self.history_config, self.last_status)
        if not self._stop.is_set() and self._terminal is None and status not in self._lan_notice_seen:
            self._lan_notice_seen.add(status)
            emit_lan_notice(status, self.operator_registry, self.dashboard_port)

    def _lan_notice_loop(self):
        # Independent from the sole registration writer. A slow TLS probe or
        # stderr cannot postpone terminal publication or compute completion.
        while not self._stop.is_set() and self._terminal is None:
            self._lan_notice_wake.wait(30)
            self._lan_notice_wake.clear()
            if self._stop.is_set():
                return
            if self.last_observation is not None:
                if self.startup_options is not None:
                    if self._observe_startup():
                        return
                else:
                    self._observe_lan_startup()
            if "local_https_verified" in self._lan_notice_seen:
                return

    def configure_documents(self, meter_path, audit_path):
        """Bind the producer's exact run-local sources before starting."""
        if self._thread is not None or self._document_reporter is not None:
            return
        if self._deferred:
            self._document_sources = (meter_path, audit_path)
            return
        self._bind_documents(meter_path, audit_path)

    def _bind_documents(self, meter_path, audit_path):
        binding = {}
        if self.operator_registry is not None or self.history_config is not None:
            binding["expected_config"] = managed_config_digest(
                self.operator_registry, self.dashboard_port, history=self.history_config,
                maintenance_days=self.maintenance_days, maintenance_interval=self.maintenance_interval)
        from czjLLM.job_manager.central_document_reporter import CentralDocumentReporter
        self._document_reporter = CentralDocumentReporter(
            self.runtime_dir, self.run_id, self.generation, meter_path, audit_path, **binding)
        from czjLLM.job_manager.central_quality_reporter import CentralQualityReporter
        self._quality_reporter = CentralQualityReporter(
            self.runtime_dir, self.run_id, self.generation, audit_path, **binding)

    def start(self, scheduled_bar, completed_bar):
        if self._thread is not None:
            return
        self._bars = (scheduled_bar, completed_bar)
        self._thread = threading.Thread(
            target=self._run, args=(scheduled_bar, completed_bar),
            name="glm-central-reporter", daemon=True)
        self._thread.start()
        if not self._deferred:
            self._start_observers()

    def _start_observers(self):
        if self.startup_options is not None or type(self.operator_registry) is LanMonitorTLS:
            try:
                self._lan_notice_thread = threading.Thread(
                    target=self._lan_notice_loop, name="glm-central-lan-notice", daemon=True)
                self._lan_notice_thread.start()
            except RuntimeError:
                self._lan_notice_thread = None
        if self._document_reporter is not None:
            try:
                self._document_reporter.start()
            except Exception:
                pass
        if self._quality_reporter is not None:
            try:
                self._quality_reporter.start()
            except Exception:
                pass

    def _run(self, scheduled_bar, completed_bar):
        if self._deferred:
            options = self._read_options()
            if options is None or self._stop.is_set():
                return
            self.startup_options = options
            self.runtime_dir, self.dashboard_port = options.runtime, options.port
            self.operator_registry, self.history_config = options.transport, options.history
            self.maintenance_days, self.maintenance_interval = options.maintenance_days, options.maintenance_interval
            if self._document_sources is not None:
                try:
                    self._bind_documents(*self._document_sources)
                except Exception:
                    pass
            self._start_observers()
        previous = None
        sequence = 0
        while not self._stop.is_set():
            terminal = self._terminal
            state = terminal[0] if terminal is not None else "running"
            try:
                # Terminal counters are frozen by the caller at the explicit
                # transition. Never derive them from subsequent worker activity.
                if terminal is None:
                    counts = (scheduled_bar.total, scheduled_bar.n, completed_bar.n)
                    if self._terminal is not None:
                        continue
                else:
                    counts = terminal[1]
                if counts is None:
                    if previous is None:
                        raise ValueError("no observed counters")
                    counts = (previous.total, previous.scheduled, previous.completed)
                obs = RunObservation(sequence, *counts, state)
                if previous is not None and (
                        obs.scheduled < previous.scheduled
                        or obs.completed < previous.completed):
                    if terminal is None:
                        raise ValueError("counter regression")
                    # Preserve the entire last valid observation, never
                    # manufacture a mixed or regressed set of counters.
                    obs = RunObservation(sequence, previous.total,
                                         previous.scheduled, previous.completed, state)
                previous = obs
                sequence += 1
                self.last_observation = obs
                self.last_status = publish_reconnecting(
                    self.runtime_dir, self.run_id, self.generation, obs,
                    idle_timeout=self.idle_timeout, dashboard_port=self.dashboard_port,
                    **({"startup_receipt": self._startup_receipt}
                       if self.startup_options is not None else {}),
                    **({"operator_registry": self.operator_registry} if self.operator_registry is not None else {}),
                    **({"history_config": self.history_config} if self.history_config is not None else {}),
                    **({"maintenance_days": self.maintenance_days,
                        "maintenance_interval": self.maintenance_interval}
                       if self.maintenance_days is not None else {}))
            except Exception:
                self.last_status = None
            if self.startup_options is not None or type(self.operator_registry) is LanMonitorTLS:
                self._lan_notice_wake.set()
            if state != "running":
                return
            # A terminal request received during IPC wakes the single writer.
            if self._terminal is None:
                self._wake.wait(self.interval)
                self._wake.clear()

    def finish(self, state):
        """Freeze first explicit terminal state; delivery remains best effort."""
        if state not in ("completed", "failed", "cancelled", "interrupted"):
            return
        if self._thread is None or not self._thread.is_alive():
            return
        if self._terminal is None:
            counts = None
            try:
                scheduled, completed = self._bars
                observed = RunObservation(0, scheduled.total, scheduled.n, completed.n, state)
                counts = (observed.total, observed.scheduled, observed.completed)
            except Exception:
                # The single writer may fall back to its last valid observation.
                pass
            self._terminal = (state, counts)
            self._wake.set()
            self._lan_notice_wake.set()
        self._thread.join(timeout=2)

    def close(self):
        """No terminal inference on exceptional unwind or lost contact."""
        self._stop.set()
        self._wake.set()
        self._lan_notice_wake.set()
        if self._document_reporter is not None:
            self._document_reporter.close()
        if self._quality_reporter is not None:
            self._quality_reporter.close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.1)
