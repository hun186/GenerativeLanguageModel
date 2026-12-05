"""Explicit managed HTTPS configuration identity; no credentials on discovery."""
import hashlib
import json
from pathlib import Path

from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS

CONFIG_REQUEST = b"registry-config-v1"


def registry_config_digest(registry, port):
    if type(registry) is not OperatorRegistryTLS or type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("invalid managed registry configuration")
    value = [1, str(Path(registry.directory)), registry.host, port,
             registry.server_pin, registry.client_pin]
    return hashlib.sha256(json.dumps(value, ensure_ascii=True,
                                     separators=(",", ":")).encode("ascii")).hexdigest()


def registry_from_environment(env):
    """Return None for legacy modes; incomplete explicit requests fail closed."""
    names = ("GLM_CENTRAL_OPERATOR_PKI_DIR", "GLM_CENTRAL_SERVER_CA_SHA256",
             "GLM_CENTRAL_CLIENT_CA_SHA256")
    values = tuple(env.get(name) for name in names)
    if not any(value is not None for value in values):
        return None
    if (env.get("GLM_WEB_REMOTE") != "mtls" or not all(values)
            or any(env.get(key) for key in ("GLM_WEB_TLS_CERT", "GLM_WEB_TLS_KEY", "GLM_WEB_CLIENT_CA"))):
        raise ValueError("incomplete or conflicting managed registry configuration")
    raw_port = env.get("GLM_WEB_PORT", "9010")
    if not raw_port.isascii() or not raw_port.isdecimal() or len(raw_port) > 5:
        raise ValueError("invalid registry port")
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ValueError("invalid registry port")
    return OperatorRegistryTLS(values[0], env.get("GLM_WEB_HOST", "127.0.0.1"),
                               values[1], values[2]), port
