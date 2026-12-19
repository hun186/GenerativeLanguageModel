"""Inspect one exact scope in an existing disposable v4 or v5 ledger."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from enum import Enum
import json
import sys

from czjLLM.es_mode.quality_retry_contract import RetryIdentity
from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger

_MAX_REQUEST_BYTES = 32_768


def load_query(stream):
    raw = stream.read(_MAX_REQUEST_BYTES + 1)
    if len(raw) > _MAX_REQUEST_BYTES:
        raise ValueError("quality status request too large")
    request = json.loads(raw)
    if not isinstance(request, dict) or set(request) - {"secret_hex", "identity", "attempt"}:
        raise ValueError("invalid quality status request")
    secret = bytes.fromhex(request["secret_hex"])
    identity = RetryIdentity(**request["identity"])
    attempt = request.get("attempt")
    if attempt is not None and (not isinstance(attempt, dict)
                                or set(attempt) != {"attempt_id", "claim_revision"}):
        raise ValueError("invalid quality attempt request")
    return secret, identity, attempt


def inspect(path, schema, secret, identity, attempt=None):
    ledger = DisposableQualityLedger(
        path, secret, read_only=True, receipt_history=True,
        accepted_receipt_history=True, send_reservation_history=True,
        manual_reset_audit=(schema == 5))
    if attempt is not None:
        return asdict(ledger.inspect_recovery(identity, **attempt))
    return asdict(ledger.inspect_status(identity))


def show_status(data):
    import tkinter as tk
    from tkinter import ttk

    labels = {
        "phase": "狀態", "revision": "修訂", "failed_repairs": "已失敗修復次數",
        "reset_generation": "解除次數", "last_failure_code": "最後品質失敗碼",
        "review_required": "待人工審查", "outstanding_attempt": "仍有未結算嘗試",
        "send_hold": "寫回保留", "observation": "寫回觀察",
    }
    try:
        root = tk.Tk()
    except tk.TclError:
        raise ValueError("quality status window unavailable") from None
    root.title("GLM 品質帳本狀態（唯讀）")
    frame = ttk.Frame(root, padding=16)
    frame.grid(sticky="nsew")
    for row, (key, value) in enumerate(data.items()):
        if isinstance(value, bool):
            value = "是" if value else "否"
        elif value is None:
            value = "—"
        elif isinstance(value, Enum):
            value = value.value
        ttk.Label(frame, text=labels[key]).grid(row=row, column=0, sticky="w", padx=(0, 16), pady=3)
        ttk.Label(frame, text=value).grid(row=row, column=1, sticky="w", pady=3)
    ttk.Button(frame, text="關閉", command=root.destroy).grid(row=len(data), column=1, sticky="e", pady=(12, 0))
    root.mainloop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", help="existing private SQLite file")
    parser.add_argument("--schema", type=int, choices=(4, 5), required=True)
    parser.add_argument("--gui", action="store_true", help="display one read-only snapshot in Tk")
    args = parser.parse_args(argv)
    try:
        data = inspect(args.ledger, args.schema, *load_query(sys.stdin.buffer))
        if args.gui:
            show_status(data)
        else:
            print(json.dumps(data, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, ImportError, RecursionError):
        print("quality ledger status unavailable", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
