"""Explicit registry-backed mTLS admission for the standalone dashboard."""
from dataclasses import dataclass
import hashlib
import hmac
import ssl

from czjLLM.job_manager.central_operator_enrollment import OPERATOR_ID, PIN
from czjLLM.job_manager.central_operator_management import manage_operator, _management_roots
from czjLLM.job_manager.central_pki import (
    PKIUnavailable, MAX_FILE_BYTES, _settings, _trusted_parent, _private_dir, _acquire, _validate, _leaf_state,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable
from czjLLM.job_manager.web_monitor_tls import MonitorTLS


@dataclass(frozen=True)
class OperatorRegistryTLS:
    directory: str
    host: str
    server_pin: str
    client_pin: str

    def __post_init__(self):
        if any(type(pin) is not str or not PIN.fullmatch(pin)
               for pin in (self.server_pin, self.client_pin)):
            raise ValueError("explicit CA fingerprints required")
        _settings(self.directory, self.host)

    def context(self):
        return self.context_state()[0]

    def context_state(self):
        """Build a fresh context and matching leaf metadata under one PKI lease."""
        root, executable = _settings(self.directory, self.host)
        try:
            _trusted_parent(root)
            _private_dir(root)
            with _acquire(root):
                server, client, server_pin, _, _ = _management_roots(
                    executable, root, self.server_pin, self.client_pin)
                identity = _validate(executable, server, self.host)
                if not hmac.compare_digest(identity.ca_sha256, server_pin):
                    raise PKIUnavailable("server identity pin mismatch")
                pin, _, expiry = _leaf_state(executable, server)
                context = MonitorTLS(self.host, str(identity.cert), str(identity.key),
                                     str(client/"ca.pem")).context()
                return context, pin, expiry
        except (OSError, ValueError, SingletonUnavailable):
            raise PKIUnavailable("registry TLS unavailable") from None

    def allows(self, connection, *, cancel_event=None):
        """Check the actual peer on every GET; never trust HTTP identity data.

        The decision is at request admission. A request already admitted may
        finish if a later management action revokes the identity.
        """
        if (not isinstance(connection, ssl.SSLSocket)
                or (cancel_event is not None and cancel_event.is_set())):
            return False
        try:
            der = connection.getpeercert(binary_form=True)
            peer = connection.getpeercert()
            if type(der) is not bytes or not 0 < len(der) <= MAX_FILE_BYTES:
                return False
            subject = peer.get("subject", ())
            # Enrollment issues precisely one admin-selected CN. It is only
            # a locator; authorization requires the exact registered DER hash.
            if len(subject) != 1 or len(subject[0]) != 1:
                return False
            name, operator_id = subject[0][0]
            if name != "commonName" or type(operator_id) is not str or not OPERATOR_ID.fullmatch(operator_id):
                return False
            status = manage_operator(self.directory, operator_id, self.server_pin, self.client_pin,
                                     **({"cancel_event": cancel_event} if cancel_event is not None else {}))
            return (cancel_event is None or not cancel_event.is_set()) and status.status == "valid" and hmac.compare_digest(
                status.certificate_sha256, hashlib.sha256(der).hexdigest())
        except (OSError, ValueError, TypeError, AttributeError, PKIUnavailable, SingletonUnavailable):
            return False
