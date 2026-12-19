"""Explicit approval data for the disposable quality ledger.

A trusted offline caller supplies the authority key and authenticates the actor
outside GLM. The ledger pins the authority when created. No production identity
provider or operator session is configured here.
"""
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
import hashlib
import hmac
import json

from .quality_retry_contract import StateTransitionError, _SHA256, _uuid4


class ResetReason(str, Enum):
    SOURCE_REVIEWED = "SOURCE_REVIEWED"
    RESULT_REVIEWED = "RESULT_REVIEWED"
    SUPERVISOR_APPROVED = "SUPERVISOR_APPROVED"


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _authority_id(key):
    if type(key) is not bytes or len(key) < 32:
        raise StateTransitionError("manual reset authority unavailable")
    return hmac.new(key, b"glm-offline-quality-reset-authority-v1", hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class ResetTarget:
    ledger_id: str = field(repr=False)
    scope_key: str = field(repr=False)
    revision: int

    def __post_init__(self):
        _uuid4(self.ledger_id)
        if (type(self.scope_key) is not str or not _SHA256.fullmatch(self.scope_key)
                or type(self.revision) is not int or not 1 <= self.revision < 2**63 - 1):
            raise StateTransitionError("manual reset target invalid")


@dataclass(frozen=True)
class ManualResetApproval:
    target: ResetTarget = field(repr=False)
    action_id: str = field(repr=False)
    actor_id: str = field(repr=False)
    reason: ResetReason
    signature: str = field(repr=False)

    def __post_init__(self):
        _uuid4(self.action_id)
        _uuid4(self.actor_id)
        if (type(self.target) is not ResetTarget or type(self.reason) is not ResetReason
                or type(self.signature) is not str or not _SHA256.fullmatch(self.signature)):
            raise StateTransitionError("manual reset approval invalid")

    def _signature(self, authority_key):
        payload = asdict(self)
        del payload["signature"]
        return hmac.new(authority_key, b"glm-offline-quality-reset-approval-v1\0" +
                        _canonical(payload).encode("ascii"), hashlib.sha256).hexdigest()

    @classmethod
    def issue(cls, target, *, action_id, actor_id, reason, authority_key):
        """Called by the trusted fixture authority after explicit actor approval."""
        _authority_id(authority_key)
        approval = cls(target, action_id, actor_id, reason, "0" * 64)
        return replace(approval, signature=approval._signature(authority_key))

    def verify(self, target, *, authority_key, authority_id):
        if (self.target != target
                or not hmac.compare_digest(_authority_id(authority_key), authority_id)
                or not hmac.compare_digest(self.signature, self._signature(authority_key))):
            raise StateTransitionError("manual reset approval invalid")


@dataclass(frozen=True)
class ManualResetAudit:
    action_id: str = field(repr=False)
    actor_id: str = field(repr=False)
    reason: ResetReason
    previous_revision: int
    reset_revision: int
    generation: int
    previous_failed_repairs: int
    failure_code: str
    recorded_at_unix: int
