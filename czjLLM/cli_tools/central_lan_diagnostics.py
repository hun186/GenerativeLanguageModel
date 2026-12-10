"""Read-only local LAN HTTPS diagnostics; never starts or reconfigures GLM."""
import argparse
import hmac
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import sys

from czjLLM.job_manager.central_managed_config import (
    lan_managed_from_environment,
)
from czjLLM.job_manager.central_history_config import history_from_environment, managed_config_digest
from czjLLM.job_manager.central_service import probe_service, query_registry_config
from czjLLM.job_manager.central_pki import (
    IDENTITY, PKIUnavailable, _trusted_parent, _private_dir, _private_file,
)


def _local_bind(host):
    # Temporary UDP bind, no send/listen; checks current namespace only.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((host, 0))
        return True
    except OSError:
        return False


def _tls_probe(config, port):
    # Read existing public CA only, no provisioning, lease, keys or bearer.
    ca = config.directory / IDENTITY / "ca.pem"
    try:
        _trusted_parent(config.directory)
        _private_dir(config.directory)
        _private_dir(ca.parent)
        _private_file(ca)
        pem = ca.read_text(encoding="ascii")
        if pem.count("-----BEGIN CERTIFICATE-----") != 1 or pem.count("-----END CERTIFICATE-----") != 1:
            return "ca_unavailable"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_verify_locations(cadata=pem)
    except (OSError, ValueError, PKIUnavailable):
        return "ca_unavailable"
    conn = http.client.HTTPSConnection(config.host, port, context=context, timeout=3)
    # Local listener probe preserves advertised TLS identity and HTTP Host.
    if config.bind_host != config.host:
        target = "127.0.0.1" if config.bind_host == "0.0.0.0" else config.bind_host
        conn._create_connection = lambda address, *a, **kw: socket.create_connection(
            (target, address[1]), *a, **kw)
    try:
        conn.request("GET", "/api/runs", headers={"Connection": "close"})
        response = conn.getresponse()
        return "verified_api_denied" if response.status == 401 else "unexpected_http_status"
    except ssl.SSLCertVerificationError:
        return "certificate_verification_failed"
    except (OSError, ValueError, http.client.HTTPException):
        return "https_unavailable"
    finally:
        conn.close()


def collect(runtime, env):
    result = {"schema": 1, "scope": "local_lan_diagnostics",
              "status": "invalid_configuration", "host": None, "port": None,
              "namespace_bind": "not_checked", "bind_host": None, "container_hint": None,
              "registry": "not_checked", "configuration": "not_checked",
              "https": "not_checked", "windows_reachability_verified": False,
              "browser_trust_verified": False, "production_deployed": False}
    if sys.platform != "linux":
        return result
    result["container_hint"] = (
        "container_marker_present" if any(Path(p).exists() for p in
                                          ("/.dockerenv", "/run/.containerenv"))
        else "unknown"
    )
    try:
        runtime = Path(runtime)
        if not runtime.is_absolute() or ".." in runtime.parts:
            return result
        if env.get("GLM_UI_MODE", "auto").strip().lower() != "central":
            return result
        configured = lan_managed_from_environment(env, runtime)
        if configured is None:
            return result
        config, port = configured
        history = history_from_environment(env, runtime, dashboard_port=port, pki_dir=config.directory)
        expected = managed_config_digest(config, port, history=history)
    except (OSError, ValueError, RuntimeError):
        return result
    result["host"], result["port"] = config.host, port
    result["bind_host"] = config.bind_host
    result["namespace_bind"] = "available" if _local_bind(config.bind_host) else "unavailable"
    if not probe_service(runtime):
        result["registry"] = "unavailable"
        result["status"] = "registry_unavailable"
        return result
    result["registry"] = "observed"
    actual = query_registry_config(runtime)
    if actual is None or not hmac.compare_digest(actual, expected):
        result["configuration"] = "mismatch_or_unavailable"
        result["status"] = "configuration_mismatch"
        return result
    result["configuration"] = "matched"
    if result["namespace_bind"] != "available":
        result["status"] = "namespace_bind_unavailable"
        return result
    result["https"] = _tls_probe(config, port)
    result["status"] = ("local_https_verified" if result["https"] == "verified_api_denied"
                        else "local_https_unverified")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime_dir", nargs="?", default=None)
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        print(json.dumps({"schema": 1, "status": "linux_required"}))
        return 2
    from czjLLM.utilities.env_overrides import load_czjllm_env_files_once
    try:
        load_czjllm_env_files_once()
        result = collect(args.runtime_dir or f"/tmp/glm-central-{os.geteuid()}", os.environ)
    except (OSError, ValueError, RuntimeError):
        result = {"schema": 1, "status": "invalid_or_unavailable"}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":"), allow_nan=False))
    return 0 if result["status"] == "local_https_verified" else 3


if __name__ == "__main__":
    raise SystemExit(main())
