"""Compare a backup with independently retained operator-state evidence.

Exact comparison only; not authenticated freshness or live recovery approval.
"""
import argparse
from dataclasses import dataclass
import hashlib
import hmac
import json

from czjLLM.job_manager.central_operator_enrollment import PIN, REGISTRY
from czjLLM.job_manager.central_pki import (
    PKIUnavailable, _settings, _trusted_parent, _private_dir, _private_file, _acquire,
)
from czjLLM.job_manager.central_pki_backup import _inventory_locked
from czjLLM.job_manager.central_pki_backup_verify import _verified_backup_stage
from czjLLM.job_manager.central_singleton import SingletonUnavailable


@dataclass(frozen=True)
class OperatorState:
    sha256: str
    operators: int
    generations: int
    revoked: int


def _state_locked(root, inventory, paths, host, server_pin, client_pin):
    # Caller holds the shared lease with fully verified inventory.
    # All registry file names and bytes count; no CA or server private key.
    records = []
    for path in paths:
        relative = path.relative_to(root)
        if relative.parts[0] != REGISTRY:
            continue
        _private_file(path)
        data = path.read_bytes()
        if len(data) != path.lstat().st_size:
            raise PKIUnavailable("operator state changed")
        records.append((relative.as_posix(), hashlib.sha256(data).hexdigest()))
    evidence = [1, "glm-operator-state", host, server_pin, client_pin,
                inventory.operators, inventory.generations, inventory.revoked,
                sorted(records)]
    encoded = json.dumps(evidence, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return OperatorState(hashlib.sha256(encoded).hexdigest(), inventory.operators,
                         inventory.generations, inventory.revoked)


def capture_operator_state(directory, host, expected_server_ca_sha256, expected_client_ca_sha256):
    """Capture existing validated state; retain evidence independently."""
    if any(type(pin) is not str or not PIN.fullmatch(pin)
           for pin in (expected_server_ca_sha256, expected_client_ca_sha256)):
        raise PKIUnavailable("both CA pins required")
    root, executable = _settings(directory, host)
    try:
        _trusted_parent(root)
        _private_dir(root)
        with _acquire(root):
            inventory, paths = _inventory_locked(executable, root, host,
                                      expected_server_ca_sha256, expected_client_ca_sha256)
            return _state_locked(root, inventory, paths, host,
                                 expected_server_ca_sha256, expected_client_ca_sha256)
    except (OSError, ValueError, SingletonUnavailable):
        raise PKIUnavailable("operator state unavailable") from None


def verify_recovery_state(archive_file, workspace, host, expected_server_ca_sha256,
                          expected_client_ca_sha256, expected_archive_sha256,
                          expected_operator_state_sha256, *, confirm_private_workspace=False):
    """Require exact match; never publish a store or reconcile missing state."""
    if type(expected_operator_state_sha256) is not str or not PIN.fullmatch(expected_operator_state_sha256):
        raise PKIUnavailable("independent operator-state pin required")
    with _verified_backup_stage(
            archive_file, workspace, host, expected_server_ca_sha256,
            expected_client_ca_sha256, expected_archive_sha256,
            confirm_private_workspace=confirm_private_workspace) as (root, _):
        state = capture_operator_state(root, host, expected_server_ca_sha256,
                                       expected_client_ca_sha256)
        if not hmac.compare_digest(state.sha256, expected_operator_state_sha256):
            raise PKIUnavailable("operator state mismatch")
        return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    capture = modes.add_parser("capture")
    capture.add_argument("directory")
    verify = modes.add_parser("verify")
    verify.add_argument("archive_file")
    verify.add_argument("--workspace", required=True)
    verify.add_argument("--expected-archive-sha256", required=True)
    verify.add_argument("--expected-operator-state-sha256", required=True)
    verify.add_argument("--confirm-private-workspace", action="store_true", required=True)
    for command in (capture, verify):
        command.add_argument("--host", required=True)
        command.add_argument("--expected-server-ca-sha256", required=True)
        command.add_argument("--expected-client-ca-sha256", required=True)
    args = parser.parse_args(argv)
    pins = (args.expected_server_ca_sha256, args.expected_client_ca_sha256)
    try:
        if args.mode == "capture":
            result = capture_operator_state(args.directory, args.host, *pins)
        else:
            result = verify_recovery_state(args.archive_file, args.workspace, args.host, *pins,
                          args.expected_archive_sha256, args.expected_operator_state_sha256,
                          confirm_private_workspace=args.confirm_private_workspace)
    except PKIUnavailable:
        print(json.dumps({"schema":1,"status":"unavailable"}))
        return 3
    print(json.dumps({"schema":1,"status":"captured" if args.mode == "capture" else "matched",
                      "operator_state_sha256":result.sha256,"operators":result.operators,
                      "generations":result.generations,"revoked":result.revoked,
                      "freshness_proven":False,"live_restore_performed":False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
