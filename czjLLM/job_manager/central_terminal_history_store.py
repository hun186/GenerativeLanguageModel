"""CENTRAL-06B disposable SQLite proof. No runtime or path ownership API.

Only a caller-owned, dedicated trusted test connection is in scope. Never
pass a live GLM database, an untrusted file, or a shared connection here.
"""
import json
import sqlite3

from .central_run_registry import DEFAULT_MAX_RUNS
from .central_terminal_history import (
    SCHEMA, SCOPE, MAX_HISTORY_BATCH_BYTES, decode_terminal_history,
)

_TABLE_SQL = (
    "CREATE TABLE terminal_history (slot INTEGER PRIMARY KEY CHECK (slot = 1), "
    "packet BLOB NOT NULL CHECK (typeof(packet) = 'blob' AND "
    f"length(packet) BETWEEN 1 AND {MAX_HISTORY_BATCH_BYTES}))"
)


def _encode(records):
    packet = json.dumps(
        {"schema": SCHEMA, "scope": SCOPE, "records": records},
        ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"),
    ).encode("ascii")
    if decode_terminal_history(packet) is None:
        raise ValueError("invalid history batch")
    return packet


def _schema(connection):
    return connection.execute(
        "SELECT type, name, sql FROM main.sqlite_master LIMIT 2"
    ).fetchall()


def _read(connection):
    if _schema(connection) != [("table", "terminal_history", _TABLE_SQL)]:
        raise ValueError("invalid disposable history schema")
    # Bound materialization even when a malformed row violates its CHECK.
    rows = connection.execute(
        "SELECT slot, substr(packet, 1, ?) FROM main.terminal_history LIMIT 2",
        (MAX_HISTORY_BATCH_BYTES + 1,),
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != 1:
        raise ValueError("invalid history row")
    result = decode_terminal_history(rows[0][1])
    if result is None:
        raise ValueError("invalid history packet")
    return result


def _transaction(connection, action, *, write):
    """No borrowed transaction, no retry, no success until commit.

    None means unavailable/uncertain, never known-empty or permission to
    blindly replay after a commit error.
    """
    if type(connection) is not sqlite3.Connection:
        return None
    begun = False
    try:
        if connection.in_transaction:
            return None
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        begun = True
        result = action()
        connection.commit()
        return result
    except (sqlite3.Error, ValueError, TypeError, OverflowError):
        if begun:
            try:
                connection.rollback()
            except sqlite3.Error:
                pass
        return None


def initialize_disposable_history(connection):
    """Explicit initialization, only on a dedicated empty main schema."""
    def create():
        if _schema(connection):
            return "not_empty"
        connection.execute(_TABLE_SQL)
        connection.execute(
            "INSERT INTO main.terminal_history (slot, packet) VALUES (1, ?)",
            (_encode([]),),
        )
        return "initialized"
    return _transaction(connection, create, write=True)


def read_disposable_history(connection):
    """Validated detached record batch, or None. Never initializes a store."""
    return _transaction(connection, lambda: _read(connection), write=False)


def append_disposable_history(connection, packet):
    """Atomic append of immutable terminal observations.

    Same ID and exact record is idempotent; any different record for an ID
    rejects the entire batch. Fixed capacity refusal; no automatic eviction.
    None is unavailable/uncertain; invalid_request is an invalid input.
    """
    incoming = decode_terminal_history(packet)
    if incoming is None:
        return "invalid_request"

    def append():
        existing = _read(connection)
        records = {row["run_id"]: row for row in existing["records"]}
        changed = False
        for row in incoming["records"]:
            run_id = row["run_id"]
            if run_id in records:
                if records[run_id] != row:
                    return "identity_conflict"
            else:
                records[run_id] = row
                changed = True
        if len(records) > DEFAULT_MAX_RUNS:
            return "capacity_exceeded"
        if not changed:
            return "duplicate"
        payload = _encode([records[key] for key in sorted(records)])
        result = connection.execute(
            "UPDATE main.terminal_history SET packet = ? WHERE slot = 1",
            (payload,),
        )
        if result.rowcount != 1:
            raise ValueError("history update not applied")
        return "accepted"

    return _transaction(connection, append, write=True)
