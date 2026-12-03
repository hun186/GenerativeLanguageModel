"""Explicit offline recovery into a new private Store; never activate it."""
import argparse
import ctypes
import hmac
import json
import os
from pathlib import Path

from czjLLM.job_manager.central_operator_enrollment import PIN, REGISTRY
from czjLLM.job_manager.central_client_ca import CLIENT_CA
from czjLLM.job_manager.central_pki import (
    IDENTITY, PKIUnavailable, _settings, _trusted_parent, _private_dir,
    _private_file, _acquire, _sync_dir,
)
from czjLLM.job_manager.central_pki_backup import _inventory_locked
from czjLLM.job_manager.central_pki_backup_verify import _verified_backup_stage
from czjLLM.job_manager.central_pki_recovery_state import _state_locked
from czjLLM.job_manager.central_singleton import LOCK_NAME, SingletonUnavailable


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    raise PKIUnavailable("recovery target or workspace marker exists")


def _publish_noreplace(source, target):
    # Linux atomic no-replace directory publication. Never substitute rename()
    # because it can replace an empty destination directory on POSIX.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise PKIUnavailable("atomic no-replace recovery unsupported")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p,
                       ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        raise OSError(ctypes.get_errno(), "atomic recovery publication failed")


def _durable_stage(root, paths):
    directories = {root, root/REGISTRY}
    for path in paths:
        _private_file(path)
        fd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        for parent in path.parents:
            directories.add(parent)
            if parent == root:
                break
    # Lock file belongs to this private stage, not the source store.
    fd = os.open(root/LOCK_NAME, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        _private_dir(directory)
        _sync_dir(directory)


def recover_new_store(archive_file, destination, host, expected_server_ca_sha256,
                      expected_client_ca_sha256, expected_archive_sha256,
                      expected_operator_state_sha256, *, confirm_offline_recovery=False):
    """Verify and publish an entirely new Store. No service/configuration change."""
    if confirm_offline_recovery is not True or any(
            type(pin) is not str or not PIN.fullmatch(pin)
            for pin in (expected_server_ca_sha256, expected_client_ca_sha256,
                        expected_archive_sha256, expected_operator_state_sha256)):
        raise PKIUnavailable("explicit offline recovery and four pins required")
    target, executable = _settings(destination, host)
    parent = target.parent
    try:
        _trusted_parent(target)
        _private_dir(parent)
        # Refuse any existing Store or singleton runtime as a workspace,
        # including dangling marker symlinks. Same-UID hostile edits are not
        # a supported trust boundary, as for the existing PKI tools.
        for ancestor in (parent, *parent.parents):
            for marker in (IDENTITY, CLIENT_CA, REGISTRY, LOCK_NAME):
                _absent(ancestor/marker)
        _absent(target)
        with _verified_backup_stage(
                archive_file, parent, host, expected_server_ca_sha256,
                expected_client_ca_sha256, expected_archive_sha256,
                confirm_private_workspace=True) as (root, _):
            with _acquire(root):
                inventory, paths = _inventory_locked(
                    executable, root, host, expected_server_ca_sha256, expected_client_ca_sha256)
                state = _state_locked(root, inventory, paths, host,
                                      expected_server_ca_sha256, expected_client_ca_sha256)
                if not hmac.compare_digest(state.sha256, expected_operator_state_sha256):
                    raise PKIUnavailable("operator state mismatch")
                _durable_stage(root, paths)
            # Private stage is on the destination filesystem. No lock held
            # across rename: other cooperative actors cannot reach the random
            # staging location. Publishing is no-clobber even on a race.
            _absent(target)
            _publish_noreplace(root, target)
            _sync_dir(root.parent)
            _sync_dir(parent)
            return state
    except (OSError, ValueError, SingletonUnavailable):
        # After atomic publication a durability error may leave a complete
        # target. Never remove it, overwrite it, or report a success receipt.
        raise PKIUnavailable("offline recovery unavailable") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_file")
    parser.add_argument("--destination", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--expected-server-ca-sha256", required=True)
    parser.add_argument("--expected-client-ca-sha256", required=True)
    parser.add_argument("--expected-archive-sha256", required=True)
    parser.add_argument("--expected-operator-state-sha256", required=True)
    parser.add_argument("--confirm-offline-recovery", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        result = recover_new_store(args.archive_file, args.destination, args.host,
                    args.expected_server_ca_sha256, args.expected_client_ca_sha256,
                    args.expected_archive_sha256, args.expected_operator_state_sha256,
                    confirm_offline_recovery=args.confirm_offline_recovery)
    except PKIUnavailable:
        print(json.dumps({"schema":1,"status":"unavailable",
                          "service_started":False,"live_restore_performed":False}))
        return 3
    print(json.dumps({"schema":1,"status":"recovered","operator_state_sha256":result.sha256,
                      "operators":result.operators,"generations":result.generations,
                      "revoked":result.revoked,"new_store_created":True,
                      "freshness_proven":False,"service_started":False,
                      "live_restore_performed":False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
