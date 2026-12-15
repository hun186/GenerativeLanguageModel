"""Synthetic supplied slice shape only, not runtime/authenticated receipts."""
from dataclasses import replace
from uuid import UUID

import pytest

from czjLLM.es_mode.quality_retry_contract import RetryIdentity
from czjLLM.es_mode.quality_retry_slice_evidence import (
    MAX_SLICES, ExpectedSlice, LocalSliceObservation, RepairEvidenceScope,
    SliceEvidenceUnavailable, SliceManifest, SliceSetShape,
    inspect_repair_slice_shape,
)


def uid(n, *, hex_form=False):
    value = UUID(int=n, version=4)
    return value.hex if hex_form else str(value)


def fixture(count=2):
    identity = RetryIdentity("PRIVATE_SOURCE", "multidim_event_json", "a"*64, "quality-v1")
    scope = RepairEvidenceScope(identity, uid(1000), 2)
    manifest = SliceManifest(scope, tuple(
        ExpectedSlice(i, uid(i+1), f"{i:064x}") for i in range(count)))
    observations = tuple(
        LocalSliceObservation(scope, item.slot, item.queue_claim_event_id,
                              uid(item.slot+2000, hex_form=True),
                              item.prompt_sha256, "b"*64)
        for item in manifest.slices)
    return manifest, observations


@pytest.mark.parametrize("count", [1, 2, 20, MAX_SLICES])
def test_full_shape_is_order_independent_and_not_a_quality_decision(count):
    manifest, items = fixture(count)
    result = inspect_repair_slice_shape(manifest, tuple(reversed(items)))
    assert result.shape is SliceSetShape.COMPLETE_SHAPE_ONLY
    assert result.expected == result.observed == count
    assert set(vars(result)) == {"shape", "expected", "observed"}
    assert "PRIVATE_SOURCE" not in repr(manifest)
    assert manifest.scope.attempt_id not in repr(items)
    assert items[0].result_sha256 not in repr(items)


def test_missing_is_incomplete_not_no_result():
    manifest, items = fixture(20)
    for subset in ((), items[:1], items[1:]):
        result = inspect_repair_slice_shape(manifest, subset)
        assert result.shape is SliceSetShape.INCOMPLETE
        assert result.observed == len(subset)


@pytest.mark.parametrize("change", [
    "duplicate", "extra_slot", "other_attempt", "other_revision", "other_source",
    "other_pipeline", "other_rule", "other_output", "wrong_claim", "wrong_prompt",
    "reused_worker", "invalid_element", "mutable_collection",
])
def test_conflicting_or_replayed_shape_never_returns_complete(change):
    manifest, items = fixture()
    a,b = items
    scope = a.scope
    if change == "duplicate":
        bad = (a,a,b)
    elif change == "extra_slot":
        bad = (a,replace(b,slot=2))
    elif change == "other_attempt":
        bad = (a,replace(b,scope=replace(scope,attempt_id=uid(4000))))
    elif change == "other_revision":
        bad = (a,replace(b,scope=replace(scope,claim_revision=4)))
    elif change in ("other_source","other_pipeline","other_rule","other_output"):
        fields = {"other_source": {"source_document_id":"different"},
                  "other_pipeline":{"verified_pipeline_sha256":"c"*64},
                  "other_rule":{"quality_rule_version":"quality-v2"},
                  "other_output":{"output_col":"other"}}
        bad = (a,replace(b,scope=replace(scope,identity=replace(scope.identity,**fields[change]))))
    elif change == "wrong_claim":
        bad = (a,replace(b,queue_claim_event_id=uid(4001)))
    elif change == "wrong_prompt":
        bad = (a,replace(b,prompt_sha256="d"*64))
    elif change == "reused_worker":
        bad = (a,replace(b,worker_call_id=a.worker_call_id))
    elif change == "invalid_element":
        bad = (a,{})
    else:
        bad = [a,b]
    with pytest.raises(SliceEvidenceUnavailable, match="^repair slice evidence unavailable$"):
        inspect_repair_slice_shape(manifest,bad)


def test_manifest_rejects_ambiguity_and_unbounded_input():
    manifest, items = fixture()
    a,b = manifest.slices
    for value in ((), (b,a), (a,a), (a,replace(b,queue_claim_event_id=a.queue_claim_event_id)),
                  [a,b], (a,)*(MAX_SLICES+1)):
        with pytest.raises(SliceEvidenceUnavailable):
            SliceManifest(manifest.scope,value)
    with pytest.raises(SliceEvidenceUnavailable):
        inspect_repair_slice_shape(manifest,(items[0],)*(MAX_SLICES+1))


@pytest.mark.parametrize("field,value", [
    ("slot",True), ("slot",-1), ("queue_claim_event_id","not-uuid"),
    ("worker_call_id",uid(1)), ("worker_call_id","0"*32),
    ("prompt_sha256","A"*64), ("result_sha256","private raw result"),
])
def test_invalid_observation_values_are_rejected(field,value):
    _,items = fixture()
    with pytest.raises(SliceEvidenceUnavailable):
        replace(items[0],**{field:value})
