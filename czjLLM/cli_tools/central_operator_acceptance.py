"""CENTRAL-04E1 read-only operator evidence for an existing Linux service.

Never launches a service, changes an input, selects a sink, cancels or claims
work. Output is numeric/status evidence, NOT physical throughput/sink UAT.
"""
import argparse
import json
from pathlib import Path
import sys
import time

from czjLLM.job_manager.central_diagnostics import _id
from czjLLM.job_manager.central_service import (
    query_service_snapshot, query_diagnostic, query_comparison,
    query_worker_activity, query_quality,
)

MAX_RUNS = 8
MAX_SAMPLES = 120
TERMINAL = ("completed","failed","cancelled","interrupted")


def _matching_detail(reply, rid, sequence, field, expected):
    if reply is None or reply["run_id"] != rid:
        return "unavailable"
    if reply["status"] != "reported":
        return reply["status"]
    if reply["sequence"] != sequence:
        return "sequence_mismatch"
    if reply[field][expected[0]] != expected[1]:
        return "coverage_mismatch"
    return "matched"


def _observe(runtime, rid, row):
    result = {"run_id":rid,"state":"not_observed","sequence":None,
              "scheduled":None,"completed":None,"total":None,
              "observation_age_seconds":None,"diagnostic":"not_observed",
              "audit":"not_observed","worker":"not_observed",
              "comparison":"not_observed","quality":"not_observed",
              "quality_sequence":None,"audit_calls":None,"worker_calls":None,
              "quality_events":None}
    if row is None:
        return result
    for key in ("state","sequence","scheduled","completed","total","observation_age_seconds"):
        result[key] = row[key]
    if row["state"] != "running":
        for key in ("diagnostic","audit","worker","comparison","quality"):
            result[key] = "not_running"
        return result
    d = query_diagnostic(runtime,rid)
    if d is None or d["run_id"] != rid:
        result["diagnostic"] = "unavailable"
    elif d["status"] != "reported":
        result["diagnostic"] = d["status"]
    else:
        result["diagnostic"] = "reported"
        o = d["observation"]
        audit = o.get("audit")
        result["audit"] = audit["status"] if audit is not None else "unreported"
        if audit is not None and audit["status"] == "observed":
            result["audit_calls"] = audit["calls"]
            result["comparison"] = _matching_detail(query_comparison(runtime,rid),rid,o["sequence"],
                                                     "comparison",("total_rows",audit["calls"]))
        else:
            result["comparison"] = "unreported"
        w = o["workers"]
        if w is not None:
            result["worker_calls"] = w["count"]
            result["worker"] = _matching_detail(query_worker_activity(runtime,rid),rid,o["sequence"],
                                                 "activity",("count",w["count"]))
        else:
            result["worker"] = "unreported"
    q = query_quality(runtime,rid)
    if q is None or q["run_id"] != rid:
        result["quality"] = "unavailable"
    elif q["status"] != "reported":
        result["quality"] = q["status"]
    else:
        result["quality_sequence"] = q["sequence"]
        result["quality"] = q["quality"]["status"]
        if q["quality"]["counts"] is not None:
            result["quality_events"] = q["quality"]["counts"]["events"]
    return result


def collect(runtime, run_ids, *, samples=6, interval=5):
    """Fixed bounded samples. No global Run selection or secret link retrieval."""
    if sys.platform != "linux":
        raise ValueError("Linux only")
    if (not 1<=len(run_ids)<=MAX_RUNS or len(set(run_ids))!=len(run_ids)
            or type(samples) is not int or not 2<=samples<=MAX_SAMPLES
            or type(interval) is not int or not 1<=interval<=10):
        raise ValueError("invalid bounded sampling request")
    ids=tuple(_id(rid) for rid in run_ids)
    runtime=Path(runtime)
    if not runtime.is_absolute():
        raise ValueError("absolute runtime directory required")
    started=time.monotonic()
    records=[]
    for i in range(samples):
        snap=query_service_snapshot(runtime)
        rows={row["run_id"]:row for row in snap["runs"]} if snap is not None else {}
        record={"sample":i+1,"elapsed_seconds":round(time.monotonic()-started,3),
                "service":"observed" if snap is not None else "unavailable",
                "runs":[_observe(runtime,rid,rows.get(rid)) for rid in ids]}
        if snap is None:
            for row in record["runs"]:
                row["state"]="service_unavailable"
        records.append(record)
        if i+1<samples:
            time.sleep(interval)
    summaries=[]
    for rid in ids:
        rows=[next(row for row in record["runs"] if row["run_id"]==rid) for record in records]
        observed=[row for row in rows if row["sequence"] is not None]
        running=[row for row in observed if row["state"]=="running"]
        # A gap or sequence regression prevents claiming continuous monitoring.
        regressions=sum(b["sequence"]<a["sequence"] or b["scheduled"]<a["scheduled"]
                        or b["completed"]<a["completed"] for a,b in zip(observed,observed[1:]))
        advances=sum(b["sequence"]>a["sequence"] for a,b in zip(running,running[1:]))
        summaries.append({"run_id":rid,"observed_samples":len(observed),
                          "unobserved_samples":samples-len(observed),
                          "running_samples":len(running),"heartbeat_advances":advances,
                          "counter_or_sequence_regressions":regressions,
                          "worker_matched_samples":sum(row["worker"]=="matched" for row in rows),
                          "comparison_matched_samples":sum(row["comparison"]=="matched" for row in rows),
                          "quality_observed_samples":sum(row["quality"]=="observed" for row in rows),
                          "terminal_observed":any(row["state"] in TERMINAL for row in observed)})
    return {"schema":1,"scope":"operator_read_only_central_observation",
            "duration_seconds":round(time.monotonic()-started,3),
            "sample_count":samples,"runs":summaries,"samples":records,
            "physical_throughput_verified":False,"sink_readback_verified":False,
            "browser_verified":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime_dir")
    parser.add_argument("--run-id",required=True,action="append")
    parser.add_argument("--samples",type=int,default=6)
    parser.add_argument("--interval",type=int,default=5)
    args=parser.parse_args(argv)
    try:
        result=collect(args.runtime_dir,args.run_id,samples=args.samples,interval=args.interval)
    except (ValueError,OSError,OverflowError):
        print(json.dumps({"schema":1,"status":"invalid_or_unavailable"}))
        return 2
    print(json.dumps(result,ensure_ascii=True,separators=(",",":"),allow_nan=False))
    # Exit 0 means observations collected, not production acceptance.
    return 0 if all(r["observed_samples"]>0 for r in result["runs"]) else 3


if __name__=="__main__":
    raise SystemExit(main())
