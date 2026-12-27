"""Bounds for the in-memory table publication queue."""

DEFAULT_BATCH_ROWS = 25
DEFAULT_MAX_WAIT_SECONDS = 0.5


def table_writeback_limits(ctx):
    rows = getattr(ctx, "table_writeback_batch_rows", DEFAULT_BATCH_ROWS)
    wait = getattr(ctx, "table_writeback_max_wait_seconds", DEFAULT_MAX_WAIT_SECONDS)
    if type(rows) is not int or not 1 <= rows <= 100:
        raise ValueError("table_writeback_batch_rows must be an integer from 1 to 100")
    if type(wait) not in (int, float) or not 0.01 <= wait <= 5:
        raise ValueError("table_writeback_max_wait_seconds must be a number from 0.01 to 5")
    return rows, wait
