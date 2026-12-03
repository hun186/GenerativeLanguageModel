"""Explicit managed HTTPS configuration identity; no credentials on discovery."""
import hashlib
import json
from pathlib import Path

from czjLLM.job_manager.central_operator_gate import OperatorRegistryTLS

CONFIG_REQUEST = b"registry-config-v2"
MAINTENANCE_DAYS_ENV = "GLM_CENTRAL_MAINTENANCE_DAYS"
MAINTENANCE_INTERVAL_ENV = "GLM_CENTRAL_MAINTENANCE_INTERVAL"


def validate_maintenance_policy(days, interval):
    if (type(interval) is not int or not 1 <= interval <= 86400
            or (days is not None and (type(days) is not int or not 1 <= days <= 90))
            or (days is None and interval != 3600)):
        raise ValueError("invalid TLS maintenance policy")


def maintenance_from_environment(env, *, registry_configured):
    days = env.get(MAINTENANCE_DAYS_ENV)
    interval = env.get(MAINTENANCE_INTERVAL_ENV)
    if days is None and interval is None:
        return None, 3600
    if not registry_configured or days is None:
        raise ValueError("maintenance requires explicit Registry HTTPS and days")
    if (not days.isascii() or not days.isdecimal() or len(days) > 2
            or (interval is not None and (not interval.isascii()
                or not interval.isdecimal() or len(interval) > 5))):
        raise ValueError("invalid maintenance environment")
    result = int(days), int(interval) if interval is not None else 3600
    validate_maintenance_policy(*result)
    return result


def registry_config_digest(registry, port, *, maintenance_days=None, maintenance_interval=3600):
    if type(registry) is not OperatorRegistryTLS or type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("invalid managed registry configuration")
    validate_maintenance_policy(maintenance_days, maintenance_interval)
    value = [2, str(Path(registry.directory)), registry.host, port,
             registry.server_pin, registry.client_pin, maintenance_days, maintenance_interval]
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
