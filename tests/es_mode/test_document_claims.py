from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

from czjLLM.es_mode.runtime.document_claims import ESDocumentClaims


def test_atomic_reservation_and_owner_checked_release(tmp_path):
    first = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    second = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    barrier = Barrier(2)

    def attempt(lease):
        barrier.wait(timeout=5)
        return lease.acquire("one")

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, (first, second)))
    assert sorted(outcomes) == ["acquired", "active"]
    owner, peer = (first, second) if outcomes[0] == "acquired" else (second, first)
    with pytest.raises(RuntimeError, match="owner mismatch"):
        peer.release("one")
    assert peer.acquire("one") == "active"
    owner.begin_dispatch("one")
    owner.release("one")
    assert peer.acquire("one") == "acquired"


@pytest.mark.parametrize("dispatched", [False, True])
def test_dead_process_only_releases_a_reservation_that_never_dispatched(tmp_path, dispatched):
    script = """
import sys
from pathlib import Path
from czjLLM.es_mode.runtime.document_claims import ESDocumentClaims
claim = ESDocumentClaims(Path(sys.argv[1]), ("target", "task", "output"))
assert claim.acquire("one") == "acquired"
if sys.argv[2] == "True":
    claim.begin_dispatch("one")
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path), str(dispatched)],
                   check=True, timeout=10, cwd=Path(__file__).resolve().parents[2])
    peer = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    assert peer.acquire("one") == ("unconfirmed" if dispatched else "acquired")


def test_foreign_pid_namespace_cannot_be_taken_over(tmp_path):
    owner = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    owner.scope = "different-pid-namespace"
    owner.pid = 2147483647
    assert owner.acquire("one") == "acquired"
    peer = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    assert peer.acquire("one") == "active"


def test_malformed_claim_blocks_dispatch_without_overwriting_evidence(tmp_path):
    claim = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    assert claim.acquire("one") == "acquired"
    ledger, = tmp_path.glob("*.json")
    data = json.loads(ledger.read_text(encoding="utf-8"))
    record, = data["claims"].values()
    record["created"] = None
    evidence = json.dumps(data)
    ledger.write_text(evidence, encoding="utf-8")
    peer = ESDocumentClaims(tmp_path, ("target", "task", "output"))
    with pytest.raises(ValueError, match="Invalid ES document claim receipt"):
        peer.acquire("one")
    assert ledger.read_text(encoding="utf-8") == evidence
