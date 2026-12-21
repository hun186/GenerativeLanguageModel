"""Operator-requested diagnostics for exactly one model and one endpoint."""
import argparse
import getpass
import warnings

from czjLLM.model_configs.model_probe_utils import (
    log_model_probe,
    probe_model_endpoint,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Exact GLM base URL, including API prefix")
    parser.add_argument("--model", required=True, help="Exact provider model_name, not GLM preset alias")
    parser.add_argument("--ask-key", action="store_true", help="Read the bearer key without echo")
    parser.add_argument("--chat", action="store_true", help="Also send one synthetic one-token request")
    parser.add_argument("--timeout", type=float, default=30, help="Per-request I/O timeout in seconds")
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be greater than 0 and at most 300")
    key = None
    if args.ask_key:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = getpass.getpass("Bearer key: ")
            except (EOFError, getpass.GetPassWarning):
                parser.error("--ask-key requires a terminal with echo disabled")
    result = probe_model_endpoint(
        args.base_url, key, args.model, force_chat=args.chat, fallback_chat=False,
        catalog_timeout=args.timeout, chat_timeout=args.timeout,
    )
    log_model_probe(args.base_url, args.model, result)
    passed = (result.inference.reason == "completion_validated" if result.inference is not None
              else not args.chat and result.catalog.reason == "catalog_readable")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
