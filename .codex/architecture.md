# architecture

## Current Summary
- **2026-11-25 JSON repair candidates (PENDING):** utilities/json_rule_repair.py is pure bounded candidate selection, no Worker/Sink/Queue calls. Generic edits outside strings; MultiDim evidence path requires exact consumed source and unique boundary. Activation, source provenance and fallback remain separate.
- **2026-11-10 JSON completeness PR pending:** common.required_output_guard delegates to current ES value helpers, called by both ES pending variants at document-level. Worker rejects explicit provider length before JSON Success; audit CSV adds finish_reason while retaining old header width.
- **2026-11-10 JSON repair GUI PR #299:** utilities/json_repair_analysis.py compares original/repaired in-memory Worker strings; PromptAPIPipeline.handle_json_output attaches a bounded scalar detail to the existing JSON_REPAIR_SUCCEEDED event without extra event IDs. Existing processing_quality_events JSONL/archival reader/GUI show categories and 12 recent sanitized cases, not raw output. No new IPC, provider calls, Queue or SQL/ES alterations.
- **2026-11-10 Windows ThreadPool completion observation PR pending:** `round_runner._run_round_threads` uses `concurrent.futures.wait(FIRST_COMPLETED)` and index map: process-local completion updates independent of submission order; final results still ordered by input. Timed-out queued Futures cancel, active Threads drain. No changes to Queue state or GPU/provider concurrency; Issue #266 live acceptance open.
- **2026-11-10 proposed LB in-flight lease keeper:** `infrastructure/ollama_lb.py` adds exact-token renewal using existing `base_url_load.json` `leases` float format and file lock; `PromptAPIPipeline.proc`/`proc_0112` maintain an owned lease only across the blocking `CallLLMAPI` call, synchronously stop keeper before outer `finally` releases final token. 100-second nominal refresh (one-third of 300s), 1200s absolute monotonic cap, no resurrection of stale/missing tokens, no provider/Queue operations from keeper. Does not prove GPU utilization or diagnose a hung HTTP request.
- **2026-11-09 new operator Linux fixture boundary (pending):** `run_linux_queue_local_acceptance.sh` wraps `scripts/verify_linux_queue_local.py` on Linux 3.10/3.11, checking only fixed `pytest` disposable local-fs Queue fixture path. The runner creates ephemeral `/tmp` files, parses fail-closed JUnit without raw payloads, writes nofollow/exclusive private JSON in `~/queue-linux-acceptance-results` with fixture/deployment status separated; actual production Queue/SQL/ES is never opened. Operator host acceptance Issue #266 remains independent of Hosted CI; SMB deferred.
- **2026-11-03 PENDING ES failure-log aggregation:** `es_mode/adapters/required_output_debug.py` is an in-memory, thread-safe bounded observability helper shared by ES pending policy variants. All authoritative required-output check decisions remain in `_validate_required_output_checks`; `ElasticsearchAdapter.select_pending_rows` flushes grouped observed-failure event counts in generator `finally` on natural completion/close, without changing yielded records. Per-adapter report counts are not persistent audit, unique-document counts, or SQL/ES writeback authority.
- **2026-11-03 pending Windows GUI page overflow fix:** `job_manager/win_gui._gui_proc_main` wraps the existing main `ttk.Frame` in its own `tk.Canvas` window. The page scrollbar is shown only when DPI/geometry-measured natural content height exceeds the viewport. `Canvas/Frame <Configure>` coalesces idle recalculation, with page wheel events routed via the root bindtag while native Text/Treeview/Combobox scrolling remains separate. Audit distribution retains its own drawing Canvas, and document grid retains only its horizontal bar. View-only; no changes to Queue, LLM, meter or sink contracts.
- **2026-11-02 pending GUI Worker dispatch observation:** `prompt_pipeline/pipeline_controller.PromptAPIPipeline.proc` records best-effort metadata-only selected model/literal endpoint IP for explicitly mapped consumer row and prompt slice at `assigned`, `calling`, `returned`, `failed` phases. `job_manager/worker_dispatch_observation.py` holds atomic per-call JSON snapshots under audit-adjacent `.dispatch` (hashed row/slice and UUID4, no raw payload/URL/credentials); `document_progress.read_document_progress` projects only visible rows with post-call Audit fallback. Operational observer only, not authoritative HTTP attempt, Queue claim or SQL/ES ACK.

- `czjLLM/prompt_pipeline/pipeline_controller.py` remains the compatibility/orchestration facade; focused runtime helpers live under `prompt_pipeline/runtime_support/`, while existing imports are preserved through re-exports.
- SQL/Table/ES producer row/document concurrency and prompt-slice concurrency are separate desired widths. The shared process-local `ExecutionBudget` is the hard leaf-execution ceiling and is intentionally excluded from semantic identity.
- `combine_utils.py` remains the compatibility boundary for Success discovery, output placement, final writes and legacy cleanup; JSON repair/combination and slice-merge logic live in focused modules.
- Row Merger remains downstream writeback coordination and Output Profile remains the final strict validation boundary. Reduction Core does not own either boundary.
- ES connection/pending behavior is separated into adapter, pending-policy and value-helper boundaries. Model metadata persistence uses allowlisted non-secret fields; credentials and raw endpoint URLs are excluded.
- Per-run LLM auditing records authoritative API usage tokens/context metadata plus optional local prompt-component token estimates. Context size is never guessed from a display name; CSV/XLSX artifacts are produced per run. The Windows GUI polls the current run CSV for a default-collapsed distribution view, while numeric-only prompt-component handoff metadata lives outside TODO/RUNNING so it cannot enter the prompt queue.
- Reduction Engine v1 A–L plus the L3 release-audit corrective and documentation closure are present at verified `main` merge `99d79676b16b7fed54f9cf6e701441db79846cea`.
- Reduction flow is map/member execution → reducer → optional hierarchical rounds → final result → optional persisted aggregate/writeback. The core owns strict config, deterministic/semantic/structured-relational reducers, atomic checkpoints, shared execution budget, executable stages, explicit partial success and cooperative cancellation.
- Collection boundaries use immutable ordered `LogicalWorkUnit` / `CollectionManifest` snapshots. SQL/ES adapters build snapshots and idempotent aggregate sinks persist `AggregateOutput` using deterministic lineage identity.
- v1.1 lineage convenience helpers are pure read-only projections/comparisons of the canonical aggregate mapping, validating the existing deterministic aggregate ID; they never serve as a second truth or interfere with sink conflict/freshness policies.
- Persisted SQL/ES destination output is cross-run reuse authority when semantic freshness is explicitly configured. Runtime round workspaces are reconstructable; committed checkpoints are resume authority. A v1.1 evaluation deliberately deferred any second semantic/member result cache until measured duplicate-call evidence exists.
- Composition is bounded, not a generic DAG: one nested ReductionStage level, at most four active PipelineRef names, cycle detection, and no semantic reducer in a nested ReductionStage.
- Production cancellation is cooperative safe-drain. A run-scoped cancel intent stops new scheduling/semantic continuation while consumer/merger/writeback and already-running external calls reach safe boundaries.
- Production observability uses payload-free bounded JSONL, cumulative counters and a separate Reduction Status surface. Operational observer/cancellation state is excluded from semantic fingerprints.
- v1.1 adds one optional Python-only final-result quality/coverage hook at the `ReductionStage` boundary. The hook receives the final payload plus existing safe stage metadata, returns scalar quality metrics/warning codes or an explicit rejection, and contributes its semantic metadata to fingerprints without introducing a scorer registry/YAML platform.
- Retention is disabled by default, ownership/lease/claim based, bounded, symlink/containment guarded, and never adopts legacy unmarked artifacts. After deletion-budget exhaustion, later candidates still undergo validation/classification/counters but no further deletion is attempted.
- Successful hierarchical final writes use `cleanup_transient_on_success: true` by default, which performs the post-success transient cleanup path with effective transient TTL zero. Set it false to retain successful runtime workspaces for `transient_runtime_ttl_hours`.

## Current Processing Quality architecture (accepted through PR #239)

- `czjLLM/utilities/processing_quality.py` emits bounded, run-scoped `processing_quality_events_<run>.jsonl` records adjacent to the existing per-run request CSV. Fixed site/code taxonomy covers Consumer, Row Merger retry, Producer, Stage Runner and leaf Worker; typed SDK subcodes further refine eligible call-site exceptions. These are **catch-site observations**, not unique failed documents, provider-outage proof or an API failure-rate denominator; no document IDs, slice IDs, prompts, raw exceptions or secret endpoints may appear in run-only events.
- `processing_quality_report` uses the existing strict writer/reader/accumulator and supports one stopped run or bounded history, an allowlisted run-incident family projection and read-only archived segment replay. A manual stopped-producer rotation command creates consecutive numbered segments; an opt-in v1 SHA256 manifest detects accidental sealed-archive inconsistencies. This is self-consistency, **not** a signed trust anchor, online rotation or permission to auto-delete.
- The Windows GUI reader replays archived plus active quality JSONL in a background worker, deduplicates accepted event IDs/doc state, uses generation-change invalidation, and fails closed with explicit `capacity_exceeded`/unverified status rather than partial or stale success. Read-side GUI defaults cap event cardinality (50k), retained identity characters (~4m) and single line size (64 KiB). Offline reports retain separate full replay support.
- `processing_quality_disk_spill.DiskBackedQualityAccumulator` is opt-in and uses private temporary SQLite for **exact** event/document identity sets. It preserves `report_version=1`, deletes temporary state on ordinary/error paths, and is **not** a persisted checkpoint or authorization for disk retention/pruning.
- `czjLLM.cli_tools.processing_quality_benchmark` is an opt-in stopped-run comparative child-process benchmark. Per-mode report-only `median_seconds` and parent-clock `median_subprocess_wall_seconds` are distinct; child output is strictly checked for finite numeric data, all sample reports must match full canonical SHA256, and stat-generations of active/archive/manifest must remain unchanged before/after every sample. Linux/macOS OS peak memory uses `ru_maxrss`, Windows uses PSAPI historical `PeakWorkingSetSize`, nullable if unavailable. Windows native measurements and representative workload performance need **operator** verification.
- PR #231 (`a8711e9337b62e4b9c6ad62f37ba3e78ba4e8fea`) is still OPEN/non-mergeable at the compaction baseline; its interrupted-rotation rollback semantics must not be described as shipped.
- Source generation checks are read-only metadata checks, not an atomic filesystem snapshot or a hostile tamper detector. No crash-safe checkpoint, safe online writer/GUI rotation, automated pruning/retirement, independent live ES/LLM acceptance, or full Windows GUI acceptance is established.

## Current ES final-output and persistence integrity

- Strict ES `multidim_event` validation remains at `es_mode/output_profiles/multidim_event.py`: publication `article_date_iso` and `article_date_precision` are validated together (null ↔ unknown, month/year normalization), and linked `event_ids` must refer to unique valid `Event[].event_id` values. `utilities/slice_merge.py` keeps each source date/precision pair atomic rather than recombining halves of different slices or inferring an event date.
- `es_mode/runtime/sinks/es_sink.py` may buffer writes; Row Merger must call `confirm_writeback()` and receive ES bulk acknowledgement before releasing original Success/source artifacts. Failed/unconfirmed attempts preserve replay evidence; ES refresh/search visibility is independently verified, not presumed from enqueue. These are **current design boundaries**, not superseded archive-only records.

## Current single-extract partial resume / smart_reset source identity

- For the **single extract-stage JSON slice merge/writeback** path in `czjLLM/prompt_pipeline/pipeline_controller.py`, `resume` / `smart_reset` must validate the **complete original source** even after some slices have been removed from TODO because Success files exist. The original hash-only manifest at `<item>/_extract_slice_identity/source/original.json` intentionally lives **outside** the resettable `_stage_outputs` directory so smart_reset cannot erase its authoritative source membership evidence.
- Verify original source hash, **ordered** raw slice hashes and original filename mapping, the effective extract stage-task identity, and the dispatched prompt hashes against the saved provenance before keeping existing Success or regenerating transient snapshots. Remaining TODO is never a substitute for the original complete source membership; it can omit previously completed siblings. Any missing, mismatched, stale or ambiguous proof fails closed instead of publishing partial/old combined output.
- Split/retry child prompt files keep their verified parent/child dispatch lineage and must not be mistaken for independent new raw source chunks. Hash-only provenance records do not persist raw input text, prompts, credentials or output values. No extra cache or change to public Row Merger/output schema is introduced.

## Current strict ES importance score normalization

- The `multidim_event` ES output profile permits a **narrow lossless shape correction**: exactly `coverage`, `novelty`, `impact`, `credibility`, `importance_score` may move from article top level into nested `importance`, with `int` (not `bool`) or `null` values. Contradictory nested/top-level scores and unknown keys are rejected, never silently recomputed or overwritten. Generic JSON output processing is unchanged.

## Current cache-aware audit / GUI throughput boundaries

- The append-only per-run LLM audit at `utilities/llm_call_audit.py` writes nullable `cached_input_tokens` and `cached_input_token_source=provider_usage` only for provider-backed cache evidence; missing provider metadata is unknown, not zero. A safe `stage_identity` and local prompt-component token source permit isolation without copying plaintext prompt/task payloads into sidecar handoffs.
- The GUI `job_manager/win_gui.py` reads audit CSV outside the Tk hot path and shows `total_tok_per_s` and `effective_tok_per_s_est` separately from historical `processing_tps`. The first is API input+output divided by positive slice duration; the second subtracts **actual provider cached input** when known, otherwise may use a conservative **heuristic** only after at least two stable template samples within an identical (model, endpoint, task, YAML stage, token-source) group. Neither is pure GPU throughput; estimates never create or overwrite provider usage evidence.

## Archived History

- `.codex/archive/architecture.md-20261027-213700.md` — **exact pre-compaction** snapshot (Git blob `6b3671c46d80acabd692bf2a6f227792c1b06018`) preserving dated decisions, prior review statuses, PR SHA/CI evidence and older archival references; consult only when tracing history.
- Earlier archives referenced inside this snapshot remain unchanged; no history was deleted.
- Active summary reconciled with GitHub `main` `46b7c7290417421a6dc09e114f82c1066ce0179d` after user-authorized PR #239 merge and Linux postmerge `offline-e2e` success; Windows runner jobs remain queued/operator-deferred.

## 2026-10-28 append-only audit row UUID (pending acceptance)

- The per-run `utilities/llm_call_audit.py` producer appends a new trailing opaque `audit_record_id` UUID4 column for **newly created** CSV runs and its actual XLSX export. A pre-upgrade CSV with exactly the previous schema retains its original columns (no retroactive upgrades) and unknown headers fail closed without misaligned writes. These IDs identify *logged rows*, not provider requests, retry groups, source slices, documents or ES acknowledgement; no reader denominator/schema change is implied. Source-authoritative retry identity is a distinct future task.

## 2026-10-28 Worker call boundary metadata (pending acceptance)

- `PromptAPIPipeline.proc()` mints opaque UUID4 `worker_call_id` at the real `CallLLMAPI` invocation boundary, before calling it, and forwards it to the existing post-settlement `log_llm_call`. The separate per-record `audit_record_id` is still minted on row creation. A new CSV has the extra final `worker_call_id` column in CSV/XLSX; two preceding full headers remain supported without rewriting old audit rows. Lower-level SDK HTTP retries and source logical retry families are not observed or identified here; exception/precall/crash gaps remain, and report-v1 denominators stay observed rows.

## 2026-10-28 explicit wrapper-return observation (pending acceptance)

- The real Worker `PromptAPIPipeline.proc()` begins with `call_llm_api_returned=False`, flips to True **only after** the `CallLLMAPI` wrapper normally returns, and records it alongside the already unique `worker_call_id` and `audit_record_id` after postprocessing. New CSV/XLSX field `call_llm_api_returned` is YES/NO/unknown blank, independent of final local `ok`. A returned wrapper is not provider HTTP proof, and `NO` is not proof the provider did not process a timed-out request. Current and exactly three prior CSV headers remain append-compatible with no auto-migration. Read-only v1 reporting unchanged.

## 2026-10-29 persisted explicit split-intent family identity (pending acceptance)

- Existing single-extract `slice_identity.record_split_identity` writes a version-1 SHA256-only split-intent journal before two child files. The independent `feat/verified-split-retry-lineage-20261029` adds optional random `split_family_id` to new journals without replacing version/parent/child digests. A bounded `verified_split_family_id` verifies the exact queued parent or direct `-0`/`-1` child prompt against the persisted two-child journal; nested split inherits its verified parent group. Old journals without ID yield unknown; filename-only matches, symlink/oversize/corrupt journals yield none. This remains local, unauthenticated **intent** evidence, not proof the split committed, a provider HTTP retry, original document or safe writeback; Worker/CSV/report unchanged.

## 2026-10-29 Worker ↔ split-intent evidence boundary

- Before actual `CallLLMAPI`, `PromptAPIPipeline.proc` streaming-hashes the real queued file against its sent content without retaining another full prompt. After repair (which may first create the parent's journal), strict `verified_split_family_id` supplies an optional lineage UUIDv4 to the same Worker audit row. New trailing CSV/XLSX field keeps four prior headers compatible. This is an unauthenticated local source/intention correlation, not a lock, complete retry census, HTTP-level identity or sink readback.

## 2026-10-29 stopped-producer quality JSONL recovery (PR #231 integration)

- Separate `utilities.processing_quality_recovery` and `cli_tools.processing_quality_recover` inspect SHA256 sealed manifests, detect one extra consecutive unsealed shard without active path, and under existing quality writer lock restore it via exclusive hardlink then remove the extra name only after byte verification. Sealed manifest, accepted shards, offline quality-report semantics, GUI readers and audit CSV stay unchanged. A second interruption leaves an explicit ambiguous two-name state; unrelated writers are beyond the operator stop barrier. This feature is awaiting fresh exact-head CI/Codex after main reconciliation.

## 2026-10-29 queue transition observation boundary (pending)

- Runtime queue observer at `runtime_support/queue_observation.py` records an independent append-only UUID4 event after successful TODO/RUNNING `os.replace` in `prompt_queue` and the consumer timeout rollback. It streams real moved-file bytes, stores SHA256/size/opaque queue-name hash/time only, rejects symlinked or changing sources and reads bounded records fail-closed. Writes are best-effort; queue mechanics, Worker CallLLMAPI, split journal, CSV/XLSX, ES/SQL and quality reports are unchanged. Observed move counts are not retry identities.

## 2026-10-29 direct claim receipt → Worker boundary (new PR)

- Existing `queue_observation.record_queue_transition(return_event_id=True)` optionally exposes the **id of the just-published record**; original bool return remains default. `pick_and_claim_next_prompts(claim_ids_out=...)` retains `[(running_path,item_dir)]` and receives only valid event IDs; `llm_stream_consumer` directly attaches an id to the appropriate `PromptAPIPipeline`. A bounded `verified_claim_observation(running_path,id)` reopens only that exact stored UUIDv4 claim event with symlink, duplicate JSON, UTC, size, raw file SHA256 and basename hash checks at the Worker call boundary. Opt-in CSV/XLSX trailing id stores the observed per-claim correlation only. Legacy paths with no exact dispatch proof remain blank. Source JSON is not copied into audit or a new cache. No retry group across separate claims or HTTP/ES/SQL evidence.

## 2026-10-29 phase 2b claim no-clobber boundary (pending PR)

- At the existing file-backed queue boundary, `pick_and_claim_next_prompts` retains its [(RUNNING_path, item_dir)] API and opt-in `claim_ids_out` mapping. Before moving, basename-count TODO candidates; >1 nested source with one basename defers all to preserve bytes. For unique, reject symlink/path aliases and hardlink sources and use same-device `os.link` exclusive destination publication with file identity checks; unlink source before dispatch/audit. Existing claimed event UUID/Worker linkage remains unchanged. Unsupported hardlink/collision leaves queued item unclaimed. The hardlink + unlink window is not crash-atomic; different RUNNING→TODO/Success paths remain legacy behaviors and must be separately evaluated.

- **No-clobber liveness after producer completion:** before `start_workers`, SQL/Table/ES orchestrator publishes `_producer_done_flag` and `_queue_claim_blocked_event` on `ctx`. Consumer checks empty claim with producer done and no metered or filesystem RUNNING files; remaining TODO raises generic orchestration error and sets blocked event. Coordinator checks that event before the `pending+running==0` gate, then executes normal shutdown and terminal `run_failed(reason=unclaimable_queue_sources)` instead of indefinitely waiting. `stop_event` stays teardown-only, not reused as producer-complete/cancellation signal.

- **Blocked queue teardown:** SQL/Table/ES coordinator sets teardown stop_event after observing producer-complete/blocked signal. Row Merger recognizes ctx._queue_claim_blocked_event jointly with stop_event and performs at most one last merge pass, then exits without requiring registry empty; blocked TODO/Success sources remain untouched for replay. This prevents shutdown() indefinite merger.join(), while coordinator emits terminal run_failed rather than forged completion. Other cancellation/normal-drain modes retain their original registry-empty behavior.

## 2026-10-30 — SQL/ES private connection profile source boundary (PR #258)
- Runtime authoritative SQL/ES connection files live locally under Git-ignored `czjLLM/config_sql/private/` and `czjLLM/config_es/private/` (complete host/user/password/db/table/index per file). Git contains only sanitized `*.py.example` copy templates, not the former eleven active root `akconfig_*.py` profiles.
- Existing YAML refs to removed root `.py` profiles are resolved by the shared `private_connection_profiles.resolve_profile_path` to matching local private files; selectors enumerate private files and create the directories on demand. Missing private files fail visibly. `job_config.py` performs the resolution for both SQL and ES; existing env-variable-based templates can be copied to private unchanged if desired.
- A local opt-in pre-update migration script performs ignore-checked, verified byte-copy of pre-existing operator files to private without deleting source. Local secrets never transit GitHub/CI. Only Git remote index removal was done; published history is not rewritten.

## 2026-10-29 phase 2c — no-clobber queue recovery and Worker Success publication

- Existing `runtime_support.prompt_queue._claim_regular_source_no_clobber` is reused for nested RUNNING→TODO recovery (exclusive hardlink + verified unlink). A recover count and requeue observation exist only after completed move; prior TODO or uncertain aliases leave RUNNING. The TODO→RUNNING picker also refuses existing Success basename, never claiming a new source as an already completed older result.
- `PromptAPIPipeline.proc` publishes nonempty Success from a unique same-directory fsynced staging file via exclusive `os.link`, then runs existing success-identity and RUNNING cleanup. Existing Success is never atomically replaced; collision raises to existing Worker error path without removing queued source. Same-volume hardlink support required. The related queue/memory/model/sink boundaries retain previous semantics. No cross-process transaction, trusted retry family or final sink confirmation is inferred.

- **#254 race semantics:** The initial existing-Success preclaim filter is reinforced with a second check after a successful exclusive TODO→RUNNING move. If an old Worker published while the claim was waiting for RUNNING to clear, restore the new source to its *original* TODO path before claim event/Worker construction. A failed safe restoration yields a payload-free failure, no fabricated work. Success output's staging hardlink cleanup is best effort after atomic publication, so Worker identity/cleanup follows the committed success even when temporary unlink is denied; residual staging is visible but not authoritative output.

- **#254 terminal rollback routing:** An old Success race first attempts exclusive fresh RUNNING→original TODO restoration. Failure raises a typed `QueueClaimRollbackError`, caught around actual streaming picker to set `ctx._queue_claim_blocked_event` and re-raise to consumer incident audit; existing coordinator failure/teardown and blocked Row Merger semantics apply. The exception contains no raw source, model, path or prompt content; it never emits a completed queue claim.

- **#254 producer terminal unblock:** Consumer's typed queue rollback failure sets ctx-shared blocked event. The common pipeline backpressure waiter and SQL/Table/ES `produce_rows` inspect it during row scheduling, deferred-running waits, capacity wait, per-row post-schedule outstanding wait and final drain, preventing the independent producer thread from hanging after Consumer terminates. Producer's progress.prod_done remains false on terminal error; its wrapper sets producer_done_flag in finally as a thread-lifecycle signal only, letting Orchestrator's existing failed shutdown and Row Merger exit proceed without marking queue complete.

- **#254 terminal Success-collision and staging isolation:** The real streaming Consumer checks pending TODO vs prior Success basename after an empty claim pass, regardless of producer_done, and signals shared blocked event with fixed `QueueClaimSuccessConflictError`. Producer's terminal backpressure/drain guards and Orchestrator's failed teardown then work for both successful claim rollback and unclaimable preexisting Success (no fabricated Worker). Success publication stages content in a sibling `.success-publish-staging` outside the outermost Success ancestor, retaining atomic same-volume link into Success. A cleanup-denied staged orphan is not enumerated by recursive Success-only merges; ordinary output, identity and report semantics remain unchanged.

## 2026-10-30 — isolated Win32 queue identity groundwork (phase 2e)

- New `scripts/queue_win32_handle_identity.py` is separate from POSIX `scripts/inspect_queue_recovery_state.py` and does not change Worker, Producer, queue claim, audit, report or CLI. It pins a Windows drive root and opens literal child components relative to held directory handles through `NtCreateFile` with reparse refusal. Win32 GetFileInformationByHandleEx(FILE_ID_INFO) and GetFileInformationByHandle obtain private process-only (volume serial, 128-bit ID, link count, dir type); reject untrusted namespace and unknown IDs. Safe native directory enumeration and production Windows inspector switch remain deferred to separately reviewed phase 2f.

## 2026-10-30 — phase 2f experimental Windows native scan boundary

- The existing `scripts/queue_win32_handle_identity.py` pins drive roots and no-reparse single-component child handles and reads private 128-bit FILE_ID_INFO; new `scripts/queue_win32_native_enumeration.py` adds NtQueryDirectoryFile single-entry metadata streaming with checked `FILE_DIRECTORY_INFORMATION` layout, bounded budget/depth, per-entry no-follow handle identity and exhaustive release on error. New code returns the same private role-file tuple shape consumed by `scripts/inspect_queue_recovery_state.py`; its `--experimental-windows` switch is the only route into unvalidated native Windows enumeration, preserving default `UNSUPPORTED_SAFE_SCAN_PLATFORM` on Windows and success-independent `WINDOWS_EXPERIMENTAL_UNVERIFIED` / exit 2. POSIX production and Consumer/Producer/Worker queue semantics unchanged; UNC/SMB and all automatic repair out of scope.

## 2026-11-10 / PR #301 offline slot-refill boundary
- `prompt_pipeline/refill_scheduler.py` accepts caller-owned claim_one/run_worker/acknowledge. Receipt prevents duplicate handoff, ACK occurs before refill, max_inflight bounds active Futures, drain precedes failure escape. Real Consumer, stage orchestration, Queue meter/credits and Ollama are **not yet connected**; physical workstation rollout remains a separate gated step.

## 2026-11-10 — Queue ACK-before-Row-Merger retirement boundary (#303, in review)
- Scheduler publishes per-row queue_pending/queue_running into the per-run Meter; a Worker may publish Success while the parent Consumer batch has not yet posted its acknowledged completion. Row Merger must not retire Success/Registry/source based only on filesystem readiness or an existing combined artifact.
- Row Merger observes a bounded once-per-scan Meter snapshot and requires both counters zero before writeback. A real missing/null/corrupt row receipt remains unresolved. An actual terminated Consumer with unrecoverable receipt can publish a terminal incomplete coordinator event, never a synthetic ACK; stage-managed registration before receipt publication stays nonterminal while the Producer is active.
- Producer's two wait phases consume one shared per-row backpressure time budget. No provider endpoint/lease behavior is changed. CI and Windows physical acceptance outstanding.

## 2026-11-16 — #317 accepted offline Quality retry state model
- `es_mode/quality_retry_contract.py` contains immutable, opt-in-OFF state transitions and policy-downgrade manual-review proposal. It has no connection to live Consumer, ES pending, YAML rerun, Output Profile adapter, Queue, LLM, SQL or disk. Source-verified identity, atomic CAS and crash recovery remain separately gated.


## 2026-11-17 — Draft #310 native-GUI private JSON inspection (integration pending)
- #310 implements disabled-by-default, opt-in original/repaired JSON snapshot capture and an on-demand native Tk side-by-side viewer within the existing GLM GUI. Raw records are strictly run/event keyed and never written into ordinary Quality JSONL. Local-fs/type, lock and no-follow defenses are synthetic-tested; these are NOT a verified Windows NTFS ACL/retention boundary. Source branch was synchronized with accepted main #318–#334 without permitting production enablement. Physical operator permissions, storage/sync policy and independent security acceptance remain pre-merge gates.

## 2026-11-17 — Windows Legacy Consumer 即時空槽補位（本 PR）

`llm_stream_consumer` 在 Windows legacy single-stage 分支保留原有
Queue 初始 Claim／安全檢查，改由 `_run_windows_live_slot_refill`
把實際 Claim、LLM Worker、Success 驗證、Queue Meter 單筆 ACK 和補位
交給已離線驗證的 `refill_scheduler.run_slot_refill` 管理。按每筆完成
更新 `rows[pk].queue_running`，Row Merger 保持 Queue ACK 歸零及 sink
confirm_writeback 閘門。Linux process pool、多階段仍為原來路徑；
沒有指定 Ollama 端點或 GPU 分派。此為源碼 PR，非已部署認定。

- Live refill 的 JSON split-handoff 是獨立分支：`slice_identity.verified_new_split_todo_children`
  只讀核對來源 SHA 與兩個子 TODO SHA；Consumer 在一筆 Meter 更新中
  釋放父 RUNNING 並登錄兩個子 pending、增列 total 一，既不記 Success，
  也不提前通過 Row Merger，避免正常長輸出拆分被誤判成永遠失聯。

## 2026-11-17 — JSON repair snapshots private cache (follow-up source)
- **2026-11-18 #335 RAM-first redesign (source PENDING):** Default Windows GUI uses separate private multiprocessing.spawn Queue(maxsize=8) and GUI-process RepairMemoryRing (latest 50 event-linked raw pairs, 16 MiB total, 512 KiB per pair), avoiding raw text in GUI console or Quality JSONL; Linux/headless has no registered receiver. Existing 72h project-local disk snapshot remains opt-in only. Separate physical GUI/operator acceptance; do not treat memory snapshots as durable history or guaranteed complete sample.
- Utilities json_repair_auto_store.py computes project-local .runtime-private/json_repair from module source (not cwd) and creates strict owner-private directories. json_repair_private_capture.py retains the event-keyed snapshot contract and adds root-wide bounded expiration/quota maintenance. Existing repair GUI performs maintenance on open, and Worker captures only after successful quality event. No background deletion job, no SQL/ES/Queue mutation; checkout archives/sync must exclude the raw cache. Cross-machine Linux and Windows installs have separate local stores.
## WEB-04A document monitor
- Producer-owned Meter locator travels via bounded trusted IPC to the separate local Web subprocess. One background reader uses the desktop strict Meter reader and current-page projection; generation change invalidates the prior result, per-run HMAC aliases replace row identities. HTTP reads cached snapshots; browser disconnect cannot stop GLM. No raw paths/labels, model/IP or sink confirmation; no remote binding.

- WEB-04B: DocumentMonitor reads trusted audit locator via IPC and joins current-page running rows to validated dispatch sidecars in its background refresh. Per-run HMAC row/endpoint aliases; no raw model/IP/call ID/path; HTTP renders cached clock text without extrapolating terminal stream state.

- WEB-05A: audit_distribution.py shared numeric aggregation; desktop permissive legacy reader retained, Web background DocumentMonitor publishes separate bounded Audit snapshot from trusted IPC locator. Strict reader validates CSV width/outcomes; only allowlisted numeric metrics, no raw identities. Audit can be observed without a document Meter.

- WEB-05B2: shared Audit distributions validate completed SSE timing source and tuple consistency, track observed/unreported/invalid/no-text separately; desktop summary and Web numeric table use same percentile logic. Historical rows remain compatible; no provider native phase inference.

- WEB-05C1: shared AuditAccumulator; incremental reader retains numeric samples and hashed template groups, consumes complete CSV records, verifies file generation/checkpoint and suppresses incomplete results. Background reader caches complete snapshots. Desktop full snapshot behavior retained.

- WEB-05D1 per-generation HMAC model/endpoint aliases, context/source, max32 groups with unidentified/omitted counts. Upcoming on-demand Central Monitor isolates projections per run and listener lifetime.
- CENTRAL-01: pure in-memory locked RunRegistry; full per-run snapshots keyed by run ID and generation, monotonic sequence/counters, explicit terminal state, lost-contact hold. On-demand independent daemon planned; no IPC or runtime integration yet.
- CENTRAL-02A Linux singleton lease uses owner-only runtime directory, persistent private lock inode and nonblocking flock. Independent daemon must acquire itself and hold through listener cleanup; no PID authority.
- CENTRAL-02B1 detached candidate: own session, singleton, same-UID readiness; parent exit independent. Superseded by real service.
- CENTRAL-02C1 one connected Linux Unix seqpacket, same UID via SO_PEERCRED, bounded numeric JSON to RunRegistry; caller owns close. No listener/runtime/HTTP yet.
- CENTRAL-02C2 singleton private seqpacket, serial admission/idle, lost contact nonterminal; superseded by runtime and HTTP integration.
- CENTRAL-03A1 detached client retries same full snapshot on missing/ambiguous registration; authenticated IPC, no computation dependency.
- CENTRAL-03A2 explicit Linux central SQL/Table/ES reporter, UUID/5s console counters, bounded terminal report; legacy modes unchanged.
- CENTRAL-03B public coordinator wrapper reports KeyboardInterrupt as interrupted, rethrows; terminal counters captured at transition, single IPC writer; no worker termination or durable history inference.
- CENTRAL-04A same authenticated local seqpacket listener serves bounded read-only registry snapshots; no lifecycle refresh, no generation token, no HTTP yet.
- CENTRAL-04B1 separate opt-in local HTTP diagnostic process reads 04A; fixed loopback, transient capability, no control/launch. Daemon listener integration deferred.
- 04B2 singleton owns optional HTTP worker; locked registry reads, HTTP close before lease release; initial port via ENV, private link IPC.
- 04C1 selected Run keyed by full UUID; detail HTTP projection or same-snapshot browser selection; no alternate identity fallback.
- 04D1 bounded per-run diagnostic slot shares registry lock; separate sequence/time, no heartbeat/idle refresh, numeric visible-page coverage only.
- architecture.md-20261202-central04d2.md (a01f746283ed884b86cb5dfba1d602bcb03f33e8).
- 04D2 per-run document reader independent of heartbeat; exact producer paths, numeric projection only; selected-ID HTTP diagnostic read, abort stale selection.
- architecture.md-20261202-central04d3.md (35533fd9ed73d362eb34f4574430e58d189407d2).
- 04D3 diagnostic observation optional audit projection; same per-run reader, bounded incremental scan, legacy coverage fallback on explicit invalid_request; selected Run UI only.
- architecture.md-20261202-central04d4a.md (4924f79042dd9ae5c984909c48be1ce5feffd79c).
- 04D4A optional aggregate performance in existing 2048B diagnostic slot; validated fixed metrics/cache/SSE coverage, no extra scan; group comparison separate.
