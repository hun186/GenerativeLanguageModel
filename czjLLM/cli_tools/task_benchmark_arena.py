"""Standalone CLI for the opt-in GLM Task Benchmark Arena."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys

from filelock import Timeout

from czjLLM.benchmark_arena import storage


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("prepare", "plan", "run", "status", "cancel", "export", "key"):
        command = commands.add_parser(name)
        command.add_argument("--run-dir", required=True)
        if name == "prepare":
            command.add_argument("--dataset", required=True)
            command.add_argument("--column", default="text")
            command.add_argument("--sheet")
            task = command.add_mutually_exclusive_group(required=True)
            task.add_argument("--task")
            task.add_argument("--task-yaml")
            command.add_argument("--model-spec", action="append", required=True)
            command.add_argument("--repetitions", type=int, default=1)
            command.add_argument("--seed", type=int, default=0)
            command.add_argument("--sample-size", type=int)
            command.add_argument("--max-output-tokens", type=int, default=512)
            command.add_argument("--cache-condition", choices=("unknown", "cold", "warm", "mixed"), default="unknown")
            command.add_argument("--hardware-label")
            command.add_argument("--lease-root")
            command.add_argument("--confirm-private", action="store_true", required=True)
        elif name == "run":
            command.add_argument("--confirm-run", action="store_true")
            command.add_argument("--allow-live-inference", action="store_true")
            command.add_argument("--lease-root")
        elif name == "export":
            command.add_argument("--output")
            command.add_argument("--blind", action="store_true")
            command.add_argument("--preview", action="store_true")
            command.add_argument("--confirm-private", action="store_true")
            command.add_argument("--first-case", type=int, default=1)
            command.add_argument("--case-count", type=int)
    return root


def dispatch(args):
    if args.command in {"prepare", "run", "plan"}:
        from czjLLM.benchmark_arena import execution
        if args.command == "prepare":
            return execution.prepare(args)
        if args.command == "run":
            return execution.run(args)
    if args.command == "export":
        from czjLLM.benchmark_arena.export import export
        return export(args)
    root = storage.private_directory(args.run_dir)
    with storage.connect(root, read_only=args.command != "cancel") as db:
        if args.command == "cancel":
            return {"cancel_requested": storage.driver_active(root) and storage.request_cancel(db)}
        if args.command == "status":
            current = storage.status(db)
            return {**current, "driver_active": storage.driver_active(root)}
        manifest = storage.read_manifest(db)
        if args.command == "key":
            return {"run_id": manifest["run_id"], "local_only": True,
                    "blind_key": {m["blind_id"]: m["alias"] for m in manifest["models"]}}
        return execution.plan(manifest)


def bind_checkout():
    """Resolve GLM's existing qualified catalogue import from this checkout."""
    root = Path(__file__).resolve().parents[2]
    name = "GenerativeLanguageModel"
    loaded = sys.modules.get(name)
    if loaded is not None:
        filename = getattr(loaded, "__file__", None)
        if not filename or Path(filename).resolve().parent != root:
            raise storage.ArenaError("A different GLM checkout is already loaded.")
        return
    spec = spec_from_file_location(name, root / "__init__.py", submodule_search_locations=[str(root)])
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


def main(argv=None):
    args = parser().parse_args(argv)
    # Importing the normal catalogue in this opt-in CLI must never trigger
    # startup catalog probes or fallback inference before explicit approval.
    os.environ["CZJLLM_MODEL_ENDPOINT_PROBES"] = "off"
    try:
        with open(os.devnull, "w", encoding="utf-8") as quiet:
            with redirect_stdout(quiet), redirect_stderr(quiet):
                if args.command in {"prepare", "run"}:
                    bind_checkout()
                output = dispatch(args)
        print(json.dumps(output, ensure_ascii=False, allow_nan=False))
        return 0
    except storage.ArenaError as exc:
        print(str(exc), file=sys.stderr)
    except Timeout:
        print("A benchmark process already owns this run.", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrupted. Resume preserves uncertain work.", file=sys.stderr)
        return 130
    except Exception as exc:
        # Importers and SDK errors may embed source text, URLs or credentials.
        print(f"Benchmark operation failed ({type(exc).__name__}).", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
