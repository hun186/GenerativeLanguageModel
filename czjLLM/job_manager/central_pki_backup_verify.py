"""Verify a pinned backup in a disposable private PKI; no live restore."""
import argparse
from contextlib import contextmanager
from dataclasses import asdict
import hmac
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import zipfile

from czjLLM.job_manager.central_operator_enrollment import OPERATOR_ID, PIN, REGISTRY
from czjLLM.job_manager.central_operator_management import MAX_GENERATIONS, SUCCESSOR, PREDECESSOR, REVOKED
from czjLLM.job_manager.central_client_ca import CLIENT_CA
from czjLLM.job_manager.central_pki import (
    IDENTITY, FILES, MAX_FILE_BYTES, PKIUnavailable, _settings, _trusted_parent,
    _private_dir, _acquire,
)
from czjLLM.job_manager.central_pki_backup import (
    MAX_OPERATORS, MAX_BACKUP_BYTES, MAX_ARCHIVE_BYTES, _digest_stream, _inventory_locked,
)
from czjLLM.job_manager.central_singleton import SingletonUnavailable

MAX_FILES = 6 + MAX_OPERATORS * MAX_GENERATIONS * 4
EOCD = struct.Struct("<4s4H2LH")
CENTRAL_HEADER = struct.Struct("<4s6H3L5H2L")
MAX_ENTRY_NAME = 512


def _archive_count(fp, size):
    if size < EOCD.size:
        raise PKIUnavailable("invalid archive size")
    fp.seek(size-EOCD.size)
    signature, disk, central_disk, local_count, count, directory_size, offset, comment = EOCD.unpack(fp.read(EOCD.size))
    if (signature != b"PK\x05\x06" or disk or central_disk or comment
            or local_count != count or not 1 <= count <= MAX_FILES
            or not 0 < directory_size <= MAX_FILES*512
            or offset+directory_size != size-EOCD.size):
        raise PKIUnavailable("invalid bounded archive directory")
    # ZipFile consults the ZIP64 locator before the classic EOCD. Reject
    # the exact locator position even when the classic counts look bounded.
    eocd_offset = size-EOCD.size
    if eocd_offset >= 20:
        fp.seek(eocd_offset-20)
        if fp.read(4) == b"PK\x06\x07":
            raise PKIUnavailable("ZIP64 is not supported")
    # Count actual central directory records before ZipFile allocates its
    # eager ZipInfo list. Do not trust the declared count or ZIP64 extra data.
    fp.seek(offset)
    end = offset + directory_size
    actual = 0
    while fp.tell() < end:
        if actual >= count or end-fp.tell() < CENTRAL_HEADER.size:
            raise PKIUnavailable("invalid archive directory count")
        fields = CENTRAL_HEADER.unpack(fp.read(CENTRAL_HEADER.size))
        (sig, _made, needed, flags, method, _time, _date, _crc,
         compressed, plain, name_len, extra_len, comment_len, start_disk,
         _internal, _external, local_offset) = fields
        if (sig != b"PK\x01\x02" or needed >= 45 or flags or method
                or start_disk or extra_len or comment_len
                or not 0 < name_len <= MAX_ENTRY_NAME
                or not 0 < plain <= MAX_FILE_BYTES or compressed != plain
                or local_offset >= offset or fp.tell()+name_len > end):
            raise PKIUnavailable("invalid bounded directory entry")
        raw_name = fp.read(name_len)
        if len(raw_name) != name_len or not _allowed_name(raw_name.decode("ascii")):
            raise PKIUnavailable("invalid archive entry name")
        actual += 1
    if fp.tell() != end or actual != count:
        raise PKIUnavailable("invalid archive directory count")
    fp.seek(0)
    return count


def _allowed_name(name):
    parts = name.split("/")
    if len(parts) == 2:
        return ((parts[0] == IDENTITY and parts[1] in FILES)
                or (parts[0] == CLIENT_CA and parts[1] in ("ca.pem", "ca.key")))
    return (3 <= len(parts) <= MAX_GENERATIONS+2 and parts[0] == REGISTRY
            and OPERATOR_ID.fullmatch(parts[1]) is not None
            and all(part == SUCCESSOR for part in parts[2:-1])
            and parts[-1] in ("certificate.pem", "registration.json", PREDECESSOR, REVOKED))


def _unpack_verified(fp, root, count):
    seen = set()
    total = 0
    with zipfile.ZipFile(fp, "r") as archive:
        entries = archive.infolist()
        if len(entries) != count or archive.comment:
            raise PKIUnavailable("unexpected archive inventory")
        for item in entries:
            name = item.filename
            if (name != item.orig_filename or name in seen or not _allowed_name(name)
                    or item.create_system != 3 or item.external_attr != (0o100600 << 16)
                    or item.compress_type != zipfile.ZIP_STORED or item.flag_bits
                    or item.extra or item.comment
                    or not 0 < item.file_size <= MAX_FILE_BYTES
                    or item.compress_size != item.file_size):
                raise PKIUnavailable("unsafe archive entry")
            seen.add(name)
            total += item.file_size
            if total > MAX_BACKUP_BYTES:
                raise PKIUnavailable("backup capacity exceeded")
            data = archive.read(item)
            if len(data) != item.file_size:
                raise PKIUnavailable("invalid archive entry size")
            parent = root
            parts = name.split("/")
            for part in parts[:-1]:
                parent = parent/part
                parent.mkdir(mode=0o700, exist_ok=True)
                _private_dir(parent)
            fd = os.open(parent/parts[-1], os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(data)
    (root/REGISTRY).mkdir(mode=0o700, exist_ok=True)
    return seen, total


@contextmanager
def _verified_backup_stage(archive_file, workspace, host, expected_server_ca_sha256,
                           expected_client_ca_sha256, expected_archive_sha256, *,
                           confirm_private_workspace=False):
    """Internal disposable stage, yielded only after full pinned verification."""
    if confirm_private_workspace is not True or any(
            type(pin) is not str or not PIN.fullmatch(pin)
            for pin in (expected_server_ca_sha256, expected_client_ca_sha256, expected_archive_sha256)):
        raise PKIUnavailable("explicit private workspace and three pins required")
    source = Path(archive_file)
    parent, executable = _settings(workspace, host)
    if not source.is_absolute() or ".." in source.parts:
        raise PKIUnavailable("absolute archive path required")
    try:
        _trusted_parent(source)
        _private_dir(source.parent)
        _trusted_parent(parent)
        _private_dir(parent)
        for ancestor in (parent, *parent.parents):
            if (ancestor/IDENTITY).exists() or (ancestor/CLIENT_CA).exists() or (ancestor/REGISTRY).exists():
                raise PKIUnavailable("workspace must be outside PKI stores")
        fd = os.open(source, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fp:
            info = os.fstat(fp.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077
                    or not 0 < info.st_size <= MAX_ARCHIVE_BYTES):
                raise PKIUnavailable("unsafe backup archive")
            if not hmac.compare_digest(_digest_stream(fp), expected_archive_sha256):
                raise PKIUnavailable("backup digest mismatch")
            count = _archive_count(fp, info.st_size)
            with tempfile.TemporaryDirectory(prefix=".glm-verify-", dir=parent) as tmp:
                root = Path(tmp)/"pki"
                root.mkdir(mode=0o700)
                names, total = _unpack_verified(fp, root, count)
                fp.seek(0)
                if not hmac.compare_digest(_digest_stream(fp), expected_archive_sha256):
                    raise PKIUnavailable("archive changed during verification")
                with _acquire(root):
                    inventory, paths = _inventory_locked(executable, root, host,
                                                expected_server_ca_sha256, expected_client_ca_sha256)
                    if names != {path.relative_to(root).as_posix() for path in paths} or total != inventory.total_bytes:
                        raise PKIUnavailable("restored inventory mismatch")
                yield root, inventory
    except (OSError, ValueError, SingletonUnavailable, zipfile.BadZipFile,
            zipfile.LargeZipFile, EOFError, struct.error, NotImplementedError, OverflowError):
        raise PKIUnavailable("backup verification unavailable") from None


def verify_backup(archive_file, workspace, host, expected_server_ca_sha256,
                  expected_client_ca_sha256, expected_archive_sha256, *,
                  confirm_private_workspace=False):
    """Verify only in a disposable private directory; never publish a store."""
    with _verified_backup_stage(
            archive_file, workspace, host, expected_server_ca_sha256,
            expected_client_ca_sha256, expected_archive_sha256,
            confirm_private_workspace=confirm_private_workspace) as (_, inventory):
        return inventory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_file")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    parser.add_argument("--expected-archive-sha256", required=True)
    parser.add_argument("--confirm-private-workspace", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        result = verify_backup(args.archive_file, args.workspace, args.host,
                    args.expected_server_ca_sha256, args.expected_client_ca_sha256,
                    args.expected_archive_sha256, confirm_private_workspace=args.confirm_private_workspace)
    except PKIUnavailable:
        print(json.dumps({"schema":1,"status":"unavailable"}))
        return 3
    print(json.dumps({"schema":1,"status":"verified",**asdict(result),
                      "restore_verified":True,"live_restore_performed":False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
