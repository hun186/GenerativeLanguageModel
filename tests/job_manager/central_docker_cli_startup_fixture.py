"""Run the real GLM CLI in Docker and probe its loopback-published HTTPS port."""

import http.client
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sysconfig
from tempfile import TemporaryDirectory
import time


ROOT = Path(__file__).resolve().parents[2]
IMAGE = "python:3.11-slim-trixie"
ADVERTISED = "192.168.254.254"


def docker(*args, timeout=90):
    result = subprocess.run(["docker", *args], text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Docker fixture {args[0]} failed ({result.returncode})\n{result.stderr}")
    return result.stdout.strip()


def installed_libraries():
    libraries = subprocess.run(["ldconfig", "-p"], text=True, capture_output=True,
                               check=True, timeout=5).stdout.splitlines()
    bindings = []
    for name in ("libodbc.so.2", "libltdl.so.7"):
        source = next((line.split("=>", 1)[1].strip() for line in libraries
                       if line.strip().startswith(name + " ")), None)
        if source is None:
            raise RuntimeError(f"Missing fixture dependency {name}")
        bindings.extend(("-v", f"{Path(source).resolve()}:/tmp/glm-odbc/{name}:ro"))
    return bindings


def main():
    with TemporaryDirectory(prefix="glm-central-cli-") as directory:
        root = Path(directory)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        container = docker(
            "run", "-d", "--network", "bridge", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
            "-p", f"127.0.0.1:{port}:{port}", "-v", f"{ROOT}:/repo/GenerativeLanguageModel:ro",
            "-v", f"{root}:/fixture", "-w", "/repo/GenerativeLanguageModel",
            "-v", f"{sysconfig.get_path('purelib')}:/deps:ro", *installed_libraries(),
            "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "PYTHONPATH=/deps:/repo:/repo/GenerativeLanguageModel",
            "-e", "LD_LIBRARY_PATH=/tmp/glm-odbc",
            "-e", "HF_HUB_OFFLINE=1", "-e", "CZJLLM_MODEL_ENDPOINT_PROBES=off",
            "-e", "GLM_CENTRAL_FIXTURE_EXCHANGE=/fixture",
            "-e", f"GLM_CENTRAL_FIXTURE_PUBLISHED_PORT={port}",
            IMAGE, "python", "-m", "pytest", "-o", "addopts=", "-o", "cache_dir=/tmp/pytest-cache",
            "-q", "tests/e2e/test_central_monitor_cli_e2e.py", "--basetemp=/tmp/glm-central-e2e",
            "-k", "two_main_programs or approved_lan_cli", timeout=300)
        try:
            assert docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", container) == "bridge"
            assert docker("port", container, f"{port}/tcp") == f"127.0.0.1:{port}"
            deadline = time.monotonic() + 660
            while not (root / "ready").exists():
                if (time.monotonic() >= deadline
                        or docker("inspect", "--format", "{{.State.Running}}", container) != "true"):
                    raise RuntimeError("Container never reached its verified listener\n" + docker("logs", container))
                time.sleep(1)
            tls = ssl.create_default_context(cafile=str(root / "ca.pem"))
            conn = http.client.HTTPSConnection(ADVERTISED, port, context=tls, timeout=5)
            conn._create_connection = lambda address, *a, **kw: socket.create_connection(
                ("127.0.0.1", address[1]), *a, **kw)
            try:
                conn.request("GET", "/api/runs")
                response = conn.getresponse()
                assert response.status == 401 and response.getheader("Cache-Control") == "no-store"
            finally:
                conn.close()
            (root / "probe-ok").touch()
            assert docker("wait", container, timeout=90) == "0", docker("logs", container)
            print("Docker bridge: real GLM CLI, two runs in one singleton, trusted published HTTPS and sink readback passed.")
        finally:
            docker("rm", "-f", container)


if __name__ == "__main__":
    main()
