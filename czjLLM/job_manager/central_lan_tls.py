"""Opt-in Central LAN server TLS; no client certificate or plaintext fallback."""
import ssl
import hmac
from dataclasses import dataclass
from pathlib import Path

from .central_pki import (ensure_server_identity, PKIUnavailable, IDENTITY, _settings,
                          _trusted_parent, _private_dir, _acquire, _validate, _leaf_state)
from .central_singleton import SingletonUnavailable
from .web_monitor_tls import _valid_bind
from .central_lan_identity import select_lan_identity


@dataclass(frozen=True)
class LanMonitorTLS:
    """Explicit server-only TLS, separate from the existing mTLS modes.

    The existing API bearer remains mandatory. No per-user authorization,
    public advertised identity, plaintext fallback or implicit PKI replacement.
    A wildcard listener requires an explicit independent bind setting.
    """
    host: str
    directory: Path
    bind_host: str | None = None

    def __post_init__(self):
        if not _valid_bind(self.host):
            raise ValueError("LAN HTTPS requires an explicit private IPv4")
        bind = self.host if self.bind_host is None else self.bind_host
        if not isinstance(bind, str) or (bind != "0.0.0.0" and not _valid_bind(bind)):
            raise ValueError("invalid LAN listener IPv4")
        if bind != self.host and self.host == "127.0.0.1":
            raise ValueError("separate LAN bind requires a private advertised IPv4")
        object.__setattr__(self, "bind_host", bind)
        root = Path(self.directory)
        if not root.is_absolute() or root == root.parent or ".." in root.parts:
            raise ValueError("invalid LAN PKI directory")
        object.__setattr__(self, "directory", root)

    def context(self):
        return self.context_state()[0]

    def context_state(self, *, expected_ca=None):
        """Initial provision only without a pin; subsequent refresh never provisions.

        Build context and leaf metadata under the same persistent PKI lease.
        Keep the running listener's original CA pin for its entire lifetime.
        """
        if expected_ca is None:
            expected_ca = ensure_server_identity(self.directory, self.host).ca_sha256
        root, executable = _settings(self.directory, self.host)
        try:
            _trusted_parent(root)
            _private_dir(root)
            with _acquire(root):
                target = root / IDENTITY
                identity = _validate(executable, target, self.host)
                if not hmac.compare_digest(identity.ca_sha256, expected_ca):
                    raise PKIUnavailable("LAN CA fingerprint mismatch")
                pin, _, expiry = _leaf_state(executable, target)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.verify_mode = ssl.CERT_NONE  # server authentication only
                context.load_cert_chain(str(identity.cert), str(identity.key), password=lambda: b"")
                context.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
                return context, pin, expiry, identity.ca_sha256
        except (OSError, ValueError, SingletonUnavailable):
            raise PKIUnavailable("LAN TLS unavailable") from None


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
    host, default_bind = select_lan_identity(env)
    return LanMonitorTLS(host, root, env.get("GLM_WEB_BIND", default_bind))

