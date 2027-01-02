"""Shared selection and read-only diagnostics for the Linux central monitor."""

from dataclasses import dataclass
import hmac
import http.client
import os
from pathlib import Path
import socket
import stat
import sys

from czjLLM.cli_tools.central_lan_diagnostics import _local_bind, _tls_probe
from .central_history_config import history_from_environment, managed_config_digest
from .central_lan_tls import LanMonitorTLS
from .central_managed_config import (
    lan_managed_from_environment, maintenance_from_environment, registry_from_environment,
)
from .central_pki import PKIUnavailable
from .central_service import probe_service, query_dashboard_status, query_registry_config, query_service_snapshot

COMMAND = "python -m czjLLM.cli_tools.central_monitor"
LINK = 'python -m czjLLM.job_manager.central_dashboard "/tmp/glm-central-$(id -u)" --link'


@dataclass(frozen=True)
class RuntimeOptions:
    runtime: Path
    mode: str
    port: int | None
    transport: object = None
    history: object = None
    maintenance_days: int | None = None
    maintenance_interval: int = 3600
    problem: str | None = None


def runtime_directory():
    # Match the production singleton, including its root-owned sticky parent.
    root = Path("/tmp")
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or not info.st_mode & stat.S_ISVTX:
        raise ValueError("invalid runtime parent")
    return root / f"glm-central-{os.geteuid()}"


def requested_mode(env):
    ui = env.get("GLM_UI_MODE", "auto").strip().lower()
    if ui == "auto":
        return "desktop_auto" if sys.platform == "win32" else "console_auto"
    if ui == "central":
        if sys.platform != "linux":
            return "linux_required"
        return {"off": "local", "lan": "lan", "mtls": "mtls"}.get(
            env.get("GLM_WEB_REMOTE", "off"), "invalid_remote")
    return ui if ui in ("desktop", "off", "web") else "invalid_mode"


def select_runtime(env, runtime):
    mode = requested_mode(env)
    try:
        lan = lan_managed_from_environment(env, runtime)
        if lan is not None:
            transport, port = lan
            history = history_from_environment(env, runtime, dashboard_port=port, pki_dir=transport.directory)
            return RuntimeOptions(runtime, "lan", port, transport, history)
        if "GLM_CENTRAL_LAN_PKI_DIR" in env:
            raise ValueError("LAN requires an explicit mode")
        configured = registry_from_environment(env)
        days, interval = maintenance_from_environment(env, registry_configured=configured is not None)
        if configured is not None:
            transport, port = configured
            history = history_from_environment(env, runtime, dashboard_port=port, pki_dir=transport.directory)
            return RuntimeOptions(runtime, "mtls", port, transport, history, days, interval)
        port = None
        problem = "invalid_configuration"
        if mode == "local" and env.get("GLM_WEB_HOST", "127.0.0.1") == "127.0.0.1":
            raw = env.get("GLM_WEB_PORT", "9010")
            if raw.isascii() and raw.isdecimal() and len(raw) <= 5 and 1 <= int(raw) <= 65535:
                port, problem = int(raw), None
        # Preserve the existing registry-only fallback for unusable legacy
        # listener options. This does not silently enable HTTP.
        history = history_from_environment(env, runtime, dashboard_port=port)
        return RuntimeOptions(runtime, mode, port, history=history, problem=problem)
    except (OSError, ValueError, RuntimeError, PKIUnavailable):
        return None


def _occupied(host, port):
    target = "127.0.0.1" if host == "0.0.0.0" else host
    try:
        with socket.create_connection((target, port), timeout=0.3):
            return True
    except OSError:
        return False


def _local_http(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", "/api/runs", headers={"Connection": "close"})
        response = conn.getresponse()
        return (response.status == 401 and response.getheader("Cache-Control") == "no-store"
                and response.read(13) == b"unauthorized")
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def observe(options, *, run_id=None, registration_status=None, check_listener=True):
    """Observe only configured endpoints and existing same-UID IPC."""
    result = dict(status="invalid_configuration", registry="not_checked",
                  configuration="not_checked", registration="not_requested",
                  listener="not_checked", namespace_bind="not_checked",
                  port_observation="not_checked", tls="not_checked",
                  host=None, bind=None, port=None, url=None, remote_reachability="unverified",
                  browser_trust="unverified")
    if options is None or options.problem:
        return result
    runtime, config, port = options.runtime, options.transport, options.port
    host = config.host if config is not None else "127.0.0.1"
    bind = config.bind_host if type(config) is LanMonitorTLS else host
    result.update(host=host, bind=bind, port=port, registration=(
        "confirmed" if registration_status in ("accepted", "duplicate") else
        "unconfirmed" if registration_status is not None or run_id else "not_requested"))
    result["namespace_bind"] = "available" if _local_bind(bind) else "unavailable"
    if result["namespace_bind"] == "unavailable":
        result["status"] = "namespace_bind_unavailable"
        return result
    result["port_observation"] = "accepting_connections" if _occupied(bind, port) else "no_connection"
    if not probe_service(runtime):
        result.update(registry="unavailable",
                      status="port_in_use" if result["port_observation"] == "accepting_connections"
                      else "registry_unavailable")
        return result
    result["registry"] = "observed"
    if run_id:
        snapshot = query_service_snapshot(runtime)
        if snapshot and any(row["run_id"] == run_id for row in snapshot["runs"]):
            result["registration"] = "confirmed"
    expected = managed_config_digest(config, port, history=options.history,
        maintenance_days=options.maintenance_days, maintenance_interval=options.maintenance_interval)
    actual = query_registry_config(runtime)
    compatible = (actual is None if expected is None
                  else actual is not None and hmac.compare_digest(actual, expected))
    if not compatible:
        result.update(configuration="mismatch", status="configuration_mismatch")
        return result
    bound = query_dashboard_status(runtime)
    if bound is None:
        result["status"] = "listener_receipt_unavailable"
        return result
    if bound[0] in ("disabled", "port_conflict", "listener_failed"):
        result.update(listener=bound[0], status=bound[0])
        return result
    if bound != (options.mode, port):
        result.update(configuration="mismatch", status="configuration_mismatch")
        return result
    result.update(configuration="matched", listener="reported", status="listener_reported")
    if not check_listener:
        return result
    if options.mode == "mtls":
        result["status"] = "mtls_client_required"
        return result
    if options.mode == "lan":
        result["tls"] = _tls_probe(config, port)
        if result["tls"] != "verified_api_denied":
            result["status"] = result["tls"]
            return result
    elif not _local_http(port):
        result["status"] = "local_http_unverified"
        return result
    scheme = "https" if options.mode == "lan" else "http"
    authority = host if scheme == "https" and port == 443 else f"{host}:{port}"
    result.update(listener="verified", status="listener_verified", url=f"{scheme}://{authority}/")
    return result


MODE_LABELS = {
    "desktop_auto": "自動桌面", "console_auto": "自動終端，中央中控臺未啟用",
    "desktop": "桌面", "off": "終端，中央中控臺未啟用", "web": "單次 Web",
    "local": "中央本機", "lan": "中央 LAN HTTPS", "mtls": "中央 mTLS",
    "invalid_remote": "中央設定不符", "invalid_mode": "監控模式無效", "linux_required": "中央模式需要 Linux",
}
STATUS_HELP = {
    "disabled": "Registry 尚未提供 Web listener。用相同 UID 及設定檢查服務。",
    "invalid_configuration": "設定無法套用。請檢查模式、連線位址、埠、憑證目錄及設定優先序。",
    "registry_unavailable": "找不到可用的同 UID Registry。請檢查 runtime 權限、PKI 及同一容器命名空間。",
    "configuration_mismatch": "現有 Registry 與本次設定不相容。請統一所有程序的環境設定。",
    "namespace_bind_unavailable": "此網路命名空間無法綁定位址。Docker 請分別設定主機識別與容器 bind。",
    "port_in_use": "預期的埠已有 listener，但未確認是本次中控臺。請用 ss 查明擁有者。",
    "port_conflict": "中控臺無法綁定已占用的埠。請先用 ss 確認擁有者，再選用可用埠。",
    "listener_failed": "Registry 已啟動，但 Web listener 啟動失敗。請核對設定及埠。",
    "listener_receipt_unavailable": "Registry 有回應，但版本或狀態無法確認 Web listener。",
    "listener_reported": "Registry 回報 listener。執行 doctor 可驗證本機連線。",
    "local_http_unverified": "本機未驗證 Web 回應。請確認 listener 仍在執行。",
    "ca_unavailable": "本機 CA 無法讀取或不符合安全權限。請核對中央 LAN 的憑證設定。",
    "certificate_verification_failed": "HTTPS 憑證或識別驗證失敗。請核對主機位址與受信任 CA。",
    "https_unavailable": "本機 HTTPS 無法連線。請檢查實際 bind、port mapping 與服務狀態。",
    "unexpected_http_status": "本機 HTTPS 的回應不符合既有授權契約。",
    "mtls_client_required": "Registry 回報 mTLS listener，須使用已註冊的用戶端憑證另行驗證。",
    "listener_verified": "本機已驗證 Web listener。跨主機連線及瀏覽器信任待驗。",
}


def summary(report, *, hide_address=False):
    message = STATUS_HELP[report["status"]]
    if report.get("url") and not hide_address:
        message += f' {report["url"]} 私密連結請在同 UID 私人終端執行 {LINK}。'
    return message
