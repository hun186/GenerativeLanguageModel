#!/usr/bin/env python3
"""Measure the production Excel and tabular CSV sinks on disposable files."""

import argparse
from collections import Counter
from contextlib import ExitStack, redirect_stdout
import csv
from datetime import datetime
from hashlib import sha256
import importlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
import pandas as pd
import psutil


HEADER = ("row_id", "source", "result", "update_time")
SIDE_HEADER = ("row_id", "seq", "event", "description")
STAMP = "2026-01-01 12:34:56"
MAIN, DETAIL, KEEP = "Main", "Events", "KeepMe"
FREE_FLOOR = 512 * 1024**2
SAMPLE_SECONDS = 0.025
FIXTURE_DISK_CAP = 64 * 1024**2


def source_value(row):
    return f"合成資料 {row:05d} " + (sha256(f"source/{row}".encode()).hexdigest() * 2)


def records(row):
    return [
        {"event": f"event-{row:05d}-{part}", "description": sha256(f"{row}/{part}".encode()).hexdigest()}
        for part in (1, 2)
    ]


def result_value(row):
    return json.dumps(records(row), separators=(",", ":"))


def write_seed(main, count):
    rows = ((row, source_value(row), "", "") for row in range(count))
    if main.suffix == ".csv":
        with main.open("w", encoding="utf-8-sig", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(HEADER)
            writer.writerows(rows)
        return
    workbook = openpyxl.Workbook(write_only=True)
    primary = workbook.create_sheet(MAIN)
    primary.append(HEADER)
    for row in rows:
        primary.append(row)
    workbook.create_sheet(KEEP).append(("untouched fixture",))
    workbook.save(main)


def normalize_main(row):
    key, source, result, timestamp = row
    if isinstance(timestamp, datetime):
        timestamp = timestamp.isoformat(sep=" ", timespec="seconds")
    return int(key), source, result or "", timestamp or ""


def read_csv(path, header):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        assert tuple(next(reader)) == header
        return list(reader)


def read_disk(main):
    """Use readers independent of sink code and DataFrame state."""
    if main.suffix == ".csv":
        primary = read_csv(main, HEADER)
        side = read_csv(main.with_name(f"{main.stem}_{DETAIL}.csv"), SIDE_HEADER)
    else:
        book = openpyxl.load_workbook(main, read_only=True, data_only=True)
        try:
            assert tuple(next(book[KEEP].values)) == ("untouched fixture",)
            primary_rows = book[MAIN].values
            assert tuple(next(primary_rows)) == HEADER
            primary = list(primary_rows)
            side = []
            if DETAIL in book.sheetnames:
                side_rows = book[DETAIL].values
                assert tuple(next(side_rows)) == SIDE_HEADER
                side = list(side_rows)
        finally:
            book.close()
    main_rows = [normalize_main(row) for row in primary]
    side_rows = [(int(key), int(seq), event, desc) for key, seq, event, desc in side]
    return main_rows, sorted(side_rows)


def verify(main, requested, committed, detail, pending_detail_rows=0):
    main_rows, side_rows = read_disk(main)
    expected_main = [
        (row, source_value(row), result_value(row) if row < committed else "", STAMP if row < committed else "")
        for row in range(requested)
    ]
    expected_side = [
        (row, ordinal, entry["event"], entry["description"])
        for row in range(committed)
        for ordinal, entry in enumerate(records(row), 1)
    ] if detail else []
    assert main_rows == expected_main, "main keys, sources, results, timestamps or pending rows differ"
    pending_detail = False
    if pending_detail_rows and side_rows != expected_side:
        expected_side.extend(
            (row, ordinal, entry["event"], entry["description"])
            for row in range(committed, committed + pending_detail_rows)
            for ordinal, entry in enumerate(records(row), 1)
        )
        pending_detail = True
    assert side_rows == expected_side, "detail records missing, duplicated or changed"
    digest = sha256(json.dumps([main_rows, side_rows], ensure_ascii=False).encode()).hexdigest()
    receipt = {"main_rows": len(main_rows), "committed_rows": committed,
               "detail_rows": len(side_rows), "sha256": digest}
    if pending_detail:
        receipt["pending_detail_rows"] = 2 * pending_detail_rows
    return receipt


class Measurements:
    def __init__(self, sink_module, work, main):
        self.sink_module = sink_module
        self.work = work
        self.main = main
        self.counters = Counter()
        self.process = psutil.Process()
        self.stop = Event()
        self.sampler = Thread(target=self.sample)
        self.peak = Counter()
        self.failure = None

    def snapshot(self):
        sizes = Counter()
        for path in self.work.iterdir():
            if not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            key = "temp" if path.name.startswith((".writeback-", "openpyxl.")) else "output"
            sizes[key] += size
        self.peak["temp_bytes"] = max(self.peak["temp_bytes"], sizes["temp"])
        self.peak["files_bytes"] = max(self.peak["files_bytes"], sum(sizes.values()))
        self.observe_rss()

    def observe_rss(self):
        self.peak["rss_bytes"] = max(self.peak["rss_bytes"], self.process.memory_info().rss)

    def sample(self):
        while not self.stop.wait(SAMPLE_SECONDS):
            if os.name == "nt":
                # Avoid opening file metadata concurrently with NTFS replace.
                self.observe_rss()
            else:
                self.snapshot()

    def wrap_serialization(self, function):
        def measured(data, path, *args, **kwargs):
            started = time.perf_counter()
            result = function(data, path, *args, **kwargs)
            if self.main.suffix == ".xlsx" and isinstance(data, dict):
                name = "workbook"
                self.counters["workbook_sheet_updates"] += len(data)
            elif self.main.suffix == ".xlsx":
                name = "workbook_main_sheet" if kwargs.get("sheet_name") == MAIN else "workbook_detail_sheet"
            else:
                name = "csv_detail" if "Events" in Path(path).name else "csv_main"
                # Staging paths do not contain the target name.
                name = getattr(self, "target_role", None) or name
            self.counters[f"{name}_serializations"] += 1
            self.counters[f"{name}_serialized_bytes"] += Path(path).stat().st_size
            self.counters["serialization_seconds"] += time.perf_counter() - started
            self.snapshot()
            return result
        return measured

    def io(self):
        return self.process.io_counters()._asdict()

    def run(self, operation):
        writes = "write_dataframe_sheet" if self.main.suffix == ".xlsx" else "write_dataframe"
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.sink_module, writes, self.wrap_serialization(getattr(self.sink_module, writes))))
            grouped_writer = getattr(self.sink_module, "write_dataframe_sheets", None)
            if grouped_writer is not None:
                stack.enter_context(patch.object(
                    self.sink_module, "write_dataframe_sheets", self.wrap_serialization(grouped_writer),
                ))
            if os.name == "nt" and self.main.suffix == ".xlsx":
                from openpyxl.worksheet._writer import WorksheetWriter

                original_cleanup = WorksheetWriter.cleanup

                def observe_xml_then_cleanup(writer):
                    self.snapshot()
                    return original_cleanup(writer)

                stack.enter_context(patch.object(WorksheetWriter, "cleanup", observe_xml_then_cleanup))
            if hasattr(self.sink_module, "staged_file_write"):
                atomic = importlib.import_module("czjLLM.utilities.atomic_io")
                original_stage = self.sink_module.staged_file_write

                def stage(path, **kwargs):
                    self.target_role = "csv_detail" if "Events" in Path(path).name else "csv_main"
                    return original_stage(path, **kwargs)

                def replace(src, dst):
                    if self.failure == Path(dst):
                        raise PermissionError("intentional fixture reject before replace")
                    result = os.replace(src, dst)
                    self.counters["replacements"] += 1
                    return result

                def copyfile(src, dst):
                    result = shutil.copyfile(src, dst)
                    self.counters["copies"] += 1
                    self.counters["copy_bytes"] += Path(dst).stat().st_size
                    return result

                def fsync(fd):
                    result = os.fsync(fd)
                    self.counters["fsyncs"] += 1
                    return result

                class Overlay:
                    def __init__(self, original, **overrides):
                        self.original = original
                        self.__dict__.update(overrides)

                    def __getattr__(self, name):
                        return getattr(self.original, name)

                stack.enter_context(patch.object(self.sink_module, "staged_file_write", stage))
                stack.enter_context(patch.object(atomic, "os", Overlay(os, replace=replace, fsync=fsync)))
                stack.enter_context(patch.object(atomic, "shutil", Overlay(shutil, copyfile=copyfile)))

            with open(os.devnull, "w", encoding="utf-8") as quiet:
                console = importlib.import_module("czjLLM.job_manager.console_ui")
                stack.enter_context(patch.object(console, "_REAL_STDOUT", quiet))
                stack.enter_context(redirect_stdout(quiet))
                start_io = self.io()
                start_cpu = self.process.cpu_times()
                self.snapshot()
                self.sampler.start()
                started = time.perf_counter()
                try:
                    receipt = operation()
                finally:
                    wall = time.perf_counter() - started
                    end_cpu = self.process.cpu_times()
                    end_io = self.io()
                    self.stop.set()
                    self.sampler.join()
                    self.snapshot()
        return {
            **receipt,
            "wall_seconds": wall,
            "cpu_user_seconds": end_cpu.user - start_cpu.user,
            "cpu_system_seconds": end_cpu.system - start_cpu.system,
            "process_io_delta": {key: end_io[key] - value for key, value in start_io.items() if value >= 0},
            "application_io": dict(self.counters),
            "sampled_peak": dict(self.peak),
        }


def measure(args, main):
    is_excel = main.suffix == ".xlsx"
    module_name = "sql_mode.runtime.sinks.excel_sink" if is_excel else "tabular_mode.runtime.sinks.csv_sink"
    # Load the exact production sink without starting the SQL orchestrator's
    # import-time model catalog discovery. The sink's own dependencies are real.
    qualified = f"czjLLM.{module_name}"
    module_path = args.repo.joinpath(*qualified.split(".")).with_suffix(".py")
    spec = importlib.util.spec_from_file_location(qualified, module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    revision = subprocess.check_output(["git", "-C", str(args.repo), "rev-parse", "HEAD"], text=True).strip()
    source = Path(module.__file__).resolve()
    assert source.is_relative_to(args.repo), (source, args.repo)
    detail = not args.main_only
    context = SimpleNamespace(
        output_col="result", input_col="source", primary_key="row_id",
        record_update_time=True, flatten_json_output=detail, subtable_name=DETAIL,
        subtable_input_col=None, allowed_output_fields=list(SIDE_HEADER[2:]), stages=None,
    )
    options = {"flush_main_every": args.buffer, "flush_sub_every": args.buffer}

    def make_sink():
        if is_excel:
            return module.ExcelSink(context, str(main), str(main), main_sheet=MAIN, **options)
        return module.CSVSink(context, str(main), **options)

    def stage_row(sink, row, confirmed):
        if confirmed:
            sink.begin_writeback()
        sink.write_main(row, {"result": result_value(row)}, STAMP)
        if detail:
            sink.ensure_flatten_schema(context.allowed_output_fields)
            sink.write_flatten(row, records(row), False, None, None)

    write_seed(main, args.rows)
    input_bytes = main.stat().st_size
    meters = Measurements(module, main.parent, main)

    def operation():
        sink = make_sink()
        confirmed_mode = callable(getattr(sink, "confirm_writeback", None))
        if args.batch_rows > 1 and not getattr(sink, "supports_writeback_batch", False):
            raise ValueError("this sink revision supports only single-row benchmark groups")
        sink.open()
        if args.recovery:
            assert confirmed_mode and detail and args.rows >= 2
            stage_row(sink, 0, confirmed_mode)
            sink.confirm_writeback()
            stage_row(sink, 1, confirmed_mode)
            meters.failure = main
            try:
                sink.confirm_writeback()
            except PermissionError:
                sink.discard_unacknowledged_writeback()
            else:
                raise AssertionError("publication failure bypassed")
            sink.close()
            failed_main, failed_detail = read_disk(main)
            assert [row[2] for row in failed_main[:2]] == [result_value(0), ""]
            assert [row[0] for row in failed_detail] == ([0, 0] if is_excel else [0, 0, 1, 1])
            assert not list(main.parent.glob(".writeback-*"))
            meters.failure = None
            sink = make_sink()
            sink.open()
            stage_row(sink, 1, confirmed_mode)
            sink.confirm_writeback()
            sink.close()
            return {"processed_rows": 2, "confirmed_rows": 2, "stop": "injected_replace_failure_and_retry",
                    "main_after_failed_replace": "row 0 retained, row 1 pending",
                    "detail_after_failed_replace": "row 0 only" if is_excel else "rows 0 and 1"}

        started = time.perf_counter()
        processed = 0
        reason = "complete"
        publication_error = None
        unacknowledged = 0
        while processed < args.rows:
            if time.perf_counter() - started >= args.seconds:
                reason = "time_cap"
                break
            if meters.peak["files_bytes"] >= FIXTURE_DISK_CAP:
                reason = "fixture_disk_cap"
                break
            if processed % 10 == 0 and shutil.disk_usage(main.parent).free < FREE_FLOOR:
                reason = "disk_free_floor"
                break
            group_rows = min(args.rows - processed, args.batch_rows)
            if confirmed_mode:
                sink.begin_writeback()
            for row in range(processed, processed + group_rows):
                stage_row(sink, row, False)
            if confirmed_mode:
                try:
                    sink.confirm_writeback()
                except OSError as error:
                    sink.discard_unacknowledged_writeback()
                    reason = "publication_error"
                    publication_error = {"type": type(error).__name__, "errno": error.errno,
                                         "winerror": getattr(error, "winerror", None)}
                    unacknowledged = group_rows
                    break
            processed += group_rows
        loop_seconds = time.perf_counter() - started
        sink.close()
        return {"processed_rows": processed, "confirmed_rows": processed if confirmed_mode else 0,
                "loop_seconds": loop_seconds, "stop": reason, "publication_error": publication_error,
                "unacknowledged_rows": unacknowledged}

    receipt = meters.run(operation)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--verify", str(main),
         "--rows", str(args.rows), "--committed", str(receipt["processed_rows"])] +
        (["--main-only"] if not detail else []) +
        (["--pending-detail-rows", str(receipt["unacknowledged_rows"])]
         if detail and not is_excel and receipt["stop"] == "publication_error" else []),
        check=True, capture_output=True, text=True,
    )
    return {
        "revision": revision, "platform": platform.platform(), "python": platform.python_version(),
        "pandas": pd.__version__, "openpyxl": openpyxl.__version__, "psutil": psutil.__version__,
        "format": args.format, "detail": detail, "fixture_rows": args.rows, "configured_buffer": args.buffer,
        "isolated_sink_import": True, "batch_rows": args.batch_rows,
        "time_cap_seconds": args.seconds, "disk_free_floor_bytes": FREE_FLOOR,
        "fixture_disk_cap_bytes": FIXTURE_DISK_CAP,
        "input_bytes": input_bytes, **receipt,
        "rows_per_second": receipt["processed_rows"] / receipt["wall_seconds"],
        "final_file_bytes": {path.name: path.stat().st_size for path in main.parent.iterdir()},
        "independent_readback": json.loads(proc.stdout),
    }


def block_network(event, _args):
    if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError(f"network is disabled for the writeback benchmark ({event})")


def cli():
    sys.addaudithook(block_network)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--format", choices=("csv", "xlsx"))
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--buffer", type=int, default=10)
    parser.add_argument("--batch-rows", type=int, default=1,
                        help="Commit this many immediately available rows per publication")
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--main-only", action="store_true")
    parser.add_argument("--recovery", action="store_true")
    parser.add_argument("--verify", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--committed", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--pending-detail-rows", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify(args.verify, args.rows, args.committed, not args.main_only, args.pending_detail_rows)))
        return
    if not all((args.repo, args.scratch, args.format)) or min(args.rows, args.buffer, args.seconds) <= 0:
        parser.error("provide --repo, --scratch, --format and positive limits")
    if not 1 <= args.batch_rows <= 100 or (args.recovery and args.batch_rows != 1):
        parser.error("batch rows must be 1–100 (single-row groups for --recovery)")
    args.repo = args.repo.resolve()
    sys.path.insert(0, str(args.repo))
    args.scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="sink-fixture-") as work:
        tempfile.tempdir = work  # includes openpyxl temporary worksheet XML in samples
        path = Path(work) / f"fixture.{args.format}"
        receipt = measure(args, path)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    cli()
