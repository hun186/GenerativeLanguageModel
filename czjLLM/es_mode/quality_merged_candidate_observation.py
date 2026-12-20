"""Explicit read-only structural verdict on the actual merged repair artifact.

No budget debit, state transition, sink write, semantic validation, or
authenticated source/pipeline/attempt authority. Unsupported or ambiguous
JSON is unavailable, not a rejected completed repair.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json

from czjLLM.prompt_pipeline.repair_worker_evidence import RepairMergeCapture
from .quality_candidate_observation import CandidateOutcome, observe_candidate


class MergedCandidateUnavailable(ValueError):
    """Fixed diagnostic; never returns payload or private paths."""


@dataclass(frozen=True)
class MergedCandidateObservation:
    scope: object = field(repr=False)
    generation_id: str = field(repr=False)
    result_sha256: str = field(repr=False)
    quality_rule_version: str
    outcome: CandidateOutcome
    detail_code: str | None = None


def _require(ok):
    if not ok:
        raise MergedCandidateUnavailable("merged quality candidate unavailable")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _invalid_constant(_):
    raise MergedCandidateUnavailable("merged quality candidate unavailable")


def observe_merged_candidate(sink, adapter, merge, output_col):
    """Reuse existing actual output profile and required-output rules.

    The captured artifact must be strict nonempty JSON object/array and match
    the original scope's rule version and output column. Read it again after
    observation. No assertion of parity for deferred/stage/flatten transforms,
    source freshness, semantic accuracy, or any future writeback.
    """
    try:
        _require(type(merge) is RepairMergeCapture)
        ctx = sink.ctx
        def combined_only():
            return (str(getattr(ctx, "sql_writeback_source", "combined") or "combined").lower()
                    == "combined" and not getattr(ctx, "sql_writeback_rules", None)
                    and not getattr(ctx, "es_writeback_rules", None)
                    and not getattr(ctx, "stages", None)
                    and not getattr(ctx, "stage_cfg", None)
                    and not getattr(ctx, "task_config", None))
        _require(combined_only())
        evidence, identity, raw = merge.artifact_snapshot()
        _require(evidence.scope.identity.output_col == output_col)
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                             parse_constant=_invalid_constant)
        _require(type(payload) in (dict, list) and bool(payload))
        # The existing candidate API normalizes and checks one payload, never
        # invokes a provider or writes the sink.
        candidate = observe_candidate(sink, adapter, payload, output_col)
        _require(candidate.quality_rule_version == evidence.scope.identity.quality_rule_version)
        _require(merge.artifact_snapshot() == (evidence, identity, raw)
                 and sink.ctx is ctx and combined_only())
        return MergedCandidateObservation(
            evidence.scope, evidence.generation_id, evidence.result_sha256,
            candidate.quality_rule_version, candidate.outcome, candidate.detail_code)
    except MergedCandidateUnavailable:
        raise
    except Exception:
        raise MergedCandidateUnavailable("merged quality candidate unavailable") from None
