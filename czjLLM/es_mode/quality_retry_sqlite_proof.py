"""Isolated, opt-in, disposable SQLite CAS proof for Issue #313.

NOT a production ES/Queue/LLM retry ledger. This module is not imported by
GLM dispatch. Caller-provided "verified" values and authorizations are NOT
authenticated here; no runtime dispatch may rely on this proof.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from uuid import UUID, uuid4
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from czjLLM.es_mode.quality_retry_contract import (
    RetryIdentity, RetryPolicy, RetryState, Phase, QualityResult,
    StaleRevision, StateTransitionError, observe_initial, claim_quality_repair,
    finalize_quality_repair, reconcile_uncertain,
    normalize_policy_exhaustion, authorized_manual_reset, _SHA256, _uuid4,
)

from .quality_retry_manual_approval import (
    ManualResetApproval, ManualResetAudit, ResetReason, ResetTarget,
    _authority_id, _canonical,
)

_SCHEMA_VERSION = 1
_RECEIPT_SCHEMA_VERSION = 2
_ACCEPTED_RECEIPT_SCHEMA_VERSION = 3
_SEND_RESERVATION_SCHEMA_VERSION = 4
_MANUAL_RESET_SCHEMA_VERSION = 5
_MAX_PAYLOAD = 4096
_FIELDS = (
    "phase", "failed_repairs", "revision", "active_attempt_id",
    "last_quality_failure_code", "manual_reset_generation",
    "last_manual_reset_id",
)


class LedgerUnavailable(StateTransitionError):
    """Fixed, private-data-free failure."""


def _secret(key: bytes) -> bytes:
    if type(key) is not bytes or len(key) < 32:
        raise LedgerUnavailable("ledger secret unavailable")
    return key


def _identity_key(identity: RetryIdentity, secret: bytes) -> str:
    if not isinstance(identity, RetryIdentity):
        raise LedgerUnavailable("ledger identity unverified")
    data = json.dumps(
        [identity.source_document_id, identity.output_col,
         identity.verified_pipeline_sha256, identity.quality_rule_version],
        separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hmac.new(secret, b"glm-quality-ledger-key-v1\0" + data,
                    hashlib.sha256).hexdigest()


def _snapshot_mac(key: str, raw: str, secret: bytes) -> str:
    return hmac.new(
        secret, b"glm-quality-ledger-snapshot-v1\0" +
        key.encode("ascii") + b"\0" + raw.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _key_check(secret: bytes, version: int = _SCHEMA_VERSION) -> str:
    domain = {
        _SCHEMA_VERSION: b"glm-disposable-ledger-key-check-v1",
        _RECEIPT_SCHEMA_VERSION: b"glm-disposable-ledger-key-check-v2",
        _ACCEPTED_RECEIPT_SCHEMA_VERSION: b"glm-disposable-ledger-key-check-v3",
        _SEND_RESERVATION_SCHEMA_VERSION: b"glm-disposable-ledger-key-check-v4",
        _MANUAL_RESET_SCHEMA_VERSION: b"glm-disposable-ledger-key-check-v5",
    }[version]
    return hmac.new(secret, domain, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class LocalRejectionReceipt:
    """Local CAS evidence only, not an authenticated provider/sink receipt."""
    claim_revision: int
    settled_revision: int
    failed_repairs: int
    phase: Phase
    failure_code: str
    max_failed_repairs: int

    def __post_init__(self):
        if (type(self.claim_revision) is not int or self.claim_revision < 2
                or type(self.settled_revision) is not int
                or self.settled_revision - self.claim_revision not in (1, 2)
                or type(self.max_failed_repairs) is not int
                or self.max_failed_repairs not in (1, 2)
                or type(self.failed_repairs) is not int
                or not 1 <= self.failed_repairs <= self.max_failed_repairs
                or self.phase is not (Phase.NEEDS_REVIEW
                                      if self.failed_repairs == self.max_failed_repairs
                                      else Phase.READY)
                or type(self.failure_code) is not str
                or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", self.failure_code)):
            raise LedgerUnavailable("local rejection receipt invalid")


def _receipt_key(identity_key, attempt_id, claim_revision, secret):
    _uuid4(attempt_id)
    if type(claim_revision) is not int or claim_revision < 2:
        raise LedgerUnavailable("local rejection receipt invalid")
    data = json.dumps([identity_key, attempt_id, claim_revision],
                      separators=(",", ":")).encode("ascii")
    return hmac.new(secret, b"glm-quality-rejection-receipt-key-v2\0" + data,
                    hashlib.sha256).hexdigest()


def _receipt_mac(key, raw, secret):
    return hmac.new(secret, b"glm-quality-rejection-receipt-v2\0" +
                    key.encode("ascii") + b"\0" + raw.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _encode_receipt(receipt):
    return json.dumps(dict(claim_revision=receipt.claim_revision,
                           settled_revision=receipt.settled_revision,
                           failed_repairs=receipt.failed_repairs,
                           phase=receipt.phase.value, failure_code=receipt.failure_code,
                           max_failed_repairs=receipt.max_failed_repairs),
                      sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _decode_receipt(raw):
    if type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD:
        raise LedgerUnavailable("local rejection receipt invalid")
    try:
        body = json.loads(raw)
        if type(body) is not dict:
            raise ValueError("invalid receipt")
        body["phase"] = Phase(body["phase"])
        return LocalRejectionReceipt(**body)
    except (ValueError, KeyError, TypeError, OverflowError):
        raise LedgerUnavailable("local rejection receipt invalid") from None


@dataclass(frozen=True)
class LocalAcceptedReceipt:
    """Local fixture CAS record, not authenticated remote write evidence."""
    claim_revision: int
    settled_revision: int
    failed_repairs: int
    generation_id: str = field(repr=False)
    result_sha256: str = field(repr=False)
    action_sha256: str = field(repr=False)
    seq_no: int
    primary_term: int
    version: int

    def __post_init__(self):
        if (type(self.claim_revision) is not int or self.claim_revision < 2
                or type(self.settled_revision) is not int
                or self.settled_revision != self.claim_revision + 1
                or type(self.failed_repairs) is not int
                or self.failed_repairs not in (0, 1)
                or type(self.seq_no) is not int or self.seq_no < 0
                or type(self.primary_term) is not int or self.primary_term < 1
                or type(self.version) is not int or self.version < 1
                or any(type(v) is not str or not re.fullmatch(r"[0-9a-f]{64}", v)
                       for v in (self.result_sha256, self.action_sha256))):
            raise LedgerUnavailable("local accepted receipt invalid")
        try:
            if (type(self.generation_id) is not str
                    or UUID(self.generation_id).version != 4
                    or UUID(self.generation_id).hex != self.generation_id):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise LedgerUnavailable("local accepted receipt invalid") from None


def _accepted_key(identity_key, attempt_id, claim_revision, secret):
    _uuid4(attempt_id)
    if type(claim_revision) is not int or claim_revision < 2:
        raise LedgerUnavailable("local accepted receipt invalid")
    data = json.dumps([identity_key, attempt_id, claim_revision],
                      separators=(",", ":")).encode("ascii")
    return hmac.new(secret, b"glm-quality-accepted-receipt-key-v3\0" + data,
                    hashlib.sha256).hexdigest()


def _accepted_mac(key, raw, secret):
    return hmac.new(secret, b"glm-quality-accepted-receipt-v3\0" +
                    key.encode("ascii") + b"\0" + raw.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _encode_accepted(receipt):
    return json.dumps(vars(receipt), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)


def _decode_accepted(raw):
    if type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD:
        raise LedgerUnavailable("local accepted receipt invalid")
    try:
        body = json.loads(raw)
        if type(body) is not dict:
            raise ValueError
        return LocalAcceptedReceipt(**body)
    except (ValueError, KeyError, TypeError, OverflowError):
        raise LedgerUnavailable("local accepted receipt invalid") from None


@dataclass(frozen=True)
class LocalSendReservation:
    """Conservative local hold, not evidence that a request reached ES."""
    claim_revision: int
    generation_id: str = field(repr=False)
    result_sha256: str = field(repr=False)
    action_sha256: str = field(repr=False)

    def __post_init__(self):
        if (type(self.claim_revision) is not int or self.claim_revision < 2
                or any(type(v) is not str or not re.fullmatch(r"[0-9a-f]{64}", v)
                       for v in (self.result_sha256, self.action_sha256))):
            raise LedgerUnavailable("local send reservation invalid")
        try:
            if (type(self.generation_id) is not str
                    or UUID(self.generation_id).version != 4
                    or UUID(self.generation_id).hex != self.generation_id):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise LedgerUnavailable("local send reservation invalid") from None


def _send_key(identity_key, attempt_id, claim_revision, secret):
    _uuid4(attempt_id)
    if type(claim_revision) is not int or claim_revision < 2:
        raise LedgerUnavailable("local send reservation invalid")
    raw = json.dumps([identity_key, attempt_id, claim_revision],
                     separators=(",", ":")).encode("ascii")
    return hmac.new(secret, b"glm-quality-send-key-v4\0" + raw, hashlib.sha256).hexdigest()


def _send_mac(key, raw, secret):
    return hmac.new(secret, b"glm-quality-send-hold-v4\0" +
                    key.encode("ascii") + b"\0" + raw.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _encode(state: RetryState) -> str:
    body = {name: (state.phase.value if name == "phase" else getattr(state, name))
            for name in _FIELDS}
    return json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _decode(raw: str, identity: RetryIdentity) -> RetryState:
    if type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD:
        raise LedgerUnavailable("ledger snapshot invalid")
    try:
        body = json.loads(raw)
        if not isinstance(body, dict) or set(body) != set(_FIELDS):
            raise ValueError("invalid snapshot")
        body["phase"] = Phase(body["phase"])
        return RetryState(identity=identity, **body)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise LedgerUnavailable("ledger snapshot invalid") from None


def _private_file(path: Path, *, create: bool) -> None:
    # This proof deliberately refuses world-readable/shared directories,
    # symlinks, hardlinks and implicit DB creation. Not an NTFS/SMB guarantee.
    try:
        parent = path.parent
        st = parent.lstat()
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise LedgerUnavailable("private ledger directory required")
        if os.name != "nt" and st.st_mode & 0o077:
            raise LedgerUnavailable("private ledger directory required")
        if create:
            flags = (os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                     getattr(os, "O_NOFOLLOW", 0))
            fd = os.open(path, flags, 0o600)
            os.close(fd)
        target = path.lstat()
        if (not stat.S_ISREG(target.st_mode) or target.st_nlink != 1
                or (os.name != "nt" and target.st_mode & 0o077)):
            raise LedgerUnavailable("private ledger file required")
    except LedgerUnavailable:
        raise
    except OSError:
        raise LedgerUnavailable("private ledger file unavailable") from None


class RecoveryObservation(str, Enum):
    """Local evidence classification only; none authorizes remote work."""
    NO_HOLD_UNVERIFIED = "NO_HOLD_UNVERIFIED"
    HOLD_REQUIRES_REVIEW = "HOLD_REQUIRES_REVIEW"
    LOCAL_ACCEPTED_RECEIPT = "LOCAL_ACCEPTED_RECEIPT"


@dataclass(frozen=True)
class LocalRecoverySnapshot:
    observation: RecoveryObservation
    revision: int
    failed_repairs: int
    phase: Phase


@dataclass(frozen=True)
class LocalQualityStatus:
    phase: Phase
    revision: int
    failed_repairs: int
    reset_generation: int
    last_failure_code: str | None
    review_required: bool
    outstanding_attempt: bool
    send_hold: bool


class DisposableQualityLedger:
    """Explicitly created local fixture; not an ES/Worker authorization API."""

    def __init__(self, path: Path, secret: bytes, *, create: bool = False,
                 receipt_history: bool = False,
                 accepted_receipt_history: bool = False,
                 send_reservation_history: bool = False,
                 manual_reset_audit: bool = False, reset_authority_key: bytes | None = None,
                 read_only: bool = False):
        if (type(receipt_history) is not bool
                or type(accepted_receipt_history) is not bool
                or type(send_reservation_history) is not bool
                or (accepted_receipt_history and not receipt_history)
                or type(manual_reset_audit) is not bool
                or type(read_only) is not bool or type(create) is not bool
                or (read_only and create)
                or (manual_reset_audit and not send_reservation_history)
                or (send_reservation_history and not accepted_receipt_history)
                or ((reset_authority_key is not None) != (create and manual_reset_audit))):
            raise LedgerUnavailable("ledger schema unsupported")
        self._schema_version = (_MANUAL_RESET_SCHEMA_VERSION if manual_reset_audit
                                else _SEND_RESERVATION_SCHEMA_VERSION if send_reservation_history
                                else _ACCEPTED_RECEIPT_SCHEMA_VERSION if accepted_receipt_history
                                else _RECEIPT_SCHEMA_VERSION if receipt_history
                                else _SCHEMA_VERSION)
        self.path = Path(path)
        self.secret = _secret(secret)
        self._read_only = read_only
        self._reset_binding = None
        authority = _authority_id(reset_authority_key) if create and manual_reset_audit else None
        if authority is not None and hmac.compare_digest(self.secret, reset_authority_key):
            raise LedgerUnavailable("manual reset requires an independent authority key")
        _private_file(self.path, create=create)
        connection = self._connect_read_only() if read_only else self._connect()
        try:
            # Explicit creation only: never silently repair or migrate.
            if create:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "CREATE TABLE quality_states ("
                    "identity_key TEXT PRIMARY KEY, revision INTEGER NOT NULL,"
                    "snapshot TEXT NOT NULL, mac TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE quality_seal (id INTEGER PRIMARY KEY,"
                    " check_hmac TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO quality_seal(id,check_hmac) VALUES(1,?)",
                    (_key_check(self.secret, self._schema_version),),
                )
                if self.receipt_history_enabled:
                    connection.execute(
                        "CREATE TABLE quality_rejection_receipts ("
                        "receipt_key TEXT PRIMARY KEY, payload TEXT NOT NULL,"
                        " mac TEXT NOT NULL)")
                if self.accepted_receipt_history_enabled:
                    connection.execute(
                        "CREATE TABLE quality_accepted_receipts ("
                        "receipt_key TEXT PRIMARY KEY, payload TEXT NOT NULL,"
                        " mac TEXT NOT NULL)")
                if self.send_reservation_history_enabled:
                    connection.execute(
                        "CREATE TABLE quality_send_reservations ("
                        "receipt_key TEXT PRIMARY KEY, payload TEXT NOT NULL,"
                        " mac TEXT NOT NULL)")
                if self.manual_reset_audit_enabled:
                    connection.execute(
                        "CREATE TABLE quality_reset_authority (id INTEGER PRIMARY KEY,"
                        " ledger_id TEXT NOT NULL, authority_id TEXT NOT NULL, mac TEXT NOT NULL)")
                    ledger_id = str(uuid4())
                    mac = self._reset_mac("authority", ledger_id, authority)
                    self._reset_binding = (ledger_id, authority)
                    connection.execute(
                        "INSERT INTO quality_reset_authority VALUES(1,?,?,?)",
                        (ledger_id, authority, mac))
                    connection.execute(
                        "CREATE TABLE quality_reset_audit (action_key TEXT PRIMARY KEY,"
                        " scope_key TEXT NOT NULL, payload TEXT NOT NULL, mac TEXT NOT NULL)")
                connection.execute(f"PRAGMA user_version={self._schema_version}")
                connection.commit()
            else:
                connection.execute("BEGIN")
                self._reset_binding = self._validate_seal(connection)
                connection.commit()
        except sqlite3.Error:
            raise LedgerUnavailable("ledger schema unavailable") from None
        finally:
            connection.close()

    @property
    def receipt_history_enabled(self) -> bool:
        return self._schema_version in (_RECEIPT_SCHEMA_VERSION,
                                        _ACCEPTED_RECEIPT_SCHEMA_VERSION,
                                        _SEND_RESERVATION_SCHEMA_VERSION,
                                        _MANUAL_RESET_SCHEMA_VERSION)

    @property
    def accepted_receipt_history_enabled(self) -> bool:
        return self._schema_version in (_ACCEPTED_RECEIPT_SCHEMA_VERSION,
                                        _SEND_RESERVATION_SCHEMA_VERSION,
                                        _MANUAL_RESET_SCHEMA_VERSION)

    @property
    def send_reservation_history_enabled(self) -> bool:
        return self._schema_version in (_SEND_RESERVATION_SCHEMA_VERSION,
                                        _MANUAL_RESET_SCHEMA_VERSION)

    @property
    def manual_reset_audit_enabled(self) -> bool:
        return self._schema_version == _MANUAL_RESET_SCHEMA_VERSION

    def _validate_seal(self, con):
        """Verify the current connection within the caller's transaction."""
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version != self._schema_version:
            raise LedgerUnavailable("ledger schema unsupported")
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name IN ('quality_states','quality_seal','quality_rejection_receipts',"
            "'quality_accepted_receipts','quality_send_reservations',"
            "'quality_reset_authority','quality_reset_audit')"
        ).fetchall()
        expected = {"quality_states", "quality_seal"}
        if self.receipt_history_enabled:
            expected.add("quality_rejection_receipts")
        if self.accepted_receipt_history_enabled:
            expected.add("quality_accepted_receipts")
        if self.send_reservation_history_enabled:
            expected.add("quality_send_reservations")
        if self.manual_reset_audit_enabled:
            expected.update(("quality_reset_authority", "quality_reset_audit"))
        if {row[0] for row in rows} != expected:
            raise LedgerUnavailable("ledger schema unsupported")
        seals = con.execute(
            "SELECT id,check_hmac FROM quality_seal LIMIT 2"
        ).fetchall()
        if (len(seals) != 1 or seals[0][0] != 1
                or type(seals[0][1]) is not str
                or not hmac.compare_digest(seals[0][1], _key_check(self.secret, version))):
            raise LedgerUnavailable("ledger secret mismatch")
        if self.manual_reset_audit_enabled:
            binding = self._read_reset_authority(con)
            if self._reset_binding is not None and binding != self._reset_binding:
                raise LedgerUnavailable("manual reset ledger changed")
            return binding
        return None

    def _reset_mac(self, domain, *fields):
        ledger_id = self._reset_binding[0] if domain != "authority" else None
        payload = _canonical([domain, ledger_id, *fields]).encode("ascii")
        return hmac.new(self.secret, b"glm-quality-reset-audit-v5\0" + payload,
                        hashlib.sha256).hexdigest()

    def _read_reset_authority(self, con):
        rows = con.execute("SELECT id,ledger_id,authority_id,mac FROM quality_reset_authority"
                           " LIMIT 2").fetchall()
        if len(rows) != 1 or rows[0][0] != 1:
            raise LedgerUnavailable("manual reset authority unavailable")
        _, ledger_id, authority_id, mac = rows[0]
        _uuid4(ledger_id)
        if (type(authority_id) is not str or not _SHA256.fullmatch(authority_id)
                or type(mac) is not str or not _SHA256.fullmatch(mac)
                or not hmac.compare_digest(mac, self._reset_mac("authority", ledger_id, authority_id))):
            raise LedgerUnavailable("manual reset authority unavailable")
        return ledger_id, authority_id

    def _insert_reset_audit(self, con, scope_key, action_key, approval, previous, proposed):
        audit = ManualResetAudit(
            approval.action_id, approval.actor_id, approval.reason, previous.revision,
            proposed.revision, proposed.manual_reset_generation, previous.failed_repairs,
            previous.last_quality_failure_code, int(time.time()))
        payload = _canonical(vars(audit))
        con.execute("INSERT INTO quality_reset_audit(action_key,scope_key,payload,mac)"
                    " VALUES(?,?,?,?)", (action_key, scope_key, payload,
                        self._reset_mac("record", scope_key, action_key, payload)))

    def _read_reset_audit(self, con, scope_key, action_id):
        _uuid4(action_id)
        action_key = self._reset_mac("action", action_id)
        row = con.execute("SELECT payload,mac FROM quality_reset_audit"
                          " WHERE action_key=? AND scope_key=?", (action_key, scope_key)).fetchone()
        if row is None:
            return None
        payload, mac = row
        if (type(payload) is not str or len(payload.encode("utf-8")) > _MAX_PAYLOAD
                or type(mac) is not str or not _SHA256.fullmatch(mac)
                or not hmac.compare_digest(mac, self._reset_mac("record", scope_key, action_key, payload))):
            raise LedgerUnavailable("manual reset audit invalid")
        try:
            body = json.loads(payload)
            body["reason"] = ResetReason(body["reason"])
            audit = ManualResetAudit(**body)
            _uuid4(audit.actor_id)
            if audit.action_id != action_id:
                raise ValueError("invalid audit action")
            return audit
        except (ValueError, TypeError, KeyError):
            raise LedgerUnavailable("manual reset audit invalid") from None

    def _reset_observation(self, identity, *, action_id=None):
        if not self.manual_reset_audit_enabled or type(identity) is not RetryIdentity:
            raise LedgerUnavailable("manual reset audit unavailable")
        con = self._connect_read_only()
        try:
            con.execute("BEGIN")
            ledger_id, _ = self._validate_seal(con)
            key, state = self._read(con, identity)
            if action_id is None:
                if state.phase is not Phase.NEEDS_REVIEW:
                    raise LedgerUnavailable("manual reset requires review state")
                observation = ResetTarget(ledger_id, key, state.revision)
            else:
                observation = self._read_reset_audit(con, key, action_id)
            con.commit()
            return observation
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise LedgerUnavailable("manual reset audit unavailable") from None
        finally:
            con.close()

    def manual_reset_target(self, identity: RetryIdentity) -> ResetTarget:
        """Return the exact review revision for an external approval decision."""
        return self._reset_observation(identity)

    def read_manual_reset_audit(self, identity: RetryIdentity, *, action_id: str) -> ManualResetAudit | None:
        """Read the retained receipt for the exact private scope and action."""
        _uuid4(action_id)
        return self._reset_observation(identity, action_id=action_id)

    def inspect_status(self, identity: RetryIdentity) -> LocalQualityStatus:
        """Read redacted local status in one SQLite snapshot."""
        con = self._connect_read_only()
        try:
            con.execute("BEGIN")
            self._validate_seal(con)
            key, state = self._read(con, identity)
            outstanding = state.phase in (Phase.IN_FLIGHT, Phase.UNCERTAIN)
            hold = None
            if self.send_reservation_history_enabled and outstanding:
                revision = state.revision - (state.phase is Phase.UNCERTAIN)
                _, hold = self._read_send(con, key, state.active_attempt_id, revision)
            result = LocalQualityStatus(
                state.phase, state.revision, state.failed_repairs, state.manual_reset_generation,
                state.last_quality_failure_code, state.phase is Phase.NEEDS_REVIEW,
                outstanding, hold is not None)
            con.commit()
            return result
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise LedgerUnavailable("local quality status unavailable") from None
        finally:
            con.close()

    def _connect_read_only(self):
        _private_file(self.path, create=False)
        con = None
        try:
            con = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro",
                                  uri=True, timeout=3.0, isolation_level=None)
            con.execute("PRAGMA query_only=ON")
            return con
        except (sqlite3.Error, OSError, ValueError):
            if con is not None:
                con.close()
            raise LedgerUnavailable("ledger access unavailable") from None

    def _connect_for_read(self):
        return self._connect_read_only() if self._read_only else self._connect()

    def _connect(self):
        if self._read_only:
            raise LedgerUnavailable("read-only ledger")
        _private_file(self.path, create=False)
        con = None
        try:
            # The file is explicitly created before opening, even in create=True
            # mode. Never let sqlite silently create a replacement database.
            con = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw",
                                  uri=True, timeout=3.0, isolation_level=None)
            con.execute("PRAGMA busy_timeout=3000")
            con.execute("PRAGMA synchronous=FULL")
            mode = con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if str(mode).lower() != "delete":
                raise LedgerUnavailable("durable journal unavailable")
            return con
        except LedgerUnavailable:
            if con is not None:
                con.close()
            raise
        except (sqlite3.Error, OSError, ValueError):
            if con is not None:
                con.close()
            raise LedgerUnavailable("ledger access unavailable") from None

    def _read(self, con, identity: RetryIdentity):
        key = _identity_key(identity, self.secret)
        if self.manual_reset_audit_enabled:
            key = self._reset_mac("scope", key)
        row = con.execute(
            "SELECT revision, snapshot, mac FROM quality_states "
            "WHERE identity_key=?", (key,)
        ).fetchone()
        if row is None:
            return key, RetryState(identity)
        revision, raw, mac = row
        if (type(revision) is not int or type(raw) is not str
                or type(mac) is not str or
                not hmac.compare_digest(mac, _snapshot_mac(key, raw, self.secret))):
            raise LedgerUnavailable("ledger snapshot invalid")
        state = _decode(raw, identity)
        if state.revision != revision:
            raise LedgerUnavailable("ledger snapshot invalid")
        if self.manual_reset_audit_enabled and state.last_manual_reset_id is not None:
            audit = self._read_reset_audit(con, key, state.last_manual_reset_id)
            if (audit is None or audit.generation != state.manual_reset_generation
                    or audit.reset_revision > state.revision):
                raise LedgerUnavailable("manual reset audit invalid")
        return key, state

    def read(self, identity: RetryIdentity) -> RetryState:
        con = self._connect_for_read()
        try:
            con.execute("BEGIN")
            self._validate_seal(con)
            state = self._read(con, identity)[1]
            con.commit()
            return state
        except LedgerUnavailable:
            con.rollback()
            raise
        except (sqlite3.Error, TypeError, ValueError):
            con.rollback()
            raise LedgerUnavailable("ledger read unavailable") from None
        finally:
            con.close()

    def read_rejection_receipt(self, identity: RetryIdentity, *, attempt_id: str,
                               claim_revision: int) -> LocalRejectionReceipt | None:
        """Exact local rejection CAS receipt; absence is not evidence of no work.

        Only explicit v2 fixture stores support this. No migration, fallback,
        deletion/rollback protection or external result authentication.
        """
        if not self.receipt_history_enabled:
            raise LedgerUnavailable("local rejection receipt unavailable")
        con = self._connect_for_read()
        try:
            con.execute("BEGIN")
            self._validate_seal(con)
            identity_key, state = self._read(con, identity)
            key = _receipt_key(identity_key, attempt_id, claim_revision, self.secret)
            row = con.execute(
                "SELECT payload,mac FROM quality_rejection_receipts WHERE receipt_key=?",
                (key,)).fetchone()
            if row is None:
                con.commit()
                return None
            raw, mac = row
            if (type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD
                    or type(mac) is not str
                    or not hmac.compare_digest(mac, _receipt_mac(key, raw, self.secret))):
                raise LedgerUnavailable("local rejection receipt invalid")
            receipt = _decode_receipt(raw)
            if (receipt.claim_revision != claim_revision
                    or state.revision < receipt.settled_revision
                    or (state.revision == receipt.settled_revision
                        and (state.failed_repairs != receipt.failed_repairs
                             or state.phase is not receipt.phase
                             or state.last_quality_failure_code != receipt.failure_code))):
                raise LedgerUnavailable("local rejection receipt invalid")
            con.commit()
            return receipt
        except LedgerUnavailable:
            con.rollback()
            raise
        except (sqlite3.Error, ValueError, TypeError, OSError, OverflowError):
            con.rollback()
            raise LedgerUnavailable("local rejection receipt unavailable") from None
        finally:
            con.close()

    def _read_send(self, con, identity_key, attempt_id, claim_revision):
        key = _send_key(identity_key, attempt_id, claim_revision, self.secret)
        row = con.execute(
            "SELECT payload,mac FROM quality_send_reservations WHERE receipt_key=?",
            (key,)).fetchone()
        if row is None:
            return key, None
        raw, mac = row
        if (type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD
                or type(mac) is not str
                or not hmac.compare_digest(mac, _send_mac(key, raw, self.secret))):
            raise LedgerUnavailable("local send reservation invalid")
        try:
            body = json.loads(raw)
            if type(body) is not dict:
                raise ValueError
            reservation = LocalSendReservation(**body)
            if reservation.claim_revision != claim_revision:
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError):
            raise LedgerUnavailable("local send reservation invalid") from None
        return key, reservation

    def read_send_reservation(self, identity: RetryIdentity, *, attempt_id: str,
                              claim_revision: int) -> LocalSendReservation | None:
        """Historical hold; never proof of non-delivery or permission to resend."""
        if not self.send_reservation_history_enabled:
            raise LedgerUnavailable("local send reservation unavailable")
        con = self._connect_for_read()
        try:
            con.execute("BEGIN")
            self._validate_seal(con)
            identity_key, state = self._read(con, identity)
            _, reservation = self._read_send(con, identity_key, attempt_id, claim_revision)
            if reservation is not None and (
                    state.revision < claim_revision
                    or (state.revision == claim_revision
                        and (state.phase is not Phase.IN_FLIGHT
                             or state.active_attempt_id != attempt_id))):
                raise LedgerUnavailable("local send reservation invalid")
            con.commit()
            return reservation
        except StateTransitionError:
            con.rollback()
            raise
        except (sqlite3.Error, ValueError, TypeError, OSError):
            con.rollback()
            raise LedgerUnavailable("local send reservation unavailable") from None
        finally:
            con.close()

    def inspect_recovery(self, identity: RetryIdentity, *, attempt_id: str,
                         claim_revision: int) -> LocalRecoverySnapshot:
        """One read-only snapshot of the exact attempt, without raw identifiers.

        Existing ledger handle only; no migration, writes, release, transport,
        inferred non-delivery or historical-attempt recovery. An absent hold
        never establishes that ES did not receive a write. A local accepted
        receipt is not independently authenticated remote evidence.
        """
        if not self.send_reservation_history_enabled or type(identity) is not RetryIdentity:
            raise LedgerUnavailable("local recovery inspection unavailable")
        con = None
        try:
            _uuid4(attempt_id)
            if type(claim_revision) is not int or claim_revision < 2:
                raise LedgerUnavailable("local recovery inspection unavailable")
            con = self._connect_read_only()
            con.execute("BEGIN")
            self._validate_seal(con)
            key, state = self._read(con, identity)
            _, hold = self._read_send(con, key, attempt_id, claim_revision)
            receipt_key = _accepted_key(key, attempt_id, claim_revision, self.secret)
            row = con.execute(
                "SELECT payload,mac FROM quality_accepted_receipts WHERE receipt_key=?",
                (receipt_key,)).fetchone()
            if row is None:
                if (state.phase is not Phase.IN_FLIGHT
                        or state.revision != claim_revision
                        or state.active_attempt_id != attempt_id):
                    raise LedgerUnavailable("local recovery inspection unavailable")
                observation = (RecoveryObservation.HOLD_REQUIRES_REVIEW if hold is not None
                               else RecoveryObservation.NO_HOLD_UNVERIFIED)
            else:
                raw, mac = row
                if (type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD
                        or type(mac) is not str or not hmac.compare_digest(
                            mac, _accepted_mac(receipt_key, raw, self.secret))):
                    raise LedgerUnavailable("local recovery inspection unavailable")
                receipt = _decode_accepted(raw)
                if (receipt.claim_revision != claim_revision
                        or state.phase is not Phase.COMPLETE
                        or state.active_attempt_id is not None
                        or state.revision != receipt.settled_revision
                        or state.failed_repairs != receipt.failed_repairs
                        or hold != LocalSendReservation(
                            receipt.claim_revision, receipt.generation_id,
                            receipt.result_sha256, receipt.action_sha256)):
                    raise LedgerUnavailable("local recovery inspection unavailable")
                observation = RecoveryObservation.LOCAL_ACCEPTED_RECEIPT
            result = LocalRecoverySnapshot(observation, state.revision,
                                           state.failed_repairs, state.phase)
            con.commit()
            return result
        except (sqlite3.Error, OSError, ValueError, TypeError, StateTransitionError):
            raise LedgerUnavailable("local recovery inspection unavailable") from None
        finally:
            if con is not None:
                con.close()

    def _write_send(self, con, identity_key, attempt_id, reservation):
        key, existing = self._read_send(con, identity_key, attempt_id, reservation.claim_revision)
        if existing is not None:
            raise LedgerUnavailable("local send already reserved")
        raw = json.dumps(vars(reservation), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True)
        con.execute("INSERT INTO quality_send_reservations(receipt_key,payload,mac)"
                    " VALUES(?,?,?)", (key, raw, _send_mac(key, raw, self.secret)))

    def reserve_send(self, identity: RetryIdentity, *, attempt_id: str,
                     expected_revision: int, policy: RetryPolicy,
                     reservation: LocalSendReservation) -> None:
        """One durable local winner; never reissue a reservation.

        An exception, including a lost COMMIT acknowledgement, is a hold.
        No expiry or release is implemented. SQLite rollback/deletion,
        multi-host and real source authorization are outside this fixture.
        """
        if (not self.send_reservation_history_enabled
                or type(reservation) is not LocalSendReservation
                or type(policy) is not RetryPolicy or not policy.enabled
                or type(expected_revision) is not int
                or reservation.claim_revision != expected_revision):
            raise LedgerUnavailable("local send reservation unavailable")
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            self._validate_seal(con)
            identity_key, state = self._read(con, identity)
            if (state.revision != expected_revision or state.phase is not Phase.IN_FLIGHT
                    or state.active_attempt_id != attempt_id
                    or state.failed_repairs >= policy.max_failed_repairs):
                raise LedgerUnavailable("local send reservation unavailable")
            self._write_send(con, identity_key, attempt_id, reservation)
            con.execute("COMMIT")
        except StateTransitionError:
            con.rollback()
            raise
        except (sqlite3.Error, ValueError, TypeError, OSError):
            con.rollback()
            raise LedgerUnavailable("local send reservation unavailable") from None
        finally:
            con.close()

    def read_accepted_receipt(self, identity: RetryIdentity, *, attempt_id: str,
                              claim_revision: int) -> LocalAcceptedReceipt | None:
        """Exact local v3 receipt. Missing is not proof that ES was not written."""
        if not self.accepted_receipt_history_enabled:
            raise LedgerUnavailable("local accepted receipt unavailable")
        con = self._connect_for_read()
        try:
            con.execute("BEGIN")
            self._validate_seal(con)
            identity_key, state = self._read(con, identity)
            key = _accepted_key(identity_key, attempt_id, claim_revision, self.secret)
            row = con.execute(
                "SELECT payload,mac FROM quality_accepted_receipts WHERE receipt_key=?",
                (key,)).fetchone()
            if row is None:
                con.commit()
                return None
            raw, mac = row
            if (type(raw) is not str or len(raw.encode("utf-8")) > _MAX_PAYLOAD
                    or type(mac) is not str
                    or not hmac.compare_digest(mac, _accepted_mac(key, raw, self.secret))):
                raise LedgerUnavailable("local accepted receipt invalid")
            receipt = _decode_accepted(raw)
            if (receipt.claim_revision != claim_revision
                    or state.revision != receipt.settled_revision
                    or state.phase is not Phase.COMPLETE
                    or state.active_attempt_id is not None
                    or state.failed_repairs != receipt.failed_repairs):
                raise LedgerUnavailable("local accepted receipt invalid")
            if self.send_reservation_history_enabled:
                _, reservation = self._read_send(con, identity_key, attempt_id, claim_revision)
                if reservation != LocalSendReservation(
                        receipt.claim_revision, receipt.generation_id,
                        receipt.result_sha256, receipt.action_sha256):
                    raise LedgerUnavailable("local accepted receipt reservation mismatch")
            con.commit()
            return receipt
        except LedgerUnavailable:
            con.rollback()
            raise
        except (sqlite3.Error, ValueError, TypeError, OSError, OverflowError):
            con.rollback()
            raise LedgerUnavailable("local accepted receipt unavailable") from None
        finally:
            con.close()

    def settle_accepted(self, identity: RetryIdentity, *, expected_revision: int,
                        policy: RetryPolicy, capture) -> RetryState:
        """Explicit disposable v3 CAS; process-local capture is not authentication.

        Does not call the sink, retry a write, reconcile uncertainty or authorize
        dispatch. On a failed return inspect the original receipt, never replay ES.
        """
        return self.transition(identity, expected_revision=expected_revision,
                               operation="accept_merged_ack", policy=policy,
                               capture=capture)

    def _write_state(self, con, key, current, proposed):
        if proposed.identity != current.identity or proposed.revision != current.revision + 1:
            raise LedgerUnavailable("ledger transition invalid")
        raw = _encode(proposed)
        if len(raw.encode("utf-8")) > _MAX_PAYLOAD:
            raise LedgerUnavailable("ledger snapshot invalid")
        mac = _snapshot_mac(key, raw, self.secret)
        if current.revision == 0:
            con.execute(
                "INSERT INTO quality_states(identity_key,revision,snapshot,mac)"
                " VALUES(?,?,?,?)",
                (key, proposed.revision, raw, mac),
            )
        else:
            changed = con.execute(
                "UPDATE quality_states SET revision=?,snapshot=?,mac=?"
                " WHERE identity_key=? AND revision=?",
                (proposed.revision, raw, mac, key, current.revision),
            ).rowcount
            if changed != 1:
                raise StaleRevision("stale offline ledger revision")

    def _write_rejection_receipt(self, con, key, current, proposed, policy, claim_revision):
        receipt = LocalRejectionReceipt(
            claim_revision, proposed.revision, proposed.failed_repairs,
            proposed.phase, proposed.last_quality_failure_code,
            policy.max_failed_repairs)
        receipt_key = _receipt_key(key, current.active_attempt_id,
                                   claim_revision, self.secret)
        payload = _encode_receipt(receipt)
        con.execute(
            "INSERT INTO quality_rejection_receipts(receipt_key,payload,mac)"
            " VALUES(?,?,?)",
            (receipt_key, payload, _receipt_mac(receipt_key, payload, self.secret)))

    def _write_accepted_receipt(self, con, key, current, accepted_receipt):
        receipt_key = _accepted_key(key, current.active_attempt_id,
                                    current.revision, self.secret)
        payload = _encode_accepted(accepted_receipt)
        con.execute(
            "INSERT INTO quality_accepted_receipts(receipt_key,payload,mac)"
            " VALUES(?,?,?)",
            (receipt_key, payload, _accepted_mac(receipt_key, payload, self.secret)))

    def transition(self, identity: RetryIdentity, *, expected_revision: int,
                   operation: str, policy: RetryPolicy | None = None, **kwargs) -> RetryState:
        """Atomic fixture transition, with pinned authority verification for v5 resets."""
        actions = {
            "observe_initial": observe_initial,
            "claim": claim_quality_repair,
            "finalize": finalize_quality_repair,
            "reconcile": reconcile_uncertain,
            "normalize_exhaustion": normalize_policy_exhaustion,
            "manual_reset": authorized_manual_reset,
            "accept_merged_ack": finalize_quality_repair,
        }
        if operation == "manual_reset" and self.manual_reset_audit_enabled:
            if (set(kwargs) != {"approval", "authority_key"}
                    or type(kwargs["approval"]) is not ManualResetApproval or policy is not None):
                raise LedgerUnavailable("audited manual reset approval required")
        if operation not in actions or type(expected_revision) is not int:
            raise LedgerUnavailable("ledger operation unsupported")
        if (operation in ("claim", "finalize", "reconcile", "normalize_exhaustion",
                          "accept_merged_ack")
                and not isinstance(policy, RetryPolicy)):
            raise LedgerUnavailable("ledger policy required")
        if operation == "accept_merged_ack" and (
                not self.accepted_receipt_history_enabled or type(policy) is not RetryPolicy
                or not policy.enabled or set(kwargs) != {"capture"}):
            raise LedgerUnavailable("local accepted receipt unavailable")
        if (self.accepted_receipt_history_enabled and operation in ("finalize", "reconcile")
                and kwargs.get("result") in (QualityResult.ACCEPTED, QualityResult.ACCEPTED_UNKNOWN_DATE)):
            raise LedgerUnavailable("local accepted receipt required")

        if operation == "accept_merged_ack":
            # Lazy import avoids a module initialization cycle; import failures
            # must remain visible outside the transaction exception handler.
            from .quality_merged_write_ack import DisposableMergedWriteCapture, LocalMergedWriteAck

        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            self._validate_seal(con)
            key, current = self._read(con, identity)
            if current.revision != expected_revision:
                raise StaleRevision("stale offline ledger revision")
            reservation = None
            if self.send_reservation_history_enabled and current.phase in (Phase.IN_FLIGHT, Phase.UNCERTAIN):
                claim_revision = current.revision - (current.phase is Phase.UNCERTAIN)
                _, reservation = self._read_send(con, key, current.active_attempt_id, claim_revision)
                if reservation is not None and operation != "accept_merged_ack":
                    raise LedgerUnavailable("local send reservation blocks settlement")
            accepted_receipt = None
            opts = dict(kwargs)
            if operation == "manual_reset" and self.manual_reset_audit_enabled:
                approval = opts["approval"]
                ledger_id, authority_id = self._reset_binding
                approval.verify(ResetTarget(ledger_id, key, current.revision),
                                authority_key=opts["authority_key"], authority_id=authority_id)
                action_key = self._reset_mac("action", approval.action_id)
                if con.execute("SELECT 1 FROM quality_reset_audit WHERE action_key=?",
                               (action_key,)).fetchone() is not None:
                    raise LedgerUnavailable("manual reset action already recorded")
                opts = dict(operator_authorized=True, unique_operator_action_id=approval.action_id)
            if operation == "accept_merged_ack":
                capture = opts.pop("capture")
                if type(capture) is not DisposableMergedWriteCapture:
                    raise LedgerUnavailable("local accepted receipt unavailable")
                ack = capture.observed_ack
                if (type(ack) is not LocalMergedWriteAck
                        or ack.scope.identity != current.identity
                        or ack.scope.attempt_id != current.active_attempt_id
                        or ack.scope.claim_revision != current.revision
                        or current.phase is not Phase.IN_FLIGHT
                        or current.failed_repairs >= policy.max_failed_repairs):
                    raise LedgerUnavailable("local accepted receipt unavailable")
                if self.send_reservation_history_enabled and reservation != LocalSendReservation(
                        current.revision, ack.generation_id, ack.result_sha256, ack.action_sha256):
                    raise LedgerUnavailable("local accepted receipt reservation mismatch")
                accepted_receipt = LocalAcceptedReceipt(
                    current.revision, current.revision + 1, current.failed_repairs,
                    ack.generation_id, ack.result_sha256, ack.action_sha256,
                    ack.seq_no, ack.primary_term, ack.version)
                opts = dict(verified_attempt_id=ack.scope.attempt_id,
                            result=QualityResult.ACCEPTED)
            opts["expected_revision"] = expected_revision
            if operation in ("claim", "finalize", "reconcile", "normalize_exhaustion",
                             "accept_merged_ack"):
                proposed = actions[operation](current, policy, **opts)
            else:
                proposed = actions[operation](current, **opts)
            self._write_state(con, key, current, proposed)
            if (self.receipt_history_enabled
                    and operation in ("finalize", "reconcile")
                    and kwargs.get("result") is QualityResult.REJECTED):
                # UNCERTAIN can only be entered by finalizing the original
                # IN_FLIGHT claim; reconciliation must match that same attempt.
                claim_revision = current.revision - (operation == "reconcile")
                self._write_rejection_receipt(con, key, current, proposed, policy, claim_revision)
            if operation == "manual_reset" and self.manual_reset_audit_enabled:
                self._insert_reset_audit(con, key, action_key, approval, current, proposed)
            if accepted_receipt is not None:
                if (proposed.phase is not Phase.COMPLETE
                        or proposed.failed_repairs != current.failed_repairs
                        or proposed.active_attempt_id is not None
                        or proposed.revision != accepted_receipt.settled_revision):
                    raise LedgerUnavailable("local accepted receipt invalid")
                self._write_accepted_receipt(con, key, current, accepted_receipt)
            con.execute("COMMIT")
            return proposed
        except (LedgerUnavailable, StaleRevision, StateTransitionError):
            con.rollback()
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError):
            con.rollback()
            raise LedgerUnavailable("ledger transaction unavailable") from None
        finally:
            con.close()
