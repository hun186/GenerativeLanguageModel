"""Isolated, opt-in, disposable SQLite CAS proof for Issue #313.

NOT a production ES/Queue/LLM retry ledger. This module is not imported by
GLM dispatch. Caller-provided "verified" values and authorizations are NOT
authenticated here; no runtime dispatch may rely on this proof.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from czjLLM.es_mode.quality_retry_contract import (
    RetryIdentity, RetryPolicy, RetryState, Phase, QualityResult,
    StaleRevision, StateTransitionError, observe_initial, claim_quality_repair,
    finalize_quality_repair, reconcile_uncertain,
    normalize_policy_exhaustion, authorized_manual_reset, _uuid4,
)

_SCHEMA_VERSION = 1
_RECEIPT_SCHEMA_VERSION = 2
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
    domain = (b"glm-disposable-ledger-key-check-v2"
              if version == _RECEIPT_SCHEMA_VERSION
              else b"glm-disposable-ledger-key-check-v1")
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


class DisposableQualityLedger:
    """Explicitly created local fixture; not an ES/Worker authorization API."""

    def __init__(self, path: Path, secret: bytes, *, create: bool = False,
                 receipt_history: bool = False):
        if type(receipt_history) is not bool:
            raise LedgerUnavailable("ledger schema unsupported")
        self._schema_version = (_RECEIPT_SCHEMA_VERSION if receipt_history
                                else _SCHEMA_VERSION)
        self.path = Path(path)
        self.secret = _secret(secret)
        _private_file(self.path, create=create)
        connection = self._connect()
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
                if self._schema_version == _RECEIPT_SCHEMA_VERSION:
                    connection.execute(
                        "CREATE TABLE quality_rejection_receipts ("
                        "receipt_key TEXT PRIMARY KEY, payload TEXT NOT NULL,"
                        " mac TEXT NOT NULL)")
                    connection.execute("PRAGMA user_version=2")
                else:
                    connection.execute("PRAGMA user_version=1")
                connection.commit()
            else:
                connection.execute("BEGIN")
                self._validate_seal(connection)
                connection.commit()
        except sqlite3.Error:
            raise LedgerUnavailable("ledger schema unavailable") from None
        finally:
            connection.close()

    @property
    def receipt_history_enabled(self) -> bool:
        return self._schema_version == _RECEIPT_SCHEMA_VERSION

    def _validate_seal(self, con):
        """Verify the current connection within the caller's transaction."""
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version != self._schema_version:
            raise LedgerUnavailable("ledger schema unsupported")
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name IN ('quality_states','quality_seal','quality_rejection_receipts')"
        ).fetchall()
        expected = {"quality_states", "quality_seal"}
        if version == _RECEIPT_SCHEMA_VERSION:
            expected.add("quality_rejection_receipts")
        if {row[0] for row in rows} != expected:
            raise LedgerUnavailable("ledger schema unsupported")
        seals = con.execute(
            "SELECT id,check_hmac FROM quality_seal LIMIT 2"
        ).fetchall()
        if (len(seals) != 1 or seals[0][0] != 1
                or type(seals[0][1]) is not str
                or not hmac.compare_digest(seals[0][1], _key_check(self.secret, version))):
            raise LedgerUnavailable("ledger secret mismatch")

    def _connect(self):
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
        return key, state

    def read(self, identity: RetryIdentity) -> RetryState:
        con = self._connect()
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
        if self._schema_version != _RECEIPT_SCHEMA_VERSION:
            raise LedgerUnavailable("local rejection receipt unavailable")
        con = self._connect()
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

    def transition(self, identity: RetryIdentity, *, expected_revision: int,
                   operation: str, policy: RetryPolicy | None = None, **kwargs) -> RetryState:
        """Atomic synthetic transition. Caller authorization is NOT verified."""
        actions = {
            "observe_initial": observe_initial,
            "claim": claim_quality_repair,
            "finalize": finalize_quality_repair,
            "reconcile": reconcile_uncertain,
            "normalize_exhaustion": normalize_policy_exhaustion,
            "manual_reset": authorized_manual_reset,
        }
        if operation not in actions or type(expected_revision) is not int:
            raise LedgerUnavailable("ledger operation unsupported")
        if (operation in ("claim", "finalize", "reconcile", "normalize_exhaustion")
                and not isinstance(policy, RetryPolicy)):
            raise LedgerUnavailable("ledger policy required")

        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            self._validate_seal(con)
            key, current = self._read(con, identity)
            if current.revision != expected_revision:
                raise StaleRevision("stale offline ledger revision")
            opts = dict(kwargs)
            opts["expected_revision"] = expected_revision
            if operation in ("claim", "finalize", "reconcile", "normalize_exhaustion"):
                proposed = actions[operation](current, policy, **opts)
            else:
                proposed = actions[operation](current, **opts)
            if proposed.identity != identity or proposed.revision != current.revision + 1:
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
            if (self._schema_version == _RECEIPT_SCHEMA_VERSION
                    and operation in ("finalize", "reconcile")
                    and kwargs.get("result") is QualityResult.REJECTED):
                # UNCERTAIN can only be entered by finalizing the original
                # IN_FLIGHT claim; reconciliation must match that same attempt.
                claim_revision = current.revision - (operation == "reconcile")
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
