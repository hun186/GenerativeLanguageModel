# api contract
## Current Summary
- #360: HTTP read inactivity, SDK retries 0–10, round deadline ctx > model > env/default; thinking_level False→none/named effort, explicit suffix wins. Opt-in effort/suffix bind Extract resume/Reduction fingerprints; absent unchanged. Provider unverified. Streaming requires retries=0, finish+usage; no partial/replay; typed SDK SSE errors, numeric start/chunk/assembled/failed, no fake heartbeat/raw text.
- **#359 endpoint admission (merged):** fixed `n_process`/`nProcess` wins; otherwise positive `workers_per_endpoint` × distinct available local URLs. Positive `max_concurrent_per_endpoint` requires owned tracked leases, no untracked fallback. Nested repair shares parent scope after release; no provider cancellation guarantee.
- #299 `slice_json_repair` / `JSON_REPAIR_SUCCEEDED` allows strict scalar detail and fixed `repair_class`: JSON_REPAIR_{SYNTAX_CANDIDATE,TAIL_CANDIDATE,CONTENT_EDIT,LARGE_CHANGE,COMPARISON_UNAVAILABLE}. No extra ID/raw JSON/prompt/endpoint, v1 denominators unchanged, no semantic correctness proof.
- ThreadPool observes Futures out of order, returns in input order. `BatchRunTimeout.finished` and `CONSUMER_STATE.thread_round_{completed_count,drain_active,timeout_running,cancelled_before_start}` are local, not sink ACK. Cancel unstarted only; active Threads drain. Worker TimeoutError distinct.
- In-flight lease: renew_url_load(url, PGMSubDir, *, lease_token) extends exact unexpired token; None=lost, unchanged=lock timeout/no write. maintain_url_load_lease(..., lease_token=...) wraps CallLLMAPI, joins before release; legacy uncapped 1200s, explicit cap until foreground API return (hung client retains slot; crash TTL). No new claim on failure or HTTP/Queue/sink change.
- LB: select_idle_ollama_url(..., return_lease_token=False) returns URL; True returns (url, exact_persisted_float_token_or_None), None=no claim. release_url_load(..., lease_token=None) no-op; explicit token releases own lease; omitted legacy oldest-live. No Queue/HTTP/sink change.
- JSON list `require_complete=True` fails closed on missing/skipped/incomplete segments; default tolerant; `PromptResultHandler` opts in.
- Worker dispatch: `PromptAPIPipeline.__init__(dispatch_item_dir="")` requires item dir (blank disables). `write_worker_dispatch_observation(...)` atomic SHA256 row/slice IDs, scrubbed model/IP, assigned/calling/returned/failed. GUI max 100 rows × 256 calls. Not provider receipt, retry family or sink ACK; Meter/Audit unchanged.
### Root reduction configuration
- Root `reduction` is opt-in and strictly accepts `enabled`, `profile`, `controller`, `options`, `controller_options`, and `runtime`. Explicit reduction is incompatible with `merge_slices=true`; absence or disabled reduction preserves legacy behavior.
- Controllers are `single_pass`, `fixed_rounds`, and `adaptive_hierarchical`. Hierarchical controllers require `profile: concat_text`, strict controller options and nonblank `runtime.round_task`.
- Canonical reducer profiles are `concat_text`, `concat_json_list`, `legacy_json_deep_merge`, `dedup`, `group`, `entity_union`, `rank`, `top_k`, `composite`, `semantic_llm`, and `structured_relational`. Detailed aliases/examples live in `docs/usage/reduction_engine_v1.md`.
- `execution_budget_capacity`, when configured, is a positive integer process-local hard ceiling for leaf work. Budget capacity is operational and excluded from semantic identity.
### Hierarchical checkpoints and execution identity
- `reduce_hierarchical_text()` consumes prepared text, deterministic controller policy and a narrow next-round callback. Completed checkpoint JSON is the commit marker; corrupt/incompatible committed chains fail closed.
- Checkpointed execution requires deterministic semantic identity. Effective task/prompt semantics, tokenizer/input-cut and model-generation semantics intentionally influence the fingerprint hash; plaintext prompts, credentials, raw endpoint URLs, paths, PIDs and other operational values are not persisted as fingerprint metadata.
- Fixed/adaptive hierarchical production execution uses the prompt-aware tokenizer/render/LLM boundary and never recursively calls business-stage/combine orchestration.
### ReductionStage and bounded nesting
- `ReductionStage` defaults to `failure_policy.mode=require_all`. `allow_partial` additionally accepts strict `min_success_count` and `min_success_ratio`; failed members never enter reducers and only `ExecutionError` is recoverable.
- `ExecutionCancelled` is never a recoverable member failure. Programmer/system faults such as `TypeError`, `AssertionError`, and `MemoryError` remain outside the partial-success channel.
- `ExecutionNestingState` hard-limits v1 to one nested ReductionStage boundary and at most four active PipelineRef names. Cycles/depth overflow fail closed.
- Nested ReductionStage executables reject semantic/composite-semantic child reducers. `TokenizerInputPreparer` and `TokenizerRoundPreparer` use production prompt-aware preflight where available.
- One checkpointed `ReductionStageExecutable` instance serializes complete child-stage executions conservatively; the lock is operational and excluded from semantic identity.
### Collection and aggregate APIs
- Python collection APIs expose immutable `LogicalWorkUnit`, `CollectionManifest`, SQL/ES collection adapters, manifest persistence, `AggregateOutput`, and idempotent aggregate sinks. There is no general collection YAML surface.
- Caller-supplied member ordering is authoritative and fingerprinted. Aggregate sinks reject conflicting lineage; existing ES documents require complete matching aggregate lineage before replacement.
- Complete `AggregateOutput` mapping preserves lineage for aggregate-of-aggregates use.
- Reduction lineage: `AggregateOutput.lineage_mapping()`, `extract_aggregate_lineage(...)`, `same_aggregate_lineage(...)` check version, aggregate/collection IDs, manifest fingerprint, output key, deterministic ID; malformed rejected. Match ≠ payload equality/authenticity/freshness; `to_mapping()` and sink authority unchanged.
### Persisted reuse and semantic freshness
- SQL/ES persisted destination results are the v1 cross-run reuse authority; runtime workspaces are not a reusable result cache.
- Persisted semantic processing identity is opt-in. SQL uses `semantic_freshness.execution_fingerprint` plus a required nonconflicting `processing_identity_column`; ES uses `rerun.execution_fingerprint`.
- `execution_fingerprint: auto` derives identity from effective Executable semantics. Omitting the option leaves no expected identity bound and legacy completeness/rerun rules continue to govern reuse.
- Discovery and pre-dispatch/completion recheck share destination-specific freshness semantics. Recheck diagnostics are bounded and payload-free.
### Task-specific final quality/coverage hook
- `ReductionStage` accepts an optional Python-only `quality_hook`; root YAML and the strict ReductionStage config parser do not expose a generic quality schema.
- A hook implements `evaluate(payload, context, metrics, provenance) -> QualityAssessment` plus `fingerprint_metadata(context)` and a nonblank `contract_version`.
- `QualityAssessment` contains only `accepted: bool`, safe lowercase metric keys with finite bool/int/float values, and safe lowercase warning codes. It does not persist source/prompt/output payloads.
- Accepted assessments are nested under `ReductionStageResult.metrics["quality"]` and summarized payload-free in `audit["quality"]`. Rejected assessments raise `QualityCheckRejectedError`; ordinary hook execution failures raise `QualityCheckError`.
- Hook semantic metadata enters the stage execution fingerprint only when a hook is configured; no-hook stage fingerprints remain unchanged.
- The hook runs once against the final stage result after single-pass or hierarchical reduction. It is an application extension point, not a scorer registry or generic evaluation platform.
### Per-run LLM token/context audit
- API-reported `input_tokens`, `output_tokens`, `total_tokens` and derived `context_usage_ratio` remain the authoritative runtime usage metrics when `token_usage_source=llm_api_usage`; failed/unreported calls must not be treated as synthetic zero-token usage.
- Each actual LLM request emits at most one audit row. The row is written only after request post-processing/persistence settles; if a successful API response is followed by a local failure, the single row is `ok=NO` while retaining that response's API usage/latency instead of emitting a success+failure pair.
- Prompt generation may additionally record `task_text_tokens`, `template_tokens`, `rendered_prompt_tokens`, and `prompt_component_token_source`. These are local tokenizer observability estimates, not billing/runtime usage authority.
- `rendered_prompt_tokens` is counted after the same runtime user-content finalization used by `CallLLMAPI()` (including model-specific suffixes such as Qwen `/no_think`). `template_tokens` is the non-task-text finalized prompt overhead estimate (`rendered_prompt_tokens - task_text_tokens`, floored at zero). Missing component metadata stays blank rather than being guessed.
- Prompt-component handoff is numeric-only and stored outside the TODO/RUNNING queue so queue claiming cannot dispatch metadata files as prompts. No source text, rendered prompt, credentials, or model output is copied into the handoff metadata.
- Windows GUI distribution statistics read the current run's append-only audit CSV. `elapsed_seconds` is exposed as Slice latency only for filesystem-backed rows with a nonblank `prompt_file`; direct repair calls remain in overall audit totals but are excluded from the slice-latency distribution. GUI state does not participate in execution semantics or fingerprints.
### Cancellation and observability
- Production cancellation is cooperative. It stops new scheduling and semantic continuation but does not hard-kill an already-running external request; already-running deterministic safe-drain work may complete.
- Canonical production Reduction events/counters are payload-free. Observer, tags and cancellation state are operational and excluded from semantic fingerprints.
### Retention
- Root `reduction_retention` is a separate frozen operational policy and defaults to disabled.
- Defaults: terminal checkpoint 14 days, incomplete checkpoint 30 days, transient runtime 24 hours, `cleanup_transient_on_success=true`, 100 delete entries, 1 GiB delete bytes and 10,000 scanned entries per sweep.
- Unknown keys/types and invalid TTL/bounds fail strictly. Incomplete TTL cannot be shorter than terminal TTL. `dry_run=true` performs bounded discovery/validation/classification/planning without mutation.
- Only L3-owned marked artifacts are eligible. Legacy unmarked artifacts, final outputs, persisted SQL/ES results, manifests, aggregates, stage artifacts and logs are outside GC ownership.
- After the first deletion entry/byte budget exhaustion, validation/classification/counters continue for later candidates while deletion stays disabled for the rest of that sweep.
- Successful hierarchical final write with `cleanup_transient_on_success=true` invokes immediate eligible transient cleanup using effective transient TTL zero; set it false to retain successful runtime workspaces for the configured transient TTL.
### ES metadata safety
- Persisted model metadata is allowlisted. Credential-like keys, actual endpoint URLs, API keys/tokens/passwords/private keys and raw model specs must not be written into ES metadata.
## Current Processing Quality contracts
Accepted through #239; historical chronology is archived.
### run-scoped processing-quality JSONL v1 (PR #218)
- Per-run sibling of `llm_call_audit_<run_id>.csv`: `processing_quality_events_<run_id>.jsonl`.
- Every record: `schema_version=1`, UUID `event_id`, UTC `ts`, `run_id`, `event`, `scope`, `code`, `outcome`, `document_id`, `slice_id`. Event families: `slice_json_validation`, `slice_json_repair`, `document_schema_rejected`, `document_writeback_confirmed`. No raw prompts, outputs, secrets or exception bodies.
- GUI percentages: first-pass invalid / completed JSON validation attempts; repair successful / completed repair attempts; final schema pending (distinct document IDs with rejection but without later confirmation) / distinct documents with writeback decision. Unknown denominator is not shown as 0%.
### offline CLI quality report contract (separate PR)
- `python -m czjLLM.cli_tools.processing_quality_report --audit-path <llm_call_audit_run.csv>` reads the matching JSONL, or `--audit-dir <directory> [--limit 1..100]` reads bounded sorted run history; optional `--output <report.json>` is atomic and refuses JSONL as a destination.
- Report `report_version=1` contains observed `QualityAccumulator` aggregate metrics only, with `state`, `sample_advisories`, `incomplete_or_concurrent_append`; never exports raw event/document IDs or silently converts missing denominators to 0%. Recovered schema does not remain failed. No cross-run aggregate percentage, and explicit acknowledgment only (currently ES) does not imply ES readback.
- Report `skipped_corrupt_complete_lines` and `state=degraded_corrupt_lines` explicitly warn whenever newline-terminated UTF-8/JSON decoding fails; partial last lines remain excluded until complete. Counters do not count corrupt records as valid attempts.
- Existing `QualityTailReader` now exposes `skipped_corrupt_lines` counting both undecodable complete JSONL and valid-JSON records rejected by the quality accumulator (except valid duplicate IDs). Incremental input generation detection uses inode plus bounded consumed head/tail consistency, not size alone. Existing GUI `poll() -> (changed, stats)` remains unchanged.
- Quality per-event allowlists: validation JSON_VALID/JSON_SYNTAX_INVALID; repair succeeded/failed; schema SCHEMA_*; writeback WRITEBACK_CONFIRMED. Reject mismatched scope/code, missing doc identity, noninteger schema_version; legacy missing scope compatible.
- Duplicate `event_id` is accepted as a harmless idempotent replay only when the canonical JSON record is identical; conflicting reuse counts as a degraded complete line. Reader reset publishes `changed=True` even when the new file is empty/invalid, preserving GUI update contract. Nonstring event/code values are rejected rather than raising TypeError.
- Quality JSONL reader rejects nonstandard NaN/±Infinity JSON tokens; accumulator requires non-whitespace event IDs and document IDs for document events. Canonical event signatures reject non-finite Python float extras by allow_nan=False. Malformed full lines increase skipped_corrupt_complete_lines and do not contribute to quality metrics.
- The optional legacy `scope` field is compatible ONLY when genuinely omitted. If supplied, `scope` must be the exact `slice` or `document` value derived from the event. Explicit JSON null, blank string, or mismatched scope degrades the report and never enters its denominator.
- A recursion-depth failure while decoding a complete JSONL line counts as a rejected corrupt complete line; the reader continues with subsequent lines instead of aborting a whole report or keeping a stale GUI snapshot. GUI document error label is now 'LLM 文件結構異常（待處理）', describing observed post-merge output validation failures, not Elasticsearch mapping errors.
### quality JSONL Consumer incident schema
- Existing version 1 schema additionally accepts `event=consumer_orchestration_failure` with `scope=run` and allowlisted codes `CONSUMER_ROUND_TIMEOUT`, `CONSUMER_ROUND_EXCEPTION`, `CONSUMER_TERMINATED`. Invalid code/scope combinations fail closed; there is no source, prompt, document, or slice ID in this event.
- `QualityAccumulator.snapshot()` adds integer `consumer_orchestration_failure_events`; no percentage or denominator is introduced. Existing JSON validation/repair and document decision rates are unchanged. Retries can produce multiple events.
### Producer operational quality extension (P2 PR proposal)
- Existing per-run `processing_quality_events_<run_id>.jsonl` schema v1 admits one new `event=producer_operational_failure`, `scope=run`, `outcome=observed` with fixed codes: `PRODUCER_SCHEDULE_EXCEPTION`, `PRODUCER_BACKPRESSURE_EXCEPTION`, `PRODUCER_FUTURE_EXCEPTION`. The write and read boundaries reject nonempty/null `document_id` or `slice_id`; events do not include exception text, input/prompt text, URLs, secrets, paths or PKs.
- `QualityAccumulator.snapshot()` adds `producer_operational_failure_events` and `error_codes`: observed caught exceptions only, not slice/repair/doc/LLM failure denominator. Schema/API unchanged; legacy GUI missing count zero. Other failures and rate denominator outside contract.
- Added Producer production catch-site regression gate to Hosted Linux offline E2E; exact-head Codex and CI acceptance pending.
### Stage orchestration quality events
- Quality v1 `event=stage_orchestration_failure`, `scope=run`, `outcome=observed`: STAGE_PREPARE_EXCEPTION (task/input prep), STAGE_RUNNER_EXCEPTION (escaped actual Runner exception after legacy fallback). Reject nonempty/null/nonstring document/slice IDs; no raw exception, identities, endpoint, prompt/output, paths or secrets.
- Add `stage_orchestration_failure_events` to `QualityAccumulator.snapshot`, with codes in existing `error_codes`. Not a distinct failed document count, provider request failure, full worker exception taxonomy or a rate denominator. An `ExecutionCancelled`, normal `{ok:false}` or successful 2-arg Runner fallback does not emit an incident. The original Runner/Stage exception remains authoritative and propagates.
### leaf Worker quality phase event extension
- Quality v1 `worker_phase_failure`, run/observed, allowlist WORKER_PRECALL_EXCEPTION, WORKER_LLM_CALL_EXCEPTION, WORKER_RESPONSE_EXCEPTION, WORKER_PERSIST_EXCEPTION. Reject nonempty/nonstring doc/slice IDs; no request/stage/doc identity, raw exception, URL/prompt/response.
- `QualityAccumulator.snapshot()` adds `worker_phase_failure_events`; codes appear in existing `error_codes`. These are exception observations only (no denominator) and never imply a distinct failed LLM call/document or failure rate. The existing `PromptAPIPipeline.proc` return dict, CSV request audit, cancellation handling, and mock results are unchanged.
### Worker SDK typed subtype extension
- Existing `worker_phase_failure` `scope=run` allowlist gains `WORKER_LLM_TIMEOUT_EXCEPTION`, `WORKER_LLM_CONNECTION_EXCEPTION`, `WORKER_LLM_RATE_LIMIT_EXCEPTION`, `WORKER_LLM_HTTP_SERVER_EXCEPTION`, `WORKER_LLM_HTTP_CLIENT_EXCEPTION`, `WORKER_LLM_RESPONSE_VALIDATION_EXCEPTION`. Events still have no document/slice/stage IDs, prompt, endpoint, credentials, raw error or response; writer/reader reject misplaced identities and codes.
- One caught leaf Worker error produces at most one `worker_phase_failure` quality record; its existing `worker_phase_failure_events` count and old request CSV format/exception return remain unchanged. Unknown SDK/local errors retain `WORKER_LLM_CALL_EXCEPTION`. Only typed SDK exceptions / status (4xx/5xx) and known wrapped direct causes qualify for refinement.
### read-only incident family diagnostics report
- Existing `processing_quality_report.py` `report_for_audit(audit_path, *, incident_family=None)`, `report_history(audit_dir, *, limit=20, incident_family=None)`, and `summarize_quality_stream(path, *, incident_family=None)` gain an optional fixed allowlist run-only event-family focus. CLI adds `--incident-family {consumer_orchestration_failure,row_merger_retryable_failure,producer_operational_failure,stage_orchestration_failure,worker_phase_failure}` for `--audit-path` or `--audit-dir`. Unknown or document/slice family is an error, never a silent zero.
- Additive run.incident_diagnostics: scope=run, denominator explanation, focus_family, observed_run_incident_events, families[event]={observed_events,codes,share_of_observed_incidents_pct}, low-sample advisory. Fixed JSONL code enums/count>0; strict event/scope mapping. Focus preserves full metrics/all run-only denominator, not document failure rate.
- Empty observed incident denominator produces `share_of_observed_incidents_pct=null`, not 0%; counts can be zero. Repeated catch sites may describe one logical failure. Corrupt complete lines and incomplete tail retain existing degraded/incomplete status; no raw JSONL, event IDs, document/slice IDs, URLs, prompts or exception text in new diagnostics. No change to `report_version=1`, legacy result fields, producer CSV or JSONL schema.
### manual JSONL segment rotation stage 1
- `czjLLM.cli_tools.processing_quality_rotate --audit-path llm_call_audit_<run>.csv --confirm-stopped [--max-segments N]`: manual, returns mode=manual_quality_rotation, rotated:bool, archived_segments:int. Reject absent ACK/bad audit name/incomplete final record/symlink/gap/collision/bound exhausted; no timer/deletion.
- `rotate_quality_event_stream(audit_path, *, max_segments=64)` produces `processing_quality_events_<run>.jsonl.seg-00000001` etc using the existing writer lock. New emits still append to `processing_quality_events_<run>.jsonl`.
- `summarize_quality_stream`, `report_for_audit`, `report_history`: one accumulator replays archive+optional active; archive-only supported, gaps rejected; degraded_incomplete_archive distinct. run.metrics/incident_diagnostics logical run; additive archived_segments:int. JSONL/report_version=1/CSV/GUI unchanged.
### quality archive consistency manifest v1
- Sidecar derived from active path: `processing_quality_events_<run>.jsonl.manifest.json`; JSON v1 contains exactly `schema_version:1`, `segments: [{sequence:1..N, bytes:int, sha256:64-lowercase-hex}, ...]`, `ledger_sha256` (canonical segments JSON hash). Maximum 64 shards and 24 KiB metadata; no raw event identifiers, documents, model addresses or secrets. This is self-consistency, NOT an authenticated chain/signature.
- `python -m czjLLM.cli_tools.processing_quality_manifest --audit-path ...`: mode=quality_archive_manifest/status/sealed_segments. One-time --initialize --confirm-stopped baseline; no overwrite/in-place edits. Rotate unchanged CLI, validates/extends sealed manifest atomically under same writer lock.
- Offline single/history run.archive_integrity={status:verified|unsealed_legacy|not_applicable,sealed_segments:int}; report_version=1 unchanged. Mismatch/missing archive/bad sidecar/symlink/concurrent metadata mutation raises ValueError; archive-only missing sealed shards error. state=observed not sealed proof; unsealed_legacy warns. No CSV/JSONL/GUI/provider changes.
### GUI quality cumulative stream snapshot
- `QualityRunTailReader(path).poll()`: QualityAccumulator.snapshot() plus quality_stream_status(observed/not_initialized/unsealed_legacy/incomplete_tail/degraded_corrupt_lines), quality_archived_segments, quality_archive_integrity(verified/unsealed_legacy/not_applicable), quality_skipped_corrupt_lines; cross-archive dedup, full replay only on generation change; event percentages unchanged.
- GUI unsafe/invalid archive/active/manifest I/O -> aggregate-only quality_stream_status=unverified, explicit unknown; no stale green/raw errors/URLs/run IDs/docs/payload/local paths. JSONL/report_version=1 unchanged; no GUI rotate.
### GUI read-side safety-budget contract
- `QualityAccumulator(*, max_events: int|None=None, max_identity_chars: int|None=None)` and `QualityTailReader(path='', *, accumulator=None, max_line_bytes: int|None=None)` remain unlimited by default. Positive (non-bool) integer budgets may be supplied by read-side callers; crossing a budget raises `QualityCapacityExceeded(ValueError)`, without accepting the over-limit event or advancing the committed JSONL byte offset. `empty_copy()` preserves limits on an active generation reset.
- `QualityRunTailReader(path='', *, max_events=50000, max_identity_chars=4000000, max_line_bytes=65536)` enforces the same finite budget across sealed and legacy archived segments plus active JSONL. GUI-only `quality_stream_status=capacity_exceeded` is distinct from `unverified`; GUI publishes no partial metrics on either status. No event schema, persisted file, manifest format, or offline `report_version=1` change; archived events remain losslessly available to the separate uncapped offline report.
### unchanged GUI over-cap generation behavior
- `QualityRunTailReader.poll()` may raise `QualityCapacityExceeded` immediately after metadata checks on subsequent polls of the same previously failed generation. This is intentional; its public contract continues to provide **no partial snapshot** while over-cap. Archive/Manifest/active identity changes invalidate this fast path, and switching to a new reader/path resets it. Original offline report and event output contracts unchanged.
### optional offline report SQLite identity spill
- `summarize_quality_stream(path, *, incident_family=None, disk_backed=False)`, `report_for_audit(..., disk_backed=False)`, `report_history(..., disk_backed=False)`, and CLI `--disk-backed` enable ephemeral local SQLite exact event/document identity retention. Default False retains prior API behavior.
- Results use the **same** `report_version=1` single/history payload, diagnostics, percentages, safety statuses and integrity validation; raw IDs and temporary DB paths must not enter the JSON report. OS-managed private temporary SQLite stores are destroyed in normal/error cleanup; no persistent data/index contract.
### offline quality benchmark CLI
- `processing_quality_benchmark --audit-path <llm_call_audit_*.csv> [--repetitions 1..5] [--timeout 1..3600]` is opt-in read-only; v1 JSON reports complete-report SHA256 parity, `memory/sqlite` sample counts and median elapsed, Python peak, nullable OS RSS and SQLite DB bytes.
- The tool does not change offline report v1 JSON/CLI output or JSONL lifecycle. Its private stdin-only worker protocol is **not** a stable public API. Source/payload/identity and private paths must not be printed or persisted.
### benchmark source-generation fail-closed extension
- Existing `benchmark_quality_run(...)` and CLI/JSON output shapes remain unchanged. Input now must contain a physical quality stream (active or valid numbered archive), not merely a CSV-shaped audit filename. Before/after every child sample, the benchmark validates unchanged canonical JSONL/shard/manifest path metadata; altered generations raise sanitized `ValueError` and CLI exits 2 without emitting performance JSON.
- Inputs must be regular non-symlink files; no claim of synchronized/atomic content hashing. Existing `report_sha256` parity check remains independent and required.
### Win32 native benchmark memory semantics
- Existing `benchmark_quality_run()` and CLI JSON contract remain unchanged. On Windows, `median_peak_process_rss_bytes` now intends to report native PSAPI `PROCESS_MEMORY_COUNTERS.PeakWorkingSetSize` in bytes. The field remains null when the API fails, rather than making up a metric or deriving it from `tracemalloc`. On Linux/macOS original `ru_maxrss` interpretation is unchanged.
- This Windows statistic is a peak resident **working set**, not private committed/virtual bytes, a zero-cost in-report memory peak, or a hard RSS guarantee. Only intra-host comparisons on stable inputs are valid. Windows self-hosted tests not yet run.
### optional benchmark subprocess wall-time metric
- `benchmark_quality_run()`/CLI benchmark_version=1 prior keys; measurements.{memory,sqlite}.median_subprocess_wall_seconds>=0 from parent monotonic subprocess.run() only; median_seconds inner report runtime unchanged. No report-v1/worker stdin/source/archive changes.
- This value includes process spawn/import, IPC and child exit but excludes parent metadata integrity guards and entire CLI time. It is not performance superiority, a worker-selected metric or a production SLA.
### benchmark numeric validity at private worker boundary
- Benchmark benchmark_version=1; finite standard JSON only; reject NaN/±Infinity/exponent overflow, nonfinite/negative wall time, noninteger/negative traced bytes, invalid parent subprocess wall time; no partial result, exit2 sanitized error, no raw identities/paths/stdout/child error.
- Private worker protocol remains internal; invalid data fails closed rather than substituted with zero or inferred values. Existing report-version 1 and SHA256/source-generation parity contracts unchanged.
## Current Elasticsearch multidimensional Event / writeback contracts (accepted)
- Strict ES `multidim_event` (czjLLM/es_mode/output_profiles/multidim_event.py): required paired article_date_iso valid YYYY-MM-DD or null and article_date_precision day/month/year/unknown; null iff unknown, month requires YYYY-MM-01/year requires YYYY-01-01. Reject missing/mismatched; no inference from event time_raw; publication separate.
- `slice_merge.py`: select atomic (date, precision) from one slice via conflict policy; no mixed pair, event date or invented validity. Strict profile rejects invalid preserved pair.
- Event is a list with unique nonblank event_id; Person, Involved_Parties, Impact, Event_Timeline and evidence event_ids must refer to existing IDs. Legacy shapes unsupported; preserve raw/Success on schema/reference failure.
- `czjLLM/es_mode/runtime/sinks/es_sink.py` `write_main()`/`write_flatten()` can **enqueue** buffered ES bulk actions: enqueue/dispatch alone does not mean an acknowledged durable write. `confirm_writeback()` flushes pending bulk operations before Row Merger marks a row complete or deletes its original Success/source artifacts. On an exception, `discard_unacknowledged_writeback()` clears queued unacknowledged actions and preserved source/result artifacts remain replay authority; some idempotent writes may already have applied. Search visibility/refresh is separate from acknowledgement and needs independent readback in operator E2E.
- Active constraints: no weakened validation, guessed unknowns or unacknowledged ES success.
## Current strict ES importance normalization contract (accepted)
- In `czjLLM/es_mode/output_profiles/multidim_event.py::_normalize_flat_importance_fields()`, **only** the five exact documented top-level metric keys `coverage`, `novelty`, `impact`, `credibility`, `importance_score` can be **losslessly moved** into the nested `importance` object. Values must be an `integer` (excluding booleans) or `null`; floating, string and boolean scores fail strict type checks.
- Validate both nested and top-level scores; reject conflicting values and malformed equal values (True == 1). Unknown fields still fail strict validation. No overwrite, recomputation or unrelated fields; other profiles unchanged.
- The move is a shape normalization only, not a license to infer article publication metadata, source provenance or ES bulk acknowledgement.
## Current cache-aware audit and GUI throughput contract
- `append_llm_call_audit()` preserves API input/output/total tokens and original `processing_tps`. `cached_input_tokens` nullable: missing data stays unknown; reported zero cached input is valid; `cached_input_token_source=provider_usage` only for actual supported usage. No estimated hits in audit. GUI hit=sum(cached)/sum(input) on valid provider-reported positive-input slices; show row coverage.
- Prompt-component audit may carry a safe `stage_identity` (or a separately recognized `single_stage` where appropriate) and local `prompt_component_token_source`, not raw prompts, output payloads or sensitive task metadata. The GUI groups heuristic template-history comparisons by **model, endpoint, task, YAML stage identity and tokenizer/source**; different stages must never share a cacheable-template estimate.
- `win_gui.py`: GUI-only `total_tok_per_s=(API input_tokens+output_tokens)/elapsed_seconds` for real prompt-file slices, `token_usage_source=llm_api_usage`, finite nonnegative counts, positive elapsed. Historical `processing_tps` semantics unchanged.
- GUI `effective_tok_per_s_est` = `(input_tokens - cached_input_tokens + output_tokens) / elapsed_seconds` for valid `provider_usage` (including 0). Otherwise labeled heuristic only with at least two prior near-stable same model/endpoint/task/stage/source template sizes, maximum 50% discount of stable floor. Missing identity/components/history => no sample, not zero or provider hit. Separate provider/heuristic counts.
- Both throughput metrics include network/queue/TTFT, not GPU speed or billing savings; heuristic labeled.
## Archived History
- Exact #359: `api_contract.md-20261126-135900.md` (`040c2439a36503adc82119026b954f816e653fba`).
- Exact pre-policy: `api_contract.md-20261126-100300.md` (`cb07616d8500d44c10c6386ce69d36ec6ee86657`).
- Exact original: `api_contract.md-20261027-213700.md` (`b1ef36b488496a83059bf82123c391b719cd3aab`).
- #239 accepted on `46b7c7290417421a6dc09e114f82c1066ce0179d`; Linux passed; Windows operator-deferred.
## 2026-10-28 protected report and split-lineage contract (accepted PR #241 and #242)
- Quality/failure reports refuse symlink/non-`.json` output, reserved `processing_quality_events_*.jsonl.manifest.json` (even cross-directory), same-source overwrite and partial writes. Atomic legitimate output; `--since` inclusive/`--before` exclusive strict producer-local `YYYY-MM-DDTHH:MM:SS`, unknown zones rejected; unfiltered v1 unchanged.
- Worker Audit CSV/XLSX retains `audit_record_id`, verified `worker_call_id`, `call_llm_api_returned`, `split_family_id` UUID4 and legacy headers. No inferred HTTP attempts, children completed, unique documents or SQL/ES ACK. SHA256 split intent/claim is not completion; `pick_and_claim_next_prompts` must not overwrite TODO/RUNNING/Success or discard blocked work.
- #335 RAM-first: Windows GUI exact run/event FIFO 50 pairs, 16 MiB/512 KiB each, 8 IPC pending; headless none. Quality schema unchanged; `CZJLLM_JSON_REPAIR_CAPTURE=1/on` opts into 72h disk TTL/ACL/quota, directory alone does not. No effect on LLM/Queue/ES/writeback; RAM ends on exit; no public API.
## Local Web monitor WEB-04A
- GET /api/v1/status.documents: observed/waiting_for_meter/unavailable/stale/delivery_incomplete; rows(alias,stage,done,total,pending,running), all/active/errors/matching/omitted, sink_readback_verified=false; first12/2s/8s expiry; unsafe/missing/stale hides; loopback, no raw IDs/path/filter.
- WEB-04B documents.workers: <=24 visible calls, counts, aliases, stream flags/chunks/clock_text; no GPU inference.
- WEB-05A /api/v1/status.audit: strict YES/NO, counts/P50/P95/max, failures/provider/heuristic coverage; unknown null; stale/unsafe/dropped hides; 05C1 supersedes bounds.
- WEB-05B2 audit.stream_timing: all-Audit coverage; client_monotonic_completed_sse, TTFT/thinking/content/chunks distributions; native phases null.
- WEB-05C1: 4MiB/read,512MiB/200k rows,4096 groups; catching_up bytes only; complete exact; unchanged cached; append-only trust, not historical integrity.
- WEB-05D1 audit.comparison <=32 anonymous model/endpoint/context/source groups, unidentified/omitted, distributions/cache; no raw labels/GPU inference; heuristics nonadditive.
- RunRegistry.publish: monotonic counters/sequence, 32hex IDs, immutable generation/terminal, duplicate no refresh, lost20s, idle7200s(0 disables), max256/no eviction.
- SingletonLease: owner-private absolute dir, persistent flock; trusted ancestors. central-service.sock GLM-CENTRAL-SERVICE-1.
- Same-UID schema1 register/update: run_id,generation,sequence,total,scheduled,completed,state; 2048B/0.5s, reject unknown/duplicate/truncated, None ambiguous; Linux 5s/UUID/frozen terminal/Ctrl+C/2s join; no sink ACK.
- snapshot-v1 schema1/128KiB/256, bearer GET /api/runs[/{32hex}],401/404/503,1s cache; same-UID dashboard-link-v1. diagnostics-update-v1:/diagnostics-v1 2048B nullable coverage/generation/seq/8s expiry; terminal/lost/stale hide; GET /api/runs/{32hex}/diagnostics.
- `api_contract.md-20261130-central02c1.md` (`de47ca453a6e5d43517d537a00b538023c52746e`).
- Required exact archives: api_contract.md-20261110-013200.md (2c14b81b42e23ef0a43e87a29469796a2c12a851); api_contract.md-20261118-0918.md.
- api_contract.md-20261202-pr401-pre-index-fix.md (660e92d9401017141b0d033ed37fc5f968c5f7aa).
- 04D3 audit status/counts/byte progress; 200k rows/512MiB; explicit rejection fallback.
- 04D4A observed audit: eight distributions/cache/effective/SSE coverage.
- 04D4B comparison-update-v1:/comparison-v1 32KiB/32 groups, generation/diag seq/counts; bearer GET /api/runs/{32hex}/comparison,404/503.
- 04D5A observed-only Quality counts/incidents; 64MiB/50k events/4M chars/64KiB line.
- 04D5B quality-update-v1:/quality-v1 2048B, generation/seq/8s expiry; bearer GET /api/runs/{32hex}/quality,404/503.
- 04D6B worker-activity-v1/update 16KiB/24 calls/12 rows, generation/diag seq/coverage; bearer GET /api/runs/{32hex}/worker-activity,404/503.
- WEB-04C1 workers.coverage partitions visible_running_rows: rows_with_active_observations, rows_without_item_dir, rows_without_records, rows_with_terminal_records_only.
- #399 exact archives: api_contract.md-20261130-web04c1.md and api_contract.md-20261202-pr399-pre-index-fix.md.
- 04E1 read-only JSON schema1 <=8 IDs/120 samples; exit0 observed each,3 missing,2 invalid; no certification.
- 05A --mtls private IPv4/absolute cert/key/client CA, TLS>=1.2+bearer, exact Host/Origin, no fallback.
- 05B1/2 private dir/IP, identity-v1 CA/leaf; strict verify, pinned leaf-only --renew --expected-ca-sha256, keys preserved.
- 05C1 pinned server root; client-ca-v1 CA/key, public pins, no overwrite.
- 05C2/3A/B local enrollment/status/revoke/renew/history, exact pin, no revoked renewal or HTTP; docs/usage/web_monitor_central_operator_{enrollment,management,renewal}.md.
- 05C3C registry mTLS: docs/usage/web_monitor_central_operator_gate.md; GET 403, bearer retained.
- 05D1 private HTTPS CLI/discovery; exit3 failure; docs/usage/web_monitor_central_managed_https.md.
- 05D2 v2 digest incl timer; registry-publish-v1 base, registry-detail-v1 four detail writes; configuration_mismatch no mutation.
- 05E1/E2 --maintain-days/--maintenance-days 1–90, --maintenance-interval 1–86400s; default off; GLM_CENTRAL_MAINTENANCE_DAYS/INTERVAL; one-shot unchanged/renewed, leaf pin/expiry, listener_reloaded=false.
- 05E3 CENTRAL_REGISTRY_AUTHORIZATION_SAMPLE / CENTRAL_REGISTRY_SHUTDOWN_SAMPLE; read-only cancel_event.
- Registry corrupt JSON -> unavailable/403; revoke retry requires fsync; docs/usage/web_monitor_central_registry_record_hardening.md.
- 05E4A/B central_pki_backup preflight/private export: archive_sha256 + operator_state_sha256, no restore.
- 05E4C/F central_pki_recovery_state capture/verify; archive, CA, state pins; exit0 match/3 unavailable; no live restore.
- Dec3 CENTRAL archive references: .codex/archive/central-20261203-recovery-index.md; exact snapshot api_contract.md-20261203-recovery-index.md (21f00694155407cd6036e28239d82b6341b41cb3).
- 05E4G central_pki_offline_recovery --destination --confirm-offline-recovery + four pins; exit0 recovered/3 unavailable; no service start/live restore.

- LAN candidate GLM_WEB_BIND (private IPv4 or explicit 0.0.0.0) only for LAN, --lan-bind daemon flag; GLM_WEB_HOST remains exact advertised IPv4/SAN/Host/Origin. Legacy digest unchanged for same bind; independent bind uses lan-v2.

- #313 disposable v5 `manual_reset_target` returns the current review target. `transition(operation="manual_reset")` requires a target-bound `ManualResetApproval` and the pinned authority key. `read_manual_reset_audit` resolves an exact private scope and action. The read-only status tool accepts scoped input over stdin. Schema and workflow are in `docs/usage/quality_retry_offline_operator.md`.

- #313 managed ES: docs/usage/es_managed_quality_runtime.md. H100 preflight accepts the task YAML via `--config`.
- #558 catalog admission is unverified; fallback requires a valid 2xx completion. ModelEndpoint logs probe/inference, origin, status and reason.
