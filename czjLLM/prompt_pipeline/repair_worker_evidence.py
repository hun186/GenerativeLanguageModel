"""Local observations from the real wrapper and single-stage Worker boundary.

Not authenticated provider receipts, dispatch permission, sink ACK, or a
durable repair result. The future trusted Consumer must supply a current
one-shot Queue handoff and independently verify scope/pipeline/liveness.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from .repair_generation import (
    ClaimedRepairSlice, MAX_PROMPT_BYTES, _matches_generated_file,
    _read_snapshot, _sha, _text_sha,
)
from .runtime_support.queue_observation import verified_claim_observation


@dataclass(frozen=True)
class ReturnedRepairCall:
    input_text_sha256: str = field(repr=False)
    sent_text_sha256: str = field(repr=False)
    response_text_sha256: str = field(repr=False)


@dataclass(frozen=True)
class LocalWorkerRepairEvidence:
    claim: ClaimedRepairSlice = field(repr=False)
    worker_call_id: str = field(repr=False)
    call: ReturnedRepairCall = field(repr=False)
    result_file_sha256: str = field(repr=False)


def _bounded_text(value):
    return (type(value) is str and 0 < len(value) <= MAX_PROMPT_BYTES
            and len(value.encode("utf-8")) <= MAX_PROMPT_BYTES)


def observe_returned_repair_call(original, sent, response):
    """Observe only one complete, ordinary text choice; no raw text retained."""
    try:
        choices = response.choices
        if len(choices) != 1:
            return None
        choice = choices[0]
        msg = choice.message
        result = msg.content
        if (choice.finish_reason != "stop" or getattr(msg, "tool_calls", None)
                or getattr(msg, "function_call", None)
                or not all(_bounded_text(x) for x in (original, sent, result))):
            return None
        return ReturnedRepairCall(_text_sha(original), _text_sha(sent), _text_sha(result))
    except Exception:
        return None


def verified_worker_repair_claim(claim, item_dir, prompt_file, content, claim_id):
    """Recheck actual current local bytes and the explicitly handed-off claim."""
    try:
        p = Path(prompt_file)
        if (type(claim) is ClaimedRepairSlice and item_dir
                and p.parent == Path(item_dir) / "RUNNING"
                and claim.queue_claim_event_id == claim_id
                and type(claim_id) is str and bool(claim_id)
                and _bounded_text(content)
                and _text_sha(content) == claim.receipt.prompt_text_sha256
                and _matches_generated_file(claim.receipt, p)
                and verified_claim_observation(p, claim_id) == claim_id):
            return claim
    except Exception:
        pass
    return None


def observe_published_repair_result(claim, item_dir, prompt_file, content,
                                    claim_id, worker_call_id, call, output_file, result):
    """Observe the direct published Success only for unchanged returned text.

    The Worker calls this after its actual exclusive publication, before
    unlinking RUNNING. No nested repair/transformed result proof is inferred.
    """
    try:
        if (verified_worker_repair_claim(claim, item_dir, prompt_file, content, claim_id)
                is not claim or type(call) is not ReturnedRepairCall
                or type(worker_call_id) is not str):
            return None
        parsed = UUID(worker_call_id)
        if parsed.hex != worker_call_id or parsed.version != 4:
            return None
        if (call.input_text_sha256 != claim.receipt.prompt_text_sha256
                or not _bounded_text(result)
                or _text_sha(result) != call.response_text_sha256):
            return None
        p = Path(output_file)
        if p.parent != Path(item_dir) / "Success" or p.name != claim.receipt.basename:
            return None
        _, raw = _read_snapshot(p)
        if raw != result.encode("utf-8"):
            return None
        return LocalWorkerRepairEvidence(claim, worker_call_id, call, _sha(raw))
    except Exception:
        return None

class LocalRepairDocumentUnavailable(ValueError):
    """Fixed diagnostic for conflicting, stale or unsupported local evidence."""


def inspect_local_repair_document(registry, item_dir, results):
    """Check actual round-runner return envelopes against original slots.

    Counts are derived from the initial registered generation, not from
    the number of Worker results. This is only local shape/file consistency,
    not an authenticated result, merged document, quality or settlement proof.
    Call before Registry removal or Success cleanup. No runtime caller enabled.
    """
    from czjLLM.es_mode.quality_retry_slice_evidence import (
        MAX_SLICES, ExpectedSlice, LocalSliceObservation, SliceManifest,
        SliceSetObservation, SliceSetShape, inspect_repair_slice_shape,
    )
    from .repair_generation import GeneratedRepairSlice, _safe
    from .runtime_support.load_meter import RepairReservation

    def require(ok):
        if not ok:
            raise LocalRepairDocumentUnavailable("local repair document unavailable")

    try:
        snapshot = registry.repair_dispatch_snapshot(str(item_dir))
        require(snapshot is not None and type(results) is tuple and len(results) <= MAX_SLICES)
        generation, expected_pairs, taken_pairs = snapshot
        expected = dict(expected_pairs)
        require(1 <= len(expected) <= MAX_SLICES and len(expected) == len(expected_pairs)
                and all(type(value) is GeneratedRepairSlice and value.basename == name
                        for name, value in expected_pairs))
        ordered = sorted(expected.values(), key=lambda value: value.slot)
        scope = ordered[0].scope
        require(tuple(value.slot for value in ordered) == tuple(range(len(ordered)))
                and all(value.scope == scope and value.generation_id == ordered[0].generation_id
                        for value in ordered))
        root = Path(item_dir)
        _safe(root)
        taken = {}
        claim_ids = set()
        for name, pair in taken_pairs:
            claim_id, ticket = pair
            require(name in expected and name not in taken and type(ticket) is RepairReservation
                    and ticket.item_dir == str(item_dir) and ticket.basename == name
                    and ticket.generation == generation and ticket.receipt == expected[name]
                    and claim_id not in claim_ids)
            # Reuse the existing canonical Queue claim and digest contract.
            value = ExpectedSlice(expected[name].slot, claim_id, expected[name].prompt_text_sha256)
            claim_ids.add(claim_id)
            taken[name] = value
        observations = []
        seen = set()
        worker_ids = set()
        for result in results:
            require(type(result) is dict and result.get("ok") is True and result.get("error") == "")
            raw = result.get("raw")
            require(type(raw) is dict and raw.get("ok") is True and raw.get("error") == "")
            evidence = raw.get("local_repair_evidence")
            require(type(evidence) is LocalWorkerRepairEvidence
                    and type(evidence.claim) is ClaimedRepairSlice
                    and type(evidence.claim.receipt) is GeneratedRepairSlice
                    and type(evidence.call) is ReturnedRepairCall)
            name = evidence.claim.receipt.basename
            require(name in taken and name not in seen
                    and evidence.claim.receipt == expected[name]
                    and evidence.claim.registry_generation == generation
                    and evidence.claim.queue_claim_event_id == taken[name].queue_claim_event_id
                    and evidence.call.input_text_sha256 == expected[name].prompt_text_sha256
                    and evidence.worker_call_id not in worker_ids)
            running = root / "RUNNING" / name
            success = root / "Success" / name
            require(Path(result.get("prompt_file", "")) == running
                    and Path(raw.get("promptFile", "")) == running
                    and Path(raw.get("outputSaveFN", "")) == success
                    and not running.exists() and not running.is_symlink())
            todo = root / "TODO" / name
            require(not todo.exists() and not todo.is_symlink())
            output = raw.get("output")
            require(_bounded_text(output) and result.get("output") == output)
            _, data = _read_snapshot(success)
            require(data == output.encode("utf-8")
                    and _sha(data) == evidence.result_file_sha256
                    and evidence.call.response_text_sha256 == evidence.result_file_sha256)
            # This field represents actual finalized SDK content, distinct from
            # the original Queue prompt. Its hash is only a local observation.
            sent = evidence.call.sent_text_sha256
            require(type(sent) is str and len(sent) == 64
                    and all(ch in "0123456789abcdef" for ch in sent))
            observations.append(LocalSliceObservation(
                scope, expected[name].slot, taken[name].queue_claim_event_id,
                evidence.worker_call_id, evidence.call.input_text_sha256,
                evidence.result_file_sha256))
            seen.add(name)
            worker_ids.add(evidence.worker_call_id)
        require(registry.repair_dispatch_snapshot(str(item_dir)) == snapshot)
        if len(taken) != len(expected) or len(seen) != len(expected):
            return SliceSetObservation(SliceSetShape.INCOMPLETE, len(expected), len(seen))
        # Complete local shape additionally requires the exact current result
        # set, not merely a matching number of outputs.
        for folder in ("TODO", "RUNNING"):
            path = root / folder
            require(not path.is_symlink())
            if path.exists():
                require(path.is_dir() and not any(path.iterdir()))
        success = root / "Success"
        _safe(success)
        require(set(p.name for p in success.iterdir()) == set(expected))
        manifest = SliceManifest(scope, tuple(sorted(taken.values(), key=lambda value: value.slot)))
        observation = inspect_repair_slice_shape(manifest, tuple(observations))
        require(registry.repair_dispatch_snapshot(str(item_dir)) == snapshot)
        return observation
    except Exception:
        raise LocalRepairDocumentUnavailable("local repair document unavailable") from None

MAX_CONSUMER_CAPTURE_BYTES = 16_000_000


class ConsumerRepairCapture:
    """Explicit, single-row, process-local observation of real Consumer returns.

    Construct only for a disposable, already registered generation. The
    existing runtime does not construct or enable this object. It never
    authorizes dispatch, changes retries, writes a sink or settles a ledger.
    Only Consumer coordinator callbacks use it; never send it to Workers.
    """

    def __init__(self, registry, item_dir):
        from .repair_generation import GeneratedRepairSlice
        from czjLLM.es_mode.quality_retry_slice_evidence import MAX_SLICES

        snapshot = registry.repair_dispatch_snapshot(str(item_dir))
        if (snapshot is None or snapshot[2] or not 1 <= len(snapshot[1]) <= MAX_SLICES
                or any(type(value) is not GeneratedRepairSlice for _, value in snapshot[1])):
            raise LocalRepairDocumentUnavailable("local repair document unavailable")
        self._registry = registry
        self._item = str(item_dir)
        self._initial = snapshot[:2]
        self._paths = {str(Path(self._item) / "RUNNING" / name)
                       for name, _ in snapshot[1]}
        self._issued = {}
        self._results = {}
        self._bytes = 0
        self._invalid = False
        self._observation = inspect_local_repair_document(registry, self._item, ())
        self._completed_evidence = ()

    @property
    def observation(self):
        """Historical local shape observed before Meter ACK, not current authority."""
        return self._observation

    @property
    def completed_evidence(self):
        """Bounded digest-only evidence; callers must revalidate before further use."""
        return self._completed_evidence

    def invalidate(self):
        self._invalid = True
        self._results.clear()
        self._issued.clear()
        self._bytes = 0
        self._observation = None
        self._completed_evidence = ()

    def _current(self):
        snapshot = self._registry.repair_dispatch_snapshot(self._item)
        return not self._invalid and snapshot is not None and snapshot[:2] == self._initial

    # Narrow adapter for the existing optional Queue observation entry.
    # Unrelated rows must not consume their independent repair receipts.
    def reserve_repair_handoff(self, item_dir, basename):
        if str(item_dir) != self._item:
            return None
        if not self._current():
            self.invalidate()
            return None
        return self._registry.reserve_repair_handoff(item_dir, basename)

    def bind_repair_claim(self, ticket, claim_id):
        if ticket.item_dir != self._item or not self._current():
            self.invalidate()
            return False
        return self._registry.bind_repair_claim(ticket, claim_id)

    def retire_repair_handoff(self, ticket):
        return self._registry.retire_repair_handoff(ticket)

    def worker_kwargs(self, registry, item_dir, prompt_file, claim_id):
        from .repair_generation import take_verified_repair_handoff

        if str(item_dir) != self._item:
            return {}
        try:
            path = str(prompt_file)
            if (registry is not self._registry or not self._current()
                    or path not in self._paths or path in self._issued
                    or self._completed_evidence):
                raise LocalRepairDocumentUnavailable("local repair document unavailable")
            claim = take_verified_repair_handoff(registry, item_dir, path, claim_id)
            if claim is None:
                raise LocalRepairDocumentUnavailable("local repair document unavailable")
            self._issued[path] = claim
            return {"repair_claimed_slice": claim}
        except Exception:
            self.invalidate()
            return {}

    def observe_batch(self, batch, results):
        """Consume actual normalized Worker envelopes before completion Meter ACK.

        Missing, duplicate, contradictory or over-budget returns irreversibly
        invalidate this capture. No inference from queue counts or Success alone.
        Temporary raw output references are bounded and released on completion
        or invalidation; nothing is logged/persisted here.
        """
        if self._invalid:
            return
        try:
            selected = [str(path) for path, item in batch if str(item) == self._item]
            if not selected:
                return
            if (not self._current() or self._completed_evidence
                    or len(selected) != len(set(selected))
                    or any(path not in self._issued or path in self._results for path in selected)):
                raise LocalRepairDocumentUnavailable("local repair document unavailable")
            matches = {}
            for result in results or ():
                if type(result) is not dict:
                    continue
                path = result.get("prompt_file")
                if path not in selected:
                    continue
                if path in matches:
                    raise LocalRepairDocumentUnavailable("local repair document unavailable")
                matches[path] = result
            if set(matches) != set(selected):
                raise LocalRepairDocumentUnavailable("local repair document unavailable")
            for path, result in matches.items():
                raw = result.get("raw")
                evidence = raw.get("local_repair_evidence") if type(raw) is dict else None
                output = result.get("output")
                if (type(evidence) is not LocalWorkerRepairEvidence
                        or evidence.claim != self._issued[path] or not _bounded_text(output)):
                    raise LocalRepairDocumentUnavailable("local repair document unavailable")
                self._bytes += len(output.encode("utf-8"))
                if self._bytes > MAX_CONSUMER_CAPTURE_BYTES:
                    raise LocalRepairDocumentUnavailable("local repair document unavailable")
                # Retain only fields required by the existing document check,
                # not arbitrary raw Worker metadata.
                self._results[path] = {
                    "prompt_file": path, "ok": result.get("ok"), "error": result.get("error"),
                    "output": output, "raw": {
                        "promptFile": raw.get("promptFile"), "outputSaveFN": raw.get("outputSaveFN"),
                        "ok": raw.get("ok"), "error": raw.get("error"),
                        "output": raw.get("output"), "local_repair_evidence": evidence,
                    },
                }
            observation = inspect_local_repair_document(
                self._registry, self._item, tuple(self._results.values()))
            self._observation = observation
            from czjLLM.es_mode.quality_retry_slice_evidence import SliceSetShape
            if observation.shape is SliceSetShape.COMPLETE_SHAPE_ONLY:
                self._completed_evidence = tuple(
                    result["raw"]["local_repair_evidence"]
                    for result in self._results.values())
                self._results.clear()
                self._bytes = 0
        except Exception:
            self.invalidate()


@dataclass(frozen=True)
class LocalMergedRepairEvidence:
    """Historical local read/write association; never a quality or sink ACK."""
    scope: object = field(repr=False)
    generation_id: str = field(repr=False)
    slices: tuple = field(repr=False)
    result_sha256: str = field(repr=False)


class RepairMergeCapture:
    """Explicit single-use observation for the existing legacy combiner.

    Only a completed Consumer capture is accepted. No production caller,
    authenticated origin, atomic cross-file snapshot or durable authority.
    Unsupported or inconsistent evidence fails the explicit disposable call,
    without changing the uninstrumented legacy path.
    """

    def __init__(self, consumer):
        self._state = "new"
        self._evidence = None
        self._consumer = consumer
        self._seen = {}
        self._snapshot = None
        self._expected = {}

    @property
    def evidence(self):
        return self._evidence

    def invalidate(self):
        self._state = "invalid"
        self._evidence = None

    def _require(self, condition):
        if not condition:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable")

    def _current(self):
        c = self._consumer
        self._require(type(c) is ConsumerRepairCapture and c._current()
                      and c._registry.repair_dispatch_snapshot(c._item) == self._snapshot)

    def begin(self, item, reduction_enabled):
        from czjLLM.es_mode.quality_retry_slice_evidence import SliceSetShape
        try:
            c = self._consumer
            self._require(self._state == "new" and type(c) is ConsumerRepairCapture
                          and str(item) == c._item and not reduction_enabled
                          and c.observation is not None
                          and c.observation.shape is SliceSetShape.COMPLETE_SHAPE_ONLY)
            self._snapshot = c._registry.repair_dispatch_snapshot(c._item)
            self._current()
            generation, expected, taken = self._snapshot
            receipts, claims = dict(expected), dict(taken)
            self._expected = {e.claim.receipt.basename: e for e in c.completed_evidence}
            self._require(len(self._expected) == len(c.completed_evidence) == len(receipts)
                          == len(claims) and set(self._expected) == set(receipts) == set(claims))
            for name, e in self._expected.items():
                claim_id, ticket = claims[name]
                self._require(e.claim.receipt == receipts[name] == ticket.receipt
                              and e.claim.registry_generation == generation == ticket.generation
                              and e.claim.queue_claim_event_id == claim_id)
            self._state = "reading"
            self._check_sources()
        except Exception:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable") from None

    def _check_sources(self):
        from .repair_generation import _safe
        self._current()
        root = Path(self._consumer._item)
        _safe(root / "Success")
        self._require({p.name for p in (root / "Success").iterdir()} == set(self._expected))
        for folder in ("TODO", "RUNNING"):
            p = root / folder
            _safe(p)
            self._require(not p.exists() or (p.is_dir() and not any(p.iterdir())))

    def read(self, path):
        from .repair_generation import _normalize
        try:
            self._require(self._state == "reading")
            self._current()
            p = Path(path)
            self._require(p.parent == Path(self._consumer._item) / "Success"
                          and p.name in self._expected and p.name not in self._seen)
            identity, raw = _read_snapshot(p)
            self._require(_sha(raw) == self._expected[p.name].result_file_sha256)
            text = _normalize(raw.decode("utf-8"))
            self._seen[p.name] = identity
            return text
        except Exception:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable") from None

    def before_write(self, path, text):
        from .repair_generation import _safe
        import os
        try:
            self._require(self._state == "reading" and set(self._seen) == set(self._expected))
            self._check_sources()
            root = Path(self._consumer._item)
            for name, identity in self._seen.items():
                current, raw = _read_snapshot(root / "Success" / name)
                self._require(current == identity and _sha(raw) == self._expected[name].result_file_sha256)
            self._current()
            p = Path(path)
            _safe(p)
            self._require(root.resolve() not in (p.resolve(), *p.resolve().parents))
            self._require(_bounded_text(text))
            # Match the existing text-mode writer, including Windows newlines.
            raw = text.replace("\n", os.linesep).encode("utf-8")
            self._require(0 < len(raw) <= MAX_PROMPT_BYTES)
            self._output = (p, _sha(raw))
            self._state = "writing"
        except Exception:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable") from None

    def after_write(self, path):
        try:
            self._require(self._state == "writing" and Path(path) == self._output[0])
            self._check_sources()
            root = Path(self._consumer._item)
            for name, identity in self._seen.items():
                current, raw = _read_snapshot(root / "Success" / name)
                self._require(current == identity and _sha(raw) == self._expected[name].result_file_sha256)
            _, raw = _read_snapshot(Path(path))
            self._require(_sha(raw) == self._output[1])
            self._current()
            ordered = tuple(sorted(self._expected.values(), key=lambda e: e.claim.receipt.slot))
            first = ordered[0].claim.receipt
            self._evidence = LocalMergedRepairEvidence(first.scope, first.generation_id,
                                                       ordered, self._output[1])
            self._state = "complete"
        except Exception:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable") from None


    def artifact_snapshot(self):
        """Read the captured output path, never a caller-supplied substitute.

        Historical byte association only; the Registry/workspace may already
        have been retired. No liveness or sink authority is inferred.
        """
        try:
            self._require(self._state == "complete" and self._evidence is not None)
            identity, raw = _read_snapshot(self._output[0])
            self._require(_sha(raw) == self._output[1] == self._evidence.result_sha256)
            return self._evidence, identity, raw
        except Exception:
            self.invalidate()
            raise LocalRepairDocumentUnavailable("local repair merge unavailable") from None
