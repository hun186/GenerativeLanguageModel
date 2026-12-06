"""Compact bounded repair-analysis projection; only aggregate scalar evidence.

Array order is a frozen wire contract. Metric values use integer hundredths,
not floats, to bound serialized width. No individual case data leaves here.
"""
from czjLLM.utilities.json_repair_analysis import validate_repair_detail

CLASSES = ("JSON_REPAIR_SYNTAX_CANDIDATE", "JSON_REPAIR_TAIL_CANDIDATE",
           "JSON_REPAIR_CONTENT_EDIT", "JSON_REPAIR_LARGE_CHANGE",
           "JSON_REPAIR_COMPARISON_UNAVAILABLE")
ERRORS = ("UNTERMINATED_STRING", "EXPECTED_DELIMITER", "EXTRA_DATA",
          "INVALID_ESCAPE", "OTHER")
METRICS = ("literal_pct", "length_delta", "key_delta", "error_pos_pct")
RECENT_LIMIT = 50
MAX_EVENTS = 50000


def _require(ok):
    if not ok:
        raise ValueError("invalid repair analysis projection")


def _count(value, cap):
    _require(type(value) is int and 0 <= value <= cap)
    return value


def _vector(values, cap):
    _require(type(values) is list and len(values) == 5)
    return [_count(v, cap) for v in values]


def _distribution(values):
    if not values:
        return [0, None, None, None, None]
    values = sorted(values)
    def percentile(p):
        lo, fraction = divmod((len(values) - 1) * p, 100)
        hi = min(lo + 1, len(values) - 1)
        return values[lo] * 100 + (values[hi] - values[lo]) * fraction
    return [len(values), values[0] * 100, percentile(50),
            percentile(95), values[-1] * 100]


def validate_analysis(data, classified):
    _count(classified, MAX_EVENTS)
    _require(type(data) is dict and set(data) ==
             {"classes", "recent_classes", "recent_errors", "metrics"})
    classes = _vector(data["classes"], MAX_EVENTS)
    recent = _vector(data["recent_classes"], RECENT_LIMIT)
    errors = _vector(data["recent_errors"], RECENT_LIMIT)
    n = min(classified, RECENT_LIMIT)
    _require(sum(classes) == classified and sum(recent) == sum(errors) == n
             and all(x <= y for x, y in zip(recent, classes)))
    metrics = data["metrics"]
    _require(type(metrics) is dict and set(metrics) == set(METRICS))
    expected = (recent[0] + recent[2] + recent[3],
                n - recent[4], n - recent[4], n)
    for key, sample_count in zip(METRICS, expected):
        row = metrics[key]
        _require(type(row) is list and len(row) == 5)
        _require(_count(row[0], RECENT_LIMIT) == sample_count)
        if not sample_count:
            _require(all(v is None for v in row[1:]))
            continue
        bound = 10000 if key in ("literal_pct", "error_pos_pct") else 100000000
        lower = 0 if bound == 10000 else -bound
        _require(all(type(v) is int and lower <= v <= bound for v in row[1:])
                 and row[1:] == sorted(row[1:])
                 and row[1] % 100 == row[4] % 100 == 0
                 and (sample_count != 1 or len(set(row[1:])) == 1))


def project_analysis(stats):
    """Reuse the existing exact run counts and latest classified-success ring."""
    try:
        count = _count(stats["repair_analysis_count"], MAX_EVENTS)
        categories = stats["repair_analysis_categories"]
        recent = stats["repair_analysis_recent"]
        _require(type(categories) is dict and set(categories).issubset(CLASSES)
                 and type(recent) is list and len(recent) == min(count, RECENT_LIMIT))
        classes = [categories.get(key, 0) for key in CLASSES]
        recent_classes, errors = [0] * 5, [0] * 5
        samples = {key: [] for key in METRICS}
        for case in recent:
            _require(type(case) is dict)
            detail, code = case.get("detail"), case.get("code")
            _require(validate_repair_detail(detail) and code in CLASSES
                     and detail.get("repair_class") == code)
            i = CLASSES.index(code)
            recent_classes[i] += 1
            errors[ERRORS.index(detail["error_kind"])] += 1
            samples["error_pos_pct"].append(detail["error_pos_pct"])
            if i in (0, 2, 3):
                samples["literal_pct"].append(detail["same_literal_pct"])
            if i != 4:
                samples["length_delta"].append(detail["repaired_chars"] - detail["original_chars"])
                samples["key_delta"].append(detail["after_key_patterns"] - detail["before_key_patterns"])
        data = {"classes": classes, "recent_classes": recent_classes,
                "recent_errors": errors,
                "metrics": {key: _distribution(samples[key]) for key in METRICS}}
        validate_analysis(data, count)
        return data
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
