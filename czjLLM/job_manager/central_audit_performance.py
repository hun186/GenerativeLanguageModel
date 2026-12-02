"""Bounded public aggregate performance projection, without new statistics."""
import math

from czjLLM.job_manager.monitoring_core import MAX_COUNT

METRICS = ("input_tokens", "output_tokens", "elapsed_seconds",
           "total_tok_per_s", "effective_tok_per_s_est",
           "stream_ttft_seconds", "stream_first_thinking_seconds",
           "stream_first_content_seconds")
CACHE_FIELDS = ("eligible_rows", "observed_rows", "observed_input_tokens", "observed_cached_tokens")
STREAM_FIELDS = ("observed_rows", "unreported_rows", "invalid_rows", "no_text_rows")
EFFECTIVE_FIELDS = ("effective_provider_rows", "effective_heuristic_rows")
FIELDS = ("metrics", "cache", "stream", "effective")
DIST_FIELDS = ("count", "p50", "p95", "max")


def _count(value, limit=MAX_COUNT):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError("invalid performance count")
    return value


def _tuple(value, length):
    if type(value) is not tuple or len(value) != length:
        raise ValueError("invalid performance tuple")
    return value


def _metric(value, calls):
    if value is None:
        return
    count, p50, p95, maximum = _tuple(value, 4)
    _count(count, calls)
    if not count:
        if any(v is not None for v in (p50, p95, maximum)):
            raise ValueError("empty distribution cannot carry quantiles")
        return
    for number in (p50, p95, maximum):
        if (type(number) not in (int, float) or not 0 <= number <= 1e100
                or (type(number) is int and number > MAX_COUNT)
                or not math.isfinite(number)):
            raise ValueError("invalid quantile")
    # Existing linear interpolation may differ by a few ULPs for equal
    # samples. Permit only rounding-sized inversions, never real disorder.
    def ordered(a, b):
        return a <= b or math.isclose(a, b, rel_tol=1e-15, abs_tol=0.0)
    if not ordered(p50, p95) or not ordered(p95, maximum) or not ordered(p50, maximum):
        raise ValueError("invalid quantile order")


def validate(value, calls):
    if value is None:
        return
    metrics, cache, stream, effective = _tuple(value, 4)
    for item in _tuple(metrics, len(METRICS)):
        _metric(item, calls)
    if cache is not None:
        eligible, observed, inp, cached = _tuple(cache, 4)
        if (_count(observed, calls) > _count(eligible, calls)
                or _count(cached) > _count(inp)
                or (observed == 0 and inp != 0) or (observed > 0 and inp < observed)):
            raise ValueError("invalid cache coverage")
    if stream is not None:
        observed, unreported, invalid, no_text = _tuple(stream, 4)
        for item in stream:
            _count(item, calls)
        if observed + unreported + invalid != calls or no_text > observed:
            raise ValueError("invalid stream coverage")
        for metric in metrics[5:]:
            if metric is not None and metric[0] > observed:
                raise ValueError("stream samples exceed observed rows")
        if metrics[5] is not None and metrics[5][0] != observed - no_text:
            raise ValueError("TTFT sample coverage mismatch")
    if effective is not None:
        provider, heuristic = _tuple(effective, 2)
        if _count(provider, calls) + _count(heuristic, calls) > calls:
            raise ValueError("invalid effective throughput coverage")
        if metrics[4] is not None and metrics[4][0] != provider + heuristic:
            raise ValueError("effective throughput coverage mismatch")


def public(value):
    metrics, cache, stream, effective = value
    def obj(vals, fields):
        return None if vals is None else dict(zip(fields, vals))
    return {"metrics": {key: obj(metric, DIST_FIELDS) for key, metric in zip(METRICS, metrics)},
            "cache": obj(cache, CACHE_FIELDS), "stream": obj(stream, STREAM_FIELDS),
            "effective": obj(effective, EFFECTIVE_FIELDS)}


def from_public(data):
    def unpack(obj, fields):
        if obj is None:
            return None
        if type(obj) is not dict or obj.keys() != set(fields):
            raise ValueError("invalid performance fields")
        return tuple(obj[k] for k in fields)
    if type(data) is not dict or data.keys() != set(FIELDS):
        raise ValueError("invalid performance fields")
    m = data["metrics"]
    if type(m) is not dict or m.keys() != set(METRICS):
        raise ValueError("invalid metrics fields")
    return (tuple(unpack(m[key], DIST_FIELDS) for key in METRICS),
            unpack(data["cache"], CACHE_FIELDS), unpack(data["stream"], STREAM_FIELDS),
            unpack(data["effective"], EFFECTIVE_FIELDS))


def project(view, calls):
    """Use the reader's computed distributions; invalid sections remain unknown."""
    if not isinstance(view, dict) or view.get("status") != "observed":
        return None
    def take(obj, fields):
        try:
            return tuple(obj[k] for k in fields)
        except (KeyError, TypeError):
            return None
    stream_view = view.get("stream_timing")
    m = view.get("metrics")
    sm = stream_view.get("metrics") if isinstance(stream_view, dict) else None
    metrics = []
    for key in METRICS:
        source = sm if key.startswith("stream_") else m
        item = take(source.get(key) if isinstance(source, dict) else None, DIST_FIELDS)
        try:
            _metric(item, calls)
            if item is not None and item[0]:
                count, p50, p95, maximum = item
                p50 = min(p50, maximum)
                p95 = min(max(p50, p95), maximum)
                item = (count, p50, p95, maximum)
        except ValueError:
            item = None
        metrics.append(item)
    metrics = tuple(metrics)
    cache = take(view.get("provider_cache"), CACHE_FIELDS)
    stream = take(stream_view, STREAM_FIELDS)
    effective = take(view, EFFECTIVE_FIELDS)
    if not isinstance(stream_view, dict) or stream_view.get("source") != "client_monotonic_completed_sse" or stream_view.get("scope") != "all_audit_calls" or stream_view.get("audit_rows") != calls:
        stream = None
        metrics = metrics[:5] + (None, None, None)
    for index, section in enumerate((cache, stream, effective)):
        parts = [metrics, None, None, None]
        parts[index + 1] = section
        try:
            validate(tuple(parts), calls)
        except ValueError:
            if index == 0:
                cache = None
            elif index == 1:
                stream = None
                metrics = metrics[:5] + (None, None, None)
            else:
                effective = None
                metrics = metrics[:4] + (None,) + metrics[5:]
    return metrics, cache, stream, effective
