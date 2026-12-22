"""Managed ES runtime coordination alongside the existing SQLite v5 state."""
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hmac
import json
import re
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from .quality_retry_contract import (
    Phase, QualityResult, RetryIdentity, RetryPolicy, claim_quality_repair, finalize_quality_repair,
    observe_initial,
)
from .quality_retry_manual_approval import _canonical
from .quality_retry_sqlite_proof import (
    DisposableQualityLedger, LedgerUnavailable, LocalAcceptedReceipt, LocalSendReservation,
    _private_file,
)

POLICY = RetryPolicy(enabled=True)
_STATUS = {"READY", "NEEDS_REVIEW", "IN_FLIGHT", "UNASSESSED", "COMPLETE", "UNCERTAIN",
           "WRITE_UNCERTAIN", "ACTIVE"}
_HISTORY_LIMIT = 12
_STATUS_LIMIT = 2000


@dataclass(frozen=True)
class RuntimeTicket:
    destination: str = field(repr=False)
    identity: RetryIdentity = field(repr=False)
    attempt: str = field(repr=False)
    revision: int
    kind: str

    @property
    def claim_revision(self):
        # Initial / forced work uses the same envelope for local file evidence.
        # Its authoritative storage token is the managed destination lease.
        return max(2, self.revision)


def read_ledger_key(path):
    try:
        path = Path(path)
        _private_file(path, create=False)
        with path.open("rb") as stream:
            raw = stream.read(66)
        value = raw.strip()
        if len(value) != 64:
            raise ValueError("invalid key")
        return bytes.fromhex(value.decode("ascii"))
    except (OSError, ValueError, TypeError):
        raise LedgerUnavailable("quality runtime key unavailable") from None


class QualityRuntimeStore:
    def __init__(self, path, key, *, create=False, read_only=False):
        # Provisioning is explicit and creates an independent reset verifier
        # whose local signing key is discarded. A desktop user cannot substitute
        # the disposable fixture HMAC authority for an authenticated operator.
        self.ledger = DisposableQualityLedger(
            path, key, create=create, read_only=read_only, receipt_history=True,
            accepted_receipt_history=True, send_reservation_history=True,
            manual_reset_audit=True, reset_authority_key=secrets.token_bytes(32) if create else None)
        if create:
            with self._transaction(write=True, provision=True) as con:
                con.execute("CREATE TABLE es_quality_runtime_seal (seal TEXT NOT NULL)")
                con.execute("INSERT INTO es_quality_runtime_seal VALUES (?)", (self._mac("schema", 1),))
                con.execute("CREATE TABLE es_quality_runtime (destination TEXT PRIMARY KEY,"
                            " snapshot TEXT NOT NULL, mac TEXT NOT NULL)")
                con.execute("CREATE TABLE es_quality_runtime_history (destination TEXT NOT NULL,"
                            " serial INTEGER NOT NULL, payload TEXT NOT NULL, mac TEXT NOT NULL,"
                            " PRIMARY KEY(destination, serial))")
                con.execute("CREATE TABLE es_quality_runtime_forces (destination TEXT NOT NULL,"
                            " epoch TEXT NOT NULL, PRIMARY KEY(destination, epoch))")
        else:
            with self._transaction():
                pass

    def _mac(self, *fields):
        return self.ledger._reset_mac("es-quality-runtime-v1", *fields)

    @contextmanager
    def _transaction(self, *, write=False, provision=False):
        con = self.ledger._connect() if write else self.ledger._connect_read_only()
        try:
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self.ledger._validate_seal(con)
            if not provision:
                rows = con.execute("SELECT seal FROM es_quality_runtime_seal LIMIT 2").fetchall()
                tables = con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                    " AND name IN ('es_quality_runtime', 'es_quality_runtime_history', 'es_quality_runtime_forces')"
                ).fetchall()
                if (rows != [(self._mac("schema", 1),)] or
                        {row[0] for row in tables} != {
                            "es_quality_runtime", "es_quality_runtime_history", "es_quality_runtime_forces"}):
                    raise LedgerUnavailable("quality runtime seal unavailable")
            yield con
            con.commit()
        except (sqlite3.Error, OSError, ValueError, TypeError):
            raise LedgerUnavailable("quality runtime transaction unavailable") from None
        finally:
            con.close()

    def _read_row(self, destination, raw, mac):
        if (type(raw) is not str or len(raw) > 16384 or type(mac) is not str
                or not hmac.compare_digest(mac, self._mac(destination, raw))):
            raise LedgerUnavailable("quality runtime record unavailable")
        return json.loads(raw)

    def _read(self, con, destination):
        row = con.execute("SELECT snapshot,mac FROM es_quality_runtime WHERE destination=?",
                          (destination,)).fetchone()
        return self._read_row(destination, *row) if row else None

    def _save(self, con, destination, row):
        raw = _canonical(row)
        con.execute("INSERT INTO es_quality_runtime VALUES (?,?,?)"
                    " ON CONFLICT(destination) DO UPDATE SET snapshot=excluded.snapshot,mac=excluded.mac",
                    (destination, raw, self._mac(destination, raw)))

    def _event(self, con, destination, row, code, state):
        serial = row["event_serial"] + 1
        event = {"at": int(time.time()), "code": code, "revision": state.revision, "serial": serial}
        payload = _canonical(event)
        con.execute("INSERT INTO es_quality_runtime_history VALUES (?,?,?,?)", (
            destination, serial, payload, self._mac("history", destination, serial, payload)))
        row["event_serial"] = serial
        row["history"] = (row["history"] + [event])[-_HISTORY_LIMIT:]

    def history(self, destination, *, before=None):
        """Return at most one page of authenticated, redacted audit entries."""
        if (type(destination) is not str or not re.fullmatch(r"[a-f0-9]{64}", destination)
                or (before is not None and (type(before) is not int or not 1 <= before < 2**63))):
            raise LedgerUnavailable("quality runtime history query unavailable")
        entries = []
        with self._transaction() as con:
            row = self._read(con, destination)
            if row is None:
                return {"entries": [], "next_before": None}
            upper = min(before if before is not None else 2**63 - 1, row["event_serial"] + 1)
            query = con.execute("SELECT serial,payload,mac FROM es_quality_runtime_history"
                                " WHERE destination=? AND serial<? ORDER BY serial DESC LIMIT 101",
                                (destination, upper))
            for serial, payload, mac in query:
                if (serial != upper - len(entries) - 1 or len(payload) > 1024
                        or not hmac.compare_digest(mac, self._mac("history", destination, serial, payload))):
                    raise LedgerUnavailable("quality runtime history unavailable")
                entries.append(json.loads(payload))
            if len(entries) != min(upper - 1, 101):
                raise LedgerUnavailable("quality runtime history incomplete")
        return {"entries": entries[:100], "next_before": entries[99]["serial"] if len(entries) > 100 else None}

    def _destination(self, source, output_col):
        return self._mac("destination", source.scoped_document_id(), output_col)

    def blocked_phase(self, source, output_col):
        with self._transaction() as con:
            row = self._read(con, self._destination(source, output_col))
            return row["phase"] if row and row["attempt"] is not None else None

    def start(self, source, identity, *, basis, force_epoch=None):
        # Destination guard ignores input revision and pipeline changes. A new
        # fingerprint must never bypass an uncertain write to the same field.
        destination = self._destination(source, identity.output_col)
        with self._transaction(write=True) as con:
            previous = self._read(con, destination)
            if previous is not None and previous["attempt"] is not None:
                return None, previous["phase"]
            if previous and previous["ack"] and previous["ack"]["seq"] > basis[0]:
                # A read older than the saved receipt cannot establish fresh
                # completion (e.g. a concurrent winner or remote rollback).
                return None, "UNCERTAIN"
            key, state = self.ledger._read(con, identity)
            if state.phase in (Phase.IN_FLIGHT, Phase.UNCERTAIN):
                return None, state.phase.value
            kind = "repair" if state.phase is Phase.READY else "initial"
            if state.phase is Phase.NEEDS_REVIEW:
                if force_epoch is None:
                    return None, state.phase.value
                forced = con.execute("INSERT OR IGNORE INTO es_quality_runtime_forces VALUES (?,?)",
                                     (destination, self._mac("force", destination, force_epoch)))
                if forced.rowcount != 1:
                    return None, state.phase.value
                kind = "force"
            attempt = str(uuid4())
            if kind == "repair":
                proposed = claim_quality_repair(state, POLICY, expected_revision=state.revision,
                                                verified_attempt_id=attempt)
                self.ledger._write_state(con, key, state, proposed)
                state = proposed
            row = {
                "attempt": attempt, "scope": key, "phase": "ACTIVE", "kind": kind,
                "failure": state.last_quality_failure_code, "detail": previous["detail"] if previous and previous["scope"] == key else None,
                "failed": state.failed_repairs,
                "history": previous["history"] if previous else [], "action": None, "ack": None,
                "event_serial": previous["event_serial"] if previous else 0,
            }
            self._event(con, destination, row, "CLAIM_" + kind.upper(), state)
            self._save(con, destination, row)
            return RuntimeTicket(destination, identity, attempt, state.revision, kind), None

    def _owned(self, con, ticket, phase):
        row = self._read(con, ticket.destination)
        key, state = self.ledger._read(con, ticket.identity)
        if (row is None or row["attempt"] != ticket.attempt or row["phase"] != phase
                or row["scope"] != key or row["kind"] != ticket.kind or state.revision != ticket.revision):
            raise LedgerUnavailable("quality runtime attempt unavailable")
        return row, key, state

    def reserve_send(self, ticket, reservation):
        with self._transaction(write=True) as con:
            row, key, state = self._owned(con, ticket, "ACTIVE")
            if reservation.claim_revision != ticket.claim_revision:
                raise LedgerUnavailable("quality runtime send scope unavailable")
            if ticket.kind == "repair":
                self.ledger._write_send(con, key, ticket.attempt, reservation)
            row.update(phase="WRITE_UNCERTAIN", action=vars(reservation))
            self._event(con, ticket.destination, row, "SEND_RESERVED", state)
            self._save(con, ticket.destination, row)

    def assert_reserved(self, ticket, reservation):
        with self._transaction() as con:
            row, key, _ = self._owned(con, ticket, "WRITE_UNCERTAIN")
            if row["action"] != vars(reservation):
                raise LedgerUnavailable("quality runtime action unavailable")
            if ticket.kind == "repair" and self.ledger._read_send(
                    con, key, ticket.attempt, ticket.revision)[1] != reservation:
                raise LedgerUnavailable("quality runtime action unavailable")

    def finish(self, ticket, *, code=None, detail=None, ack=None, no_result=False):
        with self._transaction(write=True) as con:
            row, key, state = self._owned(con, ticket, "WRITE_UNCERTAIN" if ack else "ACTIVE")
            if ack is not None:
                reservation = LocalSendReservation(**row["action"])
                if (ack["action"] != reservation.action_sha256
                        or ack["artifact"] != reservation.result_sha256
                        or ack["generation"] != reservation.generation_id):
                    raise LedgerUnavailable("quality runtime receipt unavailable")
            proposed = state
            if ticket.kind == "repair":
                outcome = (QualityResult.ACCEPTED if ack else QualityResult.PROVEN_NO_RESULT
                           if no_result else QualityResult.REJECTED)
                proposed = finalize_quality_repair(state, POLICY, expected_revision=state.revision,
                    verified_attempt_id=ticket.attempt, result=outcome, failure_code=code)
                if code:
                    self.ledger._write_rejection_receipt(con, key, state, proposed, POLICY, state.revision)
                elif ack:
                    if self.ledger._read_send(con, key, ticket.attempt, ticket.revision)[1] != reservation:
                        raise LedgerUnavailable("quality retry send receipt unavailable")
                    receipt = LocalAcceptedReceipt(state.revision, proposed.revision, proposed.failed_repairs,
                        ack["generation"], ack["artifact"], ack["action"],
                        ack["seq"], ack["term"], ack["version"])
                    self.ledger._write_accepted_receipt(con, key, state, receipt)
            elif ticket.kind != "force" and not no_result:
                if state.phase is Phase.UNASSESSED:
                    proposed = observe_initial(state, QualityResult.ACCEPTED if ack else QualityResult.REJECTED,
                                               expected_revision=0, failure_code=code)
                elif code:
                    proposed = replace(state, revision=state.revision + 1, phase=Phase.READY,
                                       last_quality_failure_code=code)
            if proposed is not state:
                self.ledger._write_state(con, key, state, proposed)
            row.update(attempt=None, phase=proposed.phase.value, action=None, ack=ack,
                       failure=code or proposed.last_quality_failure_code, failed=proposed.failed_repairs)
            if code is not None:
                row["detail"] = detail
            self._event(con, ticket.destination, row,
                        "WRITE_READBACK_CONFIRMED" if ack else code or "NO_SETTLED_RESULT", proposed)
            self._save(con, ticket.destination, row)
            return row["phase"]

    def snapshot(self, *, include_rows=True):
        rows = []
        counts = {"review": 0, "send_uncertain": 0, "incomplete": 0, "failures": 0}
        with self._transaction() as con:
            for destination, raw, mac in con.execute(
                    "SELECT destination,snapshot,mac FROM es_quality_runtime ORDER BY destination"):
                row = self._read_row(destination, raw, mac)
                phase = row["phase"]
                if phase not in _STATUS:
                    raise LedgerUnavailable("quality runtime status unavailable")
                counts["review"] += phase == "NEEDS_REVIEW"
                counts["send_uncertain"] += phase == "WRITE_UNCERTAIN"
                counts["incomplete"] += phase in {"ACTIVE", "IN_FLIGHT", "UNCERTAIN"}
                counts["failures"] += row["failure"] is not None
                if include_rows and len(rows) < _STATUS_LIMIT and (row["failure"] or phase != "COMPLETE"):
                    rows.append(dict(id=destination, phase=phase, remaining=2 - row["failed"],
                                     failure=row["failure"], detail=row["detail"], history=row["history"]))
        return {"rows": rows, "counts": counts, "truncated": len(rows) == _STATUS_LIMIT}
