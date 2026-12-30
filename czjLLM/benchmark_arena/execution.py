"""Use GLM's named profiles, prompt renderer, Worker and SDK for Arena cells."""

from contextlib import contextmanager
from copy import deepcopy
import csv
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
from secrets import SystemRandom
import subprocess
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from czjLLM.prompt_pipeline.dispatch_parallelism import (
    attach_execution_budget, configured_endpoint_concurrency_limit, lease_execution_workers,
)
from czjLLM.prompt_pipeline.request_policy import request_policy, stream_response_enabled

from . import storage
from .privacy import protected_terms, unsafe_payload


_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:+/-]{0,119}$")
_SOURCE_FIELDS = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens",
                  "total_tokens": "total_tokens"}


def _revision():
    runner = Path(__file__).resolve().parents[2]
    try:
        reply = subprocess.run(["git", "-C", str(runner), "rev-parse", "HEAD"],
                               capture_output=True, text=True, check=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return reply if re.fullmatch(r"[a-f0-9]{40}", reply) else None


def load_profiles(names):
    from czjLLM.job_manager.job_config import modelSetting

    profiles, specs = [], []
    for name in names:
        if not _LABEL.fullmatch(name) or name not in modelSetting:
            raise storage.ArenaError("Select a registered GLM model_spec name.")
        configured = deepcopy(modelSetting[name])
        model_name = configured.get("model_name")
        if (not isinstance(model_name, str) or not _LABEL.fullmatch(model_name)
                or model_name.lower().startswith("mock") or configured.get("mock_llm_mode")):
            raise storage.ArenaError("Benchmark requires an explicit SDK model identity.")
        urls = configured.get("base_url")
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, (list, tuple)) or not urls:
            raise storage.ArenaError("Model requires at least one explicit HTTP endpoint.")
        for url in urls:
            if not isinstance(url, str):
                raise storage.ArenaError("Invalid model endpoint.")
            parsed = urlsplit(url)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment):
                raise storage.ArenaError("Use explicit HTTP endpoints without URL credentials.")
        context = configured.get("num_ctx")
        if type(context) is not int or not 1 <= context <= 10_000_000:
            raise storage.ArenaError("Each selected model_spec must declare num_ctx.")
        original_retries = configured.get("llm_max_retries")
        request_policy(configured)
        configured["base_url"] = list(urls)
        configured["llm_max_retries"] = 0
        read, _, effort = request_policy(configured)
        effective = {
            "context_tokens": context,
            "endpoint_cap": configured_endpoint_concurrency_limit(configured),
            "configured_sdk_retries": original_retries,
            "sdk_retries": 0,
            "read_timeout_seconds": read,
            "configured_round_timeout_seconds": configured.get("llm_round_timeout_sec"),
            "reasoning_effort": effort,
            "stream": stream_response_enabled(configured),
        }
        private_identity = [list(urls), model_name, effective, configured.get("no_think_suffix"),
                            "no_think_suffix" in configured]
        profiles.append({"alias": name, "model": model_name, "settings": effective,
                         "profile_digest": storage.digest(private_identity)})
        specs.append(configured)
    return profiles, specs


def _task(task, task_yaml):
    import yaml
    from czjLLM.job_manager.job_config import resolve_task_spec, taskSetting
    from czjLLM.job_manager.job_config import task_template_preview

    rubric = ["Factual consistency with the input", "Completeness", "Structure and evidence"]
    if task_yaml:
        options = yaml.safe_load(storage.bounded_input(task_yaml, limit=64 * 1024).decode("utf-8-sig"))
        if (not isinstance(options, dict) or set(options) - {"task", "prompt", "rubric"}
                or ("task" in options) == ("prompt" in options)):
            raise storage.ArenaError("Task YAML requires one task or prompt and an optional rubric.")
        task = options.get("task", options.get("prompt"))
        rubric = options.get("rubric", rubric)
        named = "task" in options
    else:
        named = True
    if not isinstance(task, str) or not task.strip() or len(task) > 24000:
        raise storage.ArenaError("Invalid task text.")
    if (not isinstance(rubric, list) or not 1 <= len(rubric) <= 16
            or any(not isinstance(v, str) or not v.strip() or len(v) > 500 for v in rubric)):
        raise storage.ArenaError("Rubric requires 1–16 short criteria.")
    if named and task not in taskSetting:
        raise storage.ArenaError("Select a registered GLM task or supply a YAML prompt.")
    if not named and task in taskSetting:
        raise storage.ArenaError("Use the YAML task field for registered tasks.")
    if named:
        _, spec = resolve_task_spec(task)
        if not isinstance(spec, dict) or not callable(spec.get("template")):
            raise storage.ArenaError("Selected registry task has no single-stage renderer.")
        # These built-in tasks depend on interactive classification/context.
        if task in {"CLASS EXT", "CLASS Diff EXT", "Risk Indicator Extraction"}:
            raise storage.ArenaError("Choose a self-contained task or a fixed YAML prompt.")
    preview = task_template_preview(task) if named else task
    return task, rubric, {"kind": "registered" if named else "prompt",
                          "name": task if named else None, "template_sha256": storage.digest(preview)}


def _lease_path(option):
    return storage.checked_path(option, file=False) if option else None


def prepare(args):
    from czjLLM.job_manager.job_config import LLMJobConfig
    from czjLLM.prompt_pipeline.prompt_generator import PromptGenerator

    names = args.model_spec
    if not 1 <= len(names) <= 12 or len(set(names)) != len(names):
        raise storage.ArenaError("Select 1–12 different model_spec names.")
    if not 1 <= args.repetitions <= 8 or not 1 <= args.max_output_tokens <= 8192:
        raise storage.ArenaError("Repetitions and output token budget are out of range.")
    cases = storage.snapshot(args.dataset, args.column, args.sheet, args.sample_size, args.seed)
    if len(cases) * len(names) * args.repetitions > storage.MAX_CELLS:
        raise storage.ArenaError("The run exceeds 2,000 cells.")
    profiles, specs = load_profiles(names)
    task, rubric, task_info = _task(args.task, args.task_yaml)
    if args.hardware_label is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,23}", args.hardware_label):
        raise storage.ArenaError("Hardware label must be a short anonymous code.")
    ctx = LLMJobConfig()
    ctx.task = task
    ctx.think_mode = True
    prompts = PromptGenerator(ctx)
    prompt_size = 0
    for case in cases:
        ctx.main_file_name = case["case_id"]
        case["prompt"] = prompts.build(case["input"])
        prompt_size += len(case["prompt"].encode("utf-8"))
        if prompt_size > 2 * storage.MAX_SOURCE_BYTES:
            raise storage.ArenaError("Rendered snapshot exceeds the prompt size limit.")
        case["prompt_sha256"] = storage.digest(case["prompt"])
    order = list(range(1, len(names) + 1))
    SystemRandom().shuffle(order)
    endpoints = {}
    for profile, number, spec in zip(profiles, order, specs):
        profile["blind_id"] = f"Model-{number:02d}"
        profile["endpoints"] = [
            endpoints.setdefault(url, f"endpoint-{uuid4().hex[:12]}")
            for url in spec["base_url"]
        ]
    lease = _lease_path(args.lease_root)
    blocked = unsafe_payload([cases, rubric, task, profiles], protected_terms(specs))
    manifest = {
        "schema_version": storage.VERSION, "run_id": uuid4().hex,
        "revision": _revision(), "python": platform.python_version(), "platform": platform.system(),
        "task": task_info, "worker_task": task, "rubric": rubric, "models": profiles,
        "cases": cases, "snapshot_export_blocked": blocked, "seed": args.seed,
        "sampling": "seeded_without_replacement" if args.sample_size is not None else "complete",
        "repetitions": args.repetitions, "workers": 1, "cache_condition": args.cache_condition,
        "hardware_label": args.hardware_label,
        "max_output_tokens": args.max_output_tokens,
        "lease_scope": storage.digest(str(lease)) if lease else None,
    }
    root = storage.private_directory(args.run_dir, create=True)
    storage.initialize(root, manifest)
    return plan(manifest)


def plan(manifest):
    return {"run_id": manifest["run_id"], "cases": len(manifest["cases"]),
            "model_specs": [entry["alias"] for entry in manifest["models"]],
            "repetitions": manifest["repetitions"], "concurrency": 1,
            "maximum_model_requests": len(manifest["cases"]) * len(manifest["models"]) * manifest["repetitions"],
            "estimated_cost": None, "snapshot_export_blocked": manifest["snapshot_export_blocked"]}


def _loopback(url):
    try:
        return ipaddress.ip_address(urlsplit(url).hostname).is_loopback
    except ValueError:
        return False


def _audit_metrics(audit_file, receipt):
    if not receipt.get("worker_call_id") or not audit_file.is_file():
        return {}
    with audit_file.open(encoding="utf-8", newline="") as handle:
        records = [row for row in csv.DictReader(handle)
                   if row["worker_call_id"] == receipt["worker_call_id"]]
    if len(records) != 1:
        return {}
    row = records[0]
    numbers = {}
    if row["token_usage_source"] == "llm_api_usage":
        for field, provider_key in _SOURCE_FIELDS.items():
            if provider_key in receipt.get("provider_usage_fields", ()):
                numbers[field] = int(row[field])
        if row.get("cached_input_token_source") == "provider_usage":
            numbers["cached_input_tokens"] = int(row["cached_input_tokens"])
    if row.get("stream_ttft_seconds"):
        numbers["ttft_seconds"] = float(row["stream_ttft_seconds"])
    return numbers


class _AdmissionCancellation:
    def __init__(self, db):
        self.db = db

    def is_set(self):
        return storage.cancel_requested(self.db)

    def wait(self, seconds):
        sleep(seconds)
        return self.is_set()


def _execute_cell(root, lease, manifest, case, row, spec, profile, budget_ctx, admission_cancel):
    from czjLLM.prompt_pipeline.pipeline_controller import PromptAPIPipeline
    from czjLLM.prompt_pipeline.prompt_generator import finalize_llm_user_content
    from czjLLM.prompt_pipeline.round_runner import _run_prompt_job
    from czjLLM.tokenizer_utils import TokenizerWrapper
    from czjLLM.utilities.json_transport import is_json_output_task

    start = monotonic()
    prompt = case["prompt"]
    rendered = finalize_llm_user_content(prompt, model_spec=spec)
    tokenizer = TokenizerWrapper(spec["model_name"], manifest["worker_task"],
                                 base_path=str(Path(__file__).resolve().parents[1] / "tokenizers"))
    if not Path(tokenizer.model_dir).is_dir():
        raise storage.ArenaError("The required local GLM tokenizer is missing.")
    token_estimate = tokenizer.count_tokens(rendered) + 128
    output_limit = manifest["max_output_tokens"]
    summary = {"input_slices": 1, "input_truncated": False, "estimated_prompt_tokens_with_reserve": token_estimate}
    if token_estimate + output_limit > profile["settings"]["context_tokens"]:
        return "unsupported", {**summary, "reason": "estimated_context_exceeded",
                               "end_to_end_seconds": monotonic() - start}

    audit_file = root / f"audit-{row['sequence']:05d}.csv"
    observation = {}
    job = PromptAPIPipeline(task=manifest["worker_task"], content=prompt, max_tokens=output_limit,
                            allow_to_retry=False, model_spec=spec, PGMSubDir=str(lease or root),
                            audit_run_id=manifest["run_id"], audit_path=str(audit_file),
                            benchmark_receipt=observation, endpoint_admission_cancel_event=admission_cancel)
    with lease_execution_workers(budget_ctx, 1):
        result = _run_prompt_job(job)
    failure = observation.get("failure_code")
    reason = observation.get("finish_reason")
    request = observation.get("request") or {}
    request_seconds = request.pop("request_seconds", None)
    if observation.get("admission_defer") and not request and not observation.get("worker_call_id"):
        return "pending", {**summary, "reason": observation["admission_defer"],
                           "end_to_end_seconds": monotonic() - start}
    if reason == "length":
        state = "truncated"
    elif reason in {"tool_calls", "function_call"}:
        state = "unsupported"
    elif failure in {"WORKER_LLM_TIMEOUT_EXCEPTION", "WORKER_LLM_CONNECTION_EXCEPTION"}:
        state = "uncertain"
    elif result["ok"] and observation.get("raw_output") is not None and request:
        state = "completed"
    else:
        state = "failed"
    try:
        metrics = _audit_metrics(audit_file, observation)
    except (OSError, KeyError, ValueError, csv.Error):
        metrics = {}
    if metrics.get("total_tokens") is not None and request_seconds:
        metrics["total_tokens_per_second"] = metrics["total_tokens"] / request_seconds
    warnings = []
    if state == "truncated":
        warnings.append("provider_output_limit")
    if state == "completed" and is_json_output_task(manifest["worker_task"]):
        try:
            json.loads(result["output"])
        except (ValueError, TypeError):
            warnings.append("processed_output_not_valid_json")
    if state == "completed" and not metrics:
        warnings.append("provider_metrics_unavailable")
    slot = observation.get("endpoint_slot")
    endpoint = profile["endpoints"][slot] if slot is not None else None
    return state, {**summary, "reason": failure or reason or ("no_usable_response" if state != "completed" else None),
                   "raw_output": observation.get("raw_output"), "processed_output": result["output"] or None,
                   "request": request or None, "request_seconds": request_seconds,
                   "end_to_end_seconds": monotonic() - start, "metrics": metrics,
                   "endpoint_id": endpoint, "warnings": warnings}


@contextmanager
def _isolated_cwd(root):
    previous = Path.cwd()
    os.chdir(root)
    try:
        yield
    finally:
        os.chdir(previous)


def run(args):
    if not args.confirm_run:
        raise storage.ArenaError("Preview the plan and explicitly pass --confirm-run.")
    root = storage.private_directory(args.run_dir)
    lease = _lease_path(args.lease_root)
    with storage.run_lock(root), storage.connect(root) as db:
        manifest = storage.read_manifest(db)
        profiles, specs = load_profiles([m["alias"] for m in manifest["models"]])
        if any(new["profile_digest"] != old["profile_digest"]
               for new, old in zip(profiles, manifest["models"])):
            raise storage.ArenaError("Selected model configuration changed. Prepare a new run.")
        if manifest["revision"] != _revision():
            raise storage.ArenaError("GLM revision changed. Resume with the original revision.")
        if manifest["lease_scope"] != (storage.digest(str(lease)) if lease else None):
            raise storage.ArenaError("Use the original run's lease scope.")
        if any(not _loopback(url) for spec in specs for url in spec["base_url"]):
            if not args.allow_live_inference:
                raise storage.ArenaError("Non-loopback inference requires explicit --allow-live-inference.")
            if lease is None:
                raise storage.ArenaError("Non-loopback inference requires the shared GLM --lease-root.")
        cases = {case["case_id"]: case for case in manifest["cases"]}
        budget_ctx = SimpleNamespace(execution_budget_capacity=1)
        attach_execution_budget(budget_ctx)
        forbidden = protected_terms(specs)
        deferred_models = set()
        admission_cancel = _AdmissionCancellation(db)
        storage.start(db)
        try:
            with _isolated_cwd(root):
                while row := storage.take(db, deferred_models):
                    slot = row["model_slot"]
                    label, result = _execute_cell(root, lease, manifest, cases[row["case_id"]], row,
                                                  specs[slot], manifest["models"][slot], budget_ctx, admission_cancel)
                    result["export_blocked"] = unsafe_payload(result, forbidden)
                    storage.settle(db, row, label, result)
                    if label == "pending":
                        deferred_models.add(slot)
        finally:
            storage.stop(db)
        return storage.status(db)
