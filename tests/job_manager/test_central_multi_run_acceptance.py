"""CENTRAL-04D6C: bounded registry and real concurrent local-source acceptance.

No external LLM, SQL, ES, production paths or GPU claims. Resource samples are
observations for this test workload, not production performance thresholds.
"""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from czjLLM.job_manager import central_audit_comparison as comparison
from czjLLM.job_manager import central_quality_protocol as quality
from czjLLM.job_manager import central_worker_activity as activity
from czjLLM.job_manager.central_diagnostics import DiagnosticObservation, MAX_DIAGNOSTIC_PACKET, encode_update
from czjLLM.job_manager.central_quality_reader import unknown
from czjLLM.job_manager.central_run_registry import RunObservation, RunRegistry, DEFAULT_MAX_RUNS
from czjLLM.job_manager.central_snapshot import encode_snapshot, MAX_SNAPSHOT_BYTES


def test_central_full_registry_all_slots_capacity(tmp_path):
    from czjLLM.job_manager.audit_distribution_incremental import IncrementalAuditReader
    path=tmp_path/"llm_call_audit_20261202-capacity.csv"
    path.write_text("ok,prompt_file,token_usage_source,model,base_url,input_tokens,output_tokens,elapsed_seconds\n"
                    +"".join("YES,fixture,llm_api_usage,model"+str(i)+",http://127.0.0.1:11434,100,20,2\n"
                             for i in range(32)),encoding="utf-8")
    groups=comparison.project(IncrementalAuditReader().read(str(path)))
    assert groups["total_rows"]==32 and len(groups["groups"])==32
    calls=[{"row_alias":format(i//2+1,"020x"),"model_alias":"b"*20,"endpoint_alias":"c"*20,
            "status":"calling","stream_event":"received","chunks":65536,
            "thinking_seen":True,"content_seen":True,"observation_age_seconds":10,
            "stream_elapsed_seconds":12,"last_chunk_gap_seconds":10} for i in range(24)]
    detail={"scope":activity.SCOPE,"count":24,"omitted":0,
            "running_rows_without_observations":0,"calls":calls}
    q=unknown("not_initialized")
    now=[0.]
    reg=RunRegistry(clock=lambda:now[0])
    gen="f"*32
    obs=DiagnosticObservation(1,(12,12,0,12,0),(24,0,0),("observed",32,0,None,None))
    ids=[format(i+1,"032x") for i in range(DEFAULT_MAX_RUNS)]
    for rid in ids:
        assert reg.publish(rid,gen,RunObservation(1,40,32,24),register=True)=="accepted"
        assert reg.publish_diagnostic(rid,gen,obs)=="accepted"
        assert reg.publish_comparison(rid,gen,1,groups)=="accepted"
        assert reg.publish_worker_activity(rid,gen,1,detail)=="accepted"
        assert reg.publish_quality(rid,gen,1,q)=="accepted"
    assert reg.publish("e"*32,gen,RunObservation(1,1,0,0),register=True)=="capacity_exceeded"
    assert len(encode_snapshot(reg))<=MAX_SNAPSHOT_BYTES
    # Actual serialized stored payload size, not Python heap or process RSS.
    sizes={"diagnostic_update_wire":sum(len(encode_update(rid,gen,obs)) for rid in ids),
           "comparison_retained_wire":sum(map(len,reg._comparisons.values())),
           "worker_retained_wire":sum(map(len,reg._worker_activity.values())),
           "quality_retained_wire":sum(len(x[1]) for x in reg._quality.values())}
    assert sizes["diagnostic_update_wire"]<=DEFAULT_MAX_RUNS*MAX_DIAGNOSTIC_PACKET
    assert sizes["comparison_retained_wire"]<=DEFAULT_MAX_RUNS*comparison.MAX_COMPARISON_PACKET
    assert sizes["worker_retained_wire"]<=DEFAULT_MAX_RUNS*activity.MAX_PACKET
    assert sizes["quality_retained_wire"]<=DEFAULT_MAX_RUNS*quality.MAX_PACKET
    for rid in (ids[0],ids[-1]):
        assert reg.comparison_snapshot(rid)["comparison"]["total_rows"]==32
        assert reg.worker_activity_snapshot(rid)["activity"]["count"]==24
        assert reg.quality_snapshot(rid)["quality"]==q
    assert reg.publish_diagnostic(ids[0],gen,DiagnosticObservation(2))=="accepted"
    assert reg.worker_activity_snapshot(ids[0])["status"]=="unreported"
    assert reg.comparison_snapshot(ids[0])["status"]=="unreported"
    assert reg.worker_activity_snapshot(ids[-1])["status"]=="reported"
    assert len(reg._worker_activity)==len(reg._comparisons)==DEFAULT_MAX_RUNS-1
    now[0]=20
    assert reg.quality_snapshot(ids[-1])["status"]=="lost_contact"
    assert reg.worker_activity_snapshot(ids[-1])["status"]=="lost_contact"
    assert not reg.snapshot()["shutdown_eligible"]
    print("CENTRAL_CAPACITY_SAMPLE="+json.dumps({"registered":DEFAULT_MAX_RUNS,**sizes},sort_keys=True))


def _proc_sample(pid):
    """Linux procfs counters, no command line, paths, tokens or environment."""
    base=Path("/proc")/str(pid)
    raw=(base/"stat").read_text()
    fields=raw[raw.rfind(")")+2:].split()
    ticks=os.sysconf("SC_CLK_TCK")
    status=dict(line.split(":",1) for line in (base/"status").read_text().splitlines() if ":" in line)
    io=dict(line.split(":",1) for line in (base/"io").read_text().splitlines() if ":" in line)
    return {"cpu_seconds":(int(fields[11])+int(fields[12]))/ticks,
            "rss_kib":int(status["VmRSS"].split()[0]),
            "threads":int(status["Threads"]),
            "read_bytes":int(io["read_bytes"]),"write_bytes":int(io["write_bytes"]),
            "rchar":int(io["rchar"]),"wchar":int(io["wchar"])}


def _resource_delta(before,after):
    return {**{key:round(after[key]-before[key],6) for key in
               ("cpu_seconds","read_bytes","write_bytes","rchar","wchar")},
            "rss_before_kib":before["rss_kib"],"rss_after_kib":after["rss_kib"],
            "threads_before":before["threads"],"threads_after":after["threads"]}


def _until(fn, seconds=30):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        result=fn()
        if result:
            return result
        time.sleep(0.1)
    pytest.fail("bounded central acceptance condition not observed")


@pytest.mark.skipif(sys.platform!="linux",reason="Linux private service/procfs")
def test_central_four_real_sources_quality_stall_isolation_and_resources(tmp_path,monkeypatch):
    from czjLLM.job_manager.central_runtime_monitor import CentralRuntimeMonitor
    from czjLLM.job_manager.central_service import (
        probe_service,query_dashboard_link,query_service_snapshot,query_diagnostic,
        query_comparison,query_quality,query_worker_activity,
    )
    from czjLLM.job_manager.worker_dispatch_observation import write_worker_dispatch_observation
    from czjLLM.utilities.processing_quality import emit_quality_event,quality_event_path
    reporters=[]
    blocked=threading.Event()
    release=threading.Event()
    with tempfile.TemporaryDirectory(prefix="glm-multi-") as root:
        runtime=Path(root)/"run"
        # Owned subprocess only; never discover/terminate a user's daemon.
        service=subprocess.Popen([sys.executable,"-m","czjLLM.job_manager.central_service",
                                   str(runtime),"--idle-timeout","10","--dashboard-port","0"],
                                  stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            _until(lambda:probe_service(runtime))
            link=urlsplit(_until(lambda:query_dashboard_link(runtime)))
            before_service=_proc_sample(service.pid)
            before_producers=_proc_sample(os.getpid())
            started=time.monotonic()
            for n in range(1,5):
                item=tmp_path/("fixture-item-"+str(n));item.mkdir()
                audit=tmp_path/("llm_call_audit_20261202-multi-"+str(n)+".csv")
                audit.write_text("ok,prompt_file,token_usage_source,model,base_url,input_tokens,output_tokens,elapsed_seconds\n"
                    +("YES,fixture,llm_api_usage,model"+str(n)+",http://127.0.0.1:11434,100,20,2\n")*n,encoding="utf-8")
                meter=tmp_path/("meter-"+str(n)+".json")
                meter.write_text(json.dumps({"rows":{"fixture-row":{
                    "status":"in_progress","total":20,"done":0,"queue_running":n,"item_dir":str(item)}}}),encoding="utf-8")
                for _ in range(n):
                    write_worker_dispatch_observation(audit_path=str(audit),item_dir=str(item),
                        prompt_file=str(item/"chunk.txt"),worker_call_id=uuid4().hex,
                        model_spec={"model_name":"PRIVATE_MODEL","base_url":"http://127.0.0.1:11434"},status="calling")
                    emit_quality_event(str(audit),event="queue_recovery",code="OPERATOR_ACTION_REQUIRED",
                                       scope="run",outcome="observed",run_id="PRIVATE_RUN")
                reporter=CentralRuntimeMonitor(runtime,interval=0.25,idle_timeout=10,dashboard_port=0)
                reporter.configure_documents(meter,audit)
                reporters.append((reporter,audit))
            first=reporters[0][0]
            reader=first._quality_reporter._reader
            original=reader.read
            def stall():
                blocked.set()
                if not release.wait(30):
                    return unknown("unverified")
                return original()
            monkeypatch.setattr(reader,"read",stall)
            for n,(reporter,_) in enumerate(reporters,1):
                reporter.start(SimpleNamespace(total=100,n=n*10),SimpleNamespace(n=n))
            assert blocked.wait(10)
            def full(rid,n,expect_quality=True):
                d=query_diagnostic(runtime,rid)
                g=query_comparison(runtime,rid)
                w=query_worker_activity(runtime,rid)
                q=query_quality(runtime,rid) if expect_quality else None
                if not all(x and x["status"]=="reported" for x in (d,g,w)):
                    return None
                o=d["observation"]
                if o["workers"] is None or o.get("audit",{}).get("status")!="observed":
                    return None
                if g["sequence"]!=o["sequence"] or w["sequence"]!=o["sequence"]:
                    return None
                assert o["audit"]["calls"]==g["comparison"]["total_rows"]==n
                assert o["workers"]["count"]==w["activity"]["count"]==n
                if expect_quality:
                    if not q or q["status"]!="reported" or q["quality"]["status"]!="observed":
                        return None
                    assert q["quality"]["counts"]["events"]==n
                return o["sequence"]
            for n,(reporter,_) in enumerate(reporters,1):
                _until(lambda:full(reporter.run_id,n,n!=1))
            def heartbeat():
                snap=query_service_snapshot(runtime)
                return next((r["sequence"] for r in snap["runs"] if r["run_id"]==first.run_id
                             and r["state"]=="running"),None) if snap else None
            seq=_until(heartbeat)
            _until(lambda:(heartbeat() or 0)>seq)
            q=query_quality(runtime,first.run_id)
            assert q and q["status"]=="unreported"
            # Releasing the blocked reader must restore complete observation.
            release.set()
            _until(lambda:full(first.run_id,1))
            def get(rid,endpoint):
                conn=http.client.HTTPConnection(link.hostname,link.port,timeout=3)
                try:
                    conn.request("GET","/api/runs/"+rid+"/"+endpoint,
                                 headers={"Authorization":"Bearer "+link.fragment})
                    res=conn.getresponse()
                    raw=res.read()
                    assert res.status==200
                    assert b"PRIVATE" not in raw
                    return json.loads(raw)
                finally:
                    conn.close()
            for n,(reporter,_) in enumerate(reporters,1):
                for endpoint in ("diagnostics","comparison","worker-activity","quality"):
                    data=_until(lambda: (d if (d:=get(reporter.run_id,endpoint))["status"]=="reported" else None))
                    assert data["run_id"]==reporter.run_id
                    assert reporter.generation not in json.dumps(data)
            # Malformed quality in one run must not invalidate other runs or heartbeat.
            with quality_event_path(reporters[1][1]).open("ab") as fp:
                fp.write(b'{"partial":')
            rid=reporters[1][0].run_id
            def partial():
                q=query_quality(runtime,rid)
                return q if q and q["status"]=="reported" and q["quality"]["status"]=="incomplete_tail" else None
            assert _until(partial)["quality"]["counts"] is None
            _until(lambda:full(reporters[2][0].run_id,3))
            _until(lambda:full(reporters[3][0].run_id,4))
            assert _until(heartbeat)>seq
            after_service=_proc_sample(service.pid)
            after_producers=_proc_sample(os.getpid())
            print("CENTRAL_RESOURCE_SAMPLE="+json.dumps({
                "runs":4,"elapsed_seconds":round(time.monotonic()-started,3),
                "service":_resource_delta(before_service,after_service),
                "producer_test_process":_resource_delta(before_producers,after_producers),
                "scope":"local_fixture_workload_includes_test_driver"},sort_keys=True))
        finally:
            release.set()
            for reporter,_ in reporters:
                reporter.finish("interrupted")
                reporter.close()
            try:
                service.wait(timeout=15)
            except subprocess.TimeoutExpired:
                service.terminate()
                try:
                    service.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait(timeout=3)


def test_central_terminal_history_projection_is_explicit_and_bounded():
    from copy import deepcopy
    from czjLLM.job_manager.central_terminal_history import (
        decode_terminal_history, project_terminal_history, MAX_HISTORY_BATCH_BYTES)
    from czjLLM.job_manager.monitoring_core import MAX_COUNT
    now = [0.]
    reg = RunRegistry(clock=lambda: now[0])
    gen = "f"*32
    ids = [format(i+1,"032x") for i in range(6)]
    states = ["completed","failed","cancelled","interrupted","running","running"]
    for rid,state in reversed(list(zip(ids,states))):
        assert reg.publish(rid,gen,RunObservation(1,10,10,10,state),register=True)=="accepted"
    now[0] = 20
    # Even all counters complete must not turn lost contact into completion.
    assert reg.snapshot()["counts"]["lost_contact"]==2
    snapshot=encode_snapshot(reg)
    packet=project_terminal_history(snapshot)
    assert packet == project_terminal_history(snapshot)
    view=decode_terminal_history(packet)
    assert [r["run_id"] for r in view["records"]]==ids[:4]
    assert [r["state"] for r in view["records"]]==states[:4]
    assert all(r["sink_readback_verified"] is False for r in view["records"])
    assert gen.encode() not in packet and b"observation_age_seconds" not in packet
    assert b"generation" not in packet
    empty=RunRegistry(clock=lambda:0.)
    assert decode_terminal_history(project_terminal_history(encode_snapshot(empty)))["records"]==[]
    assert project_terminal_history(b"{}") is None
    assert project_terminal_history(None) is None
    for key,value in (("state","lost_contact"),("sequence",True),("sink_readback_verified",True),
                      ("generation",gen),("total",MAX_COUNT+1)):
        bad=deepcopy(view);bad["records"][0][key]=value
        assert decode_terminal_history(json.dumps(bad).encode()) is None
    duplicate=deepcopy(view);duplicate["records"].append(duplicate["records"][-1])
    assert decode_terminal_history(json.dumps(duplicate).encode()) is None
    unordered=deepcopy(view);unordered["records"].reverse()
    assert decode_terminal_history(json.dumps(unordered).encode()) is None
    assert decode_terminal_history(b'{"schema":1,"schema":1,"scope":"explicit_terminal_observations","records":[]}') is None
    assert decode_terminal_history(b" "* (MAX_HISTORY_BATCH_BYTES+1)) is None
    # Worst allowed batch: actual registry and real serializer, no extrapolation.
    full=RunRegistry(clock=lambda:0.)
    for i in range(DEFAULT_MAX_RUNS):
        assert full.publish(format(i+1,"032x"),gen,
                            RunObservation(MAX_COUNT,MAX_COUNT,MAX_COUNT,MAX_COUNT,"interrupted"),
                            register=True)=="accepted"
    full_packet=project_terminal_history(encode_snapshot(full))
    assert len(full_packet)<=MAX_HISTORY_BATCH_BYTES
    assert len(decode_terminal_history(full_packet)["records"])==DEFAULT_MAX_RUNS


def test_central_disposable_history_commit_reopen_and_conflicts(tmp_path):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_terminal_history_store import (
        initialize_disposable_history, read_disposable_history, append_disposable_history,
    )
    def batch(*items):
        registry = RunRegistry(clock=lambda:0.)
        for rid, state in items:
            assert registry.publish(format(rid,"032x"),"f"*32,
                RunObservation(1,10,10,8,state),register=True)=="accepted"
        return project_terminal_history(encode_snapshot(registry))
    path = tmp_path / "disposable-terminal-history.sqlite3"
    first = batch((2,"completed"),(3,"failed"))
    with closing(sqlite3.connect(path,timeout=0)) as db:
        assert read_disposable_history(db) is None
        assert append_disposable_history(db,first) is None
        assert initialize_disposable_history(db)=="initialized"
        assert read_disposable_history(db)["records"]==[]
        assert initialize_disposable_history(db)=="not_empty"
        assert append_disposable_history(db,first)=="accepted"
        saved=read_disposable_history(db)
        assert append_disposable_history(db,first)=="duplicate"
        assert append_disposable_history(db,batch((1,"completed"),(2,"failed")))=="identity_conflict"
        assert read_disposable_history(db)==saved
        assert append_disposable_history(db,b"{}")=="invalid_request"
        db.execute("BEGIN IMMEDIATE")
        assert append_disposable_history(db,batch((1,"completed"))) is None
        assert db.in_transaction
        with closing(sqlite3.connect(path,timeout=0)) as contender:
            assert append_disposable_history(contender,batch((1,"completed"))) is None
        db.rollback()
        assert read_disposable_history(db)==saved
    with closing(sqlite3.connect(path,timeout=0)) as reopened:
        assert read_disposable_history(reopened)==saved
        assert append_disposable_history(reopened,batch((1,"interrupted"),(2,"completed")))=="accepted"
        assert [row["run_id"] for row in read_disposable_history(reopened)["records"]]==[format(i,"032x") for i in (1,2,3)]
        from czjLLM.job_manager.central_terminal_history_store import MAX_HISTORY_RECORDS
        # Fill independent history across many live-registry-sized batches.
        for lo in range(4,MAX_HISTORY_RECORDS+1,DEFAULT_MAX_RUNS):
            hi=min(lo+DEFAULT_MAX_RUNS,MAX_HISTORY_RECORDS+1)
            assert append_disposable_history(reopened,batch(*[(i,"completed") for i in range(lo,hi)]))=="accepted"
        assert reopened.execute("SELECT count(*) FROM terminal_history").fetchone()==(MAX_HISTORY_RECORDS,)
        all_ids=[]
        after=None
        while True:
            page=read_disposable_history(reopened,after=after)
            assert page is not None and len(page["records"])<=DEFAULT_MAX_RUNS
            if not page["records"]:
                break
            all_ids.extend(row["run_id"] for row in page["records"])
            after=all_ids[-1]
        assert all_ids==[format(i,"032x") for i in range(1,MAX_HISTORY_RECORDS+1)]
        assert read_disposable_history(reopened,after="bad") is None
        assert append_disposable_history(reopened,first)=="duplicate"
        assert append_disposable_history(reopened,batch((MAX_HISTORY_RECORDS+1,"completed")))=="capacity_exceeded"
        # Capacity failure cannot change any existing record.
        assert reopened.execute("SELECT count(*) FROM terminal_history").fetchone()==(MAX_HISTORY_RECORDS,)
        # Valid SQLite blob, invalid application contract: affected page / ID fail closed.
        target=format(2,"032x")
        reopened.execute("UPDATE terminal_history SET packet=? WHERE run_id=?",(b"{}",target))
        reopened.commit()
        assert read_disposable_history(reopened) is None
        assert append_disposable_history(reopened,first) is None
        assert initialize_disposable_history(reopened)=="not_empty"
        assert reopened.execute("SELECT packet FROM terminal_history WHERE run_id=?",(target,)).fetchone()==(b"{}",)
    with closing(sqlite3.connect(tmp_path/"unrelated.sqlite3")) as other:
        other.execute("CREATE TABLE unrelated (value TEXT)")
        other.execute("INSERT INTO unrelated VALUES ('preserve')")
        other.commit()
        assert initialize_disposable_history(other)=="not_empty"
        assert read_disposable_history(other) is None
        assert append_disposable_history(other,first) is None
        assert other.execute("SELECT value FROM unrelated").fetchall()==[("preserve",)]


def test_central_indexed_history_process_exit_commit_boundary(tmp_path):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_terminal_history_store import (
        initialize_disposable_history, read_disposable_history, append_disposable_history,
    )
    path=tmp_path/"disposable-history-crash.sqlite3"
    with closing(sqlite3.connect(path,timeout=0)) as db:
        assert initialize_disposable_history(db)=="initialized"
    reg=RunRegistry(clock=lambda:0.)
    rid="1"*32
    assert reg.publish(rid,"f"*32,RunObservation(1,1,1,1,"completed"),register=True)=="accepted"
    packet=project_terminal_history(encode_snapshot(reg))
    # Actual child calls the same store function. A trace hook terminates
    # immediately before SQLite executes COMMIT; the other exits after
    # append returns successfully but before acknowledging to the parent.
    script = """
import os, sqlite3, sys
from czjLLM.job_manager.central_terminal_history_store import append_disposable_history
db=sqlite3.connect(sys.argv[1],timeout=0)
if sys.argv[3]=="before":
    db.set_trace_callback(lambda sql: os._exit(86) if sql.strip().upper()=="COMMIT" else None)
status=append_disposable_history(db,bytes.fromhex(sys.argv[2]))
os._exit(87 if status=="accepted" else 88)
"""
    for phase,code,expected in (("before",86,[]),("after",87,[rid])):
        child=subprocess.run([sys.executable,"-c",script,str(path),packet.hex(),phase],
                             timeout=15,check=False)
        assert child.returncode==code
        with closing(sqlite3.connect(path,timeout=0)) as db:
            result=read_disposable_history(db)
            assert result is not None
            assert [r["run_id"] for r in result["records"]]==expected
            if phase=="after":
                assert append_disposable_history(db,packet)=="duplicate"


def test_central_history_private_path_preflight(tmp_path):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_history_path import (
        preflight_history_directory as inspect, HISTORY_FILENAME, MAX_DATABASE_BYTES,
    )
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history
    assert inspect("relative")=="invalid_path"
    assert inspect(tmp_path/"missing")=="unavailable"
    assert not (tmp_path/"missing").exists()
    root=tmp_path/"history"
    root.mkdir(mode=0o700)
    assert inspect(root)=="empty_directory"
    assert list(root.iterdir())==[]
    root.chmod(0o755)
    assert inspect(root)=="unsafe_directory"
    root.chmod(0o700)
    dbpath=root/HISTORY_FILENAME
    with closing(sqlite3.connect(dbpath)) as db:
        assert initialize_disposable_history(db)=="initialized"
    dbpath.chmod(0o600)
    before=dbpath.read_bytes()
    assert inspect(root)=="existing_database"
    assert dbpath.read_bytes()==before
    dbpath.chmod(0o644)
    assert inspect(root)=="unsafe_database"
    dbpath.chmod(0o600)
    outside=tmp_path/"hardlink"
    os.link(dbpath,outside)
    assert inspect(root)=="unsafe_database"
    outside.unlink()
    sidecar=root/(HISTORY_FILENAME+"-journal")
    sidecar.write_bytes(b"keep")
    assert inspect(root)=="unexpected_entry"
    assert sidecar.read_bytes()==b"keep"
    sidecar.unlink()
    dbpath.unlink()
    outside.write_bytes(b"untouched")
    outside.chmod(0o600)
    dbpath.symlink_to(outside)
    assert inspect(root)=="unsafe_database"
    assert outside.read_bytes()==b"untouched"
    dbpath.unlink()
    dbpath.touch(mode=0o600)
    assert inspect(root)=="database_size_invalid"
    with dbpath.open("r+b") as handle:
        handle.truncate(MAX_DATABASE_BYTES+1)
    assert inspect(root)=="database_size_invalid"
    dbpath.unlink()
    alias=tmp_path/"alias"
    alias.symlink_to(root,target_is_directory=True)
    assert inspect(alias)=="unavailable"
    parent=tmp_path/"shared"
    parent.mkdir(mode=0o700)
    nested=parent/"private"
    nested.mkdir(mode=0o700)
    parent.chmod(0o777)
    try:
        assert inspect(nested)=="unavailable"
        parent_alias=tmp_path/"parent-alias"
        parent_alias.symlink_to(parent,target_is_directory=True)
        assert inspect(parent_alias/"private")=="unavailable"
    finally:
        parent.chmod(0o700)


def test_central_history_offline_readback_is_read_only(tmp_path):
    import fcntl
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_history_path import (
        read_offline_history_page as read_page, HISTORY_FILENAME,
    )
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_terminal_history_store import (
        initialize_disposable_history, append_disposable_history,
    )
    root=tmp_path/"private history # test"
    root.mkdir(mode=0o700)
    path=root/HISTORY_FILENAME
    assert read_page(root) is None
    assert not path.exists()
    registry=RunRegistry(clock=lambda:0.)
    for n in (1,2):
        assert registry.publish(format(n,"032x"),"f"*32,
            RunObservation(1,1,1,1,"completed"),register=True)=="accepted"
    packet=project_terminal_history(encode_snapshot(registry))
    with closing(sqlite3.connect(path)) as db:
        assert initialize_disposable_history(db)=="initialized"
        assert append_disposable_history(db,packet)=="accepted"
    path.chmod(0o600)
    before=path.read_bytes()
    meta=path.stat()
    page=read_page(root)
    assert page is not None
    assert [row["run_id"] for row in page["records"]]==[format(n,"032x") for n in (1,2)]
    assert read_page(root,after=format(1,"032x"))["records"]==page["records"][1:]
    assert read_page(root,after=format(2,"032x"))["records"]==[]
    assert read_page(root,after="invalid") is None
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert read_page(root) is None
    finally:
        os.close(fd)
    sidecar=root/(HISTORY_FILENAME+"-journal")
    sidecar.write_bytes(b"do not recover")
    assert read_page(root) is None
    assert sidecar.read_bytes()==b"do not recover"
    sidecar.unlink()
    assert path.read_bytes()==before
    assert path.stat().st_mtime_ns==meta.st_mtime_ns
    assert list(root.iterdir())==[path]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()==("wal",)
    assert path.read_bytes()[18:20]==b"\x02\x02"
    wal_before=path.read_bytes()
    assert read_page(root) is None
    assert path.read_bytes()==wal_before
    assert list(root.iterdir())==[path]
    path.unlink()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
        db.commit()
    path.chmod(0o600)
    unrelated=path.read_bytes()
    assert read_page(root) is None
    assert path.read_bytes()==unrelated

def test_central_history_offline_append_existing_only(tmp_path, monkeypatch):
    import fcntl
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history

    def batch(*items):
        reg=RunRegistry(clock=lambda:0.)
        for n,state in items:
            assert reg.publish(format(n,"032x"),"f"*32,
                RunObservation(1,1,1,1,state),register=True)=="accepted"
        return project_terminal_history(encode_snapshot(reg))

    root=tmp_path/"private history append # test"
    root.mkdir(mode=0o700)
    path=root/access.HISTORY_FILENAME
    packet=batch((1,"completed"),(2,"failed"))
    assert access.append_offline_history(root,b"{}")=="invalid_request"
    assert access.append_offline_history(root,packet) is None
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        assert initialize_disposable_history(db)=="initialized"
    path.chmod(0o600)
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert access.append_offline_history(root,packet) is None
    finally:
        os.close(fd)
    assert access.read_offline_history_page(root)["records"]==[]
    assert access.append_offline_history(root,packet)=="accepted"
    saved=access.read_offline_history_page(root)
    assert [r["run_id"] for r in saved["records"]]==[format(n,"032x") for n in (1,2)]
    before=path.read_bytes()
    assert access.append_offline_history(root,packet)=="duplicate"
    assert access.append_offline_history(root,batch((1,"failed"),(3,"completed")))=="identity_conflict"
    assert path.read_bytes()==before
    sidecar=root/(access.HISTORY_FILENAME+"-journal")
    sidecar.write_bytes(b"preserve")
    assert access.append_offline_history(root,batch((3,"completed"))) is None
    assert sidecar.read_bytes()==b"preserve" and path.read_bytes()==before
    sidecar.unlink()
    # Exercise real SQLITE_FULL rollback by limiting the existing main file
    # to its current size, then attempting enough new records to need pages.
    with monkeypatch.context() as patch:
        patch.setattr(access,"MAX_DATABASE_BYTES",path.stat().st_size)
        assert access.append_offline_history(root,batch(*[(n,"completed") for n in range(3,259)])) is None
        assert access.read_offline_history_page(root)==saved
    # A successful commit followed by a failed path recheck is uncertain,
    # not a success acknowledgement. Reconcile from the actual database.
    from czjLLM.job_manager import central_terminal_history_store as store
    real_append=store.append_disposable_history
    third=batch((3,"interrupted"))
    with monkeypatch.context() as patch:
        # Bind both temporary substitutions to the same context.
        def intercepted(db,payload):
            result=real_append(db,payload)
            assert result=="accepted"
            patch.setattr(access,"preflight_history_directory",lambda _: "unavailable")
            return result
        patch.setattr(store,"append_disposable_history",intercepted)
        assert access.append_offline_history(root,third) is None
    assert len(access.read_offline_history_page(root)["records"])==3
    assert access.append_offline_history(root,third)=="duplicate"
    assert list(root.iterdir())==[path]
    assert path.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()==("wal",)
    before=path.read_bytes()
    assert access.append_offline_history(root,batch((4,"completed"))) is None
    assert path.read_bytes()==before
    assert list(root.iterdir())==[path]


def test_central_history_bounded_writer_drain_and_uncertainty(tmp_path, monkeypatch):
    import fcntl
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history

    root=tmp_path/"private writer"
    root.mkdir(mode=0o700)
    path=root/access.HISTORY_FILENAME
    with closing(sqlite3.connect(path)) as db:
        assert initialize_disposable_history(db)=="initialized"
    path.chmod(0o600)

    def batch(n):
        reg=RunRegistry(clock=lambda:0.)
        assert reg.publish(format(n,"032x"),"f"*32,
            RunObservation(1,1,1,1,"completed"),register=True)=="accepted"
        return project_terminal_history(encode_snapshot(reg))

    entered=threading.Event()
    release=threading.Event()
    real_append=access.append_offline_history

    def delayed(directory, packet):
        entered.set()
        if not release.wait(5):
            return None
        return real_append(directory,packet)

    def admit(writer, packet):
        # The public API may refuse brief condition-lock contention. Retry
        # only the definite no-admission busy status, never uncertain writes.
        deadline=time.monotonic()+2
        while True:
            status=writer.submit(packet)
            if status!="busy" or time.monotonic()>=deadline:
                return status
            time.sleep(0.001)

    def account(snapshot):
        assert snapshot["submitted"]==snapshot["queued"]+snapshot["in_flight"]+sum(snapshot["results"].values())

    with monkeypatch.context() as patch:
        patch.setattr(worker,"append_offline_history",delayed)
        writer=worker.DisposableHistoryWriter(root,capacity=2)
        try:
            assert writer.submit(b"{}")=="invalid_request"
            assert admit(writer,batch(1))=="queued"
            assert entered.wait(2)
            assert access.read_offline_history_page(root)["records"]==[]
            assert admit(writer,batch(2))=="queued"
            assert admit(writer,batch(3))=="queue_full"
            pending=writer.snapshot()
            assert pending["queued"]==pending["in_flight"]==1
            assert pending["results"]["accepted"]==0
            account(pending)
            assert writer.close(timeout=0) is False
            assert admit(writer,batch(3))=="closed"
        finally:
            release.set()
            assert writer.close(timeout=5)
        final=writer.snapshot()
        account(final)
        assert final["results"]["accepted"]==2
        assert final["queued"]==final["in_flight"]==0
    assert len(access.read_offline_history_page(root)["records"])==2

    # A real cooperating lock conflict produces an uncertain storage result;
    # a queued second batch is discarded visibly, never auto-retried.
    entered.clear()
    release.clear()
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with monkeypatch.context() as patch:
            patch.setattr(worker,"append_offline_history",delayed)
            writer=worker.DisposableHistoryWriter(root,capacity=2)
            try:
                assert admit(writer,batch(3))=="queued"
                assert entered.wait(2)
                assert admit(writer,batch(4))=="queued"
            finally:
                release.set()
                assert writer.close(timeout=5)
            final=writer.snapshot()
            account(final)
            assert final["halted"] is True
            assert final["results"]["uncertain"]==1
            assert final["results"]["discarded"]==1
            assert final["results"]["accepted"]==0
            assert admit(writer,batch(5))=="closed"
    finally:
        os.close(fd)
    assert len(access.read_offline_history_page(root)["records"])==2

def test_central_history_metrics_preserve_preterminal_observation_provenance():
    from copy import deepcopy
    from czjLLM.job_manager.central_quality_reader import COUNTS, INCIDENT_CODES
    from czjLLM.job_manager.central_audit_performance import METRICS
    from czjLLM.job_manager.central_history_metrics import (
        project_history_metrics, decode_history_metrics, MAX_METRIC_RECORD_BYTES,
    )
    rid="1"*32
    gen="f"*32
    counts=dict.fromkeys(COUNTS,0)
    counts.update(events=17,slice_validation_attempts=10,slice_initial_invalid=3,
                  repair_attempts=3,repair_succeeded=2,documents_decided=4,
                  documents_schema_pending=1,documents_writeback_confirmed=3)
    q={"status":"observed","counts":counts,"incidents":dict.fromkeys(INCIDENT_CODES,0),
       "repair_methods":{"RULE_BASED":1,"LLM_BASED":1,"UNMARKED":0}}
    metrics=tuple((5,2.,3.,4.) if name=="elapsed_seconds" else
                  (5,100.,200.,300.) if name=="total_tok_per_s" else None
                  for name in METRICS)
    perf=(metrics,(5,4,400,200),None,None)
    obs=DiagnosticObservation(7,audit=("observed",5,1,None,None),performance=perf)
    qp=quality.encode_update(rid,gen,9,q)
    dp=encode_update(rid,gen,obs)
    now=[10.]
    reg=RunRegistry(clock=lambda:now[0])
    assert reg.publish(rid,gen,RunObservation(1,5,5,4),register=True)=="accepted"
    assert reg.publish_quality(rid,gen,9,q)=="accepted"
    assert reg.publish_diagnostic(rid,gen,obs)=="accepted"
    now[0]=11.25
    terminal=RunObservation(2,5,5,5,"completed")
    assert reg.publish(rid,gen,terminal)=="accepted"
    assert reg.quality_snapshot(rid)["status"]=="terminal"
    assert reg.diagnostic_snapshot(rid)["status"]=="terminal"
    packet=project_history_metrics(rid,gen,terminal,now[0],
                                   quality_sample=(qp,10.),diagnostic_sample=(dp,10.))
    assert packet is not None and len(packet)<=MAX_METRIC_RECORD_BYTES
    data=decode_history_metrics(packet)
    assert data["scope"]=="pre_terminal_observed_not_final"
    assert data["terminal_sequence"]==2 and data["quality"]["sequence"]==9
    assert data["quality"]["age_ms"]==data["audit"]["age_ms"]==1250
    assert data["quality"]["observation"]==q
    assert data["audit"]["performance"]["metrics"]["elapsed_seconds"]["p95"]==3
    assert data["audit"]["performance"]["cache"]["observed_cached_tokens"]==200
    assert data["audit"]["calls"]==5 and data["audit"]["failures"]==1
    assert gen.encode() not in packet and b"generation" not in packet
    assert b"model_alias" not in packet and b"endpoint_alias" not in packet
    # Separate clocks/sequences and independent unknown sections.
    for sample in ((qp,3.25),(qp,12.),(b"bad",10.),
                   (quality.encode_update("2"*32,gen,9,q),10.),
                   (quality.encode_update(rid,"e"*32,9,q),10.),
                   (quality.encode_update(rid,gen,9,unknown("stale")),10.)):
        result=decode_history_metrics(project_history_metrics(
            rid,gen,terminal,11.25,quality_sample=sample,diagnostic_sample=(dp,10.)))
        assert result["quality"] is None and result["audit"]==data["audit"]
    for sample in ((dp,3.25),(dp,12.),(b"bad",10.),
                   (encode_update(rid,"e"*32,obs),10.),
                   (encode_update(rid,gen,DiagnosticObservation(7)),10.)):
        result=decode_history_metrics(project_history_metrics(
            rid,gen,terminal,11.25,quality_sample=(qp,10.),diagnostic_sample=sample))
        assert result["audit"] is None and result["quality"]==data["quality"]
    unknown_record=decode_history_metrics(project_history_metrics(rid,gen,terminal,11.25))
    assert unknown_record["quality"] is None and unknown_record["audit"] is None
    assert project_history_metrics(rid,gen,RunObservation(1,5,5,4),11.25) is None
    assert project_history_metrics(rid,gen,terminal,float("nan")) is None
    for section,key,value in (("quality","age_ms",8001),("audit","calls",0),
                              ("audit","generation",gen),("quality","sequence",True)):
        bad=deepcopy(data);bad[section][key]=value
        assert decode_history_metrics(json.dumps(bad).encode()) is None
    assert decode_history_metrics(b" "*(MAX_METRIC_RECORD_BYTES+1)) is None
    assert decode_history_metrics(b'{"schema":1,"schema":1}') is None

def test_central_history_aggregate_uses_selected_run_coverage_and_weighted_counts():
    from czjLLM.job_manager.central_history_metrics import (
        project_history_metrics, aggregate_history_metrics,
    )
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_quality_reader import COUNTS, INCIDENT_CODES
    from czjLLM.job_manager.central_audit_performance import METRICS
    gen="f"*32
    reg=RunRegistry(clock=lambda:10.)
    packets=[]
    for n,attempts,invalid,calls,failures,inp,cached in (
            (1,10,5,2,1,100,90),(2,90,9,8,1,900,90)):
        rid=format(n,"032x")
        terminal=RunObservation(2,100,100,100,"completed")
        assert reg.publish(rid,gen,terminal,register=True)=="accepted"
        counts=dict.fromkeys(COUNTS,0)
        counts.update(events=attempts+2,slice_validation_attempts=attempts,
                      slice_initial_invalid=invalid,repair_attempts=2,repair_succeeded=1)
        q={"status":"observed","counts":counts,"incidents":dict.fromkeys(INCIDENT_CODES,0)}
        if n==1:
            q["repair_methods"]={"RULE_BASED":1,"LLM_BASED":0,"UNMARKED":0}
        metrics=tuple((calls,2.,3.,4.) if key=="elapsed_seconds" else None for key in METRICS)
        perf=(metrics,(calls,calls,inp,cached),None,None)
        obs=DiagnosticObservation(5,audit=("observed",calls,failures,None,None),performance=perf)
        packets.append(project_history_metrics(rid,gen,terminal,10.,
                       quality_sample=(quality.encode_update(rid,gen,6,q),9.),
                       diagnostic_sample=(encode_update(rid,gen,obs),9.)))
    for n in (3,4):
        rid=format(n,"032x")
        terminal=RunObservation(1,1,1,0,"failed")
        assert reg.publish(rid,gen,terminal,register=True)=="accepted"
        if n==3:
            packets.append(project_history_metrics(rid,gen,terminal,10.))
    page=project_terminal_history(encode_snapshot(reg))
    view=aggregate_history_metrics(page,packets)
    assert view is not None
    assert view["selected_runs"]==4 and view["metric_record_runs"]==3
    assert view["quality_runs"]==view["audit_runs"]==view["performance_runs"]==2
    assert view["terminal_states"]["completed"]==view["terminal_states"]["failed"]==2
    q=view["quality_counts"]
    assert q["slice_initial_invalid"]==14 and q["slice_validation_attempts"]==100
    assert q["repair_succeeded"]==2 and q["repair_attempts"]==4
    assert view["repair_method_runs"]==1 and view["repair_methods_covered_successes"]==1
    assert view["repair_methods"]=={"RULE_BASED":1,"LLM_BASED":0,"UNMARKED":0}
    assert view["audit_counts"]=={"calls":10,"failures":2}
    assert view["cache_counts"]["observed_cached_tokens"]==180
    assert view["cache_counts"]["observed_input_tokens"]==1000
    assert view["metric_coverage"]["elapsed_seconds"]=={"runs":2,"samples":10}
    assert view["metric_coverage"]["stream_ttft_seconds"]=={"runs":0,"samples":0}
    assert "p95" not in json.dumps(view)
    absent=aggregate_history_metrics(page,[])
    assert absent["selected_runs"]==4 and absent["quality_counts"] is None
    assert absent["audit_counts"] is None and absent["cache_counts"] is None
    assert aggregate_history_metrics(page,list(reversed(packets)))==view
    assert aggregate_history_metrics(page,packets+[packets[0]]) is None
    assert aggregate_history_metrics(page,[b"bad"]) is None
    assert aggregate_history_metrics(page,[packets[0]]*(DEFAULT_MAX_RUNS+1)) is None
    for field,value in (("terminal_sequence",3),("terminal_state","failed"),("run_id","e"*32)):
        bad=json.loads(packets[0]);bad[field]=value
        assert aggregate_history_metrics(page,[json.dumps(bad).encode()]) is None
    empty=project_terminal_history(encode_snapshot(RunRegistry(clock=lambda:0.)))
    assert aggregate_history_metrics(empty,[])["selected_runs"]==0
    assert aggregate_history_metrics(empty,packets) is None


def test_central_history_capture_at_accepted_terminal_transition(monkeypatch):
    from czjLLM.job_manager import central_history_metrics as history
    from czjLLM.job_manager.central_quality_reader import COUNTS, INCIDENT_CODES
    now = [10.]
    reg = RunRegistry(clock=lambda: now[0])
    rid, gen, other = "1"*32, "f"*32, "2"*32
    running = RunObservation(1, 5, 5, 3)
    terminal = RunObservation(2, 5, 5, 5, "completed")
    counts = dict.fromkeys(COUNTS, 0)
    counts.update(events=10, slice_validation_attempts=5, slice_initial_invalid=2)
    q = {"status":"observed", "counts":counts, "incidents":dict.fromkeys(INCIDENT_CODES,0)}
    assert reg.publish_with_history(rid, gen, running, register=True) == ("accepted", None)
    assert reg.publish_quality(rid, gen, 7, q) == "accepted"
    obs = DiagnosticObservation(3, audit=("observed", 5, 1, None, None))
    assert reg.publish_diagnostic(rid, gen, obs) == "accepted"
    assert reg.publish_with_history(rid, "e"*32, terminal) == ("identity_conflict", None)
    now[0] = 11.25
    original = history.project_history_metrics
    entered, release = threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(history, "project_history_metrics", blocked)
    result = []
    worker = threading.Thread(target=lambda: result.append(reg.publish_with_history(rid,gen,terminal)))
    worker.start()
    try:
        assert entered.wait(5)
        # The transition is already accepted; projection cannot hold the registry lock.
        # Use a separate bounded thread so a regression cannot hang the test.
        progress = []
        def concurrent():
            progress.append(reg.publish(other,gen,running,register=True))
            progress.append(reg.publish_quality(rid,gen,8,q))
            progress.append(reg.publish_with_history(rid,gen,terminal))
        peer = threading.Thread(target=concurrent, daemon=True)
        peer.start()
        peer.join(2)
        assert not peer.is_alive()
        assert progress == ["accepted", "terminal", ("duplicate", None)]
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    status, packet = result[0]
    assert status == "accepted"
    data = history.decode_history_metrics(packet)
    assert data["terminal_sequence"] == 2 and data["quality"]["sequence"] == 7
    assert data["quality"]["age_ms"] == data["audit"]["age_ms"] == 1250
    assert data["audit"]["calls"] == 5 and data["quality"]["observation"] == q
    assert gen.encode() not in packet
    assert reg.quality_snapshot(rid)["status"] == reg.diagnostic_snapshot(rid)["status"] == "terminal"
    monkeypatch.setattr(history,"project_history_metrics",original)
    assert reg.publish_quality(other,gen,1,q) == "accepted"
    now[0] = 19.25
    assert reg.publish_diagnostic(other,gen,obs) == "accepted"
    status, packet = reg.publish_with_history(other,gen,terminal)
    data = history.decode_history_metrics(packet)
    assert status == "accepted" and data["quality"] is None and data["audit"]["age_ms"] == 0
    status, packet = reg.publish_with_history("3"*32,gen,terminal,register=True)
    data = history.decode_history_metrics(packet)
    assert status == "accepted" and data["quality"] is None and data["audit"] is None
    assert reg.publish_with_history("4"*32,gen,terminal) == ("not_registered",None)
    # Lost contact is not an explicit terminal event; normal path stays unchanged.
    assert reg.publish("4"*32,gen,running,register=True) == "accepted"
    now[0] = 40.
    assert reg.snapshot()["counts"]["lost_contact"] == 1
    assert reg.publish("4"*32,gen,terminal) == "accepted"
    assert reg.publish_with_history("4"*32,gen,terminal) == ("duplicate",None)


def test_central_history_v2_atomic_pairs_reopen_and_v1_compatibility(tmp_path, monkeypatch):
    import sqlite3
    from czjLLM.job_manager import central_terminal_history_store as store
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    reg = RunRegistry(clock=lambda:10.)
    gen = "f"*32
    rid1, rid2, rid3 = ("1"*32, "2"*32, "3"*32)
    terminal = RunObservation(2,5,5,5,"completed")
    assert reg.publish(rid1,gen,RunObservation(1,5,5,4),register=True) == "accepted"
    assert reg.publish_diagnostic(rid1,gen,DiagnosticObservation(
        1,audit=("observed",5,1,None,None))) == "accepted"
    status, metric1 = reg.publish_with_history(rid1,gen,terminal)
    assert status == "accepted" and metric1 is not None
    first = project_terminal_history(encode_snapshot(reg))
    assert reg.publish(rid2,gen,terminal,register=True) == "accepted"
    both = project_terminal_history(encode_snapshot(reg))
    status, metric3 = reg.publish_with_history(rid3,gen,terminal,register=True)
    assert status == "accepted" and metric3 is not None
    all_rows = project_terminal_history(encode_snapshot(reg))
    db = tmp_path/"history-v2.sqlite"
    con = sqlite3.connect(db)
    try:
        assert store.initialize_disposable_history_v2(con) == "initialized"
        assert store.initialize_disposable_history_v2(con) == "not_empty"
        assert store.read_disposable_history(con) is None
        assert store.append_disposable_history(con,first) is None
        assert store.append_disposable_history_v2(con,first,[metric3]) == "invalid_request"
        assert store.append_disposable_history_v2(con,first,[metric1,metric1]) == "invalid_request"
        bad = json.loads(metric1)
        bad["terminal_sequence"] = 3
        assert store.append_disposable_history_v2(con,first,[json.dumps(bad).encode()]) == "invalid_request"
        assert store.append_disposable_history_v2(con,first,[metric1]) == "accepted"
        assert store.append_disposable_history_v2(con,first,[metric1]) == "duplicate"
        assert store.append_disposable_history_v2(con,both) == "identity_conflict"
        assert store.read_disposable_history_v2(con)["terminal_packet"] == first
        # A real failed COMMIT must roll back the new pair, not report success.
        def deny_commit(action, arg1, arg2, dbname, source):
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        con.set_authorizer(deny_commit)
        try:
            assert store.append_disposable_history_v2(con,all_rows,[metric1,metric3]) is None
        finally:
            con.set_authorizer(None)
        assert store.read_disposable_history_v2(con)["terminal_packet"] == first
        monkeypatch.setattr(store,"MAX_HISTORY_RECORDS",2)
        assert store.append_disposable_history_v2(con,all_rows,[metric1,metric3]) == "capacity_exceeded"
        assert store.read_disposable_history_v2(con)["terminal_packet"] == first
        assert store.append_disposable_history_v2(con,both,[metric1]) == "accepted"
    finally:
        con.close()
    con = sqlite3.connect(db)
    try:
        view = store.read_disposable_history_v2(con)
        assert view["store_version"] == 2 and view["terminal_packet"] == both
        assert view["metric_packets"] == (metric1,)
        stats = aggregate_history_metrics(view["terminal_packet"],view["metric_packets"])
        assert stats["selected_runs"] == 2 and stats["audit_runs"] == 1
        assert stats["audit_counts"] == {"calls":5,"failures":1}
        page = store.read_disposable_history_v2(con,after=rid1)
        assert page["metric_packets"] == ()
        assert store.read_disposable_history_v2(con,after=rid2)["metric_packets"] == ()
        # Malformed stored metrics cannot quietly become unknown.
        con.execute("UPDATE terminal_history SET metrics=? WHERE run_id=?",(b"bad",rid1))
        con.commit()
        assert store.read_disposable_history_v2(con) is None
    finally:
        con.close()
    legacy = sqlite3.connect(tmp_path/"history-v1.sqlite")
    try:
        assert store.initialize_disposable_history(legacy) == "initialized"
        assert store.append_disposable_history(legacy,first) == "accepted"
        assert store.initialize_disposable_history_v2(legacy) == "not_empty"
        assert store.append_disposable_history_v2(legacy,both,[metric1]) == "unsupported_version"
        old = store.read_disposable_history_v2(legacy)
        assert old == {"store_version":1,"terminal_packet":first,"metric_packets":()}
        assert store.read_disposable_history(legacy)["records"][0]["run_id"] == rid1
    finally:
        legacy.close()


def test_central_history_v2_offline_writer_preserves_pairs_and_byte_budget(tmp_path, monkeypatch):
    import sqlite3
    import fcntl
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_terminal_history_store import (
        initialize_disposable_history_v2, initialize_disposable_history,
    )
    from czjLLM.job_manager.central_terminal_history import project_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    from czjLLM.job_manager.central_history_metrics import MAX_METRIC_RECORD_BYTES

    def make_root(name, initialize):
        root=tmp_path/name
        root.mkdir(mode=0o700)
        path=root/access.HISTORY_FILENAME
        with closing(sqlite3.connect(path)) as db:
            assert initialize(db)=="initialized"
        path.chmod(0o600)
        return root

    def batch(numbers):
        reg=RunRegistry(clock=lambda:10.)
        metrics=[]
        for n in numbers:
            rid=format(n,"032x")
            assert reg.publish(rid,"f"*32,RunObservation(1,1,1,0),register=True)=="accepted"
            assert reg.publish_diagnostic(rid,"f"*32,DiagnosticObservation(
                1,audit=("observed",n,0,None,None)))=="accepted"
            status, packet=reg.publish_with_history(rid,"f"*32,RunObservation(2,1,1,1,"completed"))
            assert status=="accepted" and packet is not None
            metrics.append(packet)
        return project_terminal_history(encode_snapshot(reg)), metrics

    def admit(w,p,m):
        deadline=time.monotonic()+2
        while True:
            status=w.submit(p,metric_packets=m)
            if status!="busy" or time.monotonic()>=deadline:
                return status
            time.sleep(.001)

    root=make_root("paired v2",initialize_disposable_history_v2)
    legacy=make_root("legacy v1",initialize_disposable_history)
    first, metrics=batch([1])
    second, second_metrics=batch([2])
    assert access.read_offline_history_page(root) is None
    assert access.append_offline_history_v2(legacy,first,metrics)=="unsupported_version"
    assert access.read_offline_history_page_v2(legacy)["metric_packets"]==()
    assert access.append_offline_history_v2(root,first,second_metrics)=="invalid_request"
    entered, release=threading.Event(),threading.Event()
    original=access.append_offline_history_v2
    def delayed(directory, packet, pairs):
        entered.set()
        if not release.wait(5):
            return None
        return original(directory,packet,pairs)
    monkeypatch.setattr(worker,"append_offline_history_v2",delayed)
    writer=worker.DisposableHistoryWriter(root,version=2,capacity=2)
    try:
        assert writer.submit(first,metric_packets=second_metrics)=="invalid_request"
        large,padded=batch(range(100,140))
        padded=[m.ljust(MAX_METRIC_RECORD_BYTES,b" ") for m in padded]
        assert writer.submit(large,metric_packets=padded)=="batch_too_large"
        assert admit(writer,first,metrics)=="queued"
        assert entered.wait(2)
        metrics_copy=metrics[:]
        assert admit(writer,second,second_metrics)=="queued"
        second_metrics.clear()
        assert admit(writer,first,metrics)=="queue_full"
        assert writer.snapshot()["results"]["accepted"]==0
    finally:
        release.set()
        assert writer.close(timeout=5)
    assert writer.snapshot()["results"]["accepted"]==2
    view=access.read_offline_history_page_v2(root)
    assert view["store_version"]==2 and len(view["metric_packets"])==2
    assert view["metric_packets"][0]==metrics_copy[0]
    aggregate=aggregate_history_metrics(view["terminal_packet"],view["metric_packets"])
    assert aggregate["audit_counts"]=={"calls":3,"failures":0}
    assert access.append_offline_history_v2(root,first,metrics)=="duplicate"
    assert access.append_offline_history_v2(root,first)=="identity_conflict"
    assert len(access.read_offline_history_page_v2(root,after=format(1,"032x"))["metric_packets"])==1
    with closing(open(root/access.HISTORY_FILENAME,"rb")) as f:
        before=f.read()
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        third,third_metrics=batch([3])
        blocked=worker.DisposableHistoryWriter(root,version=2)
        try:
            assert admit(blocked,third,third_metrics)=="queued"
        finally:
            assert blocked.close(timeout=5)
        result=blocked.snapshot()
        assert result["halted"] and result["results"]["uncertain"]==1
    finally:
        os.close(fd)
    assert (root/access.HISTORY_FILENAME).read_bytes()==before
    old=worker.DisposableHistoryWriter(legacy)
    try:
        assert old.submit(first,metric_packets=metrics)=="invalid_request"
    finally:
        assert old.close(timeout=5)


@pytest.mark.skipif(sys.platform!="linux",reason="Linux private seqpacket and history path")
def test_central_history_explicit_ipc_admission_keeps_live_ack_independent(tmp_path, monkeypatch):
    import socket
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_metrics as history
    from czjLLM.job_manager.central_history_admission import HistoryAdmission
    from czjLLM.job_manager.central_history_writer import DisposableHistoryWriter
    from czjLLM.job_manager.central_registration_ipc import handle_registration, encode_registration
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history

    root=tmp_path/"explicit ipc history"
    root.mkdir(mode=0o700)
    db=root/access.HISTORY_FILENAME
    with closing(sqlite3.connect(db)) as con:
        assert initialize_disposable_history_v2(con)=="initialized"
    db.chmod(0o600)
    reg=RunRegistry(clock=lambda:10.)
    writer=DisposableHistoryWriter(root,version=2)
    admission=HistoryAdmission(reg,writer)
    gen="f"*32
    pin="a"*64
    running=RunObservation(1,2,2,1)
    terminal=RunObservation(2,2,2,2,"completed")
    def exchange(packet, *, opt_in=True):
        client,server=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        with client,server:
            client.settimeout(2)
            assert client.send(packet)==len(packet)
            assert handle_registration(server,reg,registry_config=pin,
                                       history_admission=admission if opt_in else None)
            return json.loads(client.recv(512))["status"]
    def send(n, observation, *, register=False, expected=None, opt_in=True, generation=gen):
        return exchange(encode_registration(format(n,"032x"),generation,observation,
                         register=register,expected_config=expected),opt_in=opt_in)
    try:
        assert send(1,running,register=True,expected=pin)=="accepted"
        assert reg.publish_diagnostic(format(1,"032x"),gen,DiagnosticObservation(
            1,audit=("observed",4,1,None,None)))=="accepted"
        assert send(1,terminal,expected="b"*64)=="configuration_mismatch"
        assert send(1,terminal,generation="e"*32)=="identity_conflict"
        assert admission.snapshot()["terminal_accepted"]==0
        # Definite busy admission can occur; keep this fixture deterministic
        # by serializing a real submit's short condition-lock acquisition.
        real_submit=writer.submit
        def deterministic_submit(packet, *, metric_packets=()):
            deadline=time.monotonic()+1
            while True:
                status=real_submit(packet,metric_packets=metric_packets)
                if status!="busy" or time.monotonic()>=deadline:
                    return status
                time.sleep(.001)
        monkeypatch.setattr(writer,"submit",deterministic_submit)
        assert send(1,terminal,expected=pin)=="accepted"
        assert send(1,terminal,expected=pin)=="duplicate"
        assert send(2,terminal,register=True,opt_in=False)=="accepted"
        assert send(3,terminal)=="not_registered"
        assert exchange(b"{}")=="invalid_request"
        assert admission.snapshot()["terminal_accepted"]==1
        # Projection failure after Registry mutation stays accepted, with
        # absent metrics distinct from an observed packet.
        with monkeypatch.context() as patch:
            def bad_project(*args,**kwargs):
                raise RuntimeError("PRIVATE")
            patch.setattr(history,"project_history_metrics",bad_project)
            assert send(3,terminal,register=True)=="accepted"
        # Real queue submission is replaced only to exercise refusal/exception.
        with monkeypatch.context() as patch:
            patch.setattr(writer,"submit",lambda *a,**k:"queue_full")
            assert send(4,terminal,register=True)=="accepted"
            def bad_submit(*args,**kwargs):
                raise RuntimeError("PRIVATE")
            patch.setattr(writer,"submit",bad_submit)
            assert send(5,terminal,register=True)=="accepted"
        counts=admission.snapshot()
        assert counts["terminal_accepted"]==4
        assert counts["missing_metrics"]==1
        assert counts["admission"]["queued"]==2
        assert counts["admission"]["queue_full"]==counts["admission"]["unavailable"]==1
        assert "PRIVATE" not in json.dumps(counts)
        assert sum(counts["admission"].values())==counts["terminal_accepted"]
    finally:
        assert writer.close(timeout=5)
    assert writer.snapshot()["results"]["accepted"]==2
    view=access.read_offline_history_page_v2(root)
    records=decode_terminal_history(view["terminal_packet"])["records"]
    assert [row["run_id"] for row in records]==[format(n,"032x") for n in (1,3)]
    assert all(row["sink_readback_verified"] is False for row in records)
    assert len(view["metric_packets"])==1
    assert history.decode_history_metrics(view["metric_packets"][0])["audit"]["calls"]==4


@pytest.mark.skipif(sys.platform!="linux",reason="Linux disposable service lifecycle")
def test_central_disposable_history_service_lifecycle(tmp_path):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    from czjLLM.job_manager.central_terminal_history_store import (
        initialize_disposable_history_v2, initialize_disposable_history,
    )
    from czjLLM.job_manager.central_service import (
        probe_service, publish_service, publish_diagnostic, query_service_snapshot,
    )

    def make(name, init):
        root=tmp_path/name
        root.mkdir(mode=0o700)
        db=root/access.HISTORY_FILENAME
        with closing(sqlite3.connect(db)) as con:
            assert init(con)=="initialized"
        db.chmod(0o600)
        return root

    valid=make("service v2",initialize_disposable_history_v2)
    legacy=make("service v1",initialize_disposable_history)
    absent=tmp_path/"not provisioned"
    old_bytes=(legacy/access.HISTORY_FILENAME).read_bytes()
    source=(
        "import json,sys\n"
        "from czjLLM.job_manager.central_history_fixture import DisposableHistorySession\n"
        "from czjLLM.job_manager.central_service import run_service\n"
        "fixture=DisposableHistorySession(sys.argv[2])\n"
        "status=run_service(sys.argv[1],idle_timeout=2,heartbeat_timeout=20,"
        "_history_fixture=fixture)\n"
        "print(json.dumps({'service_status':status,'history':fixture.receipt()}))\n"
    )
    def exercise(directory, n):
        with tempfile.TemporaryDirectory(prefix="glm-hist-svc-") as parent:
            runtime=Path(parent)/"run"
            proc=subprocess.Popen([sys.executable,"-c",source,str(runtime),str(directory)],
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            rid=format(n,"032x");gen="f"*32
            try:
                _until(lambda:probe_service(runtime))
                assert publish_service(runtime,rid,gen,RunObservation(1,2,2,1),register=True)=="accepted"
                assert publish_diagnostic(runtime,rid,gen,DiagnosticObservation(
                    1,audit=("observed",4,1,None,None)))=="accepted"
                final=RunObservation(2,2,2,2,"completed")
                assert publish_service(runtime,rid,gen,final)=="accepted"
                assert publish_service(runtime,rid,gen,final)=="duplicate"
                view=query_service_snapshot(runtime)
                assert view["counts"]["completed"]==1
                output,err=proc.communicate(timeout=12)
                assert proc.returncode==0,err
                result=json.loads(output)
                assert result["service_status"]==0
                assert not (runtime/"central-service.sock").exists()
                return result["history"]
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=5)
    receipt=exercise(valid,1)
    assert receipt["status"]=="worker_stopped"
    assert receipt["admission"]["terminal_accepted"]==1
    # Nonblocking busy is permitted under the actual IPC contract, but this
    # isolated single-terminal fixture must observe successful queue/write.
    assert receipt["admission"]["admission"]["queued"]==1
    assert receipt["writer"]["results"]["accepted"]==1
    assert receipt["writer"]["queued"]==receipt["writer"]["in_flight"]==0
    page=access.read_offline_history_page_v2(valid)
    assert len(decode_terminal_history(page["terminal_packet"])["records"])==1
    view=aggregate_history_metrics(page["terminal_packet"],page["metric_packets"])
    assert view["audit_counts"]=={"calls":4,"failures":1}
    for n,directory in ((2,legacy),(3,absent)):
        refused=exercise(directory,n)
        assert refused=={"status":"unavailable","admission":None,"writer":None}
    assert not absent.exists()
    assert (legacy/access.HISTORY_FILENAME).read_bytes()==old_bytes


@pytest.mark.skipif(sys.platform!="linux",reason="Linux private offline history query")
def test_central_history_bounded_query_page_coverage_and_continuation(tmp_path):
    import fcntl
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_query as query
    from czjLLM.job_manager import central_terminal_history_store as store
    from czjLLM.job_manager.central_terminal_history import project_terminal_history, project_terminal_observation

    def make(name, init):
        root=tmp_path/name
        root.mkdir(mode=0o700)
        db=root/access.HISTORY_FILENAME
        with closing(sqlite3.connect(db)) as con:
            assert init(con)=="initialized"
        db.chmod(0o600)
        return root

    root=make("history view v2",store.initialize_disposable_history_v2)
    legacy=make("history view v1",store.initialize_disposable_history)
    empty=query.read_offline_history_view(root)
    assert empty["records"]==[] and empty["aggregate"]["selected_runs"]==0
    assert empty["next_after"] is None and empty["aggregate"]["audit_counts"] is None
    assert query.read_offline_history_view(tmp_path/"missing") is None
    assert query.read_offline_history_view(root,after="bad") is None
    reg=RunRegistry(clock=lambda:10.)
    gen="f"*32
    terminal=RunObservation(2,2,2,2,"completed")
    rid=format(1,"032x")
    assert reg.publish(rid,gen,RunObservation(1,2,2,1),register=True)=="accepted"
    assert reg.publish_diagnostic(rid,gen,DiagnosticObservation(
        1,audit=("observed",4,1,None,None)))=="accepted"
    status,metric=reg.publish_with_history(rid,gen,terminal)
    assert status=="accepted" and metric is not None
    # A full page contains one metric record and 255 unobserved rows.
    for n in range(2,DEFAULT_MAX_RUNS+1):
        assert reg.publish(format(n,"032x"),gen,terminal,register=True)=="accepted"
    packet=project_terminal_history(encode_snapshot(reg))
    assert access.append_offline_history_v2(root,packet,[metric])=="accepted"
    extra=project_terminal_observation(format(DEFAULT_MAX_RUNS+1,"032x"),terminal)
    assert access.append_offline_history_v2(root,extra)=="accepted"
    assert access.append_offline_history(legacy,project_terminal_observation(rid,terminal))=="accepted"
    before=(root/access.HISTORY_FILENAME).read_bytes()
    page=query.read_offline_history_view(root)
    assert len(page["records"])==DEFAULT_MAX_RUNS
    assert page["next_after"]==format(DEFAULT_MAX_RUNS,"032x")
    assert page["records"][0]["metric_record_present"] and page["records"][0]["audit_observed"]
    assert not page["records"][1]["metric_record_present"]
    assert not page["records"][0]["quality_observed"]
    agg=page["aggregate"]
    assert agg["selected_runs"]==DEFAULT_MAX_RUNS and agg["audit_runs"]==1
    assert agg["audit_counts"]=={"calls":4,"failures":1}
    assert agg["quality_counts"] is None
    raw=json.dumps(page,ensure_ascii=True,allow_nan=False,separators=(",",":"))
    assert len(raw.encode("ascii"))<=query.MAX_HISTORY_VIEW_BYTES
    assert gen not in raw and "p95" not in raw and "metric_packets" not in raw
    assert all(row["sink_readback_verified"] is False for row in page["records"])
    following=query.read_offline_history_view(root,after=page["next_after"])
    assert following["after"]==page["next_after"] and following["next_after"] is None
    assert len(following["records"])==1 and following["aggregate"]["audit_counts"] is None
    assert query.read_offline_history_view(root,after=following["records"][0]["run_id"])["records"]==[]
    old=query.read_offline_history_view(legacy)
    assert old["store_version"]==1 and old["aggregate"]["metric_record_runs"]==0
    assert not old["records"][0]["metric_record_present"]
    # Invalid or mismatched page never masquerades as a validated empty page.
    saved=access.read_offline_history_page_v2(root)
    assert query.project_history_page(saved,after=rid) is None
    assert query.project_history_page({**saved,"store_version":True}) is None
    assert query.project_history_page({**saved,"store_version":1}) is None
    assert query.project_history_page({**saved,"metric_packets":(metric,metric)}) is None
    assert query.project_history_page({**saved,"metric_packets":(b"bad",)}) is None
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert query.read_offline_history_view(root) is None
    finally:
        os.close(fd)
    assert (root/access.HISTORY_FILENAME).read_bytes()==before
    assert list(root.iterdir())==[root/access.HISTORY_FILENAME]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux disposable serialized history worker")
def test_central_history_query_worker_serializes_reads_and_writes(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import project_terminal_observation

    root=tmp_path/"query worker"
    root.mkdir(mode=0o700)
    path=root/access.HISTORY_FILENAME
    with closing(sqlite3.connect(path)) as db:
        assert initialize_disposable_history_v2(db)=="initialized"
    path.chmod(0o600)
    entered, release=threading.Event(),threading.Event()
    original=worker.read_offline_history_view
    calls=[]
    def delayed(directory, *, after=None):
        calls.append(after)
        # Capture a real old page, then block the single worker.
        view=original(directory,after=after)
        if len(calls)==1:
            entered.set()
            assert release.wait(5)
        return view
    monkeypatch.setattr(worker,"read_offline_history_view",delayed)
    def packet(n):
        return project_terminal_observation(format(n,"032x"),RunObservation(1,1,1,1,"completed"))
    def until_status(fn, expected, limit=4):
        deadline=time.monotonic()+limit
        while time.monotonic()<deadline:
            result=fn()
            if (result[0] if isinstance(result,tuple) else result)==expected:
                return result
            time.sleep(.01)
        pytest.fail("expected bounded worker status not observed")
    with pytest.raises(ValueError):
        worker.DisposableHistoryWriter(root,enable_queries=True)
    w=worker.DisposableHistoryWriter(root,version=2,enable_queries=True)
    try:
        assert w.request_history_page(after="bad")==("invalid_request",None)
        until_status(w.request_history_page,"pending")
        assert entered.wait(2)
        until_status(w.request_history_page,"pending")
        assert w.request_history_page(after=format(2,"032x"))==("busy",None)
        until_status(lambda:w.submit(packet(1)),"queued")
        assert w.request_history_page()==("busy",None)
        assert w.snapshot()["results"]["accepted"]==0
        release.set()
        # The read captured before write admission must not become a cached
        # response; the same worker executes the pending write afterwards.
        _until(lambda:w.snapshot()["results"]["accepted"]==1)
        result=until_status(w.request_history_page,"ready")
        assert type(result[1]) is bytes
        assert len(result[1])<=worker.MAX_HISTORY_VIEW_BYTES
        view=json.loads(result[1])
        assert len(view["records"])==1 and view["records"][0]["run_id"]==format(1,"032x")
        assert calls==[None,None]
        until_status(lambda:w.submit(packet(2)),"queued")
        _until(lambda:w.snapshot()["results"]["accepted"]==2)
        cursor=format(1,"032x")
        result=until_status(lambda:w.request_history_page(after=cursor),"ready")
        assert [r["run_id"] for r in json.loads(result[1])["records"]]==[format(2,"032x")]
        # Read-only failure is not an uncertain write and must not halt it.
        with monkeypatch.context() as patch:
            patch.setattr(worker,"read_offline_history_view",lambda *a,**k:None)
            until_status(w.request_history_page,"unavailable")
        assert not w.snapshot()["halted"]
        until_status(lambda:w.submit(packet(3)),"queued")
    finally:
        release.set()
        assert w.close(timeout=5)
    assert w.request_history_page()==("closed",None)
    receipt=w.snapshot()
    assert receipt["submitted"]==receipt["results"]["accepted"]==3
    assert receipt["results"]["uncertain"]==0
    query=receipt["query"]
    reasons=query["request_reasons"]
    assert reasons["invalid_request"]==1 and reasons["other_cursor_busy"]>=1
    assert reasons["write_priority"]>=1 and reasons["same_cursor_pending"]>=1
    assert reasons["cache_hit"]>=2 and reasons["cache_unavailable"]>=1
    assert reasons["closed"]>=1 and reasons["scheduled"]>=4
    assert query["read_results"]["invalidated"]==1
    assert query["read_results"]["ready"]>=2 and query["read_results"]["unavailable"]>=1
    assert len(original(root)["records"])==3
    default=worker.DisposableHistoryWriter(root,version=2)
    try:
        assert default.request_history_page()==("disabled",None)
        assert "query" not in default.snapshot()
    finally:
        assert default.close(timeout=5)


@pytest.mark.skipif(sys.platform!="linux",reason="Linux disposable HTTP history fixture")
def test_central_history_http_read_only_authorized_nonblocking(tmp_path, monkeypatch):
    import http.client
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_dashboard import DashboardServer
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import project_terminal_observation

    root=tmp_path/"history HTTP fixture"
    root.mkdir(mode=0o700)
    db=root/access.HISTORY_FILENAME
    with closing(sqlite3.connect(db)) as con:
        assert initialize_disposable_history_v2(con)=="initialized"
    db.chmod(0o600)
    rid=format(1,"032x")
    packet=project_terminal_observation(rid,RunObservation(1,1,1,1,"completed"))
    assert access.append_offline_history_v2(root,packet)=="accepted"
    before=db.read_bytes()
    entered,release=threading.Event(),threading.Event()
    original=worker.read_offline_history_view
    calls=[]
    def stalled(directory, *, after=None):
        calls.append(after)
        if len(calls)==1:
            entered.set()
            assert release.wait(5)
        return original(directory,after=after)
    monkeypatch.setattr(worker,"read_offline_history_view",stalled)
    reg=RunRegistry(clock=lambda:10.)
    w=worker.DisposableHistoryWriter(root,version=2,enable_queries=True)
    def request(server,path, *, auth=True, method="GET", extra=None):
        headers={"Authorization":"Bearer "+server.access} if auth else {}
        if extra:
            headers.update(extra)
        with closing(http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=2)) as conn:
            conn.request(method,path,headers=headers)
            r=conn.getresponse()
            assert r.getheader("Cache-Control")=="no-store"
            return r.status,r.read()
    def poll(server,path,code):
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            status,body=request(server,path)
            if status==code:
                return body
            assert status in (202,503)
            time.sleep(.02)
        pytest.fail("history HTTP status not observed")
    try:
        with DashboardServer(str(tmp_path/"unused"),0,snapshot_provider=reg.snapshot) as disabled:
            disabled.start_managed()
            try:
                assert request(disabled,"/api/history")[0]==404
                assert b'id="history-panel"' not in request(disabled,"/")[1]
            finally:
                disabled.close_managed()
        with DashboardServer(str(tmp_path/"unused"),0,snapshot_provider=reg.snapshot,
                             _history_writer=w) as server:
            server.start_managed()
            try:
                assert b'id="history-panel"' in request(server,"/")[1]
                assert b'function queryHistory' in request(server,"/dashboard.js")[1]
                assert request(server,"/api/history",auth=False)[0]==401
                assert request(server,"/api/history",extra={"Authorization":"Bearer wrong"})[0]==401
                assert request(server,"/api/history",extra={"Host":"wrong.example"})[0]==403
                assert request(server,"/api/history",extra={"Origin":"https://wrong.example"})[0]==403
                assert request(server,"/api/history",extra={"Sec-Fetch-Site":"cross-site"})[0]==403
                assert request(server,"/api/history",method="POST")[0]==405
                assert request(server,"/api/history?after="+rid)[0]==404
                assert request(server,"/api/history/invalid")[0]==404
                assert calls==[]
                poll(server,"/api/history",202)
                assert entered.wait(2)
                assert request(server,"/api/runs")[0]==200
                assert request(server,"/api/history/"+rid)[0]==503
                release.set()
                page=json.loads(poll(server,"/api/history",200))
                assert page["records"][0]["run_id"]==rid
                assert page["aggregate"]["selected_runs"]==1
                assert page["aggregate"]["audit_counts"] is None
                # Wait for the same worker's next bounded cursor request.
                following=json.loads(poll(server,"/api/history/"+rid,200))
                assert following["records"]==[] and following["after"]==rid
                assert server.access.encode() not in json.dumps(page).encode()
            finally:
                release.set()
                server.close_managed()
    finally:
        release.set()
        assert w.close(timeout=5)
    assert db.read_bytes()==before
    assert list(root.iterdir())==[db]


def test_central_history_panel_assets_preserve_default_and_lan_access():
    from czjLLM.job_manager.central_dashboard_assets import HTML, CSS, JS, LAN_HTML, LAN_CSS, LAN_JS
    from czjLLM.job_manager.central_history_dashboard_assets import history_assets
    for html,css,js in ((HTML,CSS,JS),(LAN_HTML,LAN_CSS,LAN_JS)):
        assert 'id="history-panel"' not in html and 'queryHistory' not in js
        h,c,j=history_assets(html,css,js)
        assert 'id="history-panel"' in h and 'id="history-next"' in h
        assert 'function clear(message){\n resetHistoryPanel();' in j
        assert 'function render(data){\n revealHistoryPanel();' in j
        assert 'credentials:"omit"' in j and 'Authorization:"Bearer "+key' in j
        assert 'attempt<6' in j and '10000' in j and 'controller.abort()' in j
        assert 'innerHTML' not in j and 'localStorage' not in j and 'sessionStorage' not in j
        assert 'queryHistory(null)' in j and 'historyContinuation' in j
        assert 'res.status===401||res.status===403' in j
        assert 'JSON 初始不合法率' in j and '非時間順序' in h
        if html==LAN_HTML:
            assert 'id="lan-access"' in h and 'function requestAccess' in j


@pytest.mark.skipif(sys.platform!="linux",reason="Linux Hosted Node history behavior regression")
def test_central_history_panel_failed_cursor_remains_retryable():
    """Execute shipped history JS with controlled DOM/fetch; not browser UAT."""
    import shutil
    from czjLLM.job_manager.central_history_dashboard_assets import _SCRIPT
    node_binary=shutil.which("node")
    if node_binary is None:
        if os.environ.get("CI")=="true":
            pytest.fail("Hosted Node required for history panel behavior regression",pytrace=False)
        pytest.skip("Node unavailable outside Hosted CI")
    harness=r"""
const assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
const elements=new Map();
function element(){return {hidden:false,disabled:false,textContent:"",children:[],
 replaceChildren(...v){this.children=v;},append(...v){this.children.push(...v);},
 addEventListener(k,v){this[k]=v;}};}
const document={getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id);}};
const key="x".repeat(43),requests=[],replies=[];
const cursor="a".repeat(32),next="b".repeat(32);
let timer=0;
const sandbox={document,key,AbortController,labels:{completed:"completed"},
 node:()=>element(),setTimeout:(fn,ms)=>{if(ms===1000)queueMicrotask(fn);return ++timer;},clearTimeout:()=>{},
 fetch:async(path)=>{requests.push(path);if(!replies.length)throw Error("unexpected fetch");
 const r=replies.shift();if(r==="network")throw Error("network");
 return {status:r.status,json:async()=>r.data};}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(0,"utf8"),sandbox);
const el=id=>document.getElementById(id);
const run=source=>vm.runInContext(source,sandbox);
function page(after,id){return {schema:1,scope:"selected_terminal_page",store_version:2,after,next_after:null,
 records:[{run_id:id,state:"completed",sink_readback_verified:false,total:1,completed:1}],
 aggregate:{selected_runs:1,terminal_states:{completed:1},quality_counts:null,audit_counts:null,cache_counts:null}};}
(async()=>{
 run("resetHistoryPanel();revealHistoryPanel()");
 assert.equal(el("history-reload").disabled,true);
 // Successful later page, then reload fails: same cursor remains retryable.
 replies.push({status:200,data:page(cursor,next)});
 await run("queryHistory("+JSON.stringify(cursor)+")");
 assert.equal(el("history-reload").disabled,false);
 replies.push("network");
 await el("history-reload").click();
 assert.equal(el("history-reload").disabled,false);
 assert.equal(el("history-next").disabled,true);
 assert.equal(el("history-data").children.length,0);
 assert.match(el("history-status").textContent,/失敗/);
 replies.push(...Array.from({length:6},()=>({status:503})));
 await el("history-reload").click();
 assert.equal(el("history-reload").disabled,false);
 assert.match(el("history-status").textContent,/手動重試/);
 assert.ok(requests.every(p=>p==="/api/history/"+cursor));
 replies.push({status:200,data:page(cursor,next)});
 await el("history-reload").click();
 assert.match(el("history-status").textContent,/1 筆/);
 // First-page failure uses null as a valid retry cursor.
 replies.push("network");
 await el("history-first").click();
 assert.equal(el("history-reload").disabled,false);
 assert.equal(requests.at(-1),"/api/history");
 replies.push({status:401});
 await el("history-reload").click();
 assert.equal(requests.at(-1),"/api/history");
 assert.equal(el("history-panel").hidden,true);
 assert.equal(el("history-reload").disabled,true);
 assert.equal(el("history-data").children.length,0);
 run("revealHistoryPanel()");
 assert.equal(el("history-reload").disabled,true);
 console.log("CENTRAL_HISTORY_PANEL_RETRY=pass");
})().catch(e=>{console.error(e.message);process.exitCode=1;});
"""
    result=subprocess.run([node_binary,"-e",harness],input=_SCRIPT,text=True,
                          capture_output=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert "CENTRAL_HISTORY_PANEL_RETRY=pass" in result.stdout


@pytest.mark.skipif(sys.platform!="linux",reason="Linux lifetime history owner fixture")
def test_central_history_owner_process_contention_and_crash_release(tmp_path):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_history_owner import HistoryOwnerLease
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME, read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    root=tmp_path/"owner store"
    root.mkdir(mode=0o700)
    db=root/HISTORY_FILENAME
    with closing(sqlite3.connect(db)) as con:
        assert initialize_disposable_history_v2(con)=="initialized"
    db.chmod(0o600)
    before=db.read_bytes()
    source=(
        "import sys\n"
        "from czjLLM.job_manager.central_history_owner import HistoryOwnerLease\n"
        "lease=HistoryOwnerLease.try_acquire(sys.argv[1])\n"
        "print('owned' if lease else 'refused',flush=True)\n"
        "if lease: sys.stdin.readline(); lease.close()\n"
    )
    def child():
        return subprocess.Popen([sys.executable,"-c",source,str(root)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    first=child()
    try:
        # Avoid unbounded pipe read if the child fails before its receipt.
        import select
        assert select.select([first.stdout],[],[],5)[0]
        assert first.stdout.readline().strip()=="owned"
        assert HistoryOwnerLease.try_acquire(root) is None
        with child() as contender:
            out,err=contender.communicate(timeout=5)
            assert contender.returncode==0 and out.strip()=="refused",err
        # The lifetime inode flock must not self-lock the directory I/O flock
        # or SQLite's POSIX locks. No live write is performed here.
        assert read_offline_history_page_v2(root)["store_version"]==2
        first.kill()
        first.communicate(timeout=5)
        lease=HistoryOwnerLease.try_acquire(root)
        assert lease is not None and lease.matches(root)
        lease.close()
        second=child()
        try:
            assert select.select([second.stdout],[],[],5)[0]
            assert second.stdout.readline().strip()=="owned"
            out,err=second.communicate(input="stop\n",timeout=5)
            assert second.returncode==0,err
        finally:
            if second.poll() is None:
                second.kill();second.communicate(timeout=5)
        lease=HistoryOwnerLease.try_acquire(root)
        assert lease is not None
        lease.close()
    finally:
        if first.poll() is None:
            first.kill();first.communicate(timeout=5)
    assert db.read_bytes()==before and list(root.iterdir())==[db]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux history lifetime drain fixture")
def test_central_history_owner_retained_until_stalled_worker_exits(tmp_path,monkeypatch):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager.central_history_owner import HistoryOwnerLease
    from czjLLM.job_manager.central_history_fixture import DisposableHistorySession
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME, read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import project_terminal_observation, decode_terminal_history
    root=tmp_path/"owned store"
    root.mkdir(mode=0o700)
    db=root/HISTORY_FILENAME
    with closing(sqlite3.connect(db)) as con:
        assert initialize_disposable_history_v2(con)=="initialized"
    db.chmod(0o600)
    entered,release=threading.Event(),threading.Event()
    original=worker.append_offline_history_v2
    def stalled(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(worker,"append_offline_history_v2",stalled)
    session=DisposableHistorySession(root,enable_queries=True)
    assert session.start(RunRegistry(),tmp_path/"runtime-a") is not None
    w=session.dashboard_writer()
    try:
        rival=DisposableHistorySession(root,enable_queries=True)
        assert rival.start(RunRegistry(),tmp_path/"runtime-b") is None
        assert rival.receipt()=={"status":"unavailable","admission":None,"writer":None}
        packet=project_terminal_observation("1"*32,RunObservation(1,1,1,1,"completed"))
        _until(lambda:w.submit(packet)=="queued")
        assert entered.wait(2)
        assert w.close(timeout=0.01) is False
        assert w.request_history_page()==("closed",None)
        assert w.submit(packet)=="closed"
        assert HistoryOwnerLease.try_acquire(root) is None
        release.set()
        assert w.close(timeout=5)
        session.finish()
        assert session.receipt()["status"]=="worker_stopped"
        assert w.snapshot()["results"]["accepted"]==1
        other=DisposableHistorySession(root)
        try:
            assert other.start(RunRegistry(),tmp_path/"runtime-c") is not None
        finally:
            other.finish()
        assert other.receipt()["status"]=="worker_stopped"
    finally:
        release.set()
        session.finish()
    page=read_offline_history_page_v2(root)
    assert [r["run_id"] for r in decode_terminal_history(page["terminal_packet"])["records"]]==["1"*32]
    assert list(root.iterdir())==[db]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux explicit disposable history provision")
def test_central_history_provision_no_clobber_and_refusals(tmp_path,monkeypatch):
    import sqlite3
    import stat
    from contextlib import closing
    from czjLLM.job_manager import central_history_provision as provision
    from czjLLM.job_manager.central_history_owner import HistoryOwnerLease
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME, read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history

    def directory(name):
        root=tmp_path/name
        root.mkdir(mode=0o700)
        return root

    root=directory("fresh store")
    db=root/HISTORY_FILENAME
    assert provision.provision_disposable_history_v2(root)=="created"
    assert stat.S_IMODE(db.stat().st_mode)==0o600 and db.stat().st_nlink==1
    assert list(root.iterdir())==[db]
    page=read_offline_history_page_v2(root)
    assert page["store_version"]==2
    assert decode_terminal_history(page["terminal_packet"])["records"]==[]
    before=db.read_bytes();inode=db.stat().st_ino
    assert provision.provision_disposable_history_v2(root)=="existing_v2"
    assert db.read_bytes()==before and db.stat().st_ino==inode
    lease=HistoryOwnerLease.try_acquire(root)
    assert lease is not None
    try:
        assert provision.provision_disposable_history_v2(root)=="unavailable"
    finally:
        lease.close()
    legacy=directory("legacy")
    old=legacy/HISTORY_FILENAME
    with closing(sqlite3.connect(old)) as con:
        assert initialize_disposable_history(con)=="initialized"
    old.chmod(0o600);legacy_bytes=old.read_bytes()
    assert provision.provision_disposable_history_v2(legacy)=="unsupported_version"
    assert old.read_bytes()==legacy_bytes
    corrupt=directory("corrupt")
    bad=corrupt/HISTORY_FILENAME
    bad.write_bytes(b"not a database");bad.chmod(0o600)
    assert provision.provision_disposable_history_v2(corrupt)=="unavailable"
    assert bad.read_bytes()==b"not a database"
    leftover=root/(HISTORY_FILENAME+"-journal")
    leftover.write_bytes(b"unknown journal")
    assert provision.provision_disposable_history_v2(root)=="unavailable"
    assert leftover.read_bytes()==b"unknown journal" and db.read_bytes()==before
    residue=directory("staging residue")
    (residue/".history-init-orphan").write_bytes(b"unknown stage")
    assert provision.provision_disposable_history_v2(residue)=="unavailable"
    assert (residue/".history-init-orphan").read_bytes()==b"unknown stage"
    alias=tmp_path/"alias";alias.symlink_to(residue,target_is_directory=True)
    assert provision.provision_disposable_history_v2(alias)=="unavailable"
    insecure=directory("public");insecure.chmod(0o755)
    assert provision.provision_disposable_history_v2(insecure)=="unavailable"
    assert list(insecure.iterdir())==[]
    assert provision.provision_disposable_history_v2(tmp_path/"missing")=="unavailable"
    assert not (tmp_path/"missing").exists()
    failure=directory("failed initialization")
    with monkeypatch.context() as patch:
        patch.setattr(provision,"initialize_disposable_history_v2",lambda _:None)
        assert provision.provision_disposable_history_v2(failure)=="unavailable"
    assert list(failure.iterdir())==[]
    # An unexpected competing final name must never be overwritten or removed.
    collision=directory("publication collision")
    original_link=provision.os.link
    def collision_link(src,dst,**kwargs):
        fd=os.open(dst,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=kwargs["dst_dir_fd"])
        try:
            os.write(fd,b"existing owner")
        finally:
            os.close(fd)
        return original_link(src,dst,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(provision.os,"link",collision_link)
        assert provision.provision_disposable_history_v2(collision)=="unavailable"
    assert (collision/HISTORY_FILENAME).read_bytes()==b"existing owner"
    assert list(collision.iterdir())==[collision/HISTORY_FILENAME]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux competing provision processes")
def test_central_history_provision_independent_process_race(tmp_path):
    from czjLLM.job_manager.central_history_provision import provision_disposable_history_v2
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    root=tmp_path/"competing provision"
    root.mkdir(mode=0o700)
    source=(
        "import sys\n"
        "from czjLLM.job_manager.central_history_provision import provision_disposable_history_v2\n"
        "sys.stdin.readline()\n"
        "print(provision_disposable_history_v2(sys.argv[1]))\n"
    )
    children=[]
    try:
        for _ in range(2):
            children.append(subprocess.Popen([sys.executable,"-c",source,str(root)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
        for child in children:
            child.stdin.write("start\n");child.stdin.flush()
        results=[]
        for child in children:
            out,err=child.communicate(timeout=8)
            assert child.returncode==0,err
            results.append(out.strip())
        assert results.count("created")==1
        assert set(results)<={"created","existing_v2","unavailable"}
    finally:
        for child in children:
            if child.poll() is None:
                child.kill();child.communicate(timeout=5)
    db=root/HISTORY_FILENAME
    before=db.read_bytes()
    assert list(root.iterdir())==[db] and db.stat().st_nlink==1
    assert read_offline_history_page_v2(root)["store_version"]==2
    assert provision_disposable_history_v2(root)=="existing_v2"
    assert db.read_bytes()==before


@pytest.mark.skipif(sys.platform!="linux",reason="Linux disposable history capacity")
def test_central_history_storage_budget_known_refusal_and_live_ack(tmp_path,monkeypatch):
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager.central_history_provision import provision_disposable_history_v2
    from czjLLM.job_manager.central_history_fixture import DisposableHistorySession
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history

    root=tmp_path/"storage budget"
    root.mkdir(mode=0o700)
    assert provision_disposable_history_v2(root)=="created"
    db=root/access.HISTORY_FILENAME
    before=db.read_bytes()
    reg=RunRegistry(clock=lambda:10.)
    fixture=DisposableHistorySession(root,enable_queries=True)
    admission=fixture.start(reg,tmp_path/"runtime")
    assert admission is not None
    w=fixture.dashboard_writer()
    from czjLLM.job_manager.central_history_health import HistoryHealth
    health=HistoryHealth("created",fixture)
    assert health.snapshot()["status"]=="accepting"
    generation="f"*32
    def terminal(n):
        rid=format(n,"032x")
        return admission.publish(reg,rid,generation,RunObservation(1,1,1,1,"completed"),register=True)
    try:
        with monkeypatch.context() as patch:
            # Simulate insufficient *available* blocks. Keep actual SQLite,
            # registry, owner, queue and filesystem identities in the test.
            patch.setattr(access.os,"fstatvfs",lambda fd:SimpleNamespace(
                f_frsize=4096,f_bavail=0,f_blocks=10**9))
            assert terminal(1)=="accepted"
            _until(lambda:w.snapshot()["results"]["storage_budget_exceeded"]==1)
            receipt=w.snapshot()
            assert receipt["submitted"]==1 and receipt["results"]["accepted"]==0
            assert receipt["results"]["uncertain"]==0 and not receipt["halted"]
            assert health.snapshot()["status"]=="refusals_observed"
            assert health.snapshot()["writer"]["results"]["storage_budget_exceeded"]==1
            assert admission.snapshot()["admission"]["queued"]==1
            assert reg.snapshot()["counts"]["completed"]==1
            assert db.read_bytes()==before
            assert decode_terminal_history(access.read_offline_history_page_v2(root)["terminal_packet"])["records"]==[]
        # A later *different* terminal event can succeed; no implicit replay
        # or removal of previously refused rows. Busy is not auto-retried.
        assert terminal(2)=="accepted"
        _until(lambda:w.snapshot()["results"]["accepted"]==1)
        assert reg.snapshot()["counts"]["completed"]==2
    finally:
        fixture.finish()
    result=fixture.receipt()
    assert result["status"]=="worker_stopped"
    assert result["writer"]["results"]["storage_budget_exceeded"]==1
    assert result["writer"]["results"]["accepted"]==1
    page=access.read_offline_history_page_v2(root)
    assert [r["run_id"] for r in decode_terminal_history(page["terminal_packet"])["records"]]==[format(2,"032x")]
    assert list(root.iterdir())==[db]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux real SQLite page capacity")
def test_central_history_v2_real_page_full_is_uncertain(tmp_path,monkeypatch):
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager.central_history_provision import provision_disposable_history_v2
    from czjLLM.job_manager.central_history_writer import DisposableHistoryWriter
    from czjLLM.job_manager.central_terminal_history import project_terminal_history,project_terminal_observation
    root=tmp_path/"v2 page cap"
    root.mkdir(mode=0o700)
    assert provision_disposable_history_v2(root)=="created"
    db=root/access.HISTORY_FILENAME
    terminal=RunObservation(1,1,1,1,"completed")
    first=project_terminal_observation(format(1,"032x"),terminal)
    assert access.append_offline_history_v2(root,first)=="accepted"
    saved=access.read_offline_history_page_v2(root)
    reg=RunRegistry(clock=lambda:10.)
    for n in range(2,258):
        assert reg.publish(format(n,"032x"),"f"*32,terminal,register=True)=="accepted"
    batch=project_terminal_history(encode_snapshot(reg))
    # Actual SQLite max_page_count forces SQLITE_FULL inside the transaction,
    # not a simulated SQL exception. Its outcome is conservatively uncertain
    # until readback. Keep the prior accepted row and do not replay the batch.
    with monkeypatch.context() as patch:
        patch.setattr(access,"MAX_DATABASE_BYTES",db.stat().st_size)
        w=DisposableHistoryWriter(root,version=2)
        try:
            _until(lambda:w.submit(batch)=="queued")
            _until(lambda:w.snapshot()["results"]["uncertain"]==1)
            assert w.snapshot()["halted"] and w.snapshot()["results"]["accepted"]==0
            assert w.submit(first)=="closed"
        finally:
            assert w.close(timeout=5)
        assert access.read_offline_history_page_v2(root)==saved
    assert access.read_offline_history_page_v2(root)==saved
    assert list(root.iterdir())==[db]


@pytest.mark.skipif(sys.platform!="linux",reason="Linux explicit managed history config")
def test_central_managed_history_config_default_and_identity(tmp_path,monkeypatch):
    from czjLLM.job_manager.central_history_config import (
        ManagedHistoryConfig, history_from_environment, managed_config_digest,
    )
    from czjLLM.job_manager.central_lan_tls import LanMonitorTLS
    from czjLLM.job_manager.central_managed_config import registry_config_digest
    runtime=tmp_path/"runtime"
    pki=tmp_path/"pki"
    monkeypatch.setattr(Path,"home",lambda:tmp_path)
    assert history_from_environment({},runtime,dashboard_port=9010) is None
    assert history_from_environment({"GLM_CENTRAL_HISTORY":"off"},runtime,dashboard_port=None) is None
    config=history_from_environment({"GLM_CENTRAL_HISTORY":"on"},runtime,dashboard_port=9010,pki_dir=pki)
    assert config.directory==tmp_path/".glm-central-history"
    assert not config.directory.exists()
    lan=LanMonitorTLS("192.168.1.10",pki)
    assert managed_config_digest(lan,9010)==registry_config_digest(lan,9010)
    assert managed_config_digest(None,9010) is None
    digest=managed_config_digest(lan,9010,history=config)
    assert len(digest)==64 and digest==managed_config_digest(lan,9010,history=config)
    assert digest!=managed_config_digest(lan,9010)
    assert digest!=managed_config_digest(None,9010,history=config)
    assert digest!=managed_config_digest(lan,9011,history=config)
    assert digest!=managed_config_digest(lan,9010,history=ManagedHistoryConfig(tmp_path/"other"))
    for env,port in (
        ({"GLM_CENTRAL_HISTORY":"yes"},9010),
        ({"GLM_CENTRAL_HISTORY_DIR":str(config.directory)},9010),
        ({"GLM_CENTRAL_HISTORY":"on"},None),
        ({"GLM_CENTRAL_HISTORY":"on"},0),
        ({"GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":"relative"},9010),
        ({"GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":str(runtime/"history")},9010),
        ({"GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":str(pki)},9010),
        ({"GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":str(tmp_path)},9010),
    ):
        with pytest.raises(ValueError):
            history_from_environment(env,runtime,dashboard_port=port,pki_dir=pki)
    alias=tmp_path/"alias"
    alias.symlink_to(runtime,target_is_directory=True)
    with pytest.raises(ValueError):
        history_from_environment({"GLM_CENTRAL_HISTORY":"on","GLM_CENTRAL_HISTORY_DIR":str(alias/"history")},
                                 runtime,dashboard_port=9010,pki_dir=pki)
    assert not config.directory.exists()


@pytest.mark.skipif(sys.platform!="linux",reason="Linux explicit managed history leaf provision")
def test_central_managed_history_prepare_no_recursive_or_unsafe_creation(tmp_path):
    import stat
    from czjLLM.job_manager.central_history_config import ManagedHistoryConfig,prepare_history_store
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    runtime=tmp_path/"runtime"
    pki=tmp_path/"pki"
    def prepare(path):
        return prepare_history_store(ManagedHistoryConfig(path),runtime,pki_dir=pki)
    root=tmp_path/"managed history"
    assert prepare(root)=="created"
    assert stat.S_IMODE(root.stat().st_mode)==0o700
    db=root/HISTORY_FILENAME
    before=db.read_bytes()
    assert prepare(root)=="existing_v2"
    assert db.read_bytes()==before and read_offline_history_page_v2(root)["store_version"]==2
    assert prepare(runtime/"history")=="unavailable"
    assert not runtime.exists()
    assert prepare(pki)=="unavailable" and not pki.exists()
    missing=tmp_path/"missing"/"history"
    assert prepare(missing)=="unavailable" and not missing.parent.exists()
    public=tmp_path/"public"
    public.mkdir(mode=0o755)
    assert prepare(public)=="unavailable" and stat.S_IMODE(public.stat().st_mode)==0o755
    assert list(public.iterdir())==[]
    alias=tmp_path/"alias"
    alias.symlink_to(root,target_is_directory=True)
    assert prepare(alias)=="unavailable"
    assert db.read_bytes()==before and alias.is_symlink()
    occupied=tmp_path/"occupied"
    occupied.write_bytes(b"do not replace")
    assert prepare(occupied)=="unavailable" and occupied.read_bytes()==b"do not replace"
    residue=tmp_path/"residue"
    residue.mkdir(mode=0o700)
    (residue/"unknown").write_bytes(b"keep")
    assert prepare(residue)=="unavailable"
    assert (residue/"unknown").read_bytes()==b"keep"


@pytest.mark.skipif(sys.platform!="linux",reason="Linux managed history actual daemon fixture")
def test_central_managed_history_service_config_binding_and_refusal(tmp_path):
    import socket
    from czjLLM.job_manager.central_history_config import ManagedHistoryConfig,managed_config_digest
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history
    from czjLLM.job_manager.central_service import (
        probe_service,query_registry_config,query_service_snapshot,publish_service,
        publish_diagnostic,query_dashboard_link,
    )
    from czjLLM.job_manager.central_service_client import ensure_service,publish_reconnecting
    with tempfile.TemporaryDirectory(prefix="glm-history-config-") as parent:
        parent=Path(parent)
        for name,unsafe in (("valid",False),("refused",True)):
            runtime=parent/("run-"+name)
            store=tmp_path/("store-"+name)
            if unsafe:
                store.mkdir(mode=0o755)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1",0))
                port=reservation.getsockname()[1]
            config=ManagedHistoryConfig(store)
            digest=managed_config_digest(None,port,history=config)
            child=subprocess.Popen([sys.executable,"-m","czjLLM.job_manager.central_service",
                str(runtime),"--idle-timeout","3","--dashboard-port",str(port),
                "--history-dir",str(store)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                _until(lambda:probe_service(runtime))
                assert query_registry_config(runtime)==digest
                assert ensure_service(runtime,dashboard_port=port,history_config=config)
                wrong=ManagedHistoryConfig(tmp_path/"other")
                assert not ensure_service(runtime,dashboard_port=port,history_config=wrong)
                assert not wrong.directory.exists()
                rid="1"*32; gen="f"*32
                running=RunObservation(1,2,2,1)
                assert publish_service(runtime,rid,gen,running,register=True)=="configuration_mismatch"
                assert publish_service(runtime,rid,gen,running,register=True,
                    expected_config="0"*64)=="configuration_mismatch"
                assert query_service_snapshot(runtime)["runs"]==[]
                assert publish_reconnecting(runtime,rid,gen,running,dashboard_port=port,
                    history_config=config)=="accepted"
                obs=DiagnosticObservation(1,audit=("observed",4,1,None,None))
                assert publish_diagnostic(runtime,rid,gen,obs)=="configuration_mismatch"
                assert publish_diagnostic(runtime,rid,gen,obs,expected_config=digest)=="accepted"
                link=query_dashboard_link(runtime)
                assert link
                token=urlsplit(link).fragment
                def health_request(path,auth=True):
                    from contextlib import closing
                    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=2)) as conn:
                        conn.request("GET",path,headers={"Authorization":"Bearer "+token} if auth else {})
                        res=conn.getresponse()
                        assert res.getheader("Cache-Control")=="no-store"
                        return res.status,res.read()
                assert health_request("/api/history-health",False)[0]==401
                assert health_request("/api/history-health?path=x")[0]==404
                assert b'id="history-health-panel"' in health_request("/")[1]
                status,raw=health_request("/api/history-health")
                data=json.loads(raw)
                assert status==200 and data["scope"]=="current_service_generation"
                assert data["independent_readback_verified"] is False
                assert str(store).encode() not in raw and token.encode() not in raw
                if unsafe:
                    assert data["status"]=="unavailable" and data["writer"] is None
                    assert health_request("/api/history")[0]==404
                else:
                    assert data["status"]=="accepting" and data["writer"]["submitted"]==0
                assert publish_reconnecting(runtime,rid,gen,RunObservation(2,2,2,2,"completed"),
                    dashboard_port=port,history_config=config)=="accepted"
                assert query_service_snapshot(runtime)["counts"]["completed"]==1
                if not unsafe:
                    def saved():
                        code,raw=health_request("/api/history-health")
                        return code==200 and json.loads(raw)["writer"]["results"]["accepted"]==1
                    _until(saved)
                assert child.wait(timeout=12)==0
            finally:
                if child.poll() is None:
                    child.kill();child.wait(timeout=5)
            if unsafe:
                assert list(store.iterdir())==[]
            else:
                assert (store/HISTORY_FILENAME).is_file()
                page=read_offline_history_page_v2(store)
                assert [r["run_id"] for r in decode_terminal_history(page["terminal_packet"])["records"]]==[rid]
                assert len(page["metric_packets"])==1


def test_central_managed_history_health_assets_default_and_reset():
    from czjLLM.job_manager.central_dashboard_assets import HTML,CSS,JS,LAN_HTML,LAN_CSS,LAN_JS
    from czjLLM.job_manager.central_history_dashboard_assets import history_assets
    from czjLLM.job_manager.central_history_health_assets import history_health_assets
    for original in ((HTML,CSS,JS),(LAN_HTML,LAN_CSS,LAN_JS)):
        assert "history-health-panel" not in original[0]
        for base in (original,history_assets(*original)):
            h,c,j=history_health_assets(*base)
            assert 'id="history-health-panel"' in h
            assert 'function clear(message){\n resetHistoryHealth();' in j
            assert 'function render(data){\n revealHistoryHealth();' in j
            assert 'fetch("/api/history-health"' in j
            assert 'localStorage' not in j and 'sessionStorage' not in j and 'innerHTML' not in j
            if base!=original:
                assert 'resetHistoryPanel();resetHistoryHealth();return;' in j


@pytest.mark.skipif(sys.platform!="linux",reason="Linux owned service and procfs resource fixture")
def test_central_managed_history_off_on_resource_comparison(tmp_path):
    """Paired paced IPC work; no production performance or GPU claims."""
    import socket
    import math
    from czjLLM.job_manager.central_history_config import ManagedHistoryConfig,managed_config_digest
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    from czjLLM.job_manager.central_service import (
        probe_service,query_registry_config,query_service_snapshot,publish_service,publish_diagnostic,
    )
    rows=16
    gen="f"*32
    results=[]
    with tempfile.TemporaryDirectory(prefix="glm-history-ab-") as parent:
        for trial,enabled in enumerate((False,True,True,False),1):
            runtime=Path(parent)/("run-"+str(trial))
            store=tmp_path/("store-"+str(trial))
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1",0))
                port=reservation.getsockname()[1]
            args=[sys.executable,"-m","czjLLM.job_manager.central_service",str(runtime),
                  "--idle-timeout","4","--dashboard-port",str(port)]
            config=ManagedHistoryConfig(store) if enabled else None
            if enabled:
                args.extend(("--history-dir",str(store)))
            digest=managed_config_digest(None,port,history=config)
            proc=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            try:
                _until(lambda:probe_service(runtime))
                assert query_registry_config(runtime)==digest
                before=_proc_sample(proc.pid)
                rss=[before["rss_kib"]]
                latencies=[]
                start=time.monotonic()
                def measured(fn):
                    t=time.monotonic()
                    assert fn()=="accepted"
                    latencies.append((time.monotonic()-t)*1000)
                for n in range(1,rows+1):
                    rid=format(n,"032x")
                    measured(lambda:publish_service(runtime,rid,gen,RunObservation(1,1,1,0),
                              register=True,expected_config=digest))
                    measured(lambda:publish_diagnostic(runtime,rid,gen,
                              DiagnosticObservation(1,audit=("observed",4,1,None,None)),
                              expected_config=digest))
                    measured(lambda:publish_service(runtime,rid,gen,RunObservation(2,1,1,1,"completed"),
                              expected_config=digest))
                    # Identical cadence and snapshot workload in both modes.
                    if n%4==0:
                        assert query_service_snapshot(runtime)["counts"]["completed"]==n
                    rss.append(_proc_sample(proc.pid)["rss_kib"])
                    time.sleep(.15)
                time.sleep(.75)
                after=_proc_sample(proc.pid)
                rss.append(after["rss_kib"])
                elapsed=time.monotonic()-start
                assert len(latencies)==rows*3
                assert query_service_snapshot(runtime)["counts"]["completed"]==rows
                assert proc.wait(timeout=12)==0
                assert not (runtime/"central-service.sock").exists()
                persisted=None
                db_bytes=None
                if enabled:
                    page=read_offline_history_page_v2(store)
                    records=decode_terminal_history(page["terminal_packet"])["records"]
                    assert [r["run_id"] for r in records]==[format(n,"032x") for n in range(1,rows+1)]
                    assert aggregate_history_metrics(page["terminal_packet"],page["metric_packets"])["audit_counts"]=={"calls":4*rows,"failures":rows}
                    assert list(store.iterdir())==[store/HISTORY_FILENAME]
                    persisted=len(records)
                    db_bytes=(store/HISTORY_FILENAME).stat().st_size
                else:
                    assert not store.exists()
                ordered=sorted(latencies)
                results.append({"trial":trial,"history":"on" if enabled else "off",
                    "terminal_acks":rows,"ipc_calls":len(latencies),
                    "elapsed_seconds":round(elapsed,6),
                    "ipc_ms_p50":round(ordered[math.ceil(len(ordered)*.5)-1],6),
                    "ipc_ms_p95":round(ordered[math.ceil(len(ordered)*.95)-1],6),
                    "ipc_ms_max":round(ordered[-1],6),
                    "rss_sample_max_kib":max(rss),"service":_resource_delta(before,after),
                    "independent_reopen_rows":persisted,"database_bytes":db_bytes})
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
    assert len(results)==4
    print("CENTRAL_MANAGED_HISTORY_AB="+json.dumps({
        "schema":1,"scope":"paced_disposable_loopback_ipc_fixture",
        "order":["off","on","on","off"],"rows_per_trial":rows,
        "timing":"after_ready_through_fixed_settle_before_idle_exit",
        "results":results},sort_keys=True,allow_nan=False))


@pytest.mark.skipif(sys.platform!="linux",reason="Linux managed history concurrent HTTP fixture")
def test_central_managed_history_concurrent_readers_resource_observation(tmp_path):
    """Compare same paced producer with zero/four active HTTP clients.

    Query contention is allowed to report busy/pending; live ACK is separate
    from historical admission. Reconcile actual refusals rather than retrying
    a terminal write or silently assuming persistence.
    """
    import math
    import socket
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from collections import Counter
    from czjLLM.job_manager.central_history_config import ManagedHistoryConfig,managed_config_digest
    from czjLLM.job_manager.central_history_path import HISTORY_FILENAME,read_offline_history_page_v2
    from czjLLM.job_manager.central_terminal_history import decode_terminal_history
    from czjLLM.job_manager.central_history_metrics import aggregate_history_metrics
    from czjLLM.job_manager.central_service import (
        probe_service,query_registry_config,query_dashboard_link,query_service_snapshot,
        publish_service,publish_diagnostic,
    )
    rows=16
    gen="f"*32
    output=[]
    with tempfile.TemporaryDirectory(prefix="glm-history-readers-") as parent:
        for clients in (0,4):
            runtime=Path(parent)/("run-"+str(clients))
            store=tmp_path/("history-"+str(clients))
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1",0))
                port=reservation.getsockname()[1]
            digest=managed_config_digest(None,port,history=ManagedHistoryConfig(store))
            proc=subprocess.Popen([sys.executable,"-m","czjLLM.job_manager.central_service",
                str(runtime),"--idle-timeout","8","--dashboard-port",str(port),
                "--history-dir",str(store)],stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            stop=threading.Event()
            try:
                _until(lambda:probe_service(runtime))
                assert query_registry_config(runtime)==digest
                link=urlsplit(_until(lambda:query_dashboard_link(runtime)))
                def get(path):
                    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=3)) as conn:
                        conn.request("GET",path,headers={"Authorization":"Bearer "+link.fragment})
                        res=conn.getresponse()
                        assert res.getheader("Cache-Control")=="no-store"
                        raw=res.read(128*1024+1)
                        assert len(raw)<=128*1024 and link.fragment.encode() not in raw
                        return res.status,json.loads(raw)
                def reader(index,ready):
                    ready.set()
                    counts=Counter()
                    # Distinct cursor choices exercise the shared query slot.
                    cursor="" if index%2==0 else "/"+format(8,"032x")
                    while not stop.is_set():
                        for path in ("/api/runs","/api/history-health","/api/history"+cursor):
                            if stop.is_set():
                                break
                            code,data=get(path)
                            if path.startswith("/api/history") and path!="/api/history-health":
                                assert code in (200,202,503)
                                if code==200:
                                    assert data["scope"]=="selected_terminal_page"
                                    assert len(data["records"])<=256
                                else:
                                    assert data["status"] in ("pending","busy","unavailable")
                                counts["history_"+str(code)]+=1
                            else:
                                assert code==200
                                counts["live" if path=="/api/runs" else "health"]+=1
                        stop.wait(.2)
                    return counts
                def summary(values):
                    ordered=sorted(values)
                    return {"p50":round(ordered[math.ceil(len(ordered)*.5)-1],6),
                            "p95":round(ordered[math.ceil(len(ordered)*.95)-1],6),
                            "max":round(ordered[-1],6)}
                before=_proc_sample(proc.pid)
                rss=[before["rss_kib"]]
                latencies=[]
                started=time.monotonic()
                counts=Counter()
                with ThreadPoolExecutor(max_workers=max(1,clients)) as pool:
                    events=[threading.Event() for _ in range(clients)]
                    futures=[pool.submit(reader,i,event) for i,event in enumerate(events)]
                    try:
                        assert all(event.wait(3) for event in events)
                        def measured(fn):
                            t=time.monotonic()
                            assert fn()=="accepted"
                            latencies.append((time.monotonic()-t)*1000)
                        for n in range(1,rows+1):
                            rid=format(n,"032x")
                            measured(lambda:publish_service(runtime,rid,gen,RunObservation(1,1,1,0),
                                      register=True,expected_config=digest))
                            measured(lambda:publish_diagnostic(runtime,rid,gen,
                                      DiagnosticObservation(1,audit=("observed",4,1,None,None)),
                                      expected_config=digest))
                            measured(lambda:publish_service(runtime,rid,gen,RunObservation(2,1,1,1,"completed"),
                                      expected_config=digest))
                            rss.append(_proc_sample(proc.pid)["rss_kib"])
                            time.sleep(.2)
                        time.sleep(.75)
                        after=_proc_sample(proc.pid)
                        rss.append(after["rss_kib"])
                        elapsed=time.monotonic()-started
                    finally:
                        stop.set()
                    for future in futures:
                        counts.update(future.result(timeout=10))
                if clients:
                    assert counts["live"]>=clients and counts["health"]>=clients
                    assert sum(v for k,v in counts.items() if k.startswith("history_"))>=clients
                assert len(latencies)==rows*3
                assert query_service_snapshot(runtime)["counts"]["completed"]==rows
                def settled():
                    code,data=get("/api/history-health")
                    assert code==200
                    w=data["writer"]
                    a=data["admission"]
                    return data if a["terminal_accepted"]==rows and not w["queued"] and not w["in_flight"] else None
                health=_until(settled,seconds=4)
                admitted=health["admission"]["admission"]
                writer=health["writer"]
                assert sum(admitted.values())==rows
                assert admitted["queued"]==writer["submitted"]==sum(writer["results"].values())
                assert writer["results"]["uncertain"]==0 and not writer["halted"]
                def ready_page():
                    code,data=get("/api/history")
                    return data if code==200 else None
                page=_until(ready_page,seconds=4)
                assert len(page["records"])==writer["results"]["accepted"]
                assert proc.wait(timeout=12)==0
                reopened=read_offline_history_page_v2(store)
                records=decode_terminal_history(reopened["terminal_packet"])["records"]
                saved=len(records)
                assert saved==writer["results"]["accepted"] and saved>0
                assert aggregate_history_metrics(reopened["terminal_packet"],reopened["metric_packets"])["audit_counts"]=={"calls":4*saved,"failures":saved}
                assert [r["run_id"] for r in records]==[r["run_id"] for r in page["records"]]
                assert list(store.iterdir())==[store/HISTORY_FILENAME]
                output.append({"clients":clients,"terminal_acks":rows,
                    "ipc_calls":len(latencies),"ipc_ms":summary(latencies),
                    "elapsed_seconds":round(elapsed,6),"service":_resource_delta(before,after),
                    "rss_sample_max_kib":max(rss),"http_counts":dict(counts),
                    "admission":admitted,"writer_results":writer["results"],
                    "query_observation":writer["query"],
                    "independent_reopen_rows":saved})
            finally:
                stop.set()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
    print("CENTRAL_MANAGED_HISTORY_READERS="+json.dumps({"schema":1,
        "scope":"paced_loopback_http_clients_not_browsers","rows_per_trial":rows,
        "results":output},sort_keys=True,allow_nan=False))


@pytest.mark.skipif(sys.platform!="linux",reason="Linux real V2 history query cache")
def test_central_history_multi_cursor_cache_budget_and_write_invalidation(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import project_terminal_observation

    root=tmp_path/"multi cache"
    root.mkdir(mode=0o700)
    path=root/access.HISTORY_FILENAME
    with closing(sqlite3.connect(path)) as db:
        assert initialize_disposable_history_v2(db)=="initialized"
    path.chmod(0o600)
    # Keep real SQLite work and worker lifecycle. Extend TTL only in this
    # test to avoid a scheduling race on slow CI runners.
    monkeypatch.setattr(worker,"QUERY_TTL_SECONDS",30.0)
    monkeypatch.setattr(worker,"QUERY_INTERVAL_SECONDS",0.01)
    original=worker.read_offline_history_view
    calls=[]
    def tracked(directory, *, after=None):
        calls.append(after)
        return original(directory,after=after)
    monkeypatch.setattr(worker,"read_offline_history_view",tracked)
    w=worker.DisposableHistoryWriter(root,version=2,enable_queries=True)
    def wait_for(fn, status):
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            result=fn()
            if (result[0] if isinstance(result,tuple) else result)==status:
                return result
            time.sleep(.01)
        pytest.fail("expected cache/worker status not observed")
    def query(cursor):
        return wait_for(lambda:w.request_history_page(after=cursor),"ready")[1]
    def put(n):
        packet=project_terminal_observation(format(n,"032x"),RunObservation(1,1,1,1,"completed"))
        wait_for(lambda:w.submit(packet),"queued")
        _until(lambda:w.snapshot()["results"]["accepted"]==n)
    try:
        put(1)
        first=query(None)
        cursor=format(1,"032x")
        second=query(cursor)
        assert json.loads(first)["records"][0]["run_id"]==cursor
        assert json.loads(second)["records"]==[]
        assert query(None)==first and query(cursor)==second
        assert calls==[None,cursor]
        put(2)
        assert len(json.loads(query(None))["records"])==2
        assert len(json.loads(query(cursor))["records"])==1
        assert calls==[None,cursor,None,cursor]
        # Bounded LRU with actual stored pages.
        extra=[format(n,"032x") for n in (3,4,5)]
        for key in extra:
            query(key)
        with w._condition:
            assert len(w._query_cache)==worker.MAX_QUERY_CACHE_PAGES
            assert None not in w._query_cache
            # Exercise hard payload budget and TTL with deterministic time.
            w._query_cache.clear()
            limit=worker.MAX_QUERY_CACHE_BYTES
            w._store_query_cache(None,b"a"*(limit//2),100.0)
            w._store_query_cache(cursor,b"b"*(limit//2),101.0)
            w._store_query_cache(extra[0],b"c",102.0)
            assert list(w._query_cache)==[cursor,extra[0]]
            assert sum(len(p) for p,_ in w._query_cache.values())<=limit
            w._expire_query_cache(131.0)
            assert list(w._query_cache)==[extra[0]]
            w._expire_query_cache(132.0)
            assert not w._query_cache
        assert w.snapshot()["results"]["uncertain"]==0
    finally:
        assert w.close(timeout=5)
    assert not w._query_cache
    assert len(original(root)["records"])==2


@pytest.mark.skipif(sys.platform!="linux",reason="Linux real V2 paired cache capacity observation")
def test_central_history_cache_capacity_paired_read_phase(tmp_path, monkeypatch):
    """ABBA compares capacity only, not a legacy binary or physical workload."""
    import sqlite3
    from collections import Counter
    from contextlib import closing
    from czjLLM.job_manager import central_history_path as access
    from czjLLM.job_manager import central_history_writer as worker
    from czjLLM.job_manager.central_terminal_history_store import initialize_disposable_history_v2
    from czjLLM.job_manager.central_terminal_history import project_terminal_observation

    assert worker.QUERY_TTL_SECONDS==2.0
    assert worker.QUERY_INTERVAL_SECONDS==1.0
    assert worker.MAX_QUERY_CACHE_BYTES==128*1024
    rows=16
    requests=40
    cursor=format(8,"032x")
    expected={None:[format(n,"032x") for n in range(1,rows+1)],
              cursor:[format(n,"032x") for n in range(9,rows+1)]}
    output=[]
    for trial,pages in enumerate((1,4,4,1),1):
        root=tmp_path/("cache-abba-"+str(trial))
        root.mkdir(mode=0o700)
        path=root/access.HISTORY_FILENAME
        with closing(sqlite3.connect(path)) as db:
            assert initialize_disposable_history_v2(db)=="initialized"
        path.chmod(0o600)
        with monkeypatch.context() as patch:
            # Only entry cap differs. No production option, fake clock,
            # mocked read, skipped persistence or TTL/interval override.
            patch.setattr(worker,"MAX_QUERY_CACHE_PAGES",pages)
            w=worker.DisposableHistoryWriter(root,version=2,enable_queries=True)
            try:
                for n in range(1,rows+1):
                    packet=project_terminal_observation(format(n,"032x"),RunObservation(1,1,1,1,"completed"))
                    _until(lambda:w.submit(packet)=="queued")
                    _until(lambda:w.snapshot()["results"]["accepted"]==n)
                counts=Counter()
                per_cursor={"first":Counter(),"second":Counter()}
                started=time.monotonic()
                for i in range(requests):
                    key=None if i%2==0 else cursor
                    status,payload=w.request_history_page(after=key)
                    assert status in ("ready","pending","busy")
                    counts[status]+=1
                    per_cursor["first" if key is None else "second"][status]+=1
                    if status=="ready":
                        page=json.loads(payload)
                        assert page["after"]==key
                        assert [r["run_id"] for r in page["records"]]==expected[key]
                    else:
                        assert payload is None
                    time.sleep(max(0,started+(i+1)*.1-time.monotonic()))
                elapsed=time.monotonic()-started
                def query_idle():
                    with w._condition:
                        return w._query_pending is None and w._query_active is None
                _until(query_idle)
                receipt=w.snapshot()
                assert sum(counts.values())==requests
                assert sum(receipt["query"]["request_reasons"].values())==requests
                assert counts["ready"]==receipt["query"]["request_reasons"]["cache_hit"]
                assert receipt["query"]["read_results"]["ready"]>0
                assert receipt["query"]["read_results"]["unavailable"]==0
                assert receipt["query"]["read_results"]["invalidated"]==0
                assert receipt["results"]["accepted"]==rows
                assert receipt["results"]["uncertain"]==0 and not receipt["halted"]
            finally:
                assert w.close(timeout=5)
        reopened=worker.read_offline_history_view(root)
        assert [r["run_id"] for r in reopened["records"]]==expected[None]
        output.append({"trial":trial,"cache_pages":pages,"requests":requests,
            "elapsed_seconds":round(elapsed,6),"statuses":dict(counts),
            "per_cursor":{key:dict(value) for key,value in per_cursor.items()},
            "query_observation":receipt["query"],"independent_reopen_rows":rows})
    print("CENTRAL_HISTORY_CACHE_ABBA="+json.dumps({"schema":1,
        "scope":"real_worker_read_phase_capacity_only_not_legacy_binary",
        "order":[1,4,4,1],"rows_per_trial":rows,"requests_per_trial":requests,
        "results":output},sort_keys=True,allow_nan=False))
