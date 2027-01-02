# Architecture Decisions
## Current Summary
- **2026-11-25 conservative JSON repair:** generic engine never guesses quote boundaries; task-specific evidence profile requires exact source and unique candidate; reject incomplete/ambiguous/duplicate/non-finite structures. Do not enable runtime merely because candidate parses.
- **2026-11-11 #293:** Event-first rerun accepts explicit unknown/empty Timeline, preserves hash/force policies; operator confirmation pending.
- **2026-11-10 JSON repair GUI #299:** Reuse quality JSONL, archive reader and GUI. Scalar-only comparison detail on existing JSON repair success event; fixed labels and up to 12 anonymized cases. No raw previews, semantic-fidelity claim, repair policy or sink changes. Suppress mixed stdout JSON payloads.
- **2026-11-10 Windows ThreadPool choice (pending):** Observe FIRST_COMPLETED Futures, return ordered results, preserve Queue authority. On deadline cancel only queued work and safely drain running Threads, never detach/replay. Completion count is not sink ACK or GPU utilization.
- **2026-11-10 pending heartbeat safety choice:** Renewal is an opt-in active Worker context, no change to default 300s TTL or on-disk float format. Only exact, still-live owned token can advance; stop and join before release, bound by 1200s monotonic wall time to avoid endless zombie occupancy. Lock timeout is a no-write retry candidate, lost ownership fails closed; no automatic reclaims or evidence that an in-flight HTTP call occupies a GPU.
- **2026-11-10 endpoint lease ownership (pending):** Preserve the existing float-expiry lease storage and default public selector. For opt-in Worker ownership choose distinct exact timestamps via `math.nextafter` under existing lock, returning a token only on successful persist. Release is token-matched, so an untracked random lock fallback, duplicate release or expired token cannot remove a peer's new lease. Do not automatically renew expired 300-second leases, change provider throughput, retry Queue items, kill workers or treat the lease as live GPU authority. Keep tokenless external caller legacy behavior.
- **2026-11-03 pending ES DEBUG aggregation decision:** Suppress duplicate console noise at the policy validation caller, not by changing required-output validators or relaxing ES pending queries. Preserve first failure and bounded milestones, print exact observed check-event totals on pending scan close, cap grouping to 32 rule signatures, and never log source IDs/raw outputs. No automatic identification of distinct documents from these events.
- **2026-11-03 GUI overflow scrolling decision (pending):** Preserve all chart/detail content and current text sizes. Wrap the complete Tk page in a bounded, independently scrollable Canvas, size its child to the measured viewport, and show its vertical Scrollbar only when natural content height exceeds the viewport. Let Tk `<Configure>` and `after_idle` perform DPI/resizing/expand recalculation, avoid global wheel interception so Log Text/Treeview/Combobox keep native wheel handling; treat root-wheel handling as a UI-only event. No auto-resize to full desktop or truncation of diagnostics.
- **2026-11-02 Worker model/IP UX decision (pending):** do not infer an in-flight per-document endpoint from global model_spec or post-call Audit. At the actual selected Worker call boundary, write a separate best-effort atomically replaced, per-call local observation; keep separate from CSV and meter execution authority to avoid hot-path Queue/Success semantic changes. Store only model allowlist, literal IP, hashed item/slice and UUID4. No guessed join when item_dir absent; status is last observation, not authenticated provider receipt. GUI may show active last-observed snapshots and completed CSV evidence independently.
- `combine_utils.py` remains the compatibility facade for Success discovery/output placement/final writes; Row Merger remains writeback coordination and Output Profile remains final strict schema validation. #303: ACK precedes merge; one backpressure budget.
- Reduction is explicit opt-in and source-agnostic. Reduction rounds are not business Stages.
- Persisted SQL/ES destination results remain the sole cross-run member-result reuse authority. A v1.1 evaluation explicitly deferred any transient semantic/member cache until measured duplicate-call evidence justifies it; no persistent/global second cache may become an authority.
- Semantic processing identity is opt-in at persisted destination boundaries. `auto` derives from effective Executable semantics; prompt/task semantics affect the hash while plaintext prompts, secrets and operational state are excluded from persisted fingerprint metadata.
- Caller-supplied collection ordering and immutable manifest identity are authoritative; aggregate sinks reject conflicting lineage.
- Bounded composition is deliberate: one nested ReductionStage level, at most four active PipelineRef names, explicit cycle/depth failure, and no nested semantic reducer.
- `require_all` remains the compatibility default. Partial success is explicit opt-in and only `ExecutionError` is recoverable; cancellation and programmer/system faults propagate.
- Operator cancellation is cooperative safe-drain. Producer cancellation and worker teardown are distinct; already-running HTTP calls are not forcibly killed.
- Cancellation/observer/retention/concurrency settings are operational and excluded from semantic fingerprints.
- A configured task-specific quality hook is semantic because it can accept/reject the final result; its contract/config metadata therefore participates in the stage execution fingerprint. No-hook fingerprints remain unchanged.
- Recheck Status and Reduction Status are separate observability surfaces; diagnostic JSONL is bounded and payload-free. LLM token/context distributions are a third default-collapsed GUI observability surface sourced from the run audit CSV, not a new execution authority.
- Filesystem GC is disabled by default, ownership-based, bounded and conservative. Unmarked pre-L3 artifacts are never adopted; malformed state fails closed.
- Committed checkpoints are resume authority, runtime round directories are reconstructable, and L1 persisted SQL/ES output remains cross-run reuse authority.
- After deletion budget exhaustion, classification/reporting continues but deletion cannot resume later in the same sweep.
- `cleanup_transient_on_success=true` is the default post-success fast path; retaining successful runtime workspaces for the transient TTL requires disabling that option.
- Reduction Engine v1 A–L is complete. The L3 audit corrective merged at `91e39503c8e84d17752f9d26a23ff6b34db75b9e`, and PR #200 documentation/release closure merged at verified `main` `99d79676b16b7fed54f9cf6e701441db79846cea`.
## Current Processing Quality design decisions
The following sections describe the accepted main implementation through PR #239. Historical review/merge placeholders were superseded; see exact archived snapshot for original chronology.
### Producer operational observability boundary (P2 PR proposal)
- Instrument catch-site exceptions rather than parse console messages or infer failure from a schedule returning zero. Mark operational events run-scoped with fixed enums, no row/stage identity or source content. Do not change cancellation, pending-row skip, ordinary schedule-noop semantics or multistage Future behavior.
- Existing per-run JSONL writer and reader remain the only event authority; GUI is a projection. No new persistent store or request/document failure-rate denominator. Stage Worker and lifecycle/retention remain separate so this PR's scope stays reviewable.
### leaf Worker execution site classification decision
- Use a fixed enum set by control flow before the external model call, while running the call, after its successful return, or while persisting Success/identity. Avoid user-provided exception messages, class-name guessing, model URLs or any stage/input/prompt ID as an event field. Do not label every call-site exception a provider failure.
- A run-scoped leaf Worker phase event and a request CSV entry can both describe one failure; do not aggregate them into distinct failed documents. Keep the historical caught-error return, CSV row finalization, mock-only behavior and cancellation handling unchanged. Emitter failure is best effort and cannot replace original Worker results.
### SDK failure subtype policy
- Reuse one existing `worker_phase_failure` run-only event rather than issuing a second SDK event per caught exception. Only refine the previously established `WORKER_LLM_CALL_EXCEPTION` phase, using SDK exception classes and verified `APIStatusError.status_code`; do not infer from localized error text, URLs, regular expressions or arbitrary `RuntimeError`.
- Distinguish 429 vs HTTP 5xx vs 4xx (with generic fallback); preserve original `CallLLMAPI` exception/return and legacy CSV. A classifier failure is best effort and must never mask the original Worker failure. Categorize mechanisms as evidence, not remote-model blame.
### incident drilldown scope policy
- Deliver fixed-code, run-only **read-only reporting** first: the JSONL `QualityTailReader` remains sole authority for valid/duplicate events and corrupt line status. Filter accepted counts from the same mapping as the emitter/parser, never parse exception text, URLs or source IDs and never reread raw source to extract "examples".
- CLI family focus is an allowlisted *presentation projection*; retain unfiltered metric counters and the denominator of all observed run-scoped incidents. Show unknown percent on zero denominator and low-sample advisory. No new persistent store, event schema or cross-run aggregation; lifecycle/rotation and operator-specific privacy/redaction improvements remain future work.
### JSONL lifecycle phase 1 no-delete boundary
- Start with **opt-in manual rotation after operator stops writers/readers**, not online timer or automatic retention. Reuse the producer's cross-process append lock, same-directory atomic rename and consecutive numbered archives without rewriting or deleting any accepted event; reject partial last records, gaps and archive budget exhaustion.
- Extend existing offline report with shared-accumulator replay instead of summing per-file aggregates (which would double-count event IDs and lose document reject→confirmed recovery). Keep GUI single-live-file view as a disclosed limitation. Only introduce destructive retention and real live readers with separate consistency/manifest protocol and independently tested rollback/partial-failure semantics.
### archive integrity ledger trust boundary
- Choose manual opt-in trust-on-first-use SHA-256 sidecar over automatic migration of legacy archives; avoid falsely asserting past integrity. Hash immutable numbered archives only, not concurrently growing active JSONL. Retain original append lock and no-delete rotation; write metadata via same-directory atomic replace with fsynced payload, roll back rename on publication errors where safe.
- Verify sealed archive count and hashes both before and after offline multi-shard replay. A ledger mismatch fails closed rather than reset or inferred successful migration; retain existing strict event schema, duplicate ID and per-document recovery semantics. Explicitly distinguish self-consistency from authenticated evidence, defer signed manifests, crash recovery, automated retention and GUI continuity.
### incremental GUI multi-segment reader policy
- Rebuild one validated cumulative quality accumulator on archive/manifest/active generation changes, but tail only complete active JSONL lines during stable generations to avoid rescanning potentially large archives each GUI poll. Keep privacy-minimal and scope-correct event-id de-dup/document recovery; avoid adding slice and document percentages together.
- Treat invalid sealed history or missing known active without documented rotation as an unavailable snapshot, **not** the previous apparently valid numbers. Report unsealed/partial/corrupt completeness warnings separately and do not change the safety boundary of manual stopped-producer rotation. Run the reader outside Tk only; defer Windows visual E2E, cryptographically anchored integrity, automatic pruning and safe online rotation.
### bounded GUI event retention fail-closed policy
- Avoid silently approximating document schema rates or losing dedup consistency by pruning seen event IDs and document sets. Introduce explicit optional read-side budgets enforced **before** accepted-event state mutation and before advancing JSONL offsets. GUI alone uses finite threshold defaults, reports capacity-exceeded instead of partial numbers, and keeps archived JSONL and Manifest untouched. Offline report retains the original full audit contract.
- Bound single JSONL record length before `json.loads` in GUI readers; do not reclassify an oversized unknown event as merely a harmless invalid record. This restricts decoder spikes but is not a byte-precise process memory cap. Crash-safe bounded-memory checkpoints and guaranteed retention retirement need separate protocol and tests.
### unchanged over-cap GUI poll cache
- Do not repeat full JSONL/archive verification after a known `QualityCapacityExceeded` if all archived, manifest and active file-generation metadata were unchanged during the failed attempt. Memoize only the failure generation, not input content or a partial accumulator result. Continue raising a distinct unavailable capacity error; retry only when generation changes or a different run reader is created. Retain prior observed archive cardinality so unsealed shard disappearance after over-cap first load cannot be mistaken for a newly healthy smaller run. Bounded stat polling is not cryptographic authentication.
### offline temporary SQLite identity spill
- First relieve large offline report identity-map growth via an **explicit opt-in, temporary, exact SQLite** backend; do not silently change the uncapped original accumulator or the already budgeted GUI reader. Reuse existing event/code validation and aggregate counters; store exact identities rather than lossy hashes if claiming exact dedup. Keep run-history accumulators scoped to each run.
- Prefer private short-lived OS temp files deleted in both normal and exception paths; disclose identifier-at-rest and crash-remnant risks. This is not authorization for automatic archival pruning, a durable checkpoint or an authenticated trust anchor. Those mechanisms require separate design and crash/restart tests.
### compare cost before designing durable checkpoint
- Prefer a no-mutation, opt-in **real-run**, one-report measurement tool before changing production memory policies. Reuse accepted disk-backed and in-memory quality report implementations; isolate each in a fresh subprocess to reduce cross-mode heap contamination. Canonical SHA256 of the complete output is a hard correctness gate across all repetitions, not a proof of immutable log identity.
- Report wall time, traced Python peak, nullable platform RSS and final SQLite main DB size with explicit measurement caveats. Never publish raw event/document identities or source/temp paths, and do not misrepresent traced allocation, SQLite file size or Linux CI as a Windows production memory/ES acceptance guarantee. Durable checkpoint/rotation/delete remain separate, explicitly authorized future work.
### benchmark physical-input stability before output
- Keep the previous full-report SHA256 parity gate and add cheap read-only bounded filesystem stat generations of exactly the quality components already used by the offline report (active, canonical shards, optional manifest). Check at baseline, before, and after every child process; reject any change without writing or printing input paths.
- Prefer fail-closed measurement over presenting unverified speedups; still require stopped producers and honest metadata-only limitations rather than broadening to online locking, automatic retention, persistent checkpoint or user-content serialization.
### benchmark native Windows memory metric without dependency
- Prefer Windows `GetProcessMemoryInfo(PeakWorkingSetSize)` via stdlib ctypes/PSAPI to avoid adding psutil/native vendor dependency or copying sensitive process paths into diagnostics. Preserve existing nullable `peak_process_rss_bytes` and per-child isolation; API failure returns null, not zero or fabricated traced-RAM-equivalent value. Linux/macOS retain `resource.ru_maxrss`.
- Label the resulting number precisely as historical Windows working-set peak, not private commit or memory boundedness proof. Simulated Linux CI cannot substitute actual Windows process acceptance. PR #231 and retention/rotation remain independent.
### separate report compute and isolated child-process timing
- Preserve prior `median_seconds` as exact child-measured report function runtime and add a distinct parent-observed `median_subprocess_wall_seconds` in the experimental opt-in benchmark summary. A parent monotonic timer around `subprocess.run()` is the simplest trustworthy measurement of child startup/import/IPC/termination cost; do not trust a worker-supplied wall-time field. Keep the old metric for compatibility and no child worker JSON shape change.
- Clearly distinguish single-child wall duration from entire CLI orchestration and production throughput; do not claim genuine speedup without real stopped-run samples. Retain source integrity checks, privacy sanitization and SQLite cleanup.
### fail closed on non-finite benchmark numbers
- Python `json.loads` accepts NaN/Infinity extensions and can parse exponent overflow to non-finite floats despite expected JSON. Use strict `parse_constant` rejection plus `math.isfinite` on numeric worker duration; enforce native `tracemalloc` peak bytes as integral; reject a failed/non-finite parent monotonic sample. Do not publish statistics based on non-standard JSON numbers, convert missing values to zero or print child error payloads.
- Preserve the opt-in summary schema and report-v1 behavior; serialize final output with `allow_nan=False` as defense in depth and give fixed path-free CLI errors. Source-generation and full report digest gates remain required.
## Current ES data integrity and acknowledgement decisions
- Keep `article_date_iso` and `article_date_precision` as a single consistent publication-date evidence pair from one source slice, validated strictly for null/unknown and day/month/year alignment. Never assemble a plausible-looking date/precision from separate malformed slices or infer the article date from `Event_Timeline`/`time_raw`. This protects indexing semantics from plausible but false publication dates.
- Preserve Event[] `event_id` uniqueness and linked `event_ids` referential integrity at the strict output profile; no schema-invalid result should be promoted to ES writeback.
- For buffered ES bulk writes, a successful queue/dispatch is not Row Merger success. Require sink `confirm_writeback()` acknowledgement before releasing source and Success artifacts; on error retain replay evidence and discard only unacknowledged queued actions. Do not confuse acknowledgement with search refresh/readback visibility. Operator must separately prove stored ES results before production bulk replay.
## Current single-extract resume data-integrity decision
- For one extract-stage `merge_slices: true` JSON stage writeback (Issue #211 / PR #213), **original complete raw source membership is the authority**, not the surviving TODO filenames after successes. Keep the hash-only manifest `_extract_slice_identity/source/original.json` independent of destructible stage snapshots; verify source SHA, ordered raw chunk hashes, saved filename map, effective stage-task hash and original dispatched prompt hashes across `resume` and `smart_reset`.
- Accept reused Success and committed split child attempts only after verifying their original dispatch/child lineage; refuse incomplete/changed sources or stale stage tasks rather than silently dropping completed siblings or re-rendering a retry child as a new source. Regenerated source text in `_stage_outputs/original` is **transient**, never replacement authority.
## Current cache-aware throughput attribution decisions
- Preserve `processing_tps` as historical source metadata; compute the GUI-only `total_tok_per_s` and `effective_tok_per_s_est` distributions only for authoritative API-usage slice calls with nonzero elapsed. Do not reinterpret a failed/missing measurement as a zero token count or cache hit.
- Provider `cached_input_tokens` and `cached_input_token_source=provider_usage` are authoritative only when explicitly available (valid zero is distinguishable from absent). A possible cache reuse **heuristic** must be labeled and separately counted, derived from **two or more previous stable template sizes** within the **same model/endpoint/task/stage/source**, bounded to a 50% template discount; never compare across stages, write estimates into audit provider cache columns, or describe heuristic throughput as hardware-only generation speed.
## Archived History
- `.codex/archive/decisions.md-20261027-213700.md` — **exact pre-compaction** snapshot (Git blob `2fcdc099dfd3065af18402dfc8e7aed9618b9195`) preserving dated decisions, prior review statuses, PR SHA/CI evidence and older archival references; consult only when tracing history.
- Earlier archives referenced inside this snapshot remain unchanged; no history was deleted.
- Active summary reconciled with GitHub `main` `46b7c7290417421a6dc09e114f82c1066ce0179d` after user-authorized PR #239 merge and Linux postmerge `offline-e2e` success; Windows runner jobs remain queued/operator-deferred.
- 2026-11-11 archive-first compaction: exact pre-compaction decisions retained at `.codex/archive/decisions.md-20261111-204500.md` (original Git blob `7ab71dafd5019ae7ec8959c2413cae8ef36f7ebe`). Earlier dated decisions remain available there; active current safeguards and prior archive references retained. Hosted CI/review for #312 still pending.
## 2026-11-17 — Consumer live-refill safety decision
在 Windows legacy single-stage 分支沿用 #301 已有回填排程器，
不以 Thread Future 回傳本身推論成功：先確認實際 Success 或安全退回的
TODO，單筆 Queue ACK 先持久更新 Meter，再允許補位；Row Merger 照舊
確認 per-row queue counters 與 SQL/ES sink writeback。對不完整 Claim
receipt、失聯結果或 Meter 失敗 fail closed，保留 RUNNING/Success 證據。
限制每個 Consumer refill 輪的 Claim 數量，沿用共享 execution-budget
租約，不在這次變更 Linux 多進程和多階段流。實機 H100 尚未驗證。
- 若 Worker 沒有 Success，不可一律算作錯誤，也不可憑子檔名假設成功：
  允許唯一已記錄且來源/子 Prompt SHA 均驗證的 1→2 JSON split handoff，
  原父 RUNNING 減一、兩個子 TODO pending 加二；其他消失檔案 fail-closed。
## 2026-11-17 — prefer per-checkout secure transient capture over normal logs
- **Superseded by 2026-11-18 owner direction:** raw repair evidence is qualitative sample only, not a 72h history. Windows GUI owns an exact Run/event bounded 50-pair RAM ring accessed through a private bounded IPC queue; Linux/headless keeps only scalar metadata. Plaintext file captures require CZJLLM_JSON_REPAIR_CAPTURE=1 (no default disk writes); preserve original 72h/ACL/quota guards for optional storage, and never block LLM/Queue/ES on sampling failure.
- WEB-04A: reuse strict desktop Meter projection; publish anonymous first-page observations from a single background reader, fail closed on stale/dropped events, not a new queue/sink authority.
- WEB-04B: publish only anonymous current-page Worker observations and clocks, never infer GPU state or expose private locators.
- WEB-05A: one shared aggregation formula, permissive desktop legacy mode and strict privacy-safe Web projection; no fabricated native phase or cache measurements.
- WEB-05B2: use fixed producer SSE suffix; do not impute zeros or mix native and client timings. #390 is canonical candidate, #389 alternative remains unmerged.
- WEB-05C1: reuse complete logical CSV framing and canonical path checks; no partial percentiles. Prefer exact bounded statistics to undisclosed sampling; later approximation must explicitly identify error/coverage.
- WEB-05D1: anonymous generation-scoped groups. On-demand central daemon preferred over mandatory systemd; defaults unchanged until acceptance.
- CENTRAL-01: Linux on-demand singleton daemon, not mandatory systemd; preserve command and fail-open computation. No success inference from lost contact. Idle decision advisory until serialized with registration.
- Use kernel flock, not PID file, no forced termination of unrelated processes. Linux only; no mandatory systemd.
- Keep systemd optional. Candidate separate from real daemon; production needs bounded IPC, registration vs idle shutdown serialized, reconnect and explicit failure.
- Use strict JSON + peer credentials; no pickle, raw paths or control commands. Keep readiness candidate separate until daemon integration.
- Do not infer terminal state from socket failure/heartbeat. Explicit interruption only; shutdown serialized in service thread. Only stale owner socket with ECONNREFUSED may be removed under lock.
- CENTRAL-03A1 use actual service module (not readiness candidate), fixed subprocess args and detached session, no kill on timeout; preserve caller identity/sequence, treat missing reply as ambiguous and explicit rejection as final for that attempt.
- CENTRAL-03A2 preserve auto/web/desktop/off; explicit central mode has no HTTP listener. Single background writer observes actual console counters, never regresses or infers terminal on exception; existing post-writeback classification is sole normal terminal authority.
- CENTRAL-03B first explicit terminal state is immutable; freeze observed counters at transition, fallback only to full prior valid observation. Original KeyboardInterrupt propagates; no changes to shutdown or sink semantics.
- CENTRAL-04A reuse same-UID IPC for exact snapshot-v1 request, strict 128KiB response, no arbitrary path/filter, no auto-launch or idle refresh; distinguish absent from empty.
- CENTRAL-04B1 ephemeral fragment/bearer, exact Host/Origin, no CORS/storage/raw paths; separate diagnostic listener until daemon integration.
- 04B2 first daemon configuration wins, no producer bind/reconfigure; ephemeral capability only via same-UID IPC, no credential file.
- 04C1 exact ID and bearer for detail; 404 not observed vs 503 unknown. UI uses one snapshot and keeps selection without switching to another Run.
- 04D1 strict numeric nullable coverage; same Run/generation, separate sequence, duplicate no refresh; no paths, no arbitrary payload or auto-launch.
- 04D2 reuse DocumentMonitor with audit summary scan deferred; separate bounded stop and no launch, no raw paths on wire; selection response must match ID.
- 04D3 preserve strict legacy diagnostic shape and add exact optional audit fields; only explicit invalid_request permits same-sequence legacy fallback. No partial totals.
- 04D4A maintain 2048B bound; complete audit only, exact fields, optional performance -> audit -> coverage fallback on explicit rejection; no new statistics.
- 04D4B separate bounded packet and diagnostic sequence; first validate complete existing public projection; no raw model/endpoint labels or new scan.
- 04D4B2 separate 32KiB group packet; legacy request limit remains 2048B. Attach only after accepted/duplicate aggregate ACK, exact sequence and counts; clear old group on new sample.
- 04D5A reuse run-scoped archive reader, opt-in strict IO/byte and queue observation counts preserve legacy shape. Do not equate repairs, incidents or queue observations with failed documents.
- 04D5B independent quality slot/thread; same generation, bounded complete/unknown projection, no heartbeat/idle refresh or Audit sequence coupling.
- 04D6A reuse existing redacted dispatch view, opt-in numeric timing and model alias; keep legacy web shape unchanged. Separate bounded packet, tie to diagnostic sequence in integration.
- 04D6B attach after accepted diagnostic ACK including legacy coverage fallback; no new scans or lifecycle refresh; exact ID/sequence UI.
- 04D6C require functional/capacity/isolation assertions; collect resource samples separately without unstable hosted timing thresholds or production overhead claims.
- Reconcile #399 onto main without replacing newer central source/context; preserve legacy row partition and exact archives; IP != exact endpoint URL.
- 04E1 no automatic workload or sink mutation, operator-controlled isolated A/B; no hardcoded overhead threshold; capture CI resource output without claiming physical results.
- 05A reuse #395 TLS module; explicit standalone mTLS plus bearer; persistent PKI and managed config separate, no automatic remote bind.
- 05B1 separate server CA from client CA; reuse SingletonLease, stage atomic identity, explicit persistent location, never rotate silently; no mandatory package.
- 05B2 preserve server key during leaf renewal to make publication a single atomic file replace; require pinned CA, no automatic regeneration, no silent key/CA rotation.
- 05C1 require verified pinned server root before independent client CA creation; validate clientAuth-only CA policy, distinct public key and fingerprint, atomic private publication.
- 05C2 narrow RSA/ID, dual pins, fixed clientAuth 90d, no copied CSR subject/extensions; atomically register.
- 05C3A exact leaf fingerprint confirmation, immutable revocation marker, same lease, fail-closed corrupt records; no authorization claim.
- 05C3B fresh key, explicit current pin, no revoked renewal, immutable predecessor link; bounded full chain.
- 05C3C explicit mode only; actual peer DER, CN locator only, no positive cache or fallback; assets gated.
- 05D1 explicit service config; retain legacy loopback, separate roots, no fallback.
- 05D2 explicit complete ENV only, exact config identity, preserve legacy and never replace mismatched daemon.
- 05E1 threshold default30 recommended, max90; one-shot explicit, preserve keys/CA; no automatic recovery or root rotation.
- 05E2 explicit timer only, separate worker, immutable context swap; fail closed on detected error, retain local IPC.
- 05E3A measure first; no positive authorization cache or weaker validation.
- No revocation rewrite; repeat fsync for exact idempotent mutation.
- Measure shutdown state, do not assert cancellation from join.
- 05E4A validate exact inventory before export; no secrets in output.
- 05E4B explicit private export only; no overwrite or auto sync.
- 05E4C verify before recovery; no live overwrite or archive-trusted pins.
- Only selected numeric fixture disables pytest capture; no blanket sensitive log output.
- Cancel only read-only acquisition on shutdown; keep admin mutation atomic.
- Read-only crypto cancellation uses scoped event; admin/maintenance path unchanged.
- 05E3B reduce leaf metadata subprocess count only; no positive cache or weaker chain check.
- Explicit maintenance only; v2 exact policy match, no takeover/downgrade.
- Independent state exact match; paired receipt from archived bytes; no freshness claim.
- Dec3 CENTRAL archive references: .codex/archive/central-20261203-recovery-index.md; exact snapshot decisions.md-20261203-recovery-index.md (970ebb89de7129ef96d100b8a9df5adc9bd26ae4).
- New-store recovery only; no replace fallback; no activation; require independent latest state pin.
- 2026-12-06 CENTRAL-05 owner scope correction: ordinary exact-head CI/scan/Codex Code Review, resolved findings, parents, existing owner and UAT gates; extra independent review optional unless explicitly required. No obsolete V1 management tools; preserve history, no rollout. AGENTS.md; #468 comment 7441083556.

- CENTRAL-06 activation plan: retain default OFF; no silent migration, automatic deletion or retry after uncertain commit. Prove single persistent-store owner and bounded failure first; configuration/lifecycle, retention and physical approval separate. See docs/usage/web_monitor_central_history_activation_plan.md.

- P0 Docker: independent opt-in bind; no weakening TLS/Host/Origin/bearer, no guessing external identity or auto firewall changes. Zero-script-IP requires trusted deployment metadata; Docker/Windows validation pending.

- P0 portable LAN identity candidate: trusted one-line deployment host file, explicit native unique-address auto mode, known containers refuse inference; existing explicit/default loopback unchanged. No per-script IP after deployment metadata; no automatic CA rotation. See LAN runbook.

- P0 Docker candidate requires actual bridge publish verified TLS and authenticated live read, strict denials and disposable owned cleanup in Hosted Linux; loopback host publication only, physical LAN/Windows separate.

- P0 startup receipt candidate: fixed local bind/registry/config/registration/verified TLS observations in monitor worker, one notice per status, 30s bounded until verified; no private link or exception dump, no compute dependency, no external reachability claim.

- P0 host-side metadata helper candidate: read-only private IPv4 selection on approved host interface, unique default-route convenience with operator verification; container-side explicit no-clobber install as GLM user. No Docker socket, CA rotation or daemon changes.

- #524 LAN refresh login candidate: bounded generation-local opaque session digest store first; narrow HTTPS auth adapter and browser integration separate, strict same-origin/host-only Secure HttpOnly SameSite cookie, explicit revoke, no raw bearer browser persistence, no compute/control exposure. Eight-hour absolute expiry, 64 max, no eviction. See docs/usage/web_monitor_central_lan_session.md; no authorization changes or deployment in Stage A.

- #313 v5 uses a fresh disposable schema with a separately pinned fixture authority. A reset approval binds the ledger, hashed scope, current revision, action, actor and coded reason. CAS and a ledger-wide unique action insert share one transaction. Historical replay is denied with the retained local database. A lost response is inspected by original action ID.

- #558: keep the catalog-hit cold-start fast path. Catalog membership and inference evidence remain separate. Unlisted models require a valid completion to enter the startup pool; explicitly named jobs cannot switch models.

## #562 stage and row completion decisions

Keep exclusive Worker Success publication and use stage-specific queues. Release writeback progress after all sink acknowledgements and count a PK only once. A stage-managed writeback with three failed attempts leaves its evidence with a terminal status for this run. This ordinary batch policy confers no managed ES activation or operator authority.

- #567 caps prepared table rows and their idle wait. A failed group is discarded and retried by logical row, retaining unresolved Success. The main file remains the restart authority. CSV detail may lead main publication and replay replaces the same keys. No persistent journal added.

- #570 retains the configured capacity and admission deadline. Proven pre-call contention backs off and retries through exclusive Queue requeue. Invalid ledger and unverified ownership or transport retain evidence for operator review.

- #569 keeps the ES Queue and sink acknowledgement order. A scoped local claim prevents duplicate legacy ES dispatch through peer timeout without introducing a distributed lease or forcing ES refresh.

- #575 phase one uses a frozen unsliced prompt, a single Worker and zero automatic SDK retries. Oversize inputs, failed, truncated and uncertain cells remain in the exported matrix. Names and exact messages are confined to the selected modes.
- #577 setup owns a private low-priority sidecar. Existing dotenv and process settings retain precedence. Web confirmation uses same-UID listener metadata and a local probe. Operator connectivity stays separate.
