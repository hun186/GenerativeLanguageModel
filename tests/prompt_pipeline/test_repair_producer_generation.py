"""Disposable actual scheduler/generator path; tokenizer and model are offline fixtures."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from czjLLM.es_mode.adapters.elasticsearch_adapter import ElasticsearchAdapter
from czjLLM.es_mode.quality_retry_contract import RetryIdentity
from czjLLM.es_mode.quality_retry_manual_approval import ManualResetApproval, ResetReason
from czjLLM.es_mode.quality_retry_slice_evidence import RepairEvidenceScope
from czjLLM.es_mode.quality_retry_source_observation import SourceObservation, SourceInputObservation
from czjLLM.prompt_pipeline import prompt_generator as gen
from czjLLM.prompt_pipeline.repair_generation import RepairGenerationCapture, RepairGenerationUnavailable
from czjLLM.prompt_pipeline.runtime_support.load_meter import ItemsRegistry
from czjLLM.reduction.persisted_freshness import bind_persisted_execution_fingerprint
from czjLLM.sql_mode.runtime import scheduler


def fixture_source(text):
    digest = hashlib.sha256(json.dumps(["es-input-v1", [("body", text)]],
        ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    return SourceInputObservation(SourceObservation("cluster", "index", "fixture", "doc"), digest)


def capture(text, task="fixture task", output_col="output", rule_version="v1", *, scope=None):
    source = fixture_source(text)
    scope = scope or RepairEvidenceScope(RetryIdentity(source.scoped_document_revision(),
        output_col, "a"*64, rule_version), str(uuid4()), 2)
    return RepairGenerationCapture(scope, source, input_col="body", expected_input=text, task=task)


def setup(tmp_path, monkeypatch, chunks):
    class Tokenizer:
        def __init__(self, **kwargs): pass
        def tokenize(self, **kwargs): return {"ctxCut": chunks}
    monkeypatch.setattr(gen, "TokenizerWrapper", Tokenizer)
    monkeypatch.setattr(gen, "write_prompt_component_metrics", lambda *a, **k: None)
    monkeypatch.setattr(gen, "DirReplace",
                        lambda FilePath, SrcDir, DesDir: str(Path(DesDir)/Path(FilePath).name))
    monkeypatch.setattr(gen, "getPathFromFN", lambda p: str(Path(p).parent))
    monkeypatch.setattr(gen, "clean_path_end_chars", lambda p: p)
    monkeypatch.setattr(scheduler, "handle_single_input_file",
                        lambda path, ctx, **kw: gen.process_file_to_prompt(path, ctx))
    monkeypatch.setattr(scheduler, "get_combined_result_path", lambda *a: str(tmp_path/"out.txt"))
    monkeypatch.setattr(scheduler, "meter_update", lambda *a: None)
    monkeypatch.setattr(scheduler.faulthandler, "dump_traceback", lambda **kw: None)
    monkeypatch.setattr(scheduler, "safe_move", lambda *a: None)
    return SimpleNamespace(llm_source_dir=str(tmp_path/"src"),
        llm_source_finished_dir=str(tmp_path/"finished"), prompt_dir=str(tmp_path/"prompt"),
        mode="es", task="fixture task", model_spec_name="fixture", model_spec={},
        think_mode=True, max_tokens=1024, mock_llm_mode=False, stages=[],
        slice_timeout_sec=5, schedule_todo_wait_seconds=0.1,
        suppress_prompt_diagnostics=True)


def run(ctx, reg, text, evidence):
    return scheduler.schedule_one_row(ctx, reg, "unused", 1, "pk", text, repair_capture=evidence)


def test_real_generator_scheduler_registers_exact_fresh_slots(tmp_path, monkeypatch):
    ctx = setup(tmp_path, monkeypatch, ["first", "second"])
    reg = ItemsRegistry()
    evidence = capture("first\r\nsecond")
    assert run(ctx, reg, "first\r\nsecond", evidence) == 2
    item, = reg.list_items()
    for n in range(2):
        ticket = reg.reserve_repair_handoff(item, f"{n}.txt")
        raw = (Path(item)/"TODO"/f"{n}.txt").read_bytes()
        assert ticket.receipt.slot == n
        assert ticket.receipt.generation_id == evidence.generation_id
        assert ticket.receipt.raw_sha256 == hashlib.sha256(raw).hexdigest()
        assert ticket.receipt.prompt_text_sha256 == hashlib.sha256(
            raw.decode().replace("\r\n","\n").replace("\r","\n").encode()).hexdigest()
    with pytest.raises(RepairGenerationUnavailable):
        run(ctx, reg, "first\r\nsecond", evidence)


@pytest.mark.parametrize("chunks", [["one"," ","three"], [], ["x"]*257])
def test_bad_expected_slots_do_not_register(tmp_path, monkeypatch, chunks):
    ctx = setup(tmp_path, monkeypatch, chunks)
    reg = ItemsRegistry()
    assert run(ctx, reg, "body", capture("body")) == 0
    assert reg.list_items() == {}


def test_source_mismatch_refused_before_temp_creation(tmp_path, monkeypatch):
    ctx = setup(tmp_path, monkeypatch, ["one"])
    reg = ItemsRegistry()
    with pytest.raises(RepairGenerationUnavailable):
        run(ctx, reg, "changed", capture("body"))
    assert reg.list_items() == {}
    assert not (tmp_path/"src").exists()


def test_partial_generator_failure_does_not_register(tmp_path, monkeypatch):
    ctx = setup(tmp_path, monkeypatch, ["one", "two"])
    real = gen.PromptGenerator.build
    def fail(self, content):
        if content == "two":
            raise OSError("fixture failure")
        return real(self, content)
    monkeypatch.setattr(gen.PromptGenerator, "build", fail)
    reg = ItemsRegistry()
    assert run(ctx, reg, "body", capture("body")) == 0
    assert reg.list_items() == {}
    assert len(list((tmp_path/"prompt").rglob("0.txt"))) == 1


@pytest.mark.parametrize("kind", ["overwrite", "extra", "same_size"])
def test_stale_or_tampered_todo_rejected(tmp_path, monkeypatch, kind):
    ctx = setup(tmp_path, monkeypatch, ["one"])
    real = gen.process_file_to_prompt
    def handler(path, ctx, **kw):
        if kind == "overwrite":
            folder = Path(ctx.prompt_dir)/Path(path).stem/"TODO"
            folder.mkdir(parents=True)
            (folder/"0.txt").write_text("old", encoding="utf-8")
        real(path, ctx)
        folder = Path(ctx.prompt_dir)/Path(path).stem/"TODO"
        if kind == "extra":
            (folder/"extra.txt").write_text("stale", encoding="utf-8")
        elif kind == "same_size":
            p = folder/"0.txt"
            raw = p.read_bytes()
            p.write_bytes(bytes([raw[0]^1])+raw[1:])
    monkeypatch.setattr(scheduler, "handle_single_input_file", handler)
    reg = ItemsRegistry()
    assert run(ctx, reg, "body", capture("body")) == 0
    assert reg.list_items() == {}


def test_abandoned_timeout_cannot_publish_late_receipt(tmp_path, monkeypatch):
    ctx = setup(tmp_path, monkeypatch, ["one"])
    pending = []
    def timeout(fn, timeout_sec):
        pending.append(fn)
        return False, "timeout"
    monkeypatch.setattr(scheduler, "_run_with_timeout", timeout)
    reg = ItemsRegistry()
    evidence = capture("body")
    assert run(ctx, reg, "body", evidence) == 0
    with pytest.raises(RepairGenerationUnavailable):
        pending[0]()
    assert reg.list_items() == {}

# Direct Producer -> real filesystem Queue -> one-shot verified handoff.
# No Consumer or LLM dispatch is enabled by these fixtures.
from czjLLM.prompt_pipeline.runtime_support import prompt_queue as queue
from czjLLM.prompt_pipeline.runtime_support.queue_observation import verified_claim_observation
from czjLLM.prompt_pipeline.repair_generation import take_verified_repair_handoff


def generated_row(tmp_path, monkeypatch, *, task="fixture task", output_col="output",
                  rule_version="v1", scope=None):
    ctx = setup(tmp_path, monkeypatch, ["one", "two"])
    ctx.task = task
    reg = ItemsRegistry()
    evidence = capture("one\r\ntwo", task, output_col, rule_version, scope=scope)
    assert run(ctx, reg, "one\r\ntwo", evidence) == 2
    item, = reg.list_items()
    return reg, item, evidence


def claim_one(reg, item):
    ids = {}
    jobs = queue.pick_and_claim_next_prompts(
        [item], per_round_limit=1, claim_ids_out=ids,
        source_receipt_registry=reg, repair_receipt_registry=reg)
    return jobs, ids


def test_actual_producer_queue_verified_handoff(tmp_path, monkeypatch):
    reg, item, evidence = generated_row(tmp_path, monkeypatch)
    ids = {}
    jobs = queue.pick_and_claim_next_prompts([item], claim_ids_out=ids,
        source_receipt_registry=reg, repair_receipt_registry=reg)
    assert len(jobs) == len(ids) == 2
    claims = set()
    for path, root in jobs:
        claim = ids[path]
        assert root == item
        assert verified_claim_observation(path, claim) == claim
        assert take_verified_repair_handoff(reg, item, path, uuid4().hex) is None
        record = take_verified_repair_handoff(reg, item, path, claim)
        assert record.receipt.generation_id == evidence.generation_id
        assert record.receipt.basename == Path(path).name
        assert record.queue_claim_event_id == claim
        assert take_verified_repair_handoff(reg, item, path, claim) is None
        claims.add(claim)
    assert len(claims) == 2


def test_explicit_claim_map_required_before_move(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="explicit claim map"):
        queue.pick_and_claim_next_prompts([item], repair_receipt_registry=reg)
    assert (Path(item)/"TODO"/"0.txt").is_file()
    assert not (Path(item)/"RUNNING").exists()


@pytest.mark.parametrize("when", ["before_move", "after_move", "after_bind"])
def test_tampered_prompt_never_yields_repair_handoff(tmp_path, monkeypatch, when):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    def mutate(path):
        p = Path(path)
        info = p.stat()
        raw = p.read_bytes()
        p.write_bytes(bytes([raw[0]^1])+raw[1:])
        import os
        os.utime(p, ns=(info.st_atime_ns, info.st_mtime_ns))
    if when == "before_move":
        mutate(Path(item)/"TODO"/"0.txt")
    elif when == "after_move":
        real = queue.record_queue_transition
        def changed(path, *args, **kwargs):
            mutate(path)
            return real(path, *args, **kwargs)
        monkeypatch.setattr(queue, "record_queue_transition", changed)
    jobs, ids = claim_one(reg, item)
    assert len(jobs) == 1
    path, _ = jobs[0]
    if when == "after_bind":
        mutate(path)
    assert take_verified_repair_handoff(reg, item, path, ids[path]) is None


def test_claim_observation_failure_forfeits_fresh_receipt(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    monkeypatch.setattr(queue, "record_queue_transition", lambda *a, **k: False)
    jobs, ids = claim_one(reg, item)
    assert len(jobs) == 1 and ids == {}
    assert reg.reserve_repair_handoff(item, "0.txt") is None


def test_failed_move_retires_reservation(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    real = queue._claim_regular_source_no_clobber
    def fail_first(src, dst):
        return False if src.name == "0.txt" else real(src, dst)
    monkeypatch.setattr(queue, "_claim_regular_source_no_clobber", fail_first)
    jobs, _ = claim_one(reg, item)
    assert len(jobs) == 1 and Path(jobs[0][0]).name == "1.txt"
    monkeypatch.setattr(queue, "_claim_regular_source_no_clobber", real)
    jobs, ids = claim_one(reg, item)
    path, _ = jobs[0]
    assert Path(path).name == "0.txt"
    assert take_verified_repair_handoff(reg, item, path, ids[path]) is None


def test_same_bytes_requeue_cannot_restore_old_generation(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    jobs, ids = claim_one(reg, item)
    path, _ = jobs[0]
    old = ids[path]
    Path(path).rename(Path(item)/"TODO"/"0.txt")
    jobs, ids = claim_one(reg, item)
    new = ids[path]
    assert new != old
    # Old content-based Queue observation alone can still match.
    assert verified_claim_observation(path, old) == old
    assert take_verified_repair_handoff(reg, item, path, old) is None
    assert take_verified_repair_handoff(reg, item, path, new) is None


def test_reregister_between_move_and_bind_rejects_old_ticket(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    real = queue.record_queue_transition
    def replace_registration(*args, **kwargs):
        reg.add(item, "new-pk", "tmp", "out")
        return real(*args, **kwargs)
    monkeypatch.setattr(queue, "record_queue_transition", replace_registration)
    jobs, ids = claim_one(reg, item)
    path, _ = jobs[0]
    assert reg.get(item)["pk"] == "new-pk"
    assert take_verified_repair_handoff(reg, item, path, ids[path]) is None

# Exercise the real Worker proc + real CallLLMAPI with only the provider and
# endpoint selection substituted; actual Queue and Success filesystem remain.
from czjLLM.prompt_pipeline import llm_caller, pipeline_controller as pc
from contextlib import nullcontext
from types import SimpleNamespace


def actual_worker_fixture(tmp_path, monkeypatch, response_text="answer", finish_reason="stop",
                          fail=False, include_claim=True, wrong_content=False, row=None):
    if row is None:
        reg, item, _ = generated_row(tmp_path, monkeypatch)
    else:
        reg, item = row
    jobs, ids = claim_one(reg, item)
    path, _ = jobs[0]
    claim = ids[path]
    receipt = take_verified_repair_handoff(reg, item, path, claim)
    assert receipt is not None
    input_text = Path(path).read_text(encoding="utf-8")
    seen = []
    def create(**kwargs):
        seen.append(kwargs["messages"][1]["content"])
        if fail:
            raise OSError("offline fixture failure")
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5),
            choices=[SimpleNamespace(finish_reason=finish_reason,
                message=SimpleNamespace(content=response_text))])
    monkeypatch.setattr(llm_caller, "OpenAI",
        lambda **kwargs: SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(llm_caller, "_create_http_client", lambda: object())
    monkeypatch.setattr(pc, "select_idle_ollama_url", lambda *a, **k: "http://offline.invalid")
    monkeypatch.setattr(pc, "maintain_url_load_lease", lambda *a, **k: nullcontext())
    monkeypatch.setattr(pc, "release_url_load", lambda *a, **k: None)
    w = pc.PromptAPIPipeline(task="fixture task", promptFile=path,
        content="different" if wrong_content else input_text,
        OutputSaveFN=str(Path(item)/"Success"/Path(path).name),
        removeFinPromptFile=False, allow_to_retry=False, max_tokens=1024,
        model_spec={"base_url":["http://offline.invalid"],
                    "model_name":"qwen3-fixture", "num_ctx":2048},
        PGMSubDir=str(tmp_path), queue_claim_event_id=claim,
        dispatch_item_dir=item, repair_claimed_slice=receipt if include_claim else None)
    return w, receipt, input_text, seen


def test_worker_actual_wrapper_and_success_observation(tmp_path, monkeypatch):
    w, receipt, original, seen = actual_worker_fixture(tmp_path, monkeypatch)
    result = w.proc()
    assert result["ok"]
    evidence = result["local_repair_evidence"]
    assert evidence.claim is receipt
    assert len(evidence.worker_call_id) == 32
    assert len(seen) == 1 and seen[0] != original and seen[0].endswith("/no_think")
    assert evidence.call.input_text_sha256 == hashlib.sha256(original.encode()).hexdigest()
    assert evidence.call.sent_text_sha256 == hashlib.sha256(seen[0].encode()).hexdigest()
    assert evidence.call.response_text_sha256 == hashlib.sha256(b"answer").hexdigest()
    assert evidence.result_file_sha256 == hashlib.sha256(Path(w.OutputSaveFN).read_bytes()).hexdigest()
    # Even if legacy Success is removed for this disposable fixture, the
    # same Worker object cannot reuse its consumed repair handoff.
    Path(w.OutputSaveFN).unlink()
    assert "local_repair_evidence" not in w.proc()


@pytest.mark.parametrize("case", ["missing", "wrong_input", "truncated", "transformed", "failure"])
def test_worker_incomplete_or_unbound_evidence_is_absent(tmp_path, monkeypatch, case):
    w, _, _, seen = actual_worker_fixture(tmp_path, monkeypatch,
        response_text="<think>hidden</think>answer" if case == "transformed" else "answer",
        finish_reason="length" if case == "truncated" else "stop",
        fail=case == "failure", include_claim=case != "missing",
        wrong_content=case == "wrong_input")
    result = w.proc()
    assert len(seen) == 1
    assert "local_repair_evidence" not in result


def test_worker_success_publish_failure_never_emits_repair_evidence(tmp_path, monkeypatch):
    w, _, _, seen = actual_worker_fixture(tmp_path, monkeypatch)
    def fail(*args, **kwargs):
        raise OSError("fixture publish failure")
    monkeypatch.setattr(pc, "publish_success_text_no_clobber", fail)
    result = w.proc()
    assert len(seen) == 1 and not result["ok"]
    assert "local_repair_evidence" not in result

# Actual round-runner envelope + original registered generation, before any
# Row Merger cleanup. No live Consumer or model endpoint is required.
from czjLLM.prompt_pipeline.round_runner import _run_prompt_job
from czjLLM.prompt_pipeline.repair_worker_evidence import (
    inspect_local_repair_document, LocalRepairDocumentUnavailable,
)
from czjLLM.es_mode.quality_retry_slice_evidence import SliceSetShape


def observed_document(tmp_path, monkeypatch, count=2):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    results = []
    for _ in range(count):
        worker, _, _, _ = actual_worker_fixture(tmp_path, monkeypatch, row=(reg, item))
        worker.removeFinPromptFile = True
        result = _run_prompt_job(worker)
        assert result["ok"] and "local_repair_evidence" in result["raw"]
        results.append(result)
    return reg, item, tuple(results)


def test_original_manifest_requires_both_actual_worker_results(tmp_path, monkeypatch):
    reg, item, results = observed_document(tmp_path, monkeypatch, count=1)
    observation = inspect_local_repair_document(reg, item, results)
    assert observation.shape is SliceSetShape.INCOMPLETE
    assert (observation.expected, observation.observed) == (2, 1)
    worker, _, _, _ = actual_worker_fixture(tmp_path, monkeypatch, row=(reg, item))
    worker.removeFinPromptFile = True
    second = _run_prompt_job(worker)
    complete = inspect_local_repair_document(reg, item, (second, *results))
    assert complete.shape is SliceSetShape.COMPLETE_SHAPE_ONLY
    assert (complete.expected, complete.observed) == (2, 2)
    assert inspect_local_repair_document(reg, item, ()).shape is SliceSetShape.INCOMPLETE


@pytest.mark.parametrize("fault", ["duplicate", "tamper", "extra_success", "requeue",
                                    "replace", "remove", "wrong_worker_path"])
def test_document_conflicting_or_retired_evidence_rejected(tmp_path, monkeypatch, fault):
    reg, item, results = observed_document(tmp_path, monkeypatch)
    if fault == "duplicate":
        results = (results[0], results[0])
    elif fault == "tamper":
        (Path(item)/"Success"/"0.txt").write_bytes(b"changed")
    elif fault == "extra_success":
        (Path(item)/"Success"/"extra.txt").write_bytes(b"extra")
    elif fault == "requeue":
        # Even an unsuccessful later reservation retires the earlier taken
        # association; no reconstruction from the unchanged Success file.
        assert reg.reserve_repair_handoff(item, "0.txt") is None
    elif fault == "replace":
        reg.add(item, "new", "tmp", "out")
    elif fault == "remove":
        reg.remove(item)
    else:
        results = (dict(results[0], prompt_file=str(Path(item)/"RUNNING"/"other.txt")),
                   results[1])
    with pytest.raises(LocalRepairDocumentUnavailable):
        inspect_local_repair_document(reg, item, results)

# Actual Windows live refill callback path with disposable generated row.
# The existing Consumer scheduler runs its real claims, Workers and Meter ACKs.
from czjLLM.prompt_pipeline.repair_worker_evidence import ConsumerRepairCapture
import threading


def _completed_consumer_capture(tmp_path, monkeypatch, *, response="answer", task="fixture task",
                                output_col="output", rule_version="v1", scope=None):
    reg, item, _ = generated_row(tmp_path, monkeypatch, task=task,
                                output_col=output_col, rule_version=rule_version, scope=scope)
    capture = ConsumerRepairCapture(reg, item)
    seen = []
    def create(**kwargs):
        seen.append(kwargs["messages"][1]["content"])
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5),
            choices=[SimpleNamespace(finish_reason="stop",
                message=SimpleNamespace(content=response))])
    monkeypatch.setattr(llm_caller, "OpenAI", lambda **kw: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(llm_caller, "_create_http_client", lambda: object())
    monkeypatch.setattr(pc, "select_idle_ollama_url", lambda *a, **k: "http://offline.invalid")
    monkeypatch.setattr(pc, "maintain_url_load_lease", lambda *a, **k: nullcontext())
    monkeypatch.setattr(pc, "release_url_load", lambda *a, **k: None)
    pk = str(reg.get(item)["pk"])
    meter = {"queue": {"pending": 2, "running": 0, "completed": 0},
             "rows": {pk: {"queue_pending": 2, "queue_running": 0, "done": 0, "total": 2}}}
    def meter_update(_, operation):
        operation(meter)
        return meter
    monkeypatch.setattr(pc, "meter_update", meter_update)
    ctx = SimpleNamespace(task=task, n_process=1, max_tokens=1024,
        model_spec={"base_url":["http://offline.invalid"], "model_name":"qwen3-fixture",
                    "num_ctx":2048}, PGMSubDir=str(tmp_path), removeFinPromptFile=True)
    ids = {}
    first = queue.pick_and_claim_next_prompts([item], per_round_limit=1, claim_ids_out=ids,
                                             repair_receipt_registry=capture)
    stats = pc._run_windows_live_slot_refill(ctx, reg, str(tmp_path/"meter.json"),
        threading.Event(), threading.Event(), first=first[0], first_claim_ids=ids,
        per_round_limit=2, repair_capture=capture)
    assert stats.claimed == stats.acknowledged == len(seen) == 2
    assert capture.observation.shape is SliceSetShape.COMPLETE_SHAPE_ONLY
    assert len(capture.completed_evidence) == 2
    assert capture._results == {} and capture._bytes == 0
    assert meter["queue"]["completed"] == 2
    return reg, item, capture


def test_consumer_live_refill_collects_actual_worker_receipts(tmp_path, monkeypatch):
    _completed_consumer_capture(tmp_path, monkeypatch)


def test_consumer_capture_missing_return_cannot_recover_from_success(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    capture = ConsumerRepairCapture(reg, item)
    ids = {}
    batch = queue.pick_and_claim_next_prompts([item], per_round_limit=1, claim_ids_out=ids,
                                             repair_receipt_registry=capture)
    path, _ = batch[0]
    assert capture.worker_kwargs(reg, item, path, ids[path])
    capture.observe_batch(batch, ())
    assert capture.observation is None
    assert capture.worker_kwargs(reg, item, path, ids[path]) == {}
    assert capture.completed_evidence == ()


def test_consumer_capture_ignores_unrelated_registered_row(tmp_path, monkeypatch):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    capture = ConsumerRepairCapture(reg, item)
    # Other row's evidence is not consumed by this single-row adapter.
    reg.add("other-item", "other", "temp", "out", repair_handoffs={"0.txt": object()})
    assert capture.reserve_repair_handoff("other-item", "0.txt") is None
    assert reg.reserve_repair_handoff("other-item", "0.txt") is not None
    assert capture.worker_kwargs(reg, "other-item", "path", uuid4().hex) == {}
    assert capture.observation.shape is SliceSetShape.INCOMPLETE

# POSIX coordinator entry, real legacy round runner (serial fixture provider).
# Do not emulate sys.platform or claim multiprocessing/real-provider acceptance.
import sys


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux Consumer batch entry")
@pytest.mark.parametrize("limit,drop_return", [(1, False), (2, False), (2, True)])
def test_linux_consumer_capture_before_meter_ack(tmp_path, monkeypatch, limit, drop_return):
    reg, item, _ = generated_row(tmp_path, monkeypatch)
    capture = ConsumerRepairCapture(reg, item)
    seen = []
    def create(**kwargs):
        seen.append(kwargs["messages"][1]["content"])
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5),
            choices=[SimpleNamespace(finish_reason="stop",
                message=SimpleNamespace(content="answer"))])
    monkeypatch.setattr(llm_caller, "OpenAI", lambda **kw: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(llm_caller, "_create_http_client", lambda: object())
    monkeypatch.setattr(pc, "select_idle_ollama_url", lambda *a, **k: "http://offline.invalid")
    monkeypatch.setattr(pc, "maintain_url_load_lease", lambda *a, **k: nullcontext())
    monkeypatch.setattr(pc, "release_url_load", lambda *a, **k: None)
    pk = str(reg.get(item)["pk"])
    meter = {"queue": {"pending": 2, "running": 0, "completed": 0},
             "rows": {pk: {"queue_pending": 2, "queue_running": 0, "done": 0, "total": 2}}}
    before_ack = []
    def meter_update(_, operation):
        old = meter["queue"]["completed"]
        observation = capture.observation
        operation(meter)
        new = meter["queue"]["completed"]
        if new > old:
            before_ack.append((new, None if observation is None else observation.shape,
                               0 if observation is None else observation.observed))
        return meter
    monkeypatch.setattr(pc, "meter_update", meter_update)
    monkeypatch.setattr(pc, "meter_read", lambda _: meter)
    if drop_return:
        real_round = pc._run_legacy_leaf_round
        def missing_return(ctx, jobs):
            results = real_round(ctx, jobs)
            return results[:-1]
        monkeypatch.setattr(pc, "_run_legacy_leaf_round", missing_return)
    real_pick = pc.pick_and_claim_next_prompts
    picks = []
    def bounded_pick(*args, **kwargs):
        picks.append(1)
        if len(picks) > 8:
            raise RuntimeError("fixture exceeded expected drain")
        return real_pick(*args, **kwargs)
    monkeypatch.setattr(pc, "pick_and_claim_next_prompts", bounded_pick)
    ctx = SimpleNamespace(task="fixture task", n_process=1, max_tokens=1024,
        model_spec={"base_url":["http://offline.invalid"], "model_name":"qwen3-fixture",
                    "num_ctx":2048}, PGMSubDir=str(tmp_path), removeFinPromptFile=True,
        _queue_claim_blocked_event=threading.Event())
    stop = threading.Event()
    stop.set()  # Drain existing work, then exit; no additional Producer.
    pc.llm_stream_consumer(ctx, reg, str(tmp_path/"meter.json"), stop,
                           threading.Event(), per_round_limit=limit, repair_capture=capture)
    assert not ctx._queue_claim_blocked_event.is_set()
    assert len(seen) == 2
    assert meter["queue"] == {"pending": 0, "running": 0, "completed": 2}
    assert meter["rows"][pk]["done"] == 2
    assert meter["consumer"]["alive"] is False
    assert {p.name for p in (Path(item)/"Success").iterdir()} == {"0.txt", "1.txt"}
    if drop_return:
        assert capture.observation is None and capture.completed_evidence == ()
        assert before_ack == [(2, None, 0)]
    else:
        assert capture.observation.shape is SliceSetShape.COMPLETE_SHAPE_ONLY
        assert len(capture.completed_evidence) == 2
        assert before_ack == ([(1, SliceSetShape.INCOMPLETE, 1),
                              (2, SliceSetShape.COMPLETE_SHAPE_ONLY, 2)] if limit == 1
                             else [(2, SliceSetShape.COMPLETE_SHAPE_ONLY, 2)])
    assert capture._results == {} and capture._bytes == 0


# Actual legacy combiner, using the actual Consumer/Worker fixture above.
from czjLLM.prompt_pipeline.repair_worker_evidence import RepairMergeCapture
from czjLLM.utilities import combine_utils


@pytest.mark.parametrize("fault", ["none", "tamper", "extra", "retired", "write_mismatch"])
def test_real_combiner_local_repair_evidence(tmp_path, monkeypatch, fault):
    reg, item, consumer = _completed_consumer_capture(tmp_path, monkeypatch)
    merge = RepairMergeCapture(consumer)
    ctx = SimpleNamespace(task="fixture task", prompt_dir=str(tmp_path/"prompt"),
        temp_txt_finished_dir=str(tmp_path/"combined"), PGMSubDir=str(tmp_path),
        debug=True, merge_slices=False)
    if fault == "tamper":
        (Path(item)/"Success"/"0.txt").write_text("different", encoding="utf-8")
    elif fault == "extra":
        (Path(item)/"Success"/"other.txt").write_text("extra", encoding="utf-8")
    elif fault == "retired":
        reg.reserve_repair_handoff(item, "0.txt")
    elif fault == "write_mismatch":
        real = combine_utils.safe_atomic_write_text
        def wrong(path, text, **kw):
            return real(path, "different", **kw)
        monkeypatch.setattr(combine_utils, "safe_atomic_write_text", wrong)
    if fault != "none":
        with pytest.raises(LocalRepairDocumentUnavailable):
            combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
        assert merge.evidence is None
        return
    out = combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    assert Path(out).read_text(encoding="utf-8") == "answer\nanswer\n"
    assert merge.evidence.result_sha256 == hashlib.sha256(Path(out).read_bytes()).hexdigest()
    assert tuple(e.claim.receipt.slot for e in merge.evidence.slices) == (0, 1)
    assert merge.evidence.scope == consumer.completed_evidence[0].claim.receipt.scope
    with pytest.raises(LocalRepairDocumentUnavailable):
        combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    assert merge.evidence is None


from czjLLM.es_mode.adapters.pending_policy import ElasticsearchPendingPolicyMixin
from czjLLM.es_mode.runtime.sinks.es_sink import ESSink
from czjLLM.es_mode.quality_candidate_observation import (
    CandidateOutcome, observe_candidate_rule_version,
)
from czjLLM.es_mode.quality_merged_candidate_observation import (
    MergedCandidateUnavailable, observe_merged_candidate,
)


@pytest.mark.parametrize("case", ["accepted", "profile_rejected", "required_rejected",
                                  "tamper", "rule_change", "wrong_output", "stage"])
def test_actual_merged_candidate_existing_quality_rules(tmp_path, monkeypatch, case):
    class Adapter(ElasticsearchPendingPolicyMixin):
        pass
    adapter = Adapter()
    adapter.es = object()  # No external service or write method exists.
    col = "multidim_event_json"
    adapter.cfg = {"src_index": "index", "tgt_index": "index", "output_col": col,
                   "rerun": {"enable": True,
                             "required_output_checks": ["article_title"]}}
    sink_ctx = SimpleNamespace(_es_adapter=adapter, output_profile="multidim_event")
    sink = ESSink(sink_ctx, adapter.es, "index", col)
    version = observe_candidate_rule_version(sink, adapter, col)
    payload = {"article_date_iso": None, "article_date_precision": "unknown",
               "article_title": "fixture title", "Event": [{
                   "event_id": "E1", "time_raw": "2026-01-01",
                   "time_iso": "2026-01-01", "time_precision": "day"}]}
    if case == "profile_rejected":
        payload.pop("Event")
    if case == "required_rejected":
        payload.pop("article_title")
    task = "fixture task to json format"
    reg, item, consumer = _completed_consumer_capture(
        tmp_path, monkeypatch, response=json.dumps(payload), task=task,
        output_col=col, rule_version=version)
    merge = RepairMergeCapture(consumer)
    ctx = SimpleNamespace(task=task, prompt_dir=str(tmp_path/"prompt"),
        temp_txt_finished_dir=str(tmp_path/"combined"), PGMSubDir=str(tmp_path),
        debug=True, merge_slices=False)
    out = combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    if case == "tamper":
        Path(out).write_text("{}", encoding="utf-8")
    if case == "rule_change":
        adapter.cfg["rerun"]["required_output_checks"] = ["Event.time_iso"]
    if case == "stage":
        sink_ctx.sql_writeback_source = "stage"
    if case in {"tamper", "rule_change", "wrong_output", "stage"}:
        with pytest.raises(MergedCandidateUnavailable):
            observe_merged_candidate(sink, adapter, merge,
                                     "wrong" if case == "wrong_output" else col)
    else:
        observed = observe_merged_candidate(sink, adapter, merge, col)
        assert observed.outcome is {
            "accepted": CandidateOutcome.STRUCTURALLY_ACCEPTED,
            "profile_rejected": CandidateOutcome.PROFILE_REJECTED,
            "required_rejected": CandidateOutcome.REQUIRED_OUTPUT_REJECTED,
        }[case]
        assert observed.result_sha256 == hashlib.sha256(Path(out).read_bytes()).hexdigest()
        assert observed.scope == merge.evidence.scope
    assert sink._buffer == []


def test_non_json_actual_merged_artifact_is_unavailable(tmp_path, monkeypatch):
    reg, item, consumer = _completed_consumer_capture(tmp_path, monkeypatch)
    merge = RepairMergeCapture(consumer)
    ctx = SimpleNamespace(task="fixture task", prompt_dir=str(tmp_path/"prompt"),
        temp_txt_finished_dir=str(tmp_path/"combined"), PGMSubDir=str(tmp_path),
        debug=True, merge_slices=False)
    combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    with pytest.raises(MergedCandidateUnavailable):
        observe_merged_candidate(SimpleNamespace(ctx=SimpleNamespace()), None, merge, "output")


@pytest.mark.parametrize("case", ["direct", "transport_changed", "unattested_hook"])
def test_json_worker_direct_parse_is_not_repair(tmp_path, monkeypatch, case):
    task = "fixture task to json format"
    reg, item, _ = generated_row(tmp_path, monkeypatch, task=task)
    raw = '{"value": 1}'
    response = ("<think>hidden</think>" + raw if case == "transport_changed" else raw)
    w, _, _, seen = actual_worker_fixture(tmp_path, monkeypatch, response_text=response,
                                         row=(reg, item))
    w.task = task
    w.allow_to_retry = True
    if case == "unattested_hook":
        monkeypatch.setattr(w, "handle_json_output", lambda value: ([], value))
    result = w.proc()
    assert result["ok"] and len(seen) == 1
    if case == "direct":
        assert result["local_repair_evidence"].result_file_sha256 == hashlib.sha256(raw.encode()).hexdigest()
    else:
        assert "local_repair_evidence" not in result

# Actual local Producer/Consumer/combiner and v2 SQLite CAS. Only source
# reobservation and execution fingerprint are substituted at their boundaries;
# no live ES, model, or production ledger is exercised.
from dataclasses import replace
from czjLLM.es_mode import quality_retry_budget_inspection as budget
from czjLLM.es_mode.quality_retry_contract import Phase, QualityResult, RetryPolicy
from czjLLM.es_mode.quality_retry_disposable_claim import (
    DisposableClaim, DisposableClaimUnavailable, claim_disposable_quality_repair,
    observe_disposable_initial_rejection,
)
from czjLLM.es_mode.quality_retry_sqlite_proof import DisposableQualityLedger
from czjLLM.es_mode.quality_merged_rejection_settlement import (
    MergedSettlementUnavailable, settle_disposable_merged_rejection,
)


@pytest.mark.parametrize("case", ["reject", "exhaust", "accepted", "tamper",
                                  "wrong_claim", "source_change", "fingerprint_change",
                                  "v1", "lost_ack"])
def test_actual_merged_rejection_disposable_sqlite(tmp_path, monkeypatch, case):
    class Adapter(ElasticsearchPendingPolicyMixin):
        pass
    adapter = Adapter()
    adapter.es = object()
    col = "multidim_event_json"
    adapter.cfg = {"src_index": "fixture", "tgt_index": "fixture", "output_col": col,
                   "rerun": {"enable": True, "required_output_checks": ["article_title"]}}
    sink = ESSink(SimpleNamespace(_es_adapter=adapter, output_profile="multidim_event"),
                  adapter.es, "fixture", col)
    version = observe_candidate_rule_version(sink, adapter, col)
    payload = {"article_date_iso": None, "article_date_precision": "unknown",
               "Event": [{"event_id": "E1", "time_raw": "2026-01-01",
                          "time_iso": "2026-01-01", "time_precision": "day"}]}
    if case == "accepted":
        payload["article_title"] = "fixture title"
    task = "fixture task to json format"
    reg, item, consumer = _completed_consumer_capture(
        tmp_path, monkeypatch, response=json.dumps(payload), task=task,
        output_col=col, rule_version=version)
    merge = RepairMergeCapture(consumer)
    ctx = SimpleNamespace(task=task, prompt_dir=str(tmp_path/"prompt"),
        temp_txt_finished_dir=str(tmp_path/"combined"), PGMSubDir=str(tmp_path),
        debug=True, merge_slices=False)
    out = combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    scope = merge.evidence.scope
    digest = hashlib.sha256(json.dumps(["es-input-v1", [("body", "one\r\ntwo")]],
        ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    source = SourceInputObservation(SourceObservation("cluster","index","fixture","doc"), digest)
    if case == "source_change":
        source = replace(source, input_sha256="b"*64)
    adapter.observe_quality_retry_inputs = lambda *a, **kw: source
    monkeypatch.setattr(budget, "reobserve_computed_es_execution_fingerprint",
                        lambda *a: "b"*64 if case == "fingerprint_change" else "a"*64)
    policy = RetryPolicy(enabled=True, max_failed_repairs=1 if case == "exhaust" else 2)
    secret = b"disposable-fixture-only" * 3
    path = tmp_path / "quality-ledger.db"
    history = case != "v1"
    store = DisposableQualityLedger(path, secret, create=True, receipt_history=history)
    store.transition(scope.identity, expected_revision=0, operation="observe_initial",
                     result=QualityResult.REJECTED, failure_code="PROFILE_REJECTED")
    state = store.transition(scope.identity, expected_revision=1, operation="claim",
                             policy=policy, verified_attempt_id=scope.attempt_id)
    claim = DisposableClaim(scope.identity, scope.attempt_id, state.revision, 0, policy)
    if case == "wrong_claim":
        claim = replace(claim, attempt_id=str(uuid4()))
    if case == "tamper":
        Path(out).write_text("{}", encoding="utf-8")
    def settle():
        return settle_disposable_merged_rejection(
            sink, adapter, store, policy, claim=claim, merge=merge,
            logical_id="doc", expected_input="one\r\ntwo",
            expected_stage_inputs={}, output_col=col)
    if case == "lost_ack":
        original = store.read_rejection_receipt
        def lost(*args, **kwargs):
            raise OSError("fixture lost acknowledgement")
        monkeypatch.setattr(store, "read_rejection_receipt", lost)
        with pytest.raises(MergedSettlementUnavailable):
            settle()
        monkeypatch.setattr(store, "read_rejection_receipt", original)
    elif case in {"reject", "exhaust"}:
        result = settle()
        assert result.failed_repairs == 1
        assert result.outcome is CandidateOutcome.REQUIRED_OUTPUT_REJECTED
    else:
        with pytest.raises(MergedSettlementUnavailable):
            settle()
    reopened = DisposableQualityLedger(path, secret, receipt_history=history)
    final = reopened.read(scope.identity)
    if case in {"reject", "exhaust", "lost_ack"}:
        assert final.phase is (Phase.NEEDS_REVIEW if case == "exhaust" else Phase.READY)
        assert final.revision == 3 and final.failed_repairs == 1
        receipt = reopened.read_rejection_receipt(scope.identity,
                    attempt_id=scope.attempt_id, claim_revision=2)
        assert receipt.failed_repairs == 1 and receipt.failure_code == "REQUIRED_OUTPUT_REJECTED"
        with pytest.raises(MergedSettlementUnavailable):
            settle()
        assert reopened.read(scope.identity) == final
    else:
        assert final == state
        if history:
            assert reopened.read_rejection_receipt(scope.identity,
                       attempt_id=scope.attempt_id, claim_revision=2) is None
    assert sink._buffer == []


# Explicit single-document ACK fixture. No live endpoint or automatic caller.
from czjLLM.es_mode.quality_merged_write_ack import (
    DisposableMergedWriteCapture, MergedWriteAckUnavailable,
)
from czjLLM.es_mode.quality_retry_sqlite_proof import LedgerUnavailable
from czjLLM.es_mode.quality_retry_contract import StaleRevision
import sqlite3


@pytest.mark.parametrize("case", ["accepted", "noop", "wrong_id", "partial",
                                  "timeout", "conflict", "wrong_claim",
                                  "source_mismatch", "tamper", "source_after",
                                  "status", "wrong_version",
                                  "accepted_v3", "accepted_v3_rollback",
                                  "accepted_v3_tampered_receipt", "accepted_v3_stale",
                                  "accepted_v4", "v4_timeout", "v4_reserve_ack_lost",
                                  "v4_tampered_hold", "v4_reserve_race"])
def test_disposable_merged_single_update_ack(tmp_path, monkeypatch, case):
    class Adapter(ElasticsearchPendingPolicyMixin):
        pass
    class Client:
        def __init__(self):
            self.calls = []
        def options(self, **kwargs):
            assert kwargs == {"max_retries": 0, "retry_on_timeout": False}
            return self
        def get(self, **kwargs):
            assert kwargs == {"index": "fixture", "id": "doc", "realtime": True}
            return SimpleNamespace(meta=SimpleNamespace(status=200), body={
                "_index": "fixture", "_id": "doc", "found": True,
                "_seq_no": 7, "_primary_term": 2, "_version": 4,
                "_source": {"body": "changed" if case == "source_mismatch" else "one\r\ntwo"}})
        def update(self, **kwargs):
            self.calls.append(kwargs)
            if case in {"timeout", "conflict", "v4_timeout", "v4_tampered_hold"}:
                raise OSError("fixture uncertain response")
            return SimpleNamespace(meta=SimpleNamespace(status=201 if case == "status" else 200),
                body={"_index": "fixture", "_id": "other" if case == "wrong_id" else "doc",
                      "result": "noop" if case == "noop" else "updated",
                      "_seq_no": 8, "_primary_term": 2,
                      "_version": 7 if case == "wrong_version" else 5,
                      "_shards": {"total": 2, "successful": 1 if case == "partial" else 2,
                                  "failed": 1 if case == "partial" else 0}})
    adapter = Adapter()
    adapter.es = Client()
    col = "multidim_event_json"
    adapter.cfg = {"src_index": "fixture", "tgt_index": "fixture",
                   "id_col": "_id", "input_col": "body", "output_col": col,
                   "rerun": {"enable": True, "required_output_checks": ["article_title"]}}
    sink = ESSink(SimpleNamespace(_es_adapter=adapter, output_profile="multidim_event"),
                  adapter.es, "fixture", col)
    version = observe_candidate_rule_version(sink, adapter, col)
    payload = {"article_date_iso": None, "article_date_precision": "unknown",
               "article_title": "fixture title", "Event": [{"event_id": "E1",
                   "time_raw": "2026-01-01", "time_iso": "2026-01-01", "time_precision": "day"}]}
    task = "fixture task to json format"
    reg, item, consumer = _completed_consumer_capture(
        tmp_path, monkeypatch, response=json.dumps(payload), task=task,
        output_col=col, rule_version=version)
    merge = RepairMergeCapture(consumer)
    ctx = SimpleNamespace(task=task, prompt_dir=str(tmp_path/"prompt"),
        temp_txt_finished_dir=str(tmp_path/"combined"), PGMSubDir=str(tmp_path),
        debug=True, merge_slices=False)
    out = combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
    scope = merge.evidence.scope
    digest = hashlib.sha256(json.dumps(["es-input-v1", [("body", "one\r\ntwo")]],
        ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    source = SourceInputObservation(SourceObservation("cluster","index","fixture","doc"), digest)
    adapter.observe_quality_retry_inputs = lambda *a, **kw: (
        replace(source, input_sha256="b"*64) if case == "source_after" and adapter.es.calls else source)
    monkeypatch.setattr(budget, "reobserve_computed_es_execution_fingerprint", lambda *a: "a"*64)
    policy = RetryPolicy(enabled=True, max_failed_repairs=2)
    v4 = case == "accepted_v4" or case.startswith("v4_")
    v3 = case.startswith("accepted_v3") or v4
    db = tmp_path/"ack.db"
    secret = b"disposable-fixture-only"*3
    store = DisposableQualityLedger(db, secret, create=True, receipt_history=True,
                                    accepted_receipt_history=v3, send_reservation_history=v4)
    store.transition(scope.identity, expected_revision=0, operation="observe_initial",
                     result=QualityResult.REJECTED, failure_code="PROFILE_REJECTED")
    state = store.transition(scope.identity, expected_revision=1, operation="claim",
                             policy=policy, verified_attempt_id=scope.attempt_id)
    claim = DisposableClaim(scope.identity, scope.attempt_id, state.revision, 0, policy)
    if case == "wrong_claim":
        claim = replace(claim, attempt_id=str(uuid4()))
    if case == "tamper":
        Path(out).write_text("{}", encoding="utf-8")
    capture_ack = DisposableMergedWriteCapture()
    if case == "v4_reserve_ack_lost":
        original_reserve = store.reserve_send
        def lost_reserve(*args, **kwargs):
            original_reserve(*args, **kwargs)
            raise OSError("fixture lost reservation ACK")
        monkeypatch.setattr(store, "reserve_send", lost_reserve)
    if case == "v4_reserve_race":
        # Separate SQLite connections contend for one exact hold, independent
        # of the non-thread-safe Producer/Consumer fixture.
        from concurrent.futures import ThreadPoolExecutor
        from czjLLM.es_mode.quality_retry_sqlite_proof import LocalSendReservation
        reservation = LocalSendReservation(scope.claim_revision, merge.evidence.generation_id,
                                           merge.evidence.result_sha256, "a"*64)
        def reserve():
            other = DisposableQualityLedger(db, secret, receipt_history=True,
                accepted_receipt_history=True, send_reservation_history=True)
            try:
                other.reserve_send(scope.identity, attempt_id=scope.attempt_id,
                    expected_revision=scope.claim_revision, policy=policy, reservation=reservation)
                return True
            except LedgerUnavailable:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(lambda _: reserve(), range(2))) == [False, True]
    def observe():
        return capture_ack.observe(sink, adapter, store, policy, claim=claim, merge=merge,
            logical_id="doc", expected_input="one\r\ntwo", expected_stage_inputs={}, output_col=col)
    if case.startswith("accepted"):
        ack = observe()
        assert ack.scope == scope and ack.result_sha256 == merge.evidence.result_sha256
        assert (ack.seq_no, ack.primary_term, ack.version) == (8, 2, 5)
        assert len(ack.action_sha256) == 64
    else:
        with pytest.raises(MergedWriteAckUnavailable):
            observe()
    before_write = case in {"wrong_claim", "source_mismatch", "tamper",
                            "v4_reserve_ack_lost", "v4_reserve_race"}
    assert len(adapter.es.calls) == (0 if before_write else 1)
    if adapter.es.calls:
        action = adapter.es.calls[0]
        assert action["index"] == "fixture" and action["id"] == "doc"
        assert action["if_seq_no"] == 7 and action["if_primary_term"] == 2
        assert action["doc_as_upsert"] is False and action["retry_on_conflict"] == 0
        assert col in action["doc"] and "body" not in action["doc"]
    with pytest.raises(MergedWriteAckUnavailable):
        observe()
    assert len(adapter.es.calls) == (0 if before_write else 1)
    assert store.read(scope.identity) == state and sink._buffer == []
    if v4:
        reopened = DisposableQualityLedger(db, secret, receipt_history=True,
            accepted_receipt_history=True, send_reservation_history=True)
        with pytest.raises(LedgerUnavailable):
            DisposableQualityLedger(db, secret, receipt_history=True, accepted_receipt_history=True)
        hold = reopened.read_send_reservation(scope.identity, attempt_id=scope.attempt_id,
                                              claim_revision=scope.claim_revision)
        assert hold.generation_id == merge.evidence.generation_id
        from czjLLM.es_mode.quality_retry_sqlite_proof import RecoveryObservation
        before = db.read_bytes()
        local = reopened.inspect_recovery(scope.identity, attempt_id=scope.attempt_id,
                                           claim_revision=scope.claim_revision)
        assert local.observation is RecoveryObservation.HOLD_REQUIRES_REVIEW
        assert local.phase is Phase.IN_FLIGHT and local.failed_repairs == state.failed_repairs
        assert db.read_bytes() == before
        if case == "accepted_v4":
            assert hold.action_sha256 == ack.action_sha256
        if case == "v4_tampered_hold":
            with sqlite3.connect(db) as con:
                con.execute("UPDATE quality_send_reservations SET mac='invalid'")
            with pytest.raises(LedgerUnavailable):
                reopened.read_send_reservation(scope.identity, attempt_id=scope.attempt_id,
                                               claim_revision=scope.claim_revision)
        with pytest.raises(MergedWriteAckUnavailable):
            DisposableMergedWriteCapture().observe(
                sink, adapter, reopened, policy, claim=claim, merge=merge,
                logical_id="doc", expected_input="one\r\ntwo",
                expected_stage_inputs={}, output_col=col)
        assert len(adapter.es.calls) == (0 if before_write else 1)
        for outcome in (QualityResult.REJECTED, QualityResult.PROVEN_NO_RESULT,
                        QualityResult.UNCERTAIN):
            with pytest.raises(LedgerUnavailable):
                reopened.transition(scope.identity, expected_revision=state.revision,
                    operation="finalize", policy=policy, verified_attempt_id=scope.attempt_id,
                    result=outcome, failure_code="PROFILE_REJECTED" if outcome is QualityResult.REJECTED else None)
        assert reopened.read(scope.identity) == state
        if case != "accepted_v4":
            assert reopened.read_accepted_receipt(scope.identity, attempt_id=scope.attempt_id,
                                                  claim_revision=scope.claim_revision) is None
            return
    if not v3:
        with pytest.raises(LedgerUnavailable):
            store.read_accepted_receipt(scope.identity, attempt_id=scope.attempt_id,
                                        claim_revision=scope.claim_revision)
        return
    with pytest.raises(LedgerUnavailable):
        DisposableQualityLedger(db, secret, receipt_history=True)
    with pytest.raises(LedgerUnavailable):
        store.transition(scope.identity, expected_revision=state.revision,
                         operation="finalize", policy=policy,
                         verified_attempt_id=scope.attempt_id, result=QualityResult.ACCEPTED)
    with pytest.raises(LedgerUnavailable):
        store.settle_accepted(scope.identity, expected_revision=state.revision,
                              policy=policy, capture=DisposableMergedWriteCapture())
    assert store.read(scope.identity) == state
    def settle():
        return store.settle_accepted(scope.identity, expected_revision=state.revision,
                                     policy=policy, capture=capture_ack)
    def receipt(ledger):
        return ledger.read_accepted_receipt(scope.identity,
            attempt_id=scope.attempt_id, claim_revision=scope.claim_revision)
    if case == "accepted_v3_rollback":
        with sqlite3.connect(db) as con:
            con.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON quality_accepted_receipts "
                        "BEGIN SELECT RAISE(ABORT, 'fixture rollback'); END")
        with pytest.raises(LedgerUnavailable):
            settle()
        assert store.read(scope.identity) == state and receipt(store) is None
    elif case == "accepted_v3_stale":
        with pytest.raises(StaleRevision):
            store.settle_accepted(scope.identity, expected_revision=state.revision + 1,
                                  policy=policy, capture=capture_ack)
        assert store.read(scope.identity) == state and receipt(store) is None
    else:
        final = settle()
        assert final.phase is Phase.COMPLETE and final.failed_repairs == state.failed_repairs
        assert final.revision == state.revision + 1 and final.active_attempt_id is None
        reopened = DisposableQualityLedger(db, secret, receipt_history=True,
                                           accepted_receipt_history=True, send_reservation_history=v4)
        assert reopened.read(scope.identity) == final
        persisted = receipt(reopened)
        assert persisted.result_sha256 == ack.result_sha256
        assert persisted.action_sha256 == ack.action_sha256
        assert persisted.generation_id == ack.generation_id
        assert persisted.claim_revision == state.revision
        assert persisted.settled_revision == final.revision
        assert (persisted.seq_no, persisted.primary_term, persisted.version) == (8, 2, 5)
        assert reopened.read_accepted_receipt(scope.identity, attempt_id=str(uuid4()),
                                              claim_revision=state.revision) is None
        with pytest.raises(StaleRevision):
            settle()
        assert reopened.read(scope.identity) == final and receipt(reopened) == persisted
        if v4:
            from czjLLM.es_mode.quality_retry_sqlite_proof import RecoveryObservation
            before = db.read_bytes()
            local = reopened.inspect_recovery(scope.identity, attempt_id=scope.attempt_id,
                                               claim_revision=scope.claim_revision)
            assert local.observation is RecoveryObservation.LOCAL_ACCEPTED_RECEIPT
            assert local.phase is Phase.COMPLETE and local.revision == final.revision
            assert local.failed_repairs == state.failed_repairs
            assert db.read_bytes() == before
            with sqlite3.connect(db) as con:
                con.execute("UPDATE quality_accepted_receipts SET mac='invalid'")
            tampered = db.read_bytes()
            with pytest.raises(LedgerUnavailable):
                reopened.inspect_recovery(scope.identity, attempt_id=scope.attempt_id,
                                           claim_revision=scope.claim_revision)
            assert db.read_bytes() == tampered
        if case == "accepted_v3_tampered_receipt":
            with sqlite3.connect(db) as con:
                con.execute("UPDATE quality_accepted_receipts SET mac='invalid'")
            with pytest.raises(LedgerUnavailable):
                receipt(reopened)
    assert len(adapter.es.calls) == 1 and sink._buffer == []


@pytest.mark.parametrize("initial_unknown_accepted", [False, True])
def test_v5_actual_pipeline_quality_lifecycle(tmp_path, monkeypatch, initial_unknown_accepted):
    class Client:
        def __init__(self):
            self.updates = []
            self.indices = SimpleNamespace(get_settings=self.get_settings)

        def info(self, *, request_timeout):
            return {"cluster_uuid": "cluster"}

        def get_settings(self, *, index, request_timeout):
            assert index == "fixture"
            return {index: {"settings": {"index": {"uuid": "index"}}}}

        def search(self, *, index, request_timeout, body):
            assert index == "fixture"
            assert body == {"query": {"ids": {"values": ["doc"]}}, "_source": ["body"],
                            "size": 2, "track_total_hits": True}
            return {"timed_out": False, "_shards": {"total": 1, "successful": 1, "failed": 0},
                    "hits": {"total": {"value": 1, "relation": "eq"}, "hits": [
                        {"_index": index, "_id": "doc", "_source": {"body": "one\r\ntwo"}}]}}

        def options(self, **kwargs):
            assert kwargs == {"max_retries": 0, "retry_on_timeout": False}
            return self

        def get(self, *, index, id, realtime):
            assert (index, id, realtime) == ("fixture", "doc", True)
            return SimpleNamespace(meta=SimpleNamespace(status=200), body={
                "_index": index, "_id": id, "found": True, "_seq_no": 7,
                "_primary_term": 2, "_version": 4, "_source": {"body": "one\r\ntwo"}})

        def update(self, **kwargs):
            self.updates.append(kwargs)
            return SimpleNamespace(meta=SimpleNamespace(status=200), body={
                "_index": "fixture", "_id": "doc", "result": "updated", "_seq_no": 8,
                "_primary_term": 2, "_version": 5,
                "_shards": {"total": 2, "successful": 2, "failed": 0}})

    col = "multidim_event_json"
    task = "fixture task to json format"
    adapter = ElasticsearchAdapter({
        "src_index": "fixture", "tgt_index": "fixture", "id_col": "_id",
        "input_col": "body", "output_col": col, "rerun": {
            "enable": True, "execution_fingerprint": "auto",
            "required_output_checks": ["article_title"]}})
    adapter.es = Client()
    sink_ctx = SimpleNamespace(
        _es_adapter=adapter, output_profile="multidim_event", mode="es", task=task,
        taskSetting={task: {"task": "fixture prompt", "InputCutLen": 100}},
        model_spec_name="fixture", model_spec={"model_name": "qwen3-fixture"},
        max_tokens=1024, think_mode=True, reduction={"enabled": False},
        worker_parallelism=2, _execution_budget=SimpleNamespace(capacity=2))
    sink = ESSink(sink_ctx, adapter.es, "fixture", col)
    fingerprint = bind_persisted_execution_fingerprint(sink_ctx, adapter)
    version = observe_candidate_rule_version(sink, adapter, col)
    source = adapter.observe_quality_retry_inputs(
        "doc", expected_input="one\r\ntwo", expected_stage_inputs={})
    identity = RetryIdentity(source.scoped_document_revision(), col, fingerprint, version)
    ledger_secret = b"lifecycle fixture ledger only" * 2
    authority = b"lifecycle fixture review authority" * 2
    db = tmp_path / "lifecycle.db"

    def open_ledger(create=False):
        return DisposableQualityLedger(
            db, ledger_secret, create=create, receipt_history=True, accepted_receipt_history=True,
            send_reservation_history=True, manual_reset_audit=True,
            reset_authority_key=authority if create else None)

    def extract(name, *, title_present, scope=None, unknown=True, invalid_time=False):
        run_dir = tmp_path / name
        run_dir.mkdir()
        event_date = None if unknown else "2026-01-01"
        payload = {
            "article_date_iso": None, "article_date_precision": "unknown", "Event": [{
                "event_id": "E1", "time_raw": "undated" if unknown else "2026-01-01",
                "time_iso": "bad-time" if invalid_time else event_date,
                "time_precision": "unknown" if unknown else "day"}]}
        if title_present:
            payload["article_title"] = "fixture title"
        _, item, consumer = _completed_consumer_capture(
            run_dir, monkeypatch, response=json.dumps(payload), task=task, output_col=col,
            rule_version=version, scope=scope)
        merge = RepairMergeCapture(consumer)
        ctx = SimpleNamespace(task=task, prompt_dir=str(run_dir / "prompt"),
            temp_txt_finished_dir=str(run_dir / "combined"), PGMSubDir=str(run_dir),
            debug=True, merge_slices=False)
        out = combine_utils.combine_api_finished_item(item, ctx, repair_merge_capture=merge)
        return merge, Path(out)

    policy = RetryPolicy(enabled=True)
    store = open_ledger(create=True)
    initial, initial_output = extract("initial", title_present=True, unknown=initial_unknown_accepted,
                                      invalid_time=not initial_unknown_accepted)
    actual = observe_merged_candidate(sink, adapter, initial, col)
    if initial_unknown_accepted:
        assert actual.outcome is CandidateOutcome.STRUCTURALLY_ACCEPTED
        state = store.transition(identity, expected_revision=0, operation="observe_initial",
                                 result=QualityResult.ACCEPTED_UNKNOWN_DATE)
        assert state.phase is Phase.COMPLETE and state.failed_repairs == 0
        assert not adapter.es.updates
        return
    assert actual.outcome is CandidateOutcome.PROFILE_REJECTED
    observed = observe_disposable_initial_rejection(
        sink, adapter, store, policy, logical_id="doc", expected_input="one\r\ntwo",
        expected_stage_inputs={}, payload=json.loads(initial_output.read_text(encoding="utf-8")),
        output_col=col, expected_revision=0)
    state = store.read(identity)
    assert (state.phase, state.failed_repairs, state.revision) == (Phase.READY, 0, observed.revision)

    def start_repair(ledger, state):
        claim = claim_disposable_quality_repair(
            sink, adapter, ledger, policy, logical_id="doc", expected_input="one\r\ntwo",
            expected_stage_inputs={}, output_col=col, expected_revision=state.revision,
            attempt_id=str(uuid4()))
        return claim, RepairEvidenceScope(identity, claim.attempt_id, claim.revision)

    for i in (1, 2):
        claim, scope = start_repair(store, state)
        merge, _ = extract(f"repair-{i}", title_present=False, scope=scope, unknown=False)
        def settle():
            return settle_disposable_merged_rejection(
                sink, adapter, store, policy, claim=claim, merge=merge,
                logical_id="doc", expected_input="one\r\ntwo", expected_stage_inputs={}, output_col=col)
        assert settle().failed_repairs == i
        store = open_ledger()
        state = store.read(identity)
        assert state.failed_repairs == i
        with pytest.raises(MergedSettlementUnavailable):
            settle()
        assert store.read(identity) == state

    assert (state.phase, state.failed_repairs) == (Phase.NEEDS_REVIEW, 2)
    assert store.inspect_status(identity).review_required
    with pytest.raises(DisposableClaimUnavailable):
        start_repair(store, state)
    action = str(uuid4())
    approval = ManualResetApproval.issue(store.manual_reset_target(identity), action_id=action,
        actor_id=str(uuid4()), reason=ResetReason.RESULT_REVIEWED, authority_key=authority)
    reset = store.transition(identity, expected_revision=state.revision, operation="manual_reset",
                             approval=approval, authority_key=authority)
    store = open_ledger()
    assert store.read(identity) == reset
    assert store.read_manual_reset_audit(identity, action_id=action).previous_failed_repairs == 2
    assert not adapter.es.updates

    claim, scope = start_repair(store, reset)
    merge, _ = extract("repair-after-review", title_present=True, scope=scope)
    ack = DisposableMergedWriteCapture()
    ack.observe(sink, adapter, store, policy, claim=claim, merge=merge, logical_id="doc",
                expected_input="one\r\ntwo", expected_stage_inputs={}, output_col=col)
    state = store.settle_accepted(identity, expected_revision=claim.revision, policy=policy, capture=ack)
    reopened = open_ledger()
    assert (state.phase, state.failed_repairs, state.manual_reset_generation) == (Phase.COMPLETE, 0, 1)
    assert reopened.inspect_recovery(identity, attempt_id=claim.attempt_id,
                                     claim_revision=claim.revision).observation.value == "LOCAL_ACCEPTED_RECEIPT"
    assert len(adapter.es.updates) == 1
