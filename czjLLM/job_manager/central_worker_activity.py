"""CENTRAL-04D6A: bounded visible-page worker activity, no raw identity."""
import json
import math
import re

from czjLLM.job_manager.central_diagnostics import _id, _count, _unique
from czjLLM.job_manager.document_progress import PAGE_SIZE, MAX_PAGE_ACTIVITY_CALLS
from czjLLM.job_manager.worker_dispatch_observation import MAX_CALLS_PER_ROW

MAX_PACKET = 16384
WRITE = b"worker-activity-update-v1:"
READ = b"worker-activity-v1:"
SCOPE = "visible_page_last_observed"
_ALIAS = re.compile(r"[0-9a-f]{20}", re.ASCII)
_FIELDS = {"scope","count","omitted","running_rows_without_observations","calls"}
_CALL_FIELDS = ("row_alias","model_alias","endpoint_alias","status","stream_event",
                "chunks","thinking_seen","content_seen","observation_age_seconds",
                "stream_elapsed_seconds","last_chunk_gap_seconds")


def _alias(value, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not str or _ALIAS.fullmatch(value) is None:
        raise ValueError("invalid anonymous worker identity")


def _seconds(value, maximum):
    if value is not None and (type(value) not in (int,float)
            or not 0 <= value <= maximum or not math.isfinite(value)):
        raise ValueError("invalid worker timing")


def validate(data):
    if type(data) is not dict or data.keys() != _FIELDS or data["scope"] != SCOPE:
        raise ValueError("invalid worker activity fields")
    count, omitted, missing = (_count(data[k]) for k in
        ("count","omitted","running_rows_without_observations"))
    calls = data["calls"]
    if (type(calls) is not list or len(calls) > MAX_PAGE_ACTIVITY_CALLS
            or missing > PAGE_SIZE or count > (PAGE_SIZE - missing) * MAX_CALLS_PER_ROW
            or count != len(calls) + omitted
            or len(calls) != min(count, MAX_PAGE_ACTIVITY_CALLS)):
        raise ValueError("invalid worker activity coverage")
    rows = {}
    for call in calls:
        if type(call) is not dict or call.keys() != set(_CALL_FIELDS):
            raise ValueError("invalid worker call fields")
        _alias(call["row_alias"])
        _alias(call["model_alias"])
        _alias(call["endpoint_alias"], nullable=True)
        row = call["row_alias"]
        rows[row] = rows.get(row,0) + 1
        state, event = call["status"], call["stream_event"]
        chunks, thinking, content = call["chunks"], call["thinking_seen"], call["content_seen"]
        age, elapsed, gap = (call[k] for k in ("observation_age_seconds",
                    "stream_elapsed_seconds","last_chunk_gap_seconds"))
        if state not in ("assigned","calling"):
            raise ValueError("invalid worker state")
        _seconds(age,1e9)
        _seconds(elapsed,2e9)
        _seconds(gap,2e9)
        if event is None:
            if any(v is not None for v in (chunks,thinking,content,elapsed,gap)):
                raise ValueError("unreported stream cannot carry activity")
        else:
            if (state != "calling" or event not in ("started","received","assembled","failed")
                    or type(chunks) is not int or not 0 <= chunks <= 65536
                    or type(thinking) is not bool or type(content) is not bool
                    or (chunks == 0 and (thinking or content))
                    or (event == "started" and chunks != 0)
                    or (event == "received" and chunks == 0)):
                raise ValueError("invalid stream activity")
            if event in ("assembled","failed") and any(v is not None for v in (age,elapsed,gap)):
                raise ValueError("terminal stream cannot extrapolate timing")
        if state == "assigned" and age is not None:
            raise ValueError("assigned state has no call clock")
        if (elapsed is not None and (age is None or elapsed < age)
                or gap is not None and (elapsed is None or age is None or not age <= gap <= elapsed or chunks == 0)
                or elapsed is not None and chunks and gap is None):
            raise ValueError("inconsistent worker clock")
    if len(rows) + missing > PAGE_SIZE or any(n > MAX_CALLS_PER_ROW for n in rows.values()):
        raise ValueError("invalid visible row coverage")


def project(view):
    """Use only the opt-in central projection, never parse display strings."""
    if type(view) is not dict or view.get("status") != "observed":
        return None
    try:
        workers = view["workers"]
        if workers["status"] != "observed" or workers["scope"] != SCOPE:
            return None
        source = workers["calls"]
        if type(source) is not list or len(source) > MAX_PAGE_ACTIVITY_CALLS:
            return None
        data = {k:workers[k] for k in _FIELDS if k != "calls"}
        data["calls"] = [{k:call[k] for k in _CALL_FIELDS} for call in source]
        validate(data)
        visible = _count(view["matching"]) - _count(view["omitted"])
        if not 0 <= visible <= PAGE_SIZE:
            return None
        aliases = {r["alias"] for r in view["rows"]}
        if (len(aliases) != visible or len(view["rows"]) != visible
                or data["count"] > (visible - data["running_rows_without_observations"]) * MAX_CALLS_PER_ROW
                or any(call["row_alias"] not in aliases for call in data["calls"])
                or len({call["row_alias"] for call in data["calls"]})
                   + data["running_rows_without_observations"] > visible):
            return None
        return data
    except (KeyError,TypeError,ValueError,OverflowError):
        return None


def _encode(data,prefix=b""):
    packet = prefix + json.dumps(data,ensure_ascii=True,allow_nan=False,
                                separators=(",",":"),sort_keys=True).encode("ascii")
    if len(packet)>MAX_PACKET:
        raise ValueError("worker packet exceeds budget")
    return packet


def _decode(packet,prefix=b""):
    if type(packet) is not bytes or not 0<len(packet)<=MAX_PACKET or not packet.startswith(prefix):
        raise ValueError("invalid worker packet")
    return json.loads(packet[len(prefix):].decode("utf-8"),object_pairs_hook=_unique)


def _schema(data,keys):
    if type(data) is not dict or data.keys()!=set(keys) or type(data["schema"]) is not int or data["schema"]!=1:
        raise ValueError("invalid worker envelope")


def encode_update(run_id,generation,sequence,data):
    validate(data)
    return _encode({"schema":1,"run_id":_id(run_id),"generation":_id(generation),
                    "sequence":_count(sequence),"activity":data},WRITE)


def decode_update(packet):
    try:
        data=_decode(packet,WRITE)
        _schema(data,("schema","run_id","generation","sequence","activity"))
        validate(data["activity"])
        return _id(data["run_id"]),_id(data["generation"]),_count(data["sequence"]),data["activity"]
    except (ValueError,TypeError,OverflowError,RecursionError):
        raise ValueError("invalid worker update") from None


def encode_read(run_id):
    return READ+_id(run_id).encode("ascii")


def decode_read(packet):
    if type(packet) is not bytes or not packet.startswith(READ):
        raise ValueError("invalid worker query")
    return _id(packet[len(READ):].decode("ascii"))


def _validate_reply(data,run_id):
    _schema(data,("schema","run_id","status","sequence","activity"))
    if _id(data["run_id"])!=_id(run_id):
        raise ValueError("wrong worker identity")
    if data["status"]=="reported":
        _count(data["sequence"])
        validate(data["activity"])
    elif data["status"] in ("not_observed","unreported","stale","terminal","lost_contact"):
        if data["sequence"] is not None or data["activity"] is not None:
            raise ValueError("unknown activity cannot carry data")
    else:
        raise ValueError("invalid worker reply status")


def encode_reply(data):
    _validate_reply(data,data["run_id"])
    return _encode(data)


def decode_reply(packet,run_id):
    try:
        data=_decode(packet)
        _validate_reply(data,run_id)
        return data
    except (ValueError,TypeError,OverflowError,RecursionError):
        return None
