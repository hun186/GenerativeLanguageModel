"""Focused boundary checks for the Arena's local data and release paths."""

import json

import pytest
from openpyxl import Workbook

from czjLLM.benchmark_arena import storage
from czjLLM.benchmark_arena.export import _entries
from czjLLM.benchmark_arena.privacy import exposes_model, unsafe_payload


def test_dataset_readers_snapshot_equivalent_content(tmp_path):
    data = ["Alpha orchard", "Beta river", "Gamma station"]
    csv_file = tmp_path / "sample.csv"
    csv_file.write_text("text\n" + "\n".join(data), encoding="utf-8")
    xlsx_file = tmp_path / "sample.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    for value in ["text", *data]:
        sheet.append([value])
    book.save(xlsx_file)
    json_file = tmp_path / "sample.jsonl"
    json_file.write_text("\n".join(json.dumps({"text": item}) for item in data), encoding="utf-8")
    texts = tmp_path / "texts"
    texts.mkdir()
    for index, value in enumerate(data):
        (texts / f"{index}.txt").write_text(value, encoding="utf-8")

    def cases(path, sheet=None):
        return storage.snapshot(path, "text", sheet, 2, 11)

    expected = cases(csv_file)
    assert cases(xlsx_file, "Data") == cases(json_file) == cases(texts) == expected
    assert [case["case_id"] for case in expected] == ["case-0002", "case-0003"]
    assert all(case["input_sha256"] == storage.digest(case["input"]) for case in expected)


def test_private_run_refuses_existing_repository_and_symlinks(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").write_text("gitdir: controlled-fixture", encoding="utf-8")
    with pytest.raises(storage.ArenaError, match="outside Git"):
        storage.private_directory(checkout / "arena", create=True)
    run = storage.private_directory(tmp_path / "arena", create=True)
    with pytest.raises(FileExistsError):
        storage.private_directory(run, create=True)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(run, target_is_directory=True)
    except OSError:
        pytest.skip("Runner lacks symlink creation")
    with pytest.raises(ValueError, match="UNSAFE_FILE_TYPE"):
        storage.private_directory(alias)


def test_ledger_refuses_mutated_manifest_and_preserves_exact_interruption(tmp_path):
    run = storage.private_directory(tmp_path / "arena", create=True)
    manifest = {"schema_version": storage.VERSION, "run_id": "fixture-run",
                "cases": [{"case_id": "case-0001"}], "models": [{"alias": "fixture"}],
                "repetitions": 2}
    storage.initialize(run, manifest)
    with storage.connect(run) as db:
        storage.start(db)
        first = storage.take(db)
        assert first["repetition"] == 1
        storage.start(db)
        assert storage.status(db)["counts"] == {"uncertain": 1, "pending": 1}
        assert storage.take(db)["repetition"] == 2
        with db:
            db.execute("UPDATE manifest SET body=replace(body,'fixture-run','altered')")
        with pytest.raises(storage.ArenaError, match="manifest changed"):
            storage.read_manifest(db)


@pytest.mark.parametrize("text", [
    "read https://service.internal/route",
    "local http://127.0.0.1:9000/v1",
    "local /home/operator/result.json",
    "local C:\\Work\\result.json",
    "Authorization: Bearer dummy-credential",
])
def test_export_scanner_blocks_local_configuration_patterns(text):
    assert unsafe_payload({"raw_output": text})


def test_export_model_and_credential_checks_preserve_ordinary_citations():
    assert unsafe_payload("text includes dummy-fixture-secret", ("dummy-fixture-secret",))
    assert exposes_model("Response from Arena-Oracle.", ["arena-oracle"])
    assert not unsafe_payload("Read the public reference https://www.example.com/article.")
    assert not exposes_model("orchard and river", ["arena-oracle"])


def test_pre_call_deferral_keeps_cell_pending_and_other_models_eligible(tmp_path):
    run = storage.private_directory(tmp_path / "arena", create=True)
    manifest = {"schema_version": storage.VERSION, "run_id": "fixture-run",
                "cases": [{"case_id": "case-0001", "prompt": "orchard", "input": "orchard"}],
                "models": [{"alias": "model-one", "model": "service-one"},
                           {"alias": "model-two", "model": "service-two"}],
                "repetitions": 1, "snapshot_export_blocked": False}
    storage.initialize(run, manifest)
    with storage.connect(run) as db:
        storage.start(db)
        first = storage.take(db)
        storage.settle(db, first, "pending", {"reason": "ENDPOINT_CAPACITY_FULL"})
        peer = storage.take(db, deferred_models={first["model_slot"]})
        assert peer["model_slot"] != first["model_slot"]
        storage.settle(db, peer, "failed", {"reason": "fixture_failure"})
        assert storage.status(db)["counts"] == {"pending": 1, "failed": 1}
        with db:
            db.execute("UPDATE cells SET result='{}' WHERE model_slot=?", (peer["model_slot"],))
        with pytest.raises(storage.ArenaError, match="durable cell result changed"):
            _entries(db, blind=False, first_case=1, case_count=1)
