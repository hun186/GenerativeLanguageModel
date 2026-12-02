"""CENTRAL-04D4B1: bounded anonymous complete Audit comparison codec.

Pure projection/validation only. Registry and IPC integration follow separately.
"""
import json
import re

from czjLLM.job_manager.central_diagnostics import _id, _count, _unique, AUDIT_MAX_ROWS
from czjLLM.job_manager.central_audit_performance import _metric, DIST_FIELDS, CACHE_FIELDS

MAX_COMPARISON_PACKET = 32 * 1024
MAX_GROUPS = 32
WRITE = b"comparison-update-v1:"
READ = b"comparison-v1:"
GROUP_METRICS = ("slice_time", "total_tok_per_s", "effective_tok_per_s_est", "ttft", "first_content")
_ALIAS = re.compile(r"[0-9a-f]{24}", re.ASCII)
_CONTEXT = {"unknown", "response", "ollama_api_ps", "model_spec"}
_HEAD = {"scope", "status", "total_rows", "unidentified_rows", "omitted_rows",
         "grouped_rows", "groups", "group_limit", "aliases"}
_GROUP = {"model_alias", "endpoint_alias", "context_limit_tokens", "context_limit_source",
          "calls", "failures", "effective_provider_rows", "effective_heuristic_rows",
          "provider_cache", *GROUP_METRICS}


def _row_count(value, limit):
    if _count(value) > limit:
        raise ValueError("comparison row count exceeds total")
    return value


def _alias(value):
    if type(value) is not str or _ALIAS.fullmatch(value) is None:
        raise ValueError("invalid anonymous group alias")
    return value


def _fields(obj, keys):
    if type(obj) is not dict or obj.keys() != set(keys):
        raise ValueError("invalid comparison fields")


def _dist(obj, calls):
    if obj is None:
        return
    _fields(obj, DIST_FIELDS)
    _metric(tuple(obj[k] for k in DIST_FIELDS), calls)


def _cache(obj, calls):
    if obj is None:
        return
    _fields(obj, CACHE_FIELDS)
    eligible, observed, inp, cached = (obj[k] for k in CACHE_FIELDS)
    if (_row_count(observed, calls) > _row_count(eligible, calls)
            or _count(cached) > _count(inp)
            or (observed == 0 and inp != 0) or (observed > 0 and inp < observed)):
        raise ValueError("invalid comparison cache")


def validate(data):
    _fields(data, _HEAD)
    if (data["scope"] != "current_audit_observed_groups"
            or data["aliases"] != "ephemeral_per_scan_generation"
            or type(data["group_limit"]) is not int or data["group_limit"] != MAX_GROUPS
            or type(data["groups"]) is not list or len(data["groups"]) > MAX_GROUPS):
        raise ValueError("invalid comparison scope")
    total = _row_count(data["total_rows"], AUDIT_MAX_ROWS)
    unidentified, omitted, grouped = (_row_count(data[k], total)
        for k in ("unidentified_rows", "omitted_rows", "grouped_rows"))
    if (unidentified + omitted + grouped != total
            or data["status"] != ("limited" if omitted else "observed")
            or (omitted and len(data["groups"]) != MAX_GROUPS)):
        raise ValueError("invalid comparison coverage")
    seen = set()
    counted = 0
    for group in data["groups"]:
        _fields(group, _GROUP)
        source, context = group["context_limit_source"], group["context_limit_tokens"]
        if (type(source) is not str or source not in _CONTEXT
                or (source == "unknown") != (context is None)
                or (context is not None and _count(context) == 0)):
            raise ValueError("invalid comparison context")
        key = (_alias(group["model_alias"]), _alias(group["endpoint_alias"]), context, source)
        if key in seen:
            raise ValueError("duplicate comparison group")
        seen.add(key)
        calls = _row_count(group["calls"], total)
        if not calls:
            raise ValueError("empty comparison group")
        counted += calls
        _row_count(group["failures"], calls)
        provider = _row_count(group["effective_provider_rows"], calls)
        heuristic = _row_count(group["effective_heuristic_rows"], calls)
        if provider + heuristic > calls:
            raise ValueError("invalid effective coverage")
        for metric in GROUP_METRICS:
            _dist(group[metric], calls)
        eff = group["effective_tok_per_s_est"]
        if eff is not None and eff["count"] != provider + heuristic:
            raise ValueError("invalid effective sample count")
        _cache(group["provider_cache"], calls)
    if counted != grouped:
        raise ValueError("comparison group counts mismatch")


def project(view):
    """Reuse verified scan groups; drop invalid numeric metrics, not group rows."""
    if type(view) is not dict or view.get("status") != "observed":
        return None
    try:
        source = view["comparison"]
        if type(source["groups"]) is not list or len(source["groups"]) > MAX_GROUPS:
            return None
        data = {k: source[k] for k in _HEAD if k != "groups"}
        rows = []
        for row in source["groups"]:
            group = {k: row[k] for k in _GROUP if k not in (*GROUP_METRICS, "provider_cache")}
            for metric in GROUP_METRICS:
                try:
                    raw = row[metric]
                    dist = {k: raw[k] for k in DIST_FIELDS}
                    _dist(dist, row["calls"])
                    if dist["count"]:
                        dist["p50"] = min(dist["p50"], dist["max"])
                        dist["p95"] = min(max(dist["p50"], dist["p95"]), dist["max"])
                    group[metric] = dist
                except (KeyError, ValueError, TypeError, OverflowError):
                    group[metric] = None
            try:
                cache = {k: row["provider_cache"][k] for k in CACHE_FIELDS}
                _cache(cache, row["calls"])
                group["provider_cache"] = cache
            except (KeyError, ValueError, TypeError, OverflowError):
                group["provider_cache"] = None
            rows.append(group)
        data["groups"] = rows
        validate(data)
        if data["total_rows"] != view["calls"]:
            return None
        failed = sum(g["failures"] for g in rows)
        if not failed <= _row_count(view["failures"], data["total_rows"]) <= failed + data["unidentified_rows"] + data["omitted_rows"]:
            return None
        return data
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def _encode(data, prefix=b""):
    packet = prefix + json.dumps(data, ensure_ascii=True, allow_nan=False,
                                  separators=(",", ":")).encode("ascii")
    if len(packet) > MAX_COMPARISON_PACKET:
        raise ValueError("comparison exceeds packet budget")
    return packet


def _decode(packet, prefix=b""):
    if (type(packet) is not bytes or not 0 < len(packet) <= MAX_COMPARISON_PACKET
            or not packet.startswith(prefix)):
        raise ValueError("invalid comparison packet")
    return json.loads(packet[len(prefix):].decode("utf-8"), object_pairs_hook=_unique)


def encode_update(run_id, generation, sequence, comparison):
    validate(comparison)
    return _encode({"schema":1, "run_id":_id(run_id), "generation":_id(generation),
                    "sequence":_count(sequence), "comparison":comparison}, WRITE)


def decode_update(packet):
    try:
        data = _decode(packet, WRITE)
        _fields(data, {"schema","run_id","generation","sequence","comparison"})
        if type(data["schema"]) is not int or data["schema"] != 1:
            raise ValueError("invalid comparison schema")
        validate(data["comparison"])
        return (_id(data["run_id"]), _id(data["generation"]), _count(data["sequence"]),
                data["comparison"])
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("invalid comparison update") from None


def encode_read(run_id):
    return READ + _id(run_id).encode("ascii")


def decode_read(packet):
    if type(packet) is not bytes or not packet.startswith(READ):
        raise ValueError("invalid comparison read")
    return _id(packet[len(READ):].decode("ascii"))


def _validate_reply(data, run_id):
    _fields(data, {"schema","run_id","status","sequence","comparison"})
    if type(data["schema"]) is not int or data["schema"] != 1 or _id(data["run_id"]) != _id(run_id):
        raise ValueError("invalid comparison reply identity")
    if data["status"] == "reported":
        _count(data["sequence"])
        validate(data["comparison"])
    elif data["status"] in ("not_observed","unreported","stale","terminal","lost_contact"):
        if data["sequence"] is not None or data["comparison"] is not None:
            raise ValueError("unknown comparison cannot carry data")
    else:
        raise ValueError("invalid comparison status")


def encode_reply(data):
    _validate_reply(data, data["run_id"])
    return _encode(data)


def decode_reply(packet, run_id):
    try:
        data = _decode(packet)
        _validate_reply(data, run_id)
        return data
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None
