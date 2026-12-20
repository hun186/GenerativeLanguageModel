"""Provision or inspect a managed ES quality ledger without connecting to ES."""
import argparse
import json
import sys

from czjLLM.es_mode.quality_runtime_store import QualityRuntimeStore, read_ledger_key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger")
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--provision", action="store_true", help="create a new private local ledger")
    parser.add_argument("--history", help="exact anonymous destination from the status list")
    parser.add_argument("--before", type=int, help="continue history from next_before")
    args = parser.parse_args(argv)
    if (args.provision and args.history) or (args.before is not None and not args.history):
        parser.error("--history is required for --before and unavailable with --provision")
    try:
        store = QualityRuntimeStore(args.ledger, read_ledger_key(args.key_file), create=args.provision,
                                    read_only=not args.provision)
        result = store.history(args.history, before=args.before) if args.history else store.snapshot()
    except (ValueError, OSError):
        print("managed ES quality ledger unavailable", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
