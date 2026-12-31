"""Private snapshots and the durable case/model/repetition ledger."""

from contextlib import closing, contextmanager
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import random
import sqlite3
import stat
from zipfile import ZipFile

from filelock import FileLock, Timeout
from openpyxl import load_workbook

from czjLLM.utilities.json_repair_auto_store import (
    _checked_auto_directory, _win_current_user_sid, _win_volume_is_ntfs,
)
from czjLLM.utilities.json_repair_private_capture import _is_regular_private


VERSION = 1
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_CASES = 200
MAX_CASE_BYTES = 128 * 1024
MAX_CELLS = 2000
DATABASE = "arena.sqlite3"


class ArenaError(ValueError):
    """An operator-facing error that contains no payload or private path."""


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def checked_path(path, *, file):
    path = Path(os.path.abspath(path))
    for parent in reversed(path.parents):
        _is_regular_private(parent, directory=True)
    _is_regular_private(path, directory=not file)
    return path


def private_directory(path, *, create=False):
    path = Path(os.path.abspath(path))
    for parent in reversed(path.parents):
        _is_regular_private(parent, directory=True)
    git_markers = (folder / ".git" for folder in (path, *path.parents))
    if any(marker.is_file() or marker.is_symlink() or (marker / "HEAD").exists()
           for marker in git_markers):
        raise ArenaError("Choose a private directory outside Git worktrees.")
    if os.name == "nt":
        if not _win_volume_is_ntfs(path.parent):
            raise ArenaError("A local NTFS or ReFS volume is required.")
        sid = _win_current_user_sid()
    else:
        sid = None
    # Claim new run directories without touching a pre-existing directory.
    if create:
        if os.name == "nt":
            from czjLLM.utilities.json_repair_auto_store import _win_create_private
            _win_create_private(path, sid, exclusive=True)
        else:
            path.mkdir(mode=0o700)
    _is_regular_private(path, directory=True)
    _checked_auto_directory(path, sid)
    if os.name != "nt" and path.stat().st_uid != os.getuid():
        raise ArenaError("Private directory must be owned by the operator.")
    return path


def bounded_input(path, limit=MAX_SOURCE_BYTES):
    path = checked_path(path, file=True)
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    before = identity(path.lstat())
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(path, flags), "rb") as source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode) or before != identity(opened):
            raise ArenaError("Data file changed while creating the snapshot.")
        data = source.read(limit + 1)
        if before != identity(os.fstat(source.fileno())) or before != identity(path.lstat()):
            raise ArenaError("Data file changed while creating the snapshot.")
    if len(data) > limit:
        raise ArenaError("Data file exceeds the input limit.")
    return data


def _column(headers, column):
    if not headers or headers.count(column) != 1:
        raise ArenaError("Select one unambiguous input column.")
    return headers.index(column)


def _source_rows(path, column, sheet):
    if path.is_dir():
        checked_path(path, file=False)
        files = sorted(path.glob("*.txt"), key=lambda p: p.name)
        if not files or len(files) > MAX_CASES:
            raise ArenaError("TXT directory must contain 1–200 TXT files.")
        for item in files:
            yield bounded_input(item).decode("utf-8-sig")
        return
    suffix = path.suffix.lower()
    data = bounded_input(path)
    if suffix == ".txt":
        yield data.decode("utf-8-sig")
    elif suffix == ".csv":
        with io.StringIO(data.decode("utf-8-sig"), newline="") as stream:
            rows = csv.reader(stream)
            index = _column(next(rows, []), column)
            for row in rows:
                if index >= len(row):
                    raise ArenaError("An input row has no selected column.")
                yield row[index]
    elif suffix == ".jsonl":
        with io.StringIO(data.decode("utf-8-sig")) as stream:
            for line in stream:
                row = json.loads(line)
                if not isinstance(row, dict) or column not in row:
                    raise ArenaError("JSONL rows must contain the selected field.")
                yield row[column]
    elif suffix == ".xlsx":
        with ZipFile(io.BytesIO(data)) as archive:
            if sum(member.file_size for member in archive.infolist()) > 4 * MAX_SOURCE_BYTES:
                raise ArenaError("XLSX decompressed content exceeds the input limit.")
        with closing(load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)) as book:
            if not sheet or sheet not in book.sheetnames:
                raise ArenaError("Select an existing XLSX sheet.")
            rows = book[sheet].iter_rows(values_only=True)
            index = _column(list(next(rows, [])), column)
            for row in rows:
                yield row[index] if index < len(row) else None
    else:
        raise ArenaError("Use local TXT, CSV, XLSX or JSONL input.")


def snapshot(path, column, sheet, sample, seed):
    cases = []
    size = 0
    for ordinal, text in enumerate(_source_rows(Path(path), column, sheet), 1):
        if not isinstance(text, str) or not text.strip():
            raise ArenaError("Every selected input field must contain nonblank text.")
        row_bytes = len(text.encode("utf-8"))
        size += row_bytes
        if row_bytes > MAX_CASE_BYTES or size > MAX_SOURCE_BYTES or ordinal > MAX_CASES:
            raise ArenaError("Dataset exceeds the text or case limit.")
        cases.append({"case_id": f"case-{ordinal:04d}", "source_ordinal": ordinal,
                      "input": text, "input_sha256": digest(text)})
    if not cases or (sample is not None and not 1 <= sample <= len(cases)):
        raise ArenaError("Select a nonempty dataset and a valid sample size.")
    if sample is not None:
        cases = sorted(random.Random(seed).sample(cases, sample), key=lambda c: c["source_ordinal"])
    return cases


_SCHEMA = """
CREATE TABLE manifest (body TEXT NOT NULL, digest TEXT NOT NULL);
CREATE TABLE control (active INTEGER NOT NULL, cancelled INTEGER NOT NULL);
INSERT INTO control VALUES (0, 0);
CREATE TABLE cells (
    sequence INTEGER PRIMARY KEY, case_id TEXT NOT NULL, model_slot INTEGER NOT NULL,
    repetition INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', result TEXT, result_sha256 TEXT,
    UNIQUE (case_id, model_slot, repetition)
);
"""


def initialize(root, manifest):
    file = root / DATABASE
    with os.fdopen(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"):
        pass
    with connect(root) as db, db:
        db.executescript(_SCHEMA)
        db.execute("INSERT INTO manifest VALUES (?, ?)", (encoded(manifest), digest(manifest)))
        db.executemany("INSERT INTO cells(case_id, model_slot, repetition) VALUES (?, ?, ?)", (
            (case["case_id"], slot, repeat)
            for case in manifest["cases"]
            for repeat in range(1, manifest["repetitions"] + 1)
            for slot in range(len(manifest["models"]))
        ))


@contextmanager
def connect(root, *, read_only=False):
    file = checked_path(root / DATABASE, file=True)
    with closing(sqlite3.connect(file.as_uri() + ("?mode=ro" if read_only else "?mode=rw"),
                                 uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        yield db


def run_lock(root):
    path = root / "run.lock"
    if os.path.lexists(path):
        checked_path(path, file=True)
    return FileLock(str(path), timeout=0)


def driver_active(root):
    if not os.path.lexists(root / "run.lock"):
        return False
    try:
        with run_lock(root):
            return False
    except Timeout:
        return True


def read_manifest(db):
    entries = db.execute("SELECT body, digest FROM manifest LIMIT 2").fetchall()
    if len(entries) != 1:
        raise ArenaError("Missing or ambiguous run manifest.")
    body = json.loads(entries[0]["body"])
    if (not isinstance(body, dict) or body.get("schema_version") != VERSION
            or digest(body) != entries[0]["digest"]):
        raise ArenaError("Run manifest changed or uses an unsupported schema.")
    return body


def start(db):
    with db:
        observed = {"reason": "driver_interrupted_before_receipt"}
        db.execute("UPDATE cells SET status='uncertain', result=?, result_sha256=? WHERE status='running'",
                   (encoded(observed), digest(observed)))
        db.execute("UPDATE control SET active=1, cancelled=0")


def cancel_requested(db):
    return bool(db.execute("SELECT cancelled FROM control").fetchone()[0])


def take(db, deferred_models=()):
    # Cancel and claim serialize at the same write boundary.
    db.execute("BEGIN IMMEDIATE")
    with db:
        if cancel_requested(db):
            return None
        query = "SELECT * FROM cells WHERE status='pending'"
        if deferred_models:
            query += " AND model_slot NOT IN (" + ",".join("?" for _ in deferred_models) + ")"
        row = db.execute(query + " ORDER BY sequence LIMIT 1", tuple(deferred_models)).fetchone()
        if row is not None:
            db.execute("UPDATE cells SET status='running', result=NULL, result_sha256=NULL WHERE sequence=?",
                       (row["sequence"],))
        return row


def settle(db, row, status, result):
    with db:
        updated = db.execute("UPDATE cells SET status=?, result=?, result_sha256=? "
                             "WHERE sequence=? AND status='running'",
                             (status, encoded(result), digest(result), row["sequence"]))
        if updated.rowcount != 1:
            raise ArenaError("Cell ownership changed while publishing a result.")


def request_cancel(db):
    with db:
        return bool(db.execute("UPDATE control SET cancelled=1 WHERE active=1").rowcount)


def stop(db):
    with db:
        db.execute("UPDATE control SET active=0")


def status(db):
    active, cancelled = db.execute("SELECT active, cancelled FROM control").fetchone()
    return {"run_id": read_manifest(db)["run_id"], "active_marker": bool(active),
            "cancel_requested": bool(cancelled), "counts": dict(db.execute(
                "SELECT status, count(*) FROM cells GROUP BY status").fetchall())}
