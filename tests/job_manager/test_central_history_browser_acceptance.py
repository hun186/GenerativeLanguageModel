"""Opt-in real Chromium browser + owned Central service + disposable SQLite.

No production paths, LLMs, SQL/ES services, browser profile reuse, or saved
access links. The designated Hosted CI step must fail if ChromeDriver or
Chrome is absent; ordinary test collection does not require them.
"""
import http.client
import ipaddress
import json
import re
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager

import pytest
import psutil
from urllib.parse import urlsplit

from czjLLM.job_manager.central_run_registry import RunRegistry, RunObservation
from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
from czjLLM.job_manager.central_snapshot import encode_snapshot
from czjLLM.job_manager.central_terminal_history import project_terminal_history, decode_terminal_history
from czjLLM.job_manager.central_terminal_history_store import (
    initialize_disposable_history_v2, append_disposable_history_v2,
)
from czjLLM.job_manager.central_history_path import HISTORY_FILENAME, read_offline_history_page_v2
from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
from czjLLM.job_manager.central_service import (
    probe_service, publish_service, publish_diagnostic, query_dashboard_link,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("CZJLLM_HISTORY_BROWSER_FIXTURE") != "1",
    reason="explicit Linux disposable browser acceptance only",
)


def _until(fn, *, timeout=12, stage=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(.05)
    pytest.fail("bounded browser/fixture condition not observed"+(" / "+stage if stage else ""), pytrace=False)


def _decode_driver_reply(status, raw, stage):
    """Strict W3C envelope; classify failure without exposing raw replies."""
    prefix = "WebDriver " + stage + " HTTP " + str(status) + ": "
    if len(raw) > 512*1024:
        raise RuntimeError(prefix+"response_over_budget")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise RuntimeError(prefix+"non_json_response") from None
    if type(data) is not dict or "value" not in data:
        raise RuntimeError(prefix+"missing_w3c_value")
    value = data["value"]
    if status != 200:
        code = value.get("error") if isinstance(value, dict) else None
        known = {"unknown error", "timeout", "invalid session id",
                 "session not created", "no such window", "no such element",
                 "element not interactable", "element click intercepted",
                 "invalid argument", "javascript error"}
        category = code if isinstance(code, str) and code in known else "other"
        msg = value.get("message", "") if isinstance(value, dict) else ""
        network = next((item for item in (
            "ERR_NAME_NOT_RESOLVED", "ERR_CONNECTION_REFUSED",
            "ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED",
            "ERR_TIMED_OUT", "ERR_ADDRESS_UNREACHABLE",
            "ERR_BLOCKED_BY_CLIENT", "ERR_SSL_PROTOCOL_ERROR",
            "ERR_CERT_AUTHORITY_INVALID", "ERR_PROXY_CONNECTION_FAILED",
        ) if isinstance(msg, str) and re.search(r"\b"+item+r"\b", msg)), "unspecified")
        startup = next((label for phrase,label in (
            ("DevToolsActivePort", "devtools_port"),
            ("Chrome failed to start", "chrome_start"),
            ("Chrome instance exited", "chrome_exit"),
            ("only supports Chrome version", "version_mismatch"),
            ("user data directory is already in use", "profile_in_use"),
            ("unable to connect to renderer", "renderer_connection"),
        ) if isinstance(msg, str) and phrase in msg), "unspecified")
        raise RuntimeError(prefix+category+" / "+network+" / "+startup)
    return value


def test_history_webdriver_response_classification():
    assert _decode_driver_reply(200,b'{"value":null}',"session_command") is None
    assert _decode_driver_reply(200,b'{"value":{"sessionId":"fixture"}}',"create_session") == {"sessionId":"fixture"}
    for status,raw,expected in (
        (500,b'private invalid response',"non_json_response"),
        (200,b'{"private":"never emit"}',"missing_w3c_value"),
        (500,b'{"value":{"error":"session not created","message":"Chrome instance exited PRIVATE"}}',"chrome_exit"),
        (500,b'{"value":{"error":"unknown error","message":"net::ERR_NAME_NOT_RESOLVED PRIVATE"}}',"ERR_NAME_NOT_RESOLVED"),
    ):
        with pytest.raises(RuntimeError) as exc:
            _decode_driver_reply(status,raw,"create_session")
        assert expected in str(exc.value)
        assert "PRIVATE" not in str(exc.value) and "private" not in str(exc.value)


class _Driver:
    """Minimal local W3C WebDriver client; never log raw replies or access URL."""
    def __init__(self, port):
        self.port = port
        self.session = None

    def command(self, method, path, body=None):
        # Use fixed stage names, never the session URL or command arguments.
        stage = ("create_session" if path == "/session" else
                 "readiness" if path == "/status" else "session_command")
        # Chrome startup may be slower on a loaded Hosted runner. Only
        # session creation gets the larger budget; readiness stays short.
        timeout = 75 if stage == "create_session" else 3 if stage == "readiness" else 25
        started = time.monotonic()
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)) as conn:
                data = None if body is None else json.dumps(body).encode("utf-8")
                conn.request(method, path, body=data, headers={
                    "Content-Type":"application/json; charset=utf-8",
                    "Accept":"application/json","Connection":"close"})
                reply = conn.getresponse()
                status = reply.status
                raw = reply.read(512*1024+1)
        except (OSError, http.client.HTTPException) as exc:
            kind = ("timeout" if isinstance(exc, TimeoutError) else
                    "remote_disconnected" if isinstance(exc, http.client.RemoteDisconnected) else
                    "connection_refused" if isinstance(exc, ConnectionRefusedError) else
                    "transport")
            raise RuntimeError("WebDriver "+stage+" "+kind
                               +" (elapsed="+str(round(time.monotonic()-started, 2))
                               +"s, budget="+str(timeout)+"s)") from None
        return _decode_driver_reply(status, raw, stage)

    def ready(self):
        try:
            return self.command("GET", "/status").get("ready") is True
        except RuntimeError:
            return False

    def call(self, method, path, body=None):
        return self.command(method, "/session/"+self.session+path, body)

    def script(self, source):
        return self.call("POST", "/execute/sync", {"script":source,"args":[]})

    def click(self, selector):
        element = self.call("POST", "/element", {"using":"css selector","value":selector})
        self.call("POST", "/element/"+element["element-6066-11e4-a52e-4f735466cecf"]+"/click", {})


def _verify_driver_listeners(process, port):
    # Inspect the owned child, not all host connections. A successful /status
    # alone cannot prove that wildcard or non-loopback listeners are absent.
    # requirements-e2e.txt pins psutil 5.9.5; Process.connections is its API.
    listeners = [c.laddr for c in psutil.Process(process.pid).connections(kind="tcp")
                 if c.status == psutil.CONN_LISTEN]
    if not listeners or any(a.port != port or not ipaddress.ip_address(a.ip).is_loopback
                            for a in listeners):
        pytest.fail("WebDriver listener not exclusively loopback on selected port", pytrace=False)
    if not any(a.ip == "127.0.0.1" for a in listeners):
        pytest.fail("expected IPv4 loopback WebDriver listener absent", pytrace=False)
    print("CENTRAL_HISTORY_WEBDRIVER_LISTENERS=loopback_only")


def _check_dashboard_transport(link):
    parts = urlsplit(link)
    if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port
            or parts.path != "/" or parts.query or parts.username or parts.password
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", parts.fragment)):
        pytest.fail("unexpected disposable dashboard link shape", pytrace=False)
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", parts.port, timeout=3)) as conn:
            conn.request("GET", "/")
            response = conn.getresponse()
            body = response.read(128*1024+1)
            if response.status != 200 or b'id="history-panel"' not in body:
                raise ValueError("unexpected dashboard asset")
        with closing(http.client.HTTPConnection("127.0.0.1", parts.port, timeout=3)) as conn:
            conn.request("GET", "/api/runs", headers={"Authorization":"Bearer "+parts.fragment})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("unexpected authorized snapshot")
            response.read(128*1024+1)
    except (OSError, ValueError, http.client.HTTPException):
        pytest.fail("disposable dashboard HTTP preflight failed", pytrace=False)


@contextmanager
def _browser(profile, *, trusted_ca=None):
    driver_path = shutil.which("chromedriver")
    if driver_path is None and os.environ.get("CHROMEWEBDRIVER"):
        candidate = Path(os.environ["CHROMEWEBDRIVER"]) / "chromedriver"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            driver_path = str(candidate)
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not driver_path or not chrome:
        pytest.fail("required Hosted Chrome/ChromeDriver unavailable", pytrace=False)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    env = None
    if trusted_ca is not None:
        # Dedicated test-only trust DBs; never change the runner/user trust.
        # Cover Chrome's older and current Linux NSS locations.
        certutil = shutil.which("certutil")
        if not certutil:
            pytest.fail("required NSS certutil unavailable", pytrace=False)
        home = profile.parent / (profile.name + "-home")
        home.mkdir(mode=0o700)
        data_home = home / ".local" / "share"
        for db in (home/".pki"/"nssdb", data_home/"pki"/"nssdb"):
            db.mkdir(parents=True, mode=0o700)
            for args in (["-N","--empty-password"], ["-A","-n","GLM disposable CA",
                                                      "-t","C,,","-i",str(trusted_ca)]):
                subprocess.run([certutil,"-d","sql:"+str(db),*args],
                               check=True,timeout=15,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        env = {**os.environ, "HOME":str(home), "XDG_DATA_HOME":str(data_home),
               "XDG_CONFIG_HOME":str(home/".config"), "XDG_CACHE_HOME":str(home/".cache")}
    process = subprocess.Popen([driver_path,"--port="+str(port)],
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               start_new_session=True,env=env)
    driver = _Driver(port)
    try:
        _until(lambda:process.poll() is None and driver.ready())
        _verify_driver_listeners(process, port)
        result = driver.command("POST","/session",{"capabilities":{"alwaysMatch":{
            "browserName":"chrome","acceptInsecureCerts":False,
            "goog:chromeOptions":{"binary":chrome,"args":[
                "--headless=new","--remote-debugging-pipe","--window-size=1280,900","--user-data-dir="+str(profile),
                "--no-first-run","--no-default-browser-check","--disable-background-networking",
                "--disable-sync","--disable-default-apps","--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost, EXCLUDE [::1]",
            ]},
        }}})
        if type(result) is not dict or type(result.get("sessionId")) is not str or not result["sessionId"]:
            pytest.fail("WebDriver create_session missing valid session ID", pytrace=False)
        driver.session = result["sessionId"]
        print("CENTRAL_HISTORY_WEBDRIVER_SESSION=created")
        driver.call("POST","/timeouts",{"pageLoad":10000,"script":3000,"implicit":0})
        _verify_driver_listeners(process, port)
        yield driver
    finally:
        if driver.session is not None:
            try:
                driver.call("DELETE","")
            except RuntimeError:
                pass
        # Only the child process group created above; never discover or stop
        # a user's Chrome instance or reuse their profile.
        try:
            os.killpg(process.pid,signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=3)


def test_central_history_real_browser_service_to_sqlite(tmp_path):
    root = tmp_path / "private history"
    root.mkdir(mode=0o700)
    db = root / HISTORY_FILENAME
    terminal = RunObservation(2,2,2,2,"completed")
    generation = "f"*32
    def rid(n):
        return format(n,"032x")

    # 255 trusted disposable rows seed a full-page boundary; two additional
    # completed rows must arrive through the real service IPC, not direct SQL.
    reg = RunRegistry(clock=lambda:10.)
    for n in range(1,256):
        assert reg.publish(rid(n),generation,terminal,register=True) == "accepted"
    with closing(sqlite3.connect(db)) as con:
        assert initialize_disposable_history_v2(con) == "initialized"
        assert append_disposable_history_v2(con,project_terminal_history(encode_snapshot(reg))) == "accepted"
    db.chmod(0o600)
    source = (
        "import json,sys\n"
        "from czjLLM.job_manager.central_history_fixture import DisposableHistorySession\n"
        "from czjLLM.job_manager.central_service import run_service\n"
        "session=DisposableHistorySession(sys.argv[2],enable_queries=True)\n"
        "status=run_service(sys.argv[1],idle_timeout=6,heartbeat_timeout=240,"
        "dashboard_port=0,_history_fixture=session)\n"
        "print(json.dumps({'service_status':status,'history':session.receipt()}))\n"
    )
    with tempfile.TemporaryDirectory(prefix="glm-browser-") as parent:
        runtime = Path(parent)/"run"
        proc = subprocess.Popen([sys.executable,"-c",source,str(runtime),str(root)],
                                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,text=True)
        try:
            _until(lambda:proc.poll() is None and probe_service(runtime))
            running = RunObservation(1,2,2,1)
            assert publish_service(runtime,rid(300),generation,running,register=True)=="accepted"
            assert publish_service(runtime,rid(256),generation,running,register=True)=="accepted"
            assert publish_diagnostic(runtime,rid(256),generation,DiagnosticObservation(
                1,audit=("observed",4,1,None,None)))=="accepted"
            assert publish_service(runtime,rid(256),generation,terminal)=="accepted"
            assert publish_service(runtime,rid(256),generation,terminal)=="duplicate"
            # The second terminal admission has no observed quality/audit.
            assert publish_service(runtime,rid(257),generation,terminal,register=True)=="accepted"
            link = _until(lambda:query_dashboard_link(runtime))
            _check_dashboard_transport(link)
            with _browser(Path(parent)/"chrome-profile") as browser:
                # Navigate to the actual fixture, never substitute injected DOM.
                browser.call("POST","/url",{"url":link})
                print("CENTRAL_HISTORY_BROWSER_NAVIGATION=completed")
                _until(lambda:browser.script(
                    'return !document.getElementById("history-panel").hidden'))
                assert browser.script('return location.hash===""')
                assert browser.script('return document.getElementById("history-status").textContent==="尚未查詢"')
                assert browser.script('return document.getElementById("history-data").children.length===0')
                browser.click("#history-first")
                _until(lambda:browser.script(
                    'return document.getElementById("history-status").textContent==="本頁查詢完成（256 筆）"'))
                assert browser.script('return document.querySelectorAll("#history-data tbody tr").length===256')
                assert browser.script('return document.querySelector("#history-data tbody tr:last-child td").textContent==="'+rid(256)+'"')
                assert browser.script('return document.getElementById("history-data").textContent.includes("25.00% (1/4)")')
                assert browser.script('return !document.getElementById("history-next").disabled')
                browser.click("#history-next")
                _until(lambda:browser.script(
                    'return document.getElementById("history-status").textContent==="本頁查詢完成（1 筆）"'))
                assert browser.script('return document.querySelector("#history-data tbody tr td").textContent==="'+rid(257)+'"')
                assert browser.script('return document.getElementById("history-data").textContent.includes("未知")')
                assert browser.script('return document.getElementById("history-next").disabled')
                browser.click("#history-reload")
                _until(lambda:browser.script(
                    'return document.getElementById("history-status").textContent==="本頁查詢完成（1 筆）"'))
                assert browser.script('return document.querySelector("#history-data tbody tr td").textContent==="'+rid(257)+'"')
                # A full real browser reload has no fragment credential.
                browser.call("POST","/refresh",{})
                _until(lambda:browser.script(
                    'return document.getElementById("history-panel").hidden&&document.getElementById("history-data").children.length===0'))
                assert browser.script('return location.hash===""')
                assert browser.script('return localStorage.length===0&&sessionStorage.length===0')
            assert publish_service(runtime,rid(300),generation,terminal)=="accepted"
            output,_ = proc.communicate(timeout=15)
            assert proc.returncode==0
            receipt = json.loads(output)
            assert receipt["service_status"]==0
            assert receipt["history"]["status"]=="worker_stopped"
            assert receipt["history"]["admission"]["terminal_accepted"]==3
            assert receipt["history"]["admission"]["admission"]["queued"]==3
            assert receipt["history"]["writer"]["results"]["accepted"]==3
            assert not (runtime/"central-service.sock").exists()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
    first=read_offline_history_page_v2(root)
    rows=decode_terminal_history(first["terminal_packet"])["records"]
    assert len(rows)==256 and rows[-1]["run_id"]==rid(256)
    assert aggregate_history_metrics(first["terminal_packet"],first["metric_packets"])["audit_counts"]=={"calls":4,"failures":1}
    second=read_offline_history_page_v2(root,after=rid(256))
    assert [r["run_id"] for r in decode_terminal_history(second["terminal_packet"])["records"]]==[rid(257),rid(300)]
    assert aggregate_history_metrics(second["terminal_packet"],second["metric_packets"])["audit_counts"] is None
    print("CENTRAL_HISTORY_BROWSER_FIXTURE=real_loopback_browser_service_ipc_sqlite_pass")


def test_history_webdriver_stage_specific_timeout(monkeypatch):
    budgets=[]
    class TimeoutConnection:
        def __init__(self, host, port, *, timeout):
            assert host=="127.0.0.1"
            budgets.append(timeout)
        def request(self, *args, **kwargs):
            raise TimeoutError("private detail")
        def close(self):
            pass
    monkeypatch.setattr(http.client,"HTTPConnection",TimeoutConnection)
    driver=_Driver(12345)
    for method,path,stage,budget in (("GET","/status","readiness",3),
                                      ("POST","/session","create_session",75),
                                      ("GET","/session/fixture/url","session_command",25)):
        with pytest.raises(RuntimeError) as exc:
            driver.command(method,path)
        assert stage+" timeout" in str(exc.value)
        assert "budget="+str(budget)+"s" in str(exc.value)
        assert "private detail" not in str(exc.value)
    assert budgets==[3,75,25]


def test_central_managed_history_runtime_browser(tmp_path,monkeypatch):
    """Real environment selection, detached daemon, reporter, browser and reopen.

    Only the runtime directory and idle/heartbeat reporting cadence are
    overridden for the disposable fixture. No production source or sink.
    """
    from types import SimpleNamespace
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_history_config import managed_config_digest
    from czjLLM.job_manager.central_service import query_registry_config,query_service_snapshot
    from czjLLM.job_manager import central_service_client as launcher

    # Never inherit local monitoring or PKI settings into this test.
    for name in tuple(os.environ):
        if name.startswith(("GLM_CENTRAL_","GLM_WEB_")) or name=="GLM_UI_MODE":
            monkeypatch.delenv(name)
    monkeypatch.setenv("GLM_UI_MODE","central")
    monkeypatch.setenv("GLM_WEB_REMOTE","off")
    monkeypatch.setenv("GLM_WEB_HOST","127.0.0.1")
    original_popen=subprocess.Popen
    with tempfile.TemporaryDirectory(prefix="glm-managed-browser-") as parent:
        parent=Path(parent)
        allowed_runtime=set()
        children=[]
        monitors=[]
        def tracked_popen(args,*a,**kw):
            managed=(isinstance(args,list) and len(args)>=4 and
                     args[1:3]==["-m","czjLLM.job_manager.central_service"])
            if managed:
                assert args[3] in allowed_runtime
            child=original_popen(args,*a,**kw)
            if managed:
                children.append(child)
            return child
        monkeypatch.setattr(launcher.subprocess,"Popen",tracked_popen)

        def make_monitor(runtime,port):
            monitor=CentralRuntimeMonitor.from_environment()
            assert monitor is not None and monitor.dashboard_port==port
            monitor.runtime_dir=runtime
            monitor.idle_timeout=6
            monitor.interval=.25
            monitors.append(monitor)
            return monitor

        def scenario(name,unsafe):
            runtime=parent/("run-"+name)
            store=tmp_path/("history-"+name)
            allowed_runtime.add(str(runtime))
            if unsafe:
                store.mkdir(mode=0o755)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1",0))
                port=reservation.getsockname()[1]
            monkeypatch.setenv("GLM_WEB_PORT",str(port))
            monkeypatch.setenv("GLM_CENTRAL_HISTORY","on")
            monkeypatch.setenv("GLM_CENTRAL_HISTORY_DIR",str(store))
            keeper=make_monitor(runtime,port)
            assert keeper.history_config.directory==store
            if not unsafe:
                assert not store.exists()
            keeper.start(SimpleNamespace(total=2,n=2),SimpleNamespace(n=1))
            _until(lambda:keeper.last_status in ("accepted","duplicate"),timeout=15)
            digest=managed_config_digest(None,port,history=keeper.history_config)
            assert query_registry_config(runtime)==digest
            target=make_monitor(runtime,port)
            completed=SimpleNamespace(n=1)
            target.start(SimpleNamespace(total=2,n=2),completed)
            _until(lambda:target.last_status in ("accepted","duplicate"))
            assert publish_diagnostic(runtime,target.run_id,target.generation,DiagnosticObservation(
                1,audit=("observed",4,1,None,None)),expected_config=digest)=="accepted"
            completed.n=2
            target.finish("completed")
            _until(lambda:any(r["run_id"]==target.run_id and r["state"]=="completed"
                for r in (query_service_snapshot(runtime) or {}).get("runs",[])))
            target.close()
            link=_until(lambda:query_dashboard_link(runtime))
            return keeper,target,store,link

        try:
            keeper,target,store,link=scenario("valid",False)
            _check_dashboard_transport(link)
            with _browser(parent/"profile") as browser:
                browser.call("POST","/url",{"url":link})
                _until(lambda:browser.script('return !document.getElementById("history-health-panel").hidden'))
                browser.click("#history-health-refresh")
                _until(lambda:browser.script('return document.getElementById("history-health-status").textContent.startsWith("可承接")'))
                # A healthy worker may still have a pending write. Refresh
                # manually until the actual accepted outcome is observed.
                def observed_save():
                    if browser.script('return document.getElementById("history-health-refresh").disabled'):
                        return False
                    if browser.script('return [...document.querySelectorAll("#history-health-data dt")].some(e=>e.textContent==="已回報保存成功批次"&&e.nextElementSibling.textContent==="1")'):
                        return True
                    browser.click("#history-health-refresh")
                    return False
                _until(observed_save)
                browser.click("#history-first")
                _until(lambda:browser.script('return document.getElementById("history-status").textContent==="本頁查詢完成（1 筆）"'))
                assert browser.script('return document.querySelector("#history-data tbody tr td").textContent==="'+target.run_id+'"')
                assert browser.script('return document.getElementById("history-data").textContent.includes("25.00% (1/4)")')
                browser.call("POST","/refresh",{})
                _until(lambda:browser.script('return document.getElementById("history-health-panel").hidden&&document.getElementById("history-health-data").children.length===0&&document.getElementById("history-panel").hidden'))
                assert browser.script('return location.hash===""&&localStorage.length===0&&sessionStorage.length===0')
                keeper.finish("completed")
                keeper.close()
                _until(lambda:not probe_service(keeper.runtime_dir),timeout=15)
                page=read_offline_history_page_v2(store)
                rows=decode_terminal_history(page["terminal_packet"])["records"]
                assert {r["run_id"] for r in rows}=={keeper.run_id,target.run_id}
                assert aggregate_history_metrics(page["terminal_packet"],page["metric_packets"])["audit_counts"]=={"calls":4,"failures":1}
                assert list(store.iterdir())==[store/HISTORY_FILENAME]
                # Separate actual daemon with a refused store: same browser
                # can see live status and explicit failure, no history data.
                refused,other,bad,bad_link=scenario("refused",True)
                browser.call("POST","/url",{"url":bad_link})
                _until(lambda:browser.script('return !document.getElementById("history-health-panel").hidden'))
                assert browser.script('return document.getElementById("history-panel")===null')
                browser.click("#history-health-refresh")
                _until(lambda:browser.script('return document.getElementById("history-health-status").textContent.includes("未通過")'))
                assert browser.script('return document.getElementById("history-health-data").textContent.includes("未知")')
                assert browser.script('return document.getElementById("runs").textContent.includes("'+other.run_id+'")')
                refused.finish("completed")
                refused.close()
                _until(lambda:not probe_service(refused.runtime_dir),timeout=15)
                assert list(bad.iterdir())==[]
            assert children and all(child.wait(timeout=5)==0 for child in children)
        finally:
            for monitor in monitors:
                monitor.close()
            # Only process handles actually created by the tracked fixture.
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
    print("CENTRAL_MANAGED_HISTORY_BROWSER_FIXTURE=real_runtime_loopback_health_sqlite_pass")


def test_central_lan_real_browser_session_lifecycle(tmp_path, monkeypatch):
    """Actual trusted TLS Chrome, cookie, reload, tab, logout and denied restore."""
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment, _Handler
    from czjLLM.job_manager.central_history_health import HistoryHealth

    runtime, root = tmp_path/"run", tmp_path/"pki"
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan", "GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    reg = RunRegistry()
    assert reg.publish("a"*32,"b"*32,RunObservation(1,10,5,2),register=True)=="accepted"
    original_send = _Handler._send
    def observed_send(handler, status, content, *args, **kwargs):
        route = handler.path if handler.path in ("/","/dashboard.js","/api/runs",
                                                  "/api/auth/login","/api/auth/logout") else "other"
        if route != "other":
            origin = handler.headers.get_all("Origin")
            site = handler.headers.get_all("Sec-Fetch-Site")
            origin_class = ("exact" if origin==[handler.server.origin] else
                            "absent" if origin is None else "null" if origin==["null"] else "other")
            site_class = ("same_origin" if site==["same-origin"] else
                          "absent" if site is None else "other")
            print("CENTRAL_LAN_BROWSER_HTTP", route, status, origin_class, site_class, flush=True)
        return original_send(handler,status,content,*args,**kwargs)
    monkeypatch.setattr(_Handler,"_send",observed_send)
    with DashboardServer(runtime,0,tls=cfg,snapshot_provider=reg.snapshot,
                         _history_health=HistoryHealth("existing_v2")) as server:
        try:
            server.start_managed()
            ca = root/"identity-v1"/"ca.pem"
            with _browser(tmp_path/"lan-profile", trusted_ca=ca) as browser:
                def logged_in():
                    return browser.script('return document.getElementById("lan-auth-state").textContent==="已登入"&&document.querySelectorAll("#runs article").length===1')
                def logged_out():
                    return browser.script('return !document.getElementById("lan-access").hidden&&document.querySelectorAll("#runs article").length===0')
                # Explicitly distinguish TLS/interstitial from login failure.
                browser.call("POST","/url",{"url":server.origin+"/"})
                assert browser.script('return window.isSecureContext&&!!document.getElementById("lan-access")'), "trusted LAN document not loaded"
                _until(logged_out,stage="initial_unauthenticated_view")
                print("CENTRAL_LAN_BROWSER_STAGE=trusted_document_and_unauthenticated_view",flush=True)
                browser.call("POST","/url",{"url":server.operator_url})
                _until(logged_in,stage="fragment_login")
                print("CENTRAL_LAN_BROWSER_STAGE=fragment_login",flush=True)
                assert browser.script('return location.hash===""&&document.cookie===""&&localStorage.length===0&&sessionStorage.length===0&&window.isSecureContext')
                browser.script("window.__fixtureDocumentMarker=true;")
                browser.call("POST","/refresh",{})
                _until(lambda:browser.script("return window.__fixtureDocumentMarker===undefined") and logged_in(),stage="normal_reload")
                browser.script("window.__fixtureDocumentMarker=true;")
                browser.call("POST","/goog/cdp/execute",{"cmd":"Page.reload","params":{"ignoreCache":True}})
                _until(lambda:browser.script("return window.__fixtureDocumentMarker===undefined") and logged_in(),stage="hard_reload")
                original = browser.call("GET","/window")
                new_tab = browser.call("POST","/window/new",{"type":"tab"})["handle"]
                browser.call("POST","/window",{"handle":new_tab})
                browser.call("POST","/url",{"url":server.origin+"/"})
                _until(logged_in,stage="new_tab")

                # Inject a single transport failure in the actual served page.
                # Dispatch persisted lifecycle events to deterministically test
                # the restore handler; not a claim that Chrome used BFCache.
                browser.script('window.__fixtureFetch=window.fetch;window.fetch=(p,o)=>p==="/api/auth/logout"?Promise.reject(Error("fixture transport")):window.__fixtureFetch(p,o);')
                browser.click("#lan-logout")
                _until(lambda:browser.script('return document.getElementById("lan-auth-state").textContent==="登出未確認"'),stage="logout_fault")
                browser.script('window.dispatchEvent(new PageTransitionEvent("pagehide",{persisted:true}));window.dispatchEvent(new PageTransitionEvent("pageshow",{persisted:true}));')
                assert browser.script('return document.getElementById("lan-auth-state").textContent==="登出未確認"&&!document.getElementById("lan-logout").hidden&&document.querySelectorAll("#runs article").length===0')
                # SEC-01: a valid-shaped but wrong private link must not
                # unlock an unconfirmed logout, even after a restored page.
                wrong = "B"*43 if server.access=="A"*43 else "A"*43
                browser.call("POST","/url",{"url":server.origin+"/#"+wrong})
                _until(lambda:browser.script('return location.hash===""&&document.getElementById("status").textContent.includes("存取碼無效")'),stage="failed_relogin")
                browser.script('window.dispatchEvent(new PageTransitionEvent("pagehide",{persisted:true}));window.dispatchEvent(new PageTransitionEvent("pageshow",{persisted:true}));')
                assert browser.script('return document.getElementById("lan-auth-state").textContent==="登出未確認"&&!document.getElementById("lan-logout").hidden&&document.querySelectorAll("#runs article").length===0')
                browser.script('window.fetch=window.__fixtureFetch;delete window.__fixtureFetch;')
                browser.click("#lan-logout")
                _until(logged_out,stage="logout_retry")
                browser.call("POST","/window",{"handle":original})
                _until(logged_out,timeout=15,stage="other_tab_revocation")
                # Pasted-code path, not only fragment bootstrap.
                field=browser.call("POST","/element",{"using":"css selector","value":"#lan-code"})
                browser.call("POST","/element/"+field["element-6066-11e4-a52e-4f735466cecf"]+"/value",
                             {"text":server.access,"value":list(server.access)})
                browser.click("#lan-access button")
                _until(logged_in,stage="pasted_code_login")
                assert browser.script('return document.getElementById("lan-code").value===""')
                # SEC-04: simulate rejected reauthentication while a valid
                # server cookie remains. Both recovery actions remain visible.
                browser.script('window.__fixtureFetch=window.fetch;window.fetch=(p,o)=>p==="/api/auth/login"?Promise.resolve(new Response(null,{status:503})):window.__fixtureFetch(p,o);')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(lambda:browser.script('return document.getElementById("lan-auth-state").textContent==="登入未確認"&&!document.getElementById("lan-logout").hidden&&!document.getElementById("lan-access").hidden&&document.querySelectorAll("#runs article").length===0'),stage="failed_rotation_ui")
                browser.script('window.fetch=window.__fixtureFetch;delete window.__fixtureFetch;')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(logged_in,stage="explicit_relogin")
                # SEC-05: the actual served history-health panel receives a
                # deterministic auth rejection; all protected views clear.
                browser.script('window.__fixtureFetch=window.fetch;window.fetch=(p,o)=>p==="/api/history-health"?Promise.resolve(new Response(null,{status:401})):window.__fixtureFetch(p,o);')
                browser.click("#history-health-refresh")
                _until(lambda:browser.script('return document.getElementById("lan-auth-state").textContent==="登入未確認"&&!document.getElementById("lan-access").hidden&&document.getElementById("history-health-panel").hidden&&document.querySelectorAll("#runs article").length===0'),stage="health_auth_denied")
                browser.script('window.fetch=window.__fixtureFetch;delete window.__fixtureFetch;')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(logged_in,stage="relogin_after_health_denial")
                # SEC-06: hold only the login acknowledgement in the actual
                # served page, then simulate persisted page lifecycle events.
                # No claim of real BFCache selection or server-side login here.
                browser.script('window.__fixtureFetch=window.fetch;window.__fixtureReads=0;window.fetch=(p,o)=>p==="/api/auth/login"?new Promise(resolve=>{window.__fixtureResolveLogin=resolve;}):(p==="/api/runs"?(window.__fixtureReads++,window.__fixtureFetch(p,o)):window.__fixtureFetch(p,o));')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(lambda:browser.script('return typeof window.__fixtureResolveLogin==="function"'),stage="late_login_pending")
                browser.script('window.dispatchEvent(new PageTransitionEvent("pagehide",{persisted:true}));window.dispatchEvent(new PageTransitionEvent("pageshow",{persisted:true}));window.__fixtureResolveLogin(new Response(null,{status:204}));')
                _until(lambda:browser.script('return document.getElementById("lan-auth-state").textContent==="登入未確認"&&!document.getElementById("lan-logout").hidden&&!document.getElementById("lan-access").hidden'),stage="late_login_discarded")
                browser.script('document.dispatchEvent(new Event("visibilitychange"));')
                assert browser.script('return window.__fixtureReads===0&&document.querySelectorAll("#runs article").length===0')
                browser.script('window.fetch=window.__fixtureFetch;delete window.__fixtureFetch;delete window.__fixtureResolveLogin;')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(logged_in,stage="late_login_explicit_recovery")
                # A foreground event while normally authenticated immediately
                # revalidates instead of depending on the background timer.
                browser.script('window.__fixtureFetch=window.fetch;window.__fixtureReads=0;window.fetch=(p,o)=>(p==="/api/runs"&&window.__fixtureReads++,window.__fixtureFetch(p,o));document.dispatchEvent(new Event("visibilitychange"));')
                _until(lambda:browser.script('return window.__fixtureReads>0') and logged_in(),stage="foreground_revalidation")
                browser.script('window.fetch=window.__fixtureFetch;delete window.__fixtureFetch;')
                # Actual server revocation invalidates the browser's cookie;
                # absolute expiry itself is covered by the session clock test.
                server._browser_sessions.clear()
                _until(logged_out,timeout=15,stage="server_revocation")
                assert browser.script('return localStorage.length===0&&sessionStorage.length===0')
        finally:
            server.close_managed()
    print("CENTRAL_LAN_BROWSER_SESSION=trusted_tls_refresh_hard_reload_tab_logout_restore_revocation_pass")


def test_central_lan_browser_session_restart_and_absolute_expiry(tmp_path):
    """Same real browser/cookie, fixed HTTPS origin, new service generation."""
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    from czjLLM.job_manager.central_browser_session import BrowserSessions

    runtime, root = tmp_path/"run", tmp_path/"pki"
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    reg = RunRegistry()
    assert reg.publish("c"*32,"d"*32,RunObservation(1,10,5,2),register=True)=="accepted"
    first = DashboardServer(runtime,0,tls=cfg,snapshot_provider=reg.snapshot)
    second = None
    first_closed = False
    try:
        first.start_managed()
        port, origin = first.server_port, first.origin
        ca = root/"identity-v1"/"ca.pem"
        prior_ca = ca.read_bytes()
        with _browser(tmp_path/"restart-profile", trusted_ca=ca) as browser:
            def logged_in():
                return browser.script('return document.getElementById("lan-auth-state")?.textContent==="已登入"&&document.querySelectorAll("#runs article").length===1')
            def logged_out():
                return browser.script('return document.getElementById("lan-access")?.hidden===false&&document.querySelectorAll("#runs article").length===0')
            browser.call("POST","/url",{"url":first.operator_url})
            _until(logged_in)
            # Do not erase cookies or replace the profile before restart.
            name = first.browser_cookie_name
            def has_session_cookie():
                cookies = browser.call("GET","/cookie")
                return any(c.get("name")==name and c.get("secure") is True
                           and c.get("httpOnly") is True and c.get("sameSite")=="Strict"
                           and c.get("path")=="/" and c.get("domain")=="127.0.0.1"
                           and "expiry" not in c for c in cookies)
            assert has_session_cookie()
            browser.script("window.__fixtureRestartMarker=true;")
            first.close_managed()
            first_closed = True
            second = DashboardServer(runtime,port,tls=cfg,snapshot_provider=reg.snapshot)
            assert second.origin==origin and second.browser_cookie_name==name
            assert ca.read_bytes()==prior_ca
            # Only the disposable generation gets a short lifetime. Production
            # default remains eight hours; no clock patch or direct revocation.
            ttl = 15
            second._browser_sessions = BrowserSessions(ttl=ttl)
            second.start_managed()
            assert has_session_cookie()
            browser.call("POST","/refresh",{})
            _until(lambda:browser.script("return window.__fixtureRestartMarker===undefined") and logged_out(),stage="restart_document_replaced")
            assert has_session_cookie()
            started = time.monotonic()
            browser.call("POST","/url",{"url":second.operator_url})
            _until(logged_in)
            # Fresh successful read/refresh cannot extend absolute lifetime.
            browser.call("POST","/refresh",{})
            _until(logged_in)
            _until(logged_out, timeout=ttl+15)
            assert time.monotonic()-started>=ttl
            assert browser.script('return location.hash===""&&document.cookie===""&&localStorage.length===0&&sessionStorage.length===0')
    finally:
        if second is not None:
            second.close_managed()
        if not first_closed:
            first.close_managed()
    print("CENTRAL_LAN_BROWSER_RESTART_EXPIRY=same_origin_new_generation_absolute_expiry_pass")


def test_central_lan_real_browser_cookie_recovery(tmp_path):
    """Actual browser stores/clears only its disposable GLM host cookie."""
    from czjLLM.job_manager.central_dashboard import DashboardServer, lan_from_environment
    from czjLLM.job_manager.central_browser_session import BrowserSessions

    runtime, root = tmp_path/"run", tmp_path/"pki"
    cfg = lan_from_environment({"GLM_WEB_REMOTE":"lan","GLM_WEB_HOST":"127.0.0.1"},
                               runtime, root)
    reg = RunRegistry()
    assert reg.publish("e"*32,"f"*32,RunObservation(1,10,5,2),register=True)=="accepted"
    with DashboardServer(runtime,0,tls=cfg,snapshot_provider=reg.snapshot) as server:
        try:
            server._browser_sessions = BrowserSessions(capacity=2)
            server.start_managed()
            with _browser(tmp_path/"recovery-profile", trusted_ca=root/"identity-v1"/"ca.pem") as browser:
                name = server.browser_cookie_name
                def cookie_value(cookie_name):
                    return next((c["value"] for c in browser.call("GET","/cookie")
                                 if c["name"]==cookie_name),None)
                def no_data():
                    return browser.script('return document.querySelectorAll("#runs article").length===0')
                def state():
                    return browser.script('return document.getElementById("lan-auth-state").textContent')
                browser.call("POST","/url",{"url":server.operator_url})
                _until(lambda:state()=="已登入")
                old = cookie_value(name)
                assert old is not None and server._browser_sessions.allows(old)
                browser.call("POST","/cookie",{"cookie":{"name":"glm_fixture_sibling",
                    "value":"preserve","path":"/","secure":True,"sameSite":"Strict"}})
                # Replace only the disposable browser cookie with a malformed
                # value; the original server token remains in its own slot.
                browser.call("POST","/cookie",{"cookie":{"name":name,"value":"corrupt",
                    "path":"/","secure":True,"httpOnly":True,"sameSite":"Strict"}})
                assert cookie_value(name)=="corrupt"
                browser.click("#lan-logout")
                _until(lambda:cookie_value(name) is None and state()=="登出未確認"
                       and no_data(),stage="actual_cookie_recovery")
                assert cookie_value("glm_fixture_sibling")=="preserve"
                assert server._browser_sessions.allows(old)
                assert browser.script('return document.getElementById("status").textContent.includes("撤銷未確認")')
                # Explicit login is allowed, but the unidentified old
                # server session is NOT silently described as revoked.
                browser.call("POST","/url",{"url":server.operator_url})
                _until(lambda:state()=="已登入（先前異常 Session 撤銷未確認）",stage="recovery_login")
                recovered = cookie_value(name)
                assert recovered is not None and recovered!=old
                assert server._browser_sessions.allows(old) and server._browser_sessions.allows(recovered)
                # The store is now full. Actual re-login rotates this
                # browser's valid slot, without evicting the other slot.
                browser.call("POST","/url",{"url":server.operator_url})
                _until(lambda:cookie_value(name) not in (None,recovered)
                       and state()=="已登入（先前異常 Session 撤銷未確認）",
                       stage="full_capacity_browser_rotation")
                rotated = cookie_value(name)
                assert not server._browser_sessions.allows(recovered)
                assert server._browser_sessions.allows(old) and server._browser_sessions.allows(rotated)
                browser.click("#lan-logout")
                _until(lambda:cookie_value(name) is None and no_data()
                       and state()=="尚未登入",stage="recovered_browser_logout")
                assert not server._browser_sessions.allows(rotated)
                assert server._browser_sessions.allows(old)
                assert cookie_value("glm_fixture_sibling")=="preserve"
                assert browser.script('return document.getElementById("status").textContent.includes("先前異常 Session 撤銷仍未確認")&&localStorage.length===0&&sessionStorage.length===0')
        finally:
            server.close_managed()
    print("CENTRAL_LAN_BROWSER_COOKIE_RECOVERY=actual_cookie_clear_sibling_preserved_rotation_uncertainty_pass")
