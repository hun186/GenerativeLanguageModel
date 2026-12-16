"""Explicit single-document update ACK observation for disposable fixtures.

Not the legacy bulk path, a runtime caller, durable receipt, production write
authorization, or automatic reconciliation. No buffer, upsert or retry.
A failed observation may have applied the update: do not replay.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json

from .quality_candidate_observation import CandidateOutcome
from .quality_merged_candidate_observation import (
    observe_merged_candidate, _unique_pairs, _invalid_constant,
)
from .quality_output_profile_observation import (
    ProfileOutcome, _observe_normalized_profile,
)
from .quality_retry_budget_inspection import _inspect
from .quality_retry_contract import Phase, RetryPolicy
from .quality_retry_disposable_claim import DisposableClaim
from .quality_retry_slice_evidence import RepairEvidenceScope
from .quality_retry_source_observation import (
    SourceInputObservation, _input_snapshot, extract_by_path,
)
from .runtime.sinks.es_sink import ESSink


class MergedWriteAckUnavailable(ValueError):
    """Fixed diagnostic: absence of an ACK does not prove no write."""


@dataclass(frozen=True)
class LocalMergedWriteAck:
    scope: RepairEvidenceScope = field(repr=False)
    generation_id: str = field(repr=False)
    result_sha256: str = field(repr=False)
    action_sha256: str = field(repr=False)
    seq_no: int
    primary_term: int
    version: int


def _require(ok):
    if not ok:
        raise MergedWriteAckUnavailable("disposable merged write ACK unavailable")


def _digest(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("ascii")
    _require(0 < len(raw) <= 16_000_000)
    return hashlib.sha256(raw).hexdigest()


def _number(body, key, minimum):
    value = body[key]
    _require(type(value) is int and value >= minimum)
    return value


def _response(response, index, doc_id):
    # The SDK ObjectApiResponse carries both HTTP metadata and the body.
    _require(type(response.meta.status) is int and response.meta.status == 200)
    body = response.body
    _require(type(body) is dict and body.get("_index") == index
             and body.get("_id") == doc_id and not body.get("error"))
    return body


class DisposableMergedWriteCapture:
    """One-shot process-local observation, explicit fixture caller only.

    Reuses actual single-field Sink normalization and document construction,
    but deliberately does NOT enqueue or flush legacy Row Merger actions.
    Only exact _id, same concrete index, strict optimistic-concurrency
    update is supported. A separate future gate must authenticate the
    execution and persist the ACK; no ledger transition is made here.
    """

    def __init__(self):
        self._used = False
        self._observed_ack = None

    @property
    def observed_ack(self):
        """Historical process-local ACK, not a durable or authenticated token."""
        return self._observed_ack

    def observe(self, sink, adapter, ledger, policy, *, claim, merge, logical_id,
                expected_input, expected_stage_inputs, output_col):
        try:
            _require(not self._used)
            self._used = True
            _require(type(sink) is ESSink and type(claim) is DisposableClaim
                     and type(policy) is RetryPolicy and policy.enabled
                     and claim.policy == policy
                     and sink._buffer == [] and sink._buffer_bytes == 0)
            cfg = adapter.cfg
            _require(cfg.get("id_col") == "_id"
                     and sink._es_id_col() == "_id"
                     and not cfg.get("routing") and not cfg.get("es_routing")
                     and sink.meta_field == output_col + "_meta"
                     and (cfg.get("rerun") or {}).get("meta_field", sink.meta_field)
                         == sink.meta_field)
            stages = deepcopy(expected_stage_inputs)
            _require(stages == {})
            pairs = _input_snapshot(cfg, expected_input, stages)
            def candidate():
                return observe_merged_candidate(sink, adapter, merge, output_col)
            def inspect():
                observed, state, _ = _inspect(
                    sink, adapter, ledger, policy, logical_id=logical_id,
                    expected_input=expected_input, expected_stage_inputs=stages,
                    output_col=output_col, observe=candidate,
                    version_of=lambda value: value.quality_rule_version)
                _require(observed.outcome is CandidateOutcome.STRUCTURALLY_ACCEPTED
                         and observed.scope.identity == state.identity == claim.identity
                         and observed.scope.attempt_id == state.active_attempt_id == claim.attempt_id
                         and observed.scope.claim_revision == state.revision == claim.revision
                         and state.phase is Phase.IN_FLIGHT
                         and state.failed_repairs == claim.failed_repairs
                         and state.failed_repairs < policy.max_failed_repairs)
                return observed, state
            observed, state = inspect()
            source = adapter.observe_quality_retry_inputs(
                logical_id, expected_input=expected_input, expected_stage_inputs=stages)
            _require(type(source) is SourceInputObservation
                     and source.scoped_document_revision() == claim.identity.source_document_id
                     and source.source.document_id == logical_id
                     and source.source.concrete_index == sink.index)
            index, doc_id = source.source.concrete_index, source.source.document_id
            client = sink.es.options(max_retries=0, retry_on_timeout=False)
            before = _response(client.get(index=index, id=doc_id, realtime=True), index, doc_id)
            _require(before.get("found") is True and type(before.get("_source")) is dict
                     and all(type(extract_by_path(before["_source"], p)) is str
                             and extract_by_path(before["_source"], p) == v for p, v in pairs))
            seq = _number(before, "_seq_no", 0)
            term = _number(before, "_primary_term", 1)
            version = _number(before, "_version", 1)
            artifact, identity, raw = merge.artifact_snapshot()
            _require(artifact.scope == observed.scope
                     and artifact.result_sha256 == observed.result_sha256)
            payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                                 parse_constant=_invalid_constant)
            profile, normalized = _observe_normalized_profile(sink, payload, output_col)
            _require(profile.outcome is ProfileOutcome.STRUCTURALLY_ACCEPTED)
            doc = sink._prepare_update_doc(normalized)
            _require(output_col in doc and set(doc) <= {output_col, sink.meta_field, "update_time_ai"})
            action = dict(index=index, id=doc_id, doc=doc, doc_as_upsert=False,
                          if_seq_no=seq, if_primary_term=term, retry_on_conflict=0,
                          refresh=False)
            digest = _digest(action)
            _require(inspect() == (observed, state)
                     and adapter.observe_quality_retry_inputs(
                         logical_id, expected_input=expected_input, expected_stage_inputs=stages) == source
                     and merge.artifact_snapshot() == (artifact, identity, raw)
                     and sink._buffer == [] and sink._buffer_bytes == 0)
            if ledger.send_reservation_history_enabled:
                from .quality_retry_sqlite_proof import LocalSendReservation
                ledger.reserve_send(
                    claim.identity, attempt_id=claim.attempt_id,
                    expected_revision=claim.revision, policy=policy,
                    reservation=LocalSendReservation(
                        claim.revision, observed.generation_id, observed.result_sha256, digest))
                # If any check or return fails after COMMIT, retain the hold.
                _require(inspect() == (observed, state)
                         and _digest(action) == digest
                         and merge.artifact_snapshot() == (artifact, identity, raw)
                         and sink._buffer == [] and sink._buffer_bytes == 0)
            # Exactly one explicitly requested single update. No automatic
            # retry or legacy buffer/atexit replay on an uncertain response.
            response = _response(client.update(**action), index, doc_id)
            _require(_digest(action) == digest and response.get("result") == "updated")
            after_seq = _number(response, "_seq_no", 0)
            after_term = _number(response, "_primary_term", 1)
            after_version = _number(response, "_version", 1)
            shards = response["_shards"]
            total = _number(shards, "total", 1)
            _require(_number(shards, "successful", 1) == total
                     and _number(shards, "failed", 0) == 0
                     and after_seq > seq and after_term == term
                     and after_version == version + 1)
            _require(inspect() == (observed, state)
                     and adapter.observe_quality_retry_inputs(
                         logical_id, expected_input=expected_input, expected_stage_inputs=stages) == source
                     and merge.artifact_snapshot() == (artifact, identity, raw)
                     and sink._buffer == [] and sink._buffer_bytes == 0)
            self._observed_ack = LocalMergedWriteAck(
                observed.scope, observed.generation_id, observed.result_sha256,
                digest, after_seq, after_term, after_version)
            return self._observed_ack
        except MergedWriteAckUnavailable:
            raise
        except Exception:
            raise MergedWriteAckUnavailable("disposable merged write ACK unavailable") from None
