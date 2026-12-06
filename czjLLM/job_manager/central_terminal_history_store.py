"""CENTRAL-06B disposable SQLite proof. No runtime or path ownership API.

Only a caller-owned, dedicated trusted test connection is in scope. Never
pass a live GLM database, an untrusted file, or a shared connection here.
"""
import json
import sqlite3

from .central_run_registry import DEFAULT_MAX_RUNS, _identifier
from .central_terminal_history import (
    SCHEMA, SCOPE, MAX_HISTORY_BATCH_BYTES, decode_terminal_history,
)

# Independent fixture retention ceiling; not a production retention policy.
MAX_HISTORY_RECORDS = 4096
MAX_RECORD_BYTES = 512
_TABLE_SQL = (
    "CREATE TABLE terminal_history (run_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(run_id) = 32), "
    "packet BLOB NOT NULL CHECK (typeof(packet) = 'blob' AND "
    f"length(packet) BETWEEN 1 AND {MAX_RECORD_BYTES})) WITHOUT ROWID"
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


def _check_schema(connection):
    if _schema(connection) != [("table", "terminal_history", _TABLE_SQL)]:
        raise ValueError("invalid disposable history schema")


def _decode_row(run_id, packet):
    _identifier(run_id)
    if type(packet) is not bytes or len(packet) > MAX_RECORD_BYTES:
        raise ValueError("invalid stored history packet")
    result = decode_terminal_history(packet)
    if (result is None or len(result["records"]) != 1
            or result["records"][0]["run_id"] != run_id):
        raise ValueError("invalid stored history row")
    return result["records"][0]


def _read(connection, after):
    _check_schema(connection)
    # Keyset pages, no OFFSET or unbounded materialization.
    rows = connection.execute(
        "SELECT run_id, substr(packet, 1, ?) FROM main.terminal_history "
        "WHERE run_id > ? ORDER BY run_id LIMIT ?",
        (MAX_RECORD_BYTES + 1, after, DEFAULT_MAX_RUNS),
    ).fetchall()
    return decode_terminal_history(_encode([
        _decode_row(run_id, packet) for run_id, packet in rows
    ]))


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
        return "initialized"
    return _transaction(connection, create, write=True)


def read_disposable_history(connection, *, after=None):
    """One validated keyset page, or None. Pages are independent observations.

    Pass the last returned Run ID as after; an empty page ends enumeration.
    Not a cross-page atomic snapshot, not a time-ordered history.
    """
    if after is not None:
        try:
            _identifier(after)
        except ValueError:
            return None
    return _transaction(connection, lambda: _read(connection, after or ""), write=False)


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
        _check_schema(connection)
        additions = []
        for row in incoming["records"]:
            run_id = row["run_id"]
            previous = connection.execute(
                "SELECT substr(packet, 1, ?) FROM main.terminal_history WHERE run_id = ?",
                (MAX_RECORD_BYTES + 1, run_id),
            ).fetchone()
            if previous is not None:
                if _decode_row(run_id, previous[0]) != row:
                    return "identity_conflict"
                continue
            payload = _encode([row])
            if len(payload) > MAX_RECORD_BYTES:
                raise ValueError("history record exceeds bound")
            additions.append((run_id, payload))
        count = connection.execute(
            "SELECT count(*) FROM main.terminal_history"
        ).fetchone()[0]
        if type(count) is not int or not 0 <= count <= MAX_HISTORY_RECORDS:
            raise ValueError("invalid stored history capacity")
        if count + len(additions) > MAX_HISTORY_RECORDS:
            return "capacity_exceeded"
        if not additions:
            return "duplicate"
        result = connection.executemany(
            "INSERT INTO main.terminal_history (run_id, packet) VALUES (?, ?)",
            additions,
        )
        if result.rowcount != len(additions):
            raise ValueError("history insert not applied")
        return "accepted"

    return _transaction(connection, append, write=True)
