"""Bounded read-only history page contract, no service or HTTP activation.

Trusted disposable stores only; synchronous offline access must not be
called directly on an existing live dashboard request thread.
"""
import json

from .central_run_registry import DEFAULT_MAX_RUNS, _identifier
from .central_history_path import read_offline_history_page_v2
from .central_terminal_history import decode_terminal_history
from .central_history_metrics import aggregate_history_metrics, decode_history_metrics

MAX_HISTORY_VIEW_BYTES = 128 * 1024


def project_history_page(page, *, after=None):
    """One selected keyset page, not an all-history or chronological view.

    None is unavailable/invalid, distinct from a validated empty page.
    A full page provides a continuation cursor, not proof of another row.
    """
    try:
        if after is not None:
            _identifier(after)
        if (type(page) is not dict
                or set(page) != {"store_version", "terminal_packet", "metric_packets"}
                or type(page["store_version"]) is not int
                or page["store_version"] not in (1, 2)
                or type(page["metric_packets"]) not in (list, tuple)
                or len(page["metric_packets"]) > DEFAULT_MAX_RUNS
                or (page["store_version"] == 1 and page["metric_packets"])):
            return None
        terminal = decode_terminal_history(page["terminal_packet"])
        if terminal is None:
            return None
        rows = terminal["records"]
        if after is not None and any(row["run_id"] <= after for row in rows):
            return None
        aggregate = aggregate_history_metrics(page["terminal_packet"], page["metric_packets"])
        if aggregate is None:
            return None
        # Bounded public coverage per run, not raw metric packets, aliases,
        # timing provenance, final sink verification or pooled quantiles.
        observed = {}
        for packet in page["metric_packets"]:
            metric = decode_history_metrics(packet)
            if metric is None:
                return None
            observed[metric["run_id"]] = metric
        records = []
        for row in rows:
            metric = observed.get(row["run_id"])
            audit = None if metric is None else metric["audit"]
            records.append({**row,
                "metric_record_present": metric is not None,
                "quality_observed": metric is not None and metric["quality"] is not None,
                "audit_observed": audit is not None,
                "performance_observed": audit is not None and audit["performance"] is not None})
        result = {"schema": 1, "scope": "selected_terminal_page",
                  "store_version": page["store_version"], "after": after,
                  "next_after": rows[-1]["run_id"] if len(rows) == DEFAULT_MAX_RUNS else None,
                  "records": records, "aggregate": aggregate}
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False,
                             sort_keys=True, separators=(",", ":")).encode("ascii")
        if len(payload) > MAX_HISTORY_VIEW_BYTES:
            return None
        return result
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


def read_offline_history_view(directory, *, after=None):
    """Read one existing private store page; no write, retry, or creation."""
    if after is not None:
        try:
            _identifier(after)
        except ValueError:
            return None
    return project_history_page(read_offline_history_page_v2(directory, after=after),
                                after=after)
