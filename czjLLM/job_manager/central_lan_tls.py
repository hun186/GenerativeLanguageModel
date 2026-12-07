"""Opt-in Central LAN server TLS; no client certificate or plaintext fallback."""
import ssl
from dataclasses import dataclass
from pathlib import Path

from .central_pki import ensure_server_identity
from .web_monitor_tls import _valid_bind


@dataclass(frozen=True)
class LanMonitorTLS:
    """Explicit server-only TLS, separate from the existing mTLS modes.

    The existing API bearer remains mandatory. No per-user authorization,
    public/wildcard listener, plaintext fallback or implicit PKI replacement.
    """
    host: str
    directory: Path

    def __post_init__(self):
        if not _valid_bind(self.host):
            raise ValueError("LAN HTTPS requires an explicit private IPv4")
        root = Path(self.directory)
        if not root.is_absolute() or root == root.parent or ".." in root.parts:
            raise ValueError("invalid LAN PKI directory")
        object.__setattr__(self, "directory", root)

    def context(self):
        identity = ensure_server_identity(self.directory, self.host)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.verify_mode = ssl.CERT_NONE  # server authentication only
        context.load_cert_chain(str(identity.cert), str(identity.key), password=lambda: b"")
        context.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
        return context


def lan_from_environment(env, runtime_dir, pki_dir=None):
    if (env.get("GLM_WEB_REMOTE") != "lan" or any(key in env for key in (
            "GLM_WEB_TLS_CERT", "GLM_WEB_TLS_KEY", "GLM_WEB_CLIENT_CA",
            "GLM_CENTRAL_OPERATOR_PKI_DIR", "GLM_CENTRAL_SERVER_CA_SHA256",
            "GLM_CENTRAL_CLIENT_CA_SHA256", "GLM_CENTRAL_MAINTENANCE_DAYS",
            "GLM_CENTRAL_MAINTENANCE_INTERVAL"))):
        raise ValueError("explicit LAN HTTPS cannot mix with mTLS configuration")
    root = Path(pki_dir) if pki_dir is not None else Path.home()/".glm-central-lan-pki"
    # Keep private keys outside transient runtime and checkout. Resolve only
    # for overlap checks; the PKI provider checks the original path's safety.
    resolved = root.resolve()
    for other in (Path(runtime_dir).resolve(), Path(__file__).resolve().parents[2]):
        if resolved == other or resolved in other.parents or other in resolved.parents:
            raise ValueError("LAN PKI must be separate from runtime and checkout")
    return LanMonitorTLS(env.get("GLM_WEB_HOST", "127.0.0.1"), root)

