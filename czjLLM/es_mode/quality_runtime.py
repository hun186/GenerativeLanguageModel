"""Opt-in managed quality for the ES producer, consumer, and row merger."""
from dataclasses import dataclass, field
import json
import os
from threading import Lock

from czjLLM.prompt_pipeline.repair_generation import RepairGenerationCapture
from czjLLM.prompt_pipeline.repair_worker_evidence import (
    ConsumerRepairCapture, LocalRepairDocumentUnavailable, RepairMergeCapture,
)
from czjLLM.reduction.config import parse_reduction_config
from czjLLM.reduction.persisted_freshness import reobserve_computed_es_execution_fingerprint
from czjLLM.utilities.combine_utils import combine_api_finished_item
from czjLLM.utilities.slice_merge import should_merge_slices

from .quality_candidate_observation import CandidateOutcome, observe_candidate_rule_version
from .quality_merged_candidate_observation import observe_merged_candidate, _invalid_constant, _unique_pairs
from .quality_merged_write_ack import _digest, _number
from .quality_output_profile_observation import ProfileOutcome, _observe_normalized_profile
from .quality_retry_contract import RetryIdentity
from .quality_retry_slice_evidence import RepairEvidenceScope
from .quality_retry_sqlite_proof import LedgerUnavailable, LocalSendReservation
from .quality_retry_source_observation import SourceInputObservation, extract_by_path, observe_source_inputs
from .quality_runtime_store import QualityRuntimeStore, RuntimeTicket, read_ledger_key
from .runtime.sinks.es_sink import ESSink


class ManagedQualityUnavailable(ValueError):
    """Failure that can be reported without exposing documents or settings."""


def _require(condition):
    if not condition:
        raise ManagedQualityUnavailable("managed ES quality unavailable")


def _partial_update_value(old, update):
    """Predict ES's recursive object patch for the fields in this update."""
    if not isinstance(old, dict) or not isinstance(update, dict):
        return update
    expected = dict(old)
    for name, value in update.items():
        expected[name] = _partial_update_value(old.get(name), value)
    return expected


@dataclass(frozen=True)
class ManagedRow:
    ticket: RuntimeTicket = field(repr=False)
    source: SourceInputObservation = field(repr=False)
    text: str = field(repr=False)
    basis: tuple
    capture: RepairGenerationCapture = field(repr=False)


class ManagedConsumerCapture:
    """Route existing single-row Consumer observations by registered item."""

    def __init__(self, registry):
        self.registry = registry
        self._rows = {}
        self._lock = Lock()

    def get(self, item):
        with self._lock:
            return self._rows.get(str(item))

    def reserve_repair_handoff(self, item, basename):
        with self._lock:
            capture = self._rows.get(str(item))
            if capture is None:
                try:
                    capture = ConsumerRepairCapture(self.registry, item)
                except LocalRepairDocumentUnavailable:
                    return None
                self._rows[str(item)] = capture
        return capture.reserve_repair_handoff(item, basename)

    def bind_repair_claim(self, ticket, claim_id):
        capture = self.get(ticket.item_dir)
        return capture is not None and capture.bind_repair_claim(ticket, claim_id)

    def retire_repair_handoff(self, ticket):
        return self.registry.retire_repair_handoff(ticket)

    def worker_kwargs(self, registry, item, prompt, claim):
        capture = self.get(item)
        return capture.worker_kwargs(registry, item, prompt, claim) if capture else {}

    def observe_batch(self, batch, results):
        by_item = {}
        by_path = {str(path): str(item) for path, item in batch}
        for path, item in by_path.items():
            by_item.setdefault(item, [[], []])[0].append((path, item))
        for result in results or ():
            if isinstance(result, dict) and isinstance(result.get("prompt_file"), str):
                item = by_path.get(result["prompt_file"])
                if item is not None:
                    by_item[item][1].append(result)
        for item, (jobs, envelopes) in by_item.items():
            capture = self.get(item)
            if capture:
                capture.observe_batch(jobs, envelopes)

    def forget(self, item):
        with self._lock:
            self._rows.pop(str(item), None)

    def invalidate(self):
        with self._lock:
            for capture in self._rows.values():
                if not capture.completed_evidence:
                    capture.invalidate()


class ManagedQuality:
    def __init__(self, ctx, adapter, sink, store, transport):
        self.ctx = ctx
        self.adapter = adapter
        self.sink = sink
        self.store = store
        self.transport = transport
        self.rows = {}
        self.confirmed = []
        self.consumer = None
        self.unsettled = False

    @property
    def output(self):
        return self.sink.output_col

    def observe(self, pk, text):
        cfg = self.adapter.cfg
        fingerprint = reobserve_computed_es_execution_fingerprint(self.ctx, self.adapter)
        _require(fingerprint is not None)
        rule = observe_candidate_rule_version(self.sink, self.adapter, self.output)
        source = observe_source_inputs(self.transport.es, cfg, pk,
                                       expected_input=text, expected_stage_inputs={})
        # The legacy operator-specified pipeline hash remains part of the scope
        # in addition to the computed executable fingerprint.
        pipeline = _digest([fingerprint, (cfg.get("rerun") or {}).get("pipeline_hash")])
        identity = RetryIdentity(source.scoped_document_revision(), self.output, pipeline, rule)
        return identity, source

    def _get(self, source, text):
        concrete = source.source
        body = self.transport.es.get(index=concrete.concrete_index, id=concrete.document_id,
                                     params={"realtime": True})
        _require(type(body) is dict and body.get("_index") == concrete.concrete_index
                 and body.get("_id") == concrete.document_id and body.get("found") is True)
        document = body.get("_source")
        _require(type(document) is dict
                 and extract_by_path(document, self.adapter.cfg["input_col"]) == text)
        return document, (_number(body, "_seq_no", 0), _number(body, "_primary_term", 1),
                          _number(body, "_version", 1))

    def prepare(self, pk, text, source_inputs):
        _require(type(pk) is str and type(text) is str and not source_inputs)
        identity, source = self.observe(pk, text)
        document, basis = self._get(source, text)
        decision = self.adapter.check_source_pending(document, [self.output])
        if not decision.pending:
            blocked = self.store.blocked_phase(source.source, self.output)
            if blocked is not None:
                self.unsettled = True
            return None, blocked or "COMPLETE"
        reasons = [decision.reason, *decision.diagnostics.get("secondary_reasons", ())]
        force = (self.adapter.cfg.get("rerun") or {}).get("force_since")
        force_epoch = _digest(str(force)) if "force_since" in reasons else None
        ticket, reason = self.store.start(source.source, identity, basis=basis, force_epoch=force_epoch)
        if ticket is None:
            if reason != "COMPLETE":
                self.unsettled = True
            return None, reason
        try:
            scope = RepairEvidenceScope(identity, ticket.attempt, ticket.claim_revision)
            capture = RepairGenerationCapture(scope, source, input_col=self.adapter.cfg["input_col"],
                                              expected_input=text, task=self.ctx.task)
        except ValueError:
            # No prompt or Queue receipt has been published.
            self.store.finish(ticket, no_result=True)
            raise
        row = ManagedRow(ticket, source, text, basis, capture)
        self.rows[pk] = row
        return row, None

    def no_result(self, pk, row):
        self.store.finish(row.ticket, no_result=True)
        self.rows.pop(pk, None)
        self.unsettled = True

    def settle(self, pk, item):
        row = self.rows.get(pk)
        try:
            _require(row is not None)
            ticket = row.ticket
            capture = self.consumer.get(item)
            _require(capture is not None)
            merge = RepairMergeCapture(capture)
            combine_api_finished_item(item, self.ctx, repair_merge_capture=merge)
            observed = observe_merged_candidate(self.sink, self.adapter, merge, self.output)
            _require(observed.scope == RepairEvidenceScope(ticket.identity, ticket.attempt,
                                                            ticket.claim_revision))
            _require(self.observe(pk, row.text) == (ticket.identity, row.source))
            document, basis = self._get(row.source, row.text)
            _require(basis == row.basis and self.adapter.check_source_pending(document, [self.output]).pending)
            if observed.outcome is not CandidateOutcome.STRUCTURALLY_ACCEPTED:
                result = self.store.finish(ticket, code=observed.outcome.value, detail=observed.detail_code)
                self.unsettled = True
                return "quality_needs_review" if result == "NEEDS_REVIEW" else "quality_rejected"
            self._write(row, merge, observed, document, basis)
            self.confirmed.append(pk)
            return "merged"
        except Exception:
            # Covers failures both before and after the send reservation. Only
            # an explicit, attributable successful readback can release a send.
            self.unsettled = True
            if row is not None:
                try:
                    # This CAS can release only our exact ACTIVE lease. A
                    # committed reservation (even with lost local ACK) wins.
                    self.store.finish(row.ticket, no_result=True)
                except LedgerUnavailable:
                    pass
            return "quality_unverified"
        finally:
            self.rows.pop(pk, None)
            self.consumer.forget(item)

    def _write(self, row, merge, observed, previous_document, basis):
        evidence, artifact, raw = merge.artifact_snapshot()
        _require(evidence.result_sha256 == observed.result_sha256)
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant)
        profile, normalized = _observe_normalized_profile(self.sink, payload, self.output)
        _require(profile.outcome is ProfileOutcome.STRUCTURALLY_ACCEPTED)
        doc = self.sink._prepare_update_doc(normalized)
        _require(self.output in doc and set(doc) <= {self.output, self.sink.meta_field, "update_time_ai"})
        source = row.source.source
        seq, term, version = basis
        params = {"if_seq_no": seq, "if_primary_term": term, "retry_on_conflict": 0, "refresh": "false"}
        body = {"doc": doc, "doc_as_upsert": False}
        expected = {name: _partial_update_value(previous_document.get(name), value)
                    for name, value in doc.items()}
        action = _digest([source.concrete_index, source.document_id, body, params])
        reservation = LocalSendReservation(row.ticket.claim_revision, evidence.generation_id,
                                           evidence.result_sha256, action)
        self.store.reserve_send(row.ticket, reservation)
        self.store.assert_reserved(row.ticket, reservation)
        _require(merge.artifact_snapshot() == (evidence, artifact, raw)
                 and self.observe(source.document_id, row.text) == (row.ticket.identity, row.source))
        response = self.transport.es.update(index=source.concrete_index, id=source.document_id,
                                            body=body, params=params)
        _require(type(response) is dict and response.get("_index") == source.concrete_index
                 and response.get("_id") == source.document_id and response.get("result") == "updated"
                 and not response.get("error"))
        shards = response["_shards"]
        count = _number(shards, "total", 1)
        _require(_number(shards, "successful", 1) == count and _number(shards, "failed", 0) == 0)
        after = (_number(response, "_seq_no", 0), _number(response, "_primary_term", 1),
                 _number(response, "_version", 1))
        _require(after[0] > seq and after[1:] == (term, version + 1))
        readback, read_basis = self._get(row.source, row.text)
        _require(read_basis == after and all(readback.get(name) == value for name, value in expected.items())
                 and self.observe(source.document_id, row.text) == (row.ticket.identity, row.source))
        self.store.finish(row.ticket, ack={"action": action, "seq": after[0], "term": after[1],
                                          "version": after[2], "artifact": evidence.result_sha256,
                                          "generation": evidence.generation_id})


def open_managed_quality(ctx, adapter, sink, settings):
    if settings is None or (type(settings) is dict and set(settings) == {"enabled"}
                            and settings["enabled"] is False):
        return None
    try:
        _require(type(settings) is dict and set(settings) == {"enabled", "ledger_file", "key_file"})
        if settings["enabled"] is False:
            store = QualityRuntimeStore(settings["ledger_file"], read_ledger_key(settings["key_file"]), read_only=True)
            counts = store.snapshot(include_rows=False)["counts"]
            _require(not any(counts[key] for key in ("review", "send_uncertain", "incomplete")))
            return None
        _require(settings["enabled"] is True and os.environ.get("GLM_ES_MANAGED_QUALITY") == "1")
        cfg = adapter.cfg
        hosts = cfg.get("hosts") or [cfg.get("es_host")]
        _require(type(hosts) in (list, tuple) and len(hosts) == 1
                 and type(hosts[0]) is str and hosts[0].startswith("https://")
                 and cfg.get("es_verify_certs", True) is True and cfg.get("es_ca_certs"))
        _require(type(sink) is ESSink and sink._es_id_col() == cfg.get("id_col") == "_id"
                 and sink.meta_field == sink.output_col + "_meta"
                 and not sink._buffer and not any(cfg.get(k) for k in (
                     "routing", "es_routing", "stage_source_input_cols", "es_writeback_rules",
                     "es_flatten_writeback_rules", "reset_output", "es_apply_mapping")))
        _require(not any(getattr(ctx, k, None) for k in (
            "stages", "stage_cfg", "task_config", "sql_writeback_rules", "es_writeback_rules",
            "flatten_json_output", "es_flatten_writeback_rules"))
            and str(getattr(ctx, "sql_writeback_source", "combined") or "combined").lower() == "combined"
            and not should_merge_slices(ctx)
            and not parse_reduction_config(getattr(ctx, "reduction", None)).enabled
            and reobserve_computed_es_execution_fingerprint(ctx, adapter) is not None)
        observe_candidate_rule_version(sink, adapter, sink.output_col)
        store = QualityRuntimeStore(settings["ledger_file"], read_ledger_key(settings["key_file"]))
        return ManagedQuality(ctx, adapter, sink, store, adapter.open_quality_transport())
    except Exception:
        raise ManagedQualityUnavailable("managed ES quality activation refused") from None
