"""Disposable actual scheduler/generator path; tokenizer and model are offline fixtures."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from czjLLM.es_mode.quality_retry_contract import RetryIdentity
from czjLLM.es_mode.quality_retry_slice_evidence import RepairEvidenceScope
from czjLLM.es_mode.quality_retry_source_observation import SourceObservation, SourceInputObservation
from czjLLM.prompt_pipeline import prompt_generator as gen
from czjLLM.prompt_pipeline.repair_generation import RepairGenerationCapture, RepairGenerationUnavailable
from czjLLM.prompt_pipeline.runtime_support.load_meter import ItemsRegistry
from czjLLM.sql_mode.runtime import scheduler


def capture(text, task="fixture task"):
    digest = hashlib.sha256(json.dumps(["es-input-v1", [("body", text)]],
        ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    source = SourceInputObservation(SourceObservation("cluster","index","fixture","doc"), digest)
    scope = RepairEvidenceScope(RetryIdentity(source.scoped_document_revision(),
        "output", "a"*64, "v1"), str(uuid4()), 2)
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
