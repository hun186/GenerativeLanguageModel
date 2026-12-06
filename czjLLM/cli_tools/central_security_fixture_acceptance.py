"""CENTRAL-05 candidate: local disposable security-fixture evidence only."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

TEST_FILE = "tests/job_manager/test_central_pki.py"
TESTS = (
    "test_client_ca_concurrent_pinned_provision_and_role_separation",
    "test_operator_registry_dashboard_real_tls_admission",
    "test_registry_context_refresh_real_tls_and_failure",
    "test_registry_bound_registration_real_daemon_and_probe_race",
    "test_registry_bound_detail_updates_real_daemon",
    "test_backup_export_state_receipt_matches_exact_archive_during_real_revocation_wait",
    "test_offline_recovery_new_store_no_clobber_and_stale_pin",
    "test_offline_recovery_atomic_race_and_post_publication_failure",
    "test_verified_backup_stage_real_https_admission[disposable-stage]",
    "test_verified_backup_stage_real_https_admission[published-new-store]",
)
MAX_REPORT = 1024 * 1024
TIMEOUT_SECONDS = 1800


def _complete_report(raw):
    """Require each fixed node exactly once; no skips, failures or errors."""
    if not raw or len(raw) > MAX_REPORT or b"<!" in raw:
        return False
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError):
        return False
    if root.tag == "testsuites":
        suites = list(root)
    elif root.tag == "testsuite":
        suites = [root]
    else:
        return False
    if len(suites) != 1 or suites[0].tag != "testsuite":
        return False
    suite = suites[0]
    if (suite.get("tests") != str(len(TESTS)) or
            any(suite.get(key) != "0" for key in ("failures", "errors", "skipped"))):
        return False
    cases = list(suite.iter("testcase"))
    if any(case.get("classname") not in ("tests.job_manager.test_central_pki",
                                       "test_central_pki", "job_manager.test_central_pki")
           or any(child.tag in ("failure", "error", "skipped") for child in case)
           for case in cases):
        return False
    return Counter(case.get("name") for case in cases) == Counter(TESTS)


def _git(root, env, *args):
    return subprocess.check_output(["git", "-C", str(root), *args],
                                   env=env, stderr=subprocess.DEVNULL,
                                   timeout=30)


def _revision_matches(root, env, expected):
    return (_git(root, env, "rev-parse", "--show-toplevel").decode().strip() == str(root)
            and _git(root, env, "rev-parse", "HEAD").decode().strip() == expected
            and not _git(root, env, "status", "--porcelain", "--untracked-files=normal"))


def _run_tests(root, env, report):
    cmd = [sys.executable, "-m", "pytest", "-c", os.devnull,
           "--rootdir", str(root), "--noconftest", "-q",
           "--junitxml", str(report)] + [TEST_FILE + "::" + name for name in TESTS]
    with subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            return proc.wait(timeout=TIMEOUT_SECONDS)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise


def collect(expected_head):
    """Use only a trusted, clean local Linux checkout and disposable fixtures."""
    if sys.platform != "linux" or not re.fullmatch(r"[0-9a-f]{40}", expected_head):
        return False
    root = Path(__file__).resolve().parents[2]
    try:
        with tempfile.TemporaryDirectory(prefix="glm-central-fixtures-") as directory:
            env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": directory,
                   "TMPDIR": directory, "LC_ALL": "C", "PYTHONPATH": str(root),
                   "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                   "PYTHONDONTWRITEBYTECODE": "1", "GIT_OPTIONAL_LOCKS": "0",
                   "GIT_CONFIG_NOSYSTEM": "1"}
            if not _revision_matches(root, env, expected_head):
                return False
            report = Path(directory)/"fixture.xml"
            if _run_tests(root, env, report) != 0:
                return False
            with report.open("rb") as stream:
                raw = stream.read(MAX_REPORT + 1)
            return _complete_report(raw) and _revision_matches(root, env, expected_head)
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--confirm-disposable-fixtures", action="store_true", required=True)
    args = parser.parse_args(argv)
    passed = collect(args.expected_head)
    print(json.dumps({"schema": 1, "scope": "central05_disposable_security_fixtures",
                      "status": "fixture_pass" if passed else "unavailable_or_failed",
                      "fixture_count": len(TESTS) if passed else None,
                      "revision": args.expected_head if passed else None,
                      "release_approved": False, "independent_security_review_verified": False,
                      "physical_uat_verified": False, "production_deployed": False},
                     allow_nan=False))
    return 0 if passed else 3


if __name__ == "__main__":
    raise SystemExit(main())
