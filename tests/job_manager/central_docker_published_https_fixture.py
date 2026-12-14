"""Required Hosted disposable Docker bridge/published HTTPS proof.

Real container, real managed daemon/PKI, verified TLS over Docker host port.
Host publish is loopback-only: not physical LAN, Windows, GPU or sink UAT.
No Docker socket inside container, no production container/credentials.
"""
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
from urllib.parse import urlsplit


IMAGE = "python:3.11-bookworm"
ADVERTISED = "192.168.254.254"  # isolated fixture identity, not the runner address
RUN_ID = "1" * 32
GEN = "2" * 32
ROOT = Path(__file__).resolve().parents[2]


def docker(*args, timeout=90):
    result = subprocess.run(["docker", *args], capture_output=True, text=True,
                            timeout=timeout, check=False)
    if result.returncode:
        # Do not print subprocess output or private access links.
        raise RuntimeError("Docker fixture operation failed: " + args[0])
    return result.stdout.strip()


def main():
    container = None
    with tempfile.TemporaryDirectory(prefix="glm-docker-") as work:
        root = Path(work)
        hostfile = root / "host.txt"
        hostfile.write_text(ADVERTISED + "\n", encoding="ascii")
        hostfile.chmod(0o600)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        try:
            docker("pull", IMAGE, timeout=300)
            container = docker(
                "run", "-d", "--rm", "--network", "bridge",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "-p", f"127.0.0.1:{port}:{port}",
                "-v", f"{ROOT}:/repo:ro", "-v", f"{root}:/fixture",
                "-e", "PYTHONPATH=/repo", "-e", "GLM_UI_MODE=central",
                "-e", "GLM_WEB_REMOTE=lan",
                "-e", "GLM_CENTRAL_LAN_HOST_FILE=/fixture/host.txt",
                "-e", "GLM_CENTRAL_LAN_PKI_DIR=/fixture/pki",
                "-e", f"GLM_WEB_PORT={port}", "--entrypoint", "/bin/sleep",
                IMAGE, "180")
            if docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", container) != "bridge":
                raise AssertionError("expected bridge networking")
            assert docker("port", container, f"{port}/tcp") == f"127.0.0.1:{port}"
            docker("exec", container, "openssl", "version")
            start = """
import os
from pathlib import Path
from czjLLM.job_manager.central_managed_config import lan_managed_from_environment
from czjLLM.job_manager.central_service_client import ensure_service, publish_reconnecting
from czjLLM.job_manager.central_service import query_dashboard_link, query_registry_config
from czjLLM.job_manager.central_history_config import managed_config_digest
from czjLLM.job_manager.central_run_registry import RunObservation
runtime = Path('/fixture/run')
cfg, port = lan_managed_from_environment(os.environ, runtime)
assert cfg.bind_host == '0.0.0.0'
assert cfg.host == '192.168.254.254'
assert ensure_service(runtime, idle_timeout=90, startup_timeout=10,
                      dashboard_port=port, operator_registry=cfg)
assert query_registry_config(runtime) == managed_config_digest(cfg, port)
assert publish_reconnecting(runtime, '1'*32, '2'*32, RunObservation(1, 2, 1, 0),
                            dashboard_port=port, operator_registry=cfg) == 'accepted'
print(query_dashboard_link(runtime))
"""
            private_link = docker("exec", container, "python", "-c", start, timeout=40)
            url = urlsplit(private_link)
            assert url.scheme == "https" and url.hostname == ADVERTISED and url.port == port
            assert len(url.fragment) == 43
            verified = ssl.create_default_context(cafile=str(root/"pki"/"identity-v1"/"ca.pem"))
            assert verified.check_hostname and verified.verify_mode == ssl.CERT_REQUIRED

            def request(path, *, token=None, extra=None, method="GET", context=verified,
                        cookie_receipt=False):
                headers = {} if token is None else {"Authorization": "Bearer " + token}
                headers.update(extra or {})
                conn = http.client.HTTPSConnection(ADVERTISED, port, context=context, timeout=5)
                # Real connection to the published host port, with external IP SAN and Host.
                conn._create_connection = lambda address, *a, **kw: socket.create_connection(
                    ("127.0.0.1", address[1]), *a, **kw)
                try:
                    conn.request(method, path, headers=headers)
                    res = conn.getresponse()
                    data = res.read(128 * 1024 + 1)
                    assert len(data) <= 128 * 1024
                    assert res.getheader("Cache-Control") == "no-store"
                    if cookie_receipt:
                        return res.status, data, res.getheader("Set-Cookie")
                    return res.status, data
                finally:
                    conn.close()

            assert request("/api/runs")[0] == 401
            assert request("/api/runs", token="wrong")[0] == 401
            assert request("/api/runs", token=url.fragment, extra={"Host": "example.invalid"})[0] == 403
            assert request("/api/runs", token=url.fragment, extra={"Origin": "https://example.invalid"})[0] == 403
            assert request("/api/runs", token=url.fragment, method="POST")[0] == 405
            status, raw = request("/api/runs", token=url.fragment)
            assert status == 200 and RUN_ID.encode() in raw
            assert url.fragment.encode() not in raw
            origin = {"Origin":f"https://{ADVERTISED}:{port}","Sec-Fetch-Site":"same-origin"}
            status, _, cookie = request("/api/auth/login", token=url.fragment, extra=origin,
                                        method="POST", cookie_receipt=True)
            assert status == 204 and cookie
            assert cookie.endswith("; Path=/; Secure; HttpOnly; SameSite=Strict")
            assert "Domain=" not in cookie and "Max-Age=" not in cookie and "Expires=" not in cookie
            browser = {"Cookie":cookie.split(";",1)[0],"Sec-Fetch-Site":"same-origin"}
            status, raw = request("/api/runs",extra=browser)
            assert status == 200 and RUN_ID.encode() in raw
            assert request("/api/runs",extra={"Cookie":browser["Cookie"]})[0] == 401
            assert request("/api/runs",token=url.fragment,extra=browser)[0] == 401
            assert request("/api/auth/logout",method="POST",extra=browser)[0] == 403
            status, _, cleared = request("/api/auth/logout",method="POST",
                                         extra={**origin,**browser},cookie_receipt=True)
            assert status == 204 and cleared.endswith("; Max-Age=0")
            assert request("/api/runs",extra=browser)[0] == 401
            assert request("/api/runs",token=url.fragment)[0] == 200
            untrusted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            try:
                request("/", context=untrusted)
            except ssl.SSLCertVerificationError:
                pass
            else:
                raise AssertionError("untrusted CA was accepted")
            print("CENTRAL_DOCKER_PUBLISHED_HTTPS=" + json.dumps({
                "bridge": True, "published_loopback": True,
                "managed_daemon": True, "verified_tls": True,
                "authorized_live_read": True, "unauthorized_denied": True,
                "wrong_host_origin_denied": True, "write_denied": True,
                "session_login_cookie_read_logout_revocation": True,
                "untrusted_ca_denied": True, "physical_lan_verified": False,
                "windows_verified": False, "production_deployed": False,
            }, sort_keys=True), flush=True)
        finally:
            if container:
                # Only remove the unique container created by this fixture.
                docker("rm", "-f", container, timeout=30)


if __name__ == "__main__":
    main()
