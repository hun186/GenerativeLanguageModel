"""Read-only operator evidence: real private service and missing source."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest

from czjLLM.cli_tools.central_operator_acceptance import collect
from czjLLM.job_manager.central_run_registry import RunObservation
from czjLLM.job_manager.central_service import probe_service,publish_service,publish_diagnostic,publish_quality
from czjLLM.job_manager.central_diagnostics import DiagnosticObservation
from czjLLM.job_manager.central_quality_reader import unknown


@pytest.mark.skipif(sys.platform!="linux",reason="Linux local service")
def test_operator_missing_service_never_starts(tmp_path):
    runtime=tmp_path/"absent"
    result=collect(runtime,["1"*32],samples=2,interval=1)
    assert not runtime.exists()
    assert result["runs"][0]["observed_samples"]==0
    assert result["samples"][0]["runs"][0]["state"]=="service_unavailable"
    assert result["sink_readback_verified"] is False
    for bad in (["x"],["1"*32]*2,["1"*32]*9):
        with pytest.raises(ValueError):
            collect(runtime,bad,samples=2,interval=1)


@pytest.mark.skipif(sys.platform!="linux",reason="Linux private service")
def test_operator_evidence_real_service_selected_run_and_unknown():
    with tempfile.TemporaryDirectory(prefix="glm-uat-") as root:
        runtime=Path(root)/"run"
        service=subprocess.Popen([sys.executable,"-m","czjLLM.job_manager.central_service",
                                   str(runtime),"--idle-timeout","10"],
                                  stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            deadline=time.monotonic()+30
            while not probe_service(runtime):
                assert time.monotonic()<deadline
                time.sleep(.1)
            a,b,g="1"*32,"2"*32,"f"*32
            for rid,n in ((a,3),(b,7)):
                assert publish_service(runtime,rid,g,RunObservation(1,10,n,n),register=True)=="accepted"
                assert publish_diagnostic(runtime,rid,g,DiagnosticObservation(1))=="accepted"
                assert publish_quality(runtime,rid,g,1,unknown("not_initialized"))=="accepted"
            result=collect(runtime,[a],samples=2,interval=1)
            assert result["sample_count"]==2
            assert result["runs"][0]["observed_samples"]==2
            assert result["runs"][0]["heartbeat_advances"]==0
            assert result["runs"][0]["worker_matched_samples"]==0
            assert result["samples"][0]["runs"][0]["completed"]==3
            assert result["samples"][0]["runs"][0]["quality"]=="not_initialized"
            assert b not in json.dumps(result) and g not in json.dumps(result)
            assert result["physical_throughput_verified"] is False
            assert result["sink_readback_verified"] is False
            assert result["browser_verified"] is False
        finally:
            service.terminate()
            try:
                service.wait(timeout=3)
            except subprocess.TimeoutExpired:
                service.kill()
                service.wait(timeout=3)
