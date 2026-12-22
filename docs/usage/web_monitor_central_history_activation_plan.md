# CENTRAL-06 — 歷史統計正式啟用路線與隔離工程驗收

## 已驗收範圍

截至 2026-12-08，#474–484、#491–498 的相關隔離功能已依適用閘門合併。#498 合併 74935fac247f3b472dfd28d0534792381b567739，受驗 HEAD f8a5b0a9a03928579f82a3af723f41c782c43cc0；兩者 tree 5cc4fb3b1fe17cd36df641f4d75b430166535b55 相同。CI 48004772099 四項適用工作成功、十項隔離安全測試成功、正式 Code Review clean、Secret Scan 通過、兩個已結清 threads。job 147268245365 的瀏覽器步驟確實產出 real_loopback_browser_service_ipc_sqlite_pass。參考 https://github.com/hun186/GenerativeLanguageModel/pull/498#issuecomment-7509404376 。

已具備真實 IPC、SQLite v2、同一有界背景讀寫工作者、授權 HTTP、手動查詢 GUI 以及 Chrome loopback 驗收。尚未提供正式啟用開關；DisposableHistorySession 私有入口不屬正式操作介面。258 筆為隔離測試結果，不是真實 LLM 或 SQL/ES sink 證明。

## 啟用前的安全差距

- Runtime singleton 只約束同一 runtime 目錄。不同 runtime 或不同服務世代仍可能指向同一持久化歷史目錄。現有 directory flock 為逐次 I/O 協作鎖，不是全生命週期所有權。需獨立持有持久化目錄的單一 owner lease，且與現有逐次 I/O 鎖相容，直到所有寫入停止。不得用長期持有同一 flock 而使既有 I/O 自鎖。
- 現有路徑只允許既有私有空目錄或單一安全資料庫，拒絕 sidecar。正式 provision 需要獨立、明確、原子化建立流程，驗證 UID、權限、檔案身分及目錄隔離；禁止自動修復或覆蓋 v1、損毀、未知或含 sidecar 的 store。不可用時監控及運算維持原狀。
- 現有 4096 records / 16 MiB 檔案檢查 / 4096 次提交是隔離測試界線，不是正式保留政策。須證明寫前容量、交易中的頁面上限、rollback journal 與磁碟預算；容量用盡明確顯示拒絕，不得把舊資料刪除當成隱含授權。容量、保留期限、備份及刪除政策需獨立決策及驗收。現有 schema 無可靠時間索引，不承諾按日期清理或時間趨勢。
- 正常關閉的五秒 drain 逾時不證明工作已停止；故障後可能有晚到寫入或不確定 commit。正式 owner 生命週期須保證停止承接、拒絕新查詢、隔離未完成工作，不在未確認停止前讓新 owner 接手；不確定交易只可依讀回核對，禁止自動 replay。
- 目前統計是已接受終止通知及最後有效的數字觀測，非全歷史完整性或 sink 成功證明。顯示 admitted / persisted / refused / uncertain / missing / capacity 狀態，未知不等於零。不能從 accepted IPC 或 queue ACK 推導保存成功。

## 建議分段（尚未實作；各段獨立閘門）

| 階段 | 交付 | 驗收邊界 |
| --- | --- | --- |
| H1 | 持久化 owner lease、目錄身分及 shutdown fence | 兩個獨立 runtime/程序競用，正常退出、崩潰、逾時；不互鎖、不提前釋放，不讀寫正式 store |
| H2 | 明確選用的安全 provision 及離線核對 | 臨時目錄原子建立、權限、重複啟用、v1/損毀/sidecar/錯誤拒絕；不覆蓋或遷移 |
| H3 | 有界容量與故障觀測 | 交易內限制、磁碟滿、鎖競爭、拒絕/不確定/讀回、服務仍正常；無刪除 |
| H4 | 正式設定及服務接入候選 | default OFF、無新設定保持原行為、明確啟用且安全 store 才可寫入；設定摘要防止既有 daemon 靜默換 store；不修改現行部署 |
| H5 | 操作說明及隔離完整 E2E | 既有 Linux/Windows Hosted、真實 browser、LAN TLS/授權、安全/資源回歸；與既有監控 off/on 對照 |
| H6 | Operator 實機驗收與保留政策 | 使用者核准、Linux/Docker 拓樸、Windows 信任 CA 及真實瀏覽器、多任務/資源、備份/容量/清理政策；再決定是否啟用正式資料 |

H1–H5 是工程候選可自主開發的順序，不構成 H6 授權。每段維持既有 exact-head Hosted CI、十項隔離安全 receipt、changed-line scan、正式 Codex Code Review、resolved threads、accepted parents 及適用 owner gate。不得以文件或預期測試值宣稱實測通過。

## 易用性方向

目標為同一台 Linux 工作站上的中央 Web 提供可選的歷史統計，不要求 Windows 客戶端安裝資料庫工具，也不要求人工搬移資料庫。可研究在首次明確選用時由系統安全 provision 私有 store；這不是現在可用的設定，尚未指定 ENV 變數或正式目錄。原有 LAN HTTPS 與 CA 信任操作不變，歷史功能不另外建立瀏覽器憑證。正常既有任務不得因歷史功能故障而中斷。

現階段維持 default OFF，不啟用正式歷史寫入、不遷移、不刪除、不部署、不重啟現行 GLM。

## H1 第一切片（候選）

既有安全資料庫檔案 inode 的 Linux flock 為生命週期 owner lease，與逐次目錄 flock 及本機 SQLite POSIX 鎖分離；不新增檔案、不 provision。隔離服務先取得所有權，再驗證 v2；拒絕其他協作 session，監控仍可啟動。成功建立 worker 後由 worker 保管所有權並在最後 I/O 後釋放，join 逾時不釋放。每次讀寫前後核對目錄及檔案身分，寫入不確定停止，無自動 replay。測試包含獨立子程序競爭、正常/強制程序退出、不同 runtime 的 session、刻意阻塞寫入與有界 close、解鎖後讀回。僅適用可信本機 Linux 檔案系統及協作使用者；舊離線存取或非協作 SQLite、不可信同 UID 置換、fork、NFS/SMB 不在保障範圍。正式跨 daemon UAT、空 store provision、容量、設定及正式啟用仍未完成。


## H1 驗收與 H2 第一切片（候選）

H1 #500 合併 f456cd6a2f84149b802337dbc1e077dbc681c3b4；CI 48014725485 全部適用工作及真實 browser E2E 成功、十項隔離安全實測、正式 Review clean、無未解決 threads。仍限隔離協作程序、本機檔案系統。

H2 `provision_disposable_history_v2` 明確指定既有私有空目錄，持有非阻塞目錄 flock，以 O_EXCL 建立 0600 staging inode、SQLite DELETE/FULL 初始化並核對 V2，fsync 後使用同目錄 hardlink 無覆蓋發布，移除本次 staging name 後 fsync 目錄。既有 V2 以 owner lease 加唯讀首頁辨識，非完整 integrity check。拒絕 v1、損毀、busy、未知檔、sidecar、symlink、不安全或缺少目錄；不 provision 父目錄、不遷移、不自動修復、不刪除正式檔。異常終止可能殘留 staging/journal，保留並拒絕後續操作；發布後錯誤不可當成未建立。新增實際 SQLite、重複呼叫、衝突 no-clobber、初始化失敗及雙子程序競爭測試。正式目錄建立與設定整合後續處理。無 runtime hook 或正式寫入。


## H3 第一切片（候選）

V2 append 在取得既有逐次目錄鎖並驗證路徑/SQLite header 後、開啟 rw SQLite 之前，透過 fstatvfs(dir_fd) 取當前檔案系統可用 blocks。初始保守門檻 64 MiB（main 上限 16 MiB，另外預留 journal/其他使用空間）；低於門檻且身分未變回傳 storage_budget_exceeded，確定本次未進入 SQLite 交易，writer 增加獨立批次拒絕計數、不停止後續不同事件、不重試、不刪除。未知空間/交易錯誤仍保守處理 uncertain，停止 writer 並依讀回核對。V1 與查詢不新增此空間門檻。這不是磁碟 reservation、journal 硬性上限、quota 或正式 retention；其他程序及實際磁碟滿仍可能使交易失敗。隔離測試使用模擬 available-blocks 的 fstatvfs（非真實磁碟填滿）、真實 IPC adapter/live Registry ACK 與 SQLite 讀回，另以真實 SQLite max_page_count 強制 V2 SQLITE_FULL 並確認 rollback、uncertain stop。正式健康 API/GUI、全磁碟預算與實機保留政策尚未完成。


## H2 accepted / H3 browser startup correction

H2 #501 merged 28db452bb6b8e05197569e05d03fc4aeefbe9e11; exact-head CI 48018710778, 4 applicable jobs, ten fixtures, scan and Review clean. H3 initial CI 48021785388 failed in real browser WebDriver create_session after 25 seconds, after loopback listener verification; previous Central multi-run step succeeded. Cause of slow or stalled Chrome startup not established. Separate bounded 75-second session creation, 3-second readiness and unchanged 25-second ordinary commands; fixture heartbeat window 240 seconds only, no production timeout changes. Fixed stage/elapsed/budget diagnostic and fake-transport regression; no skip, retry of uncertain session, insecure browser flags or substitution for actual browser. Fresh full gates required.


## H3 accepted / H4A managed selection and safe leaf provisioning (candidate)

H3 #502 merged 96667a9dcb49ee06b7371341508692d38c1f9d26; CI 48041715085 all four applicable jobs, exact ten fixtures, real browser receipt, scan and Review clean. Initial browser startup failure did not recur in accepted run; cause remains unknown.

Candidate configuration contract: GLM_CENTRAL_HISTORY=off (default) or on, optional GLM_CENTRAL_HISTORY_DIR absolute dedicated local directory; default ~/.glm-central-history. Explicit on requires Linux and valid managed dashboard port. Conflicting/invalid settings rejected, selection does not touch storage. Exclude runtime, checkout and PKI overlap (lexical/resolved), keep original path for symlink checks. Legacy digest unchanged when off; enabled digest binds transport/port and path, not authentication. Explicit prepare helper creates only missing final 0700 leaf under an existing trusted parent, verifies identity, syncs parent and calls accepted H2 no-clobber V2 provision. Never recurse, chmod existing objects, delete, migrate or recover. Existing unsafe entries refused. Caller must own service singleton and separately acquire history lifetime lease before writes. Tests cover actual private leaf and DB readback, default off, digest differences, overlap and unsafe/missing parents, no clobber. No ENV example or live runtime wiring yet: these names are candidate contracts, not currently usable settings. Next H4B integrates launcher/service/producer config identity and bounded failure behavior, H5 isolated actual startup/browser/TLS regression, H6 operator policy/UAT. No production activation.


## H4B managed launch and config-bound runtime (candidate)

Runtime selects H4A settings only in Central Linux mode. Reporter and all detail producers use the same extended digest; launcher passes explicit --history-dir only when enabled. Daemon validates configuration before singleton; only singleton owner prepares the store and opens a query-enabled leased session. Storage refusal leaves live registry and dashboard working, with requested configuration identity still bound; no implicit alternate store, and no retry or deletion. If loopback dashboard fails, history session is stopped while IPC remains available; existing managed TLS failure policy unchanged. History-enabled service rejects unbound or mismatched mutation packets (including diagnostics); read-only discovery remains accessible to same UID. Older history-off loopback reporter may see configuration_mismatch, not write into a history-on store; computation independent, do not hot restart. Legacy off configuration and normal client call signatures preserved. Real disposable CLI service subprocess tests cover first creation, requested digest, wrong/unbound rejection, live ACK, readback and refused unsafe storage with continued live monitoring. No operator UAT or production activation; health visibility and full actual Runtime/launcher/LAN/browser E2E next.


## Managed history health API/UI (candidate)

H4A #503 accepted 1eb2ea486d66345167f85ae76b3b1266052da4f5, full CI 48200205169, actual browser and ten security fixtures, scan and Review clean. H4B original stacked gates passed; main-based fresh gates required. Health route /api/history-health and manual panel appear only when managed history requested, even if provision/session failed; existing history query remains disabled if unavailable. All existing HTTP/TLS/Host/Origin/bearer/no-store gates apply. Fixed startup result and bounded in-memory per-generation receipts; no disk probe, raw path, token or exception. Admission snapshot uses short receipt lock; writer and admission snapshots independently observed (not atomic across both), queue count is not saved count. Show observed refusal, capacity, unknown outcome/halted, closing, unsupported version and generic startup refusal; accepting means worker can admit, not disk health. Missing receipt null, not zero. No independent readback claim, no automatic remediation or retry. Manual query 5s budget and auth/live clear cancels and removes data; no extra periodic poll. Tests include actual CLI service HTTP valid/refused startup, auth, bounded result, actual write receipt and simulated low-space status; static asset checks only for new health UI. Real managed browser/LAN E2E remains H5. No production activation/deployment.


## H5A managed Runtime browser acceptance (candidate)

H4B #504 accepted f6eff54f8634b42efb171753cfa90c8d65ae012c, CI 48222787722 full applicable jobs, actual browser, ten fixtures, scan and Review clean. H4C original candidate gates passed; fresh main gates pending. New separate required real-browser test in existing Hosted step selects environment through CentralRuntimeMonitor.from_environment, redirects only runtime directory/cadence to isolated fixture, real detached launcher and daemon, auto-provision, two real reporters with bound IPC, numeric diagnostic, manual health/query GUI, no credential persistence after reload, normal idle shutdown and independent SQLite reopen. Separate refused insecure store uses same browser, verifies live runs and health refusal with no history query panel and no writes. Only owned child handles cleaned up. No actual pipeline/LLM/sink or physical LAN browser proof; loopback HTTP only, separate TLS managed activation and production operator gates remain. Existing 258-row browser fixture stays required. Example commented settings are source guidance, not release/activation authorization.


## H5B managed LAN TLS mode and restart acceptance (candidate)

Separate actual HTTPS test in existing required central PKI regression, using LAN TLS mode on loopback with explicit environment selection, actual detached launch and auto-provisioned CA/store. Verified Python TLS client checks CA chain and IP SAN; untrusted CA fails. Missing/wrong/old bearer, wrong Host/Origin/Sec-Fetch-Site and write method refused for history/health/live routes. Confirm masked access form and no embedded bearer, incompatible config refused without store change, bound IPC and numeric audit preserved. Normal idle restart reuses CA and V2 database, new bearer invalidates old, historical rows remain and current-generation health starts at zero; independent reopen verifies new row and lease release. No trust bypass or production credentials. Actual browser on LAN HTTPS, physical Linux/Docker and Windows CA acceptance remain separate; existing real loopback Chromium H5A retained. No deployment or retention policy change. Full fresh exact-head gates required after parent.


H5B initial CI 48230601452 failed at the second managed launch on the same port, after first verified HTTPS, terminal writes and independent reopen succeeded. Existing DashboardServer disables address reuse. Separate local Linux TCP reproduction: after server-initiated close, immediate bind fails EADDRINUSE (98) if old listener lacked SO_REUSEADDR; both listeners using SO_REUSEADDR allow sequential rebind, concurrent listener refused EADDRINUSE. This supports the TIME_WAIT hypothesis but is not direct proof of original failure cause. Candidate enables SO_REUSEADDR only for explicit LAN TLS, never SO_REUSEPORT; legacy loopback/manual/mTLS unchanged. Same-port actual TLS rebind and concurrent listener refusal regression, fixed child return-code diagnostic on launch failure. No automatic service kill, forced port takeover or production restart. Fresh real HTTPS E2E and full CI required.


## H5C resource and operator evidence (candidate)

H4C #505 accepted 7de2c4b8aec87c4a1b946d7c8f95c707a4c63a8d; full CI 48228092353, ten fixtures and Review clean. H5A original CI 48228299494 emitted both actual browser receipts including real_runtime_loopback_health_sqlite_pass; main-based fresh gate pending. H5B same-port restart correction pending. New required multi-run fixture compares identical paced IPC work OFF/ON/ON/OFF, 16 accepted terminal events each, procfs CPU/RSS/I/O and per-call P50/P95/max; ON independent readback, OFF no store. No performance threshold, no GPU/LLM or real sink. See web_monitor_central_history_operator.md for conditional maintenance, Linux/Docker storage/network, Windows CA/browser and real workload acceptance. H6 still requires explicit operator approval, retention and physical evidence. No production action.


## H5A accepted / H5B corrected candidate / H5C measured candidate

H5A #507 merged 02e82faa5299478d26357d97e014e25bc8d051a1; full CI 48237312130, both actual Chromium receipts, ten fixtures, credential regression, scan and formal Review clean. H5B corrected stacked CI 48237493454 passed all applicable jobs including required central PKI regression; fresh main-based gates pending. Initial restart failure root cause not independently proven. H5C initial CI 48237728673 passed all applicable jobs; raw resource receipt and exact provenance preserved in web_monitor_central_history_resource_evidence.md. ON 32/32 independent reopen, OFF no store, elapsed mean +0.18%, sampled RSS max mean +0.90 MiB, IPC P95 mean +0.004694 ms; no production throughput claim. Physical Windows/LAN, actual pipeline and retention/backup policy remain open. No deployment or activation.


## H5D concurrent history reader observation / retention decision (candidate)

New required multi-run fixture compares two paced managed history-on workloads, zero vs four concurrent authenticated HTTP clients, 16 terminal ACKs and 48 measured IPC calls each; clients alternate two cursor values and request live/health/history at a bounded cadence. Report HTTP 200/202/503 counts, CPU/RSS/I/O and per-trial IPC latency. After clients stop, reconcile admission and writer receipts, selected page and independent reopen; known refusals visible, never retry an accepted terminal event, require no uncertain halt. No TLS/browser/GPU/sink or physical load claim, no performance threshold. Resource evidence is descriptive; no production actions. Retention options in web_monitor_central_history_retention_options.md; A remains current non-deleting behavior, B offline verified archival proposed, C automatic eviction requires new authorization/schema. No policy activated.


## H5B accepted / H5D measured candidate

H5B #508 merged 39331fb2d14e49a3818a966736aa8211bda5f0c4; full CI 48244566181, PKI regression, both browser receipts, ten fixtures, scan and Review clean. H5C #509 repeat candidate AB 48244738378 passed with ON 32/32 independent reopen; fresh main gates required. H5D initial CI 48245607567 passed, all 32 terminal records reopened, no refusal or uncertainty; 4 HTTP clients yielded live/health 80/80 each and history 6 ready, 8 pending, 66 busy/unavailable of 80 polls. Receipt and limits in web_monitor_central_history_readers_evidence.md. Prioritize writes and bound query memory; improve cursor fairness/observability before considering extra workers. No formal policy or production activation.


## H5E query reason observability (candidate)

Initial H5D actual 6/80 ready, 8/80 pending and 66/80 503 while all writes independently reopened. Add fixed per-generation saturating numeric reason counts (2^31-1 maximum per counter), separate read outcomes ready/unavailable/invalidated, no cursor/path/token/raw request capture. Existing status, one pending/active cursor, one cache, interval/TTL, queue, worker and write priority unchanged. Separate short receipt lock not used by write submission; health and query counters sampled independently, not transactional totals. No extra HTTP poll. Managed health UI exposes reasons and actual read outcomes; counts are API calls, not session success rate. Disabled writer receipt unchanged. Extend existing actual worker regression and concurrent reader receipt. No scheduling change until evidence distinguishes write priority vs cursor/rate contention. Fresh gates after #510; no production activation.


## H5F bounded multi-cursor cache (candidate)

H5D #510 accepted 4c85c583ca269e38fd376368ee915b77a9ab58ff. H5E repeated 54/66 503 rate-limited, 8 other-cursor busy, 4 write-priority, all four reads ready and 32/32 independent reopen (CI 49068717536 / job 150937025192). H5F retains one worker, one outstanding cursor, global 1s read interval, 2s TTL and write priority. Up to four LRU entries, combined immutable payload budget 128 KiB (same as previous single-page maximum); negative entries bounded by count; cache hits do not refresh TTL. Every accepted write clears all cached pages; in-flight read revision guard remains. No new configuration, threads, storage mutations or admission policy. Real V2 worker regression checks two cursors, write invalidation, bounded eviction, expiry and reopen. Existing concurrent-reader receipt supplies descriptive comparison with H5E; not a controlled paired benchmark or guaranteed improvement, no threshold. Fresh full CI and review, accepted parent and physical UAT remain separate. History default OFF; no production activation.


## H5E accepted / H5F initial concurrent evidence / H5G paired read phase (candidate)

H5E #511 merged 4927492e60b605f9924f24ba4577143021e2b439; exact HEAD b7eea13cc30926c7a960027e992f21e4f4ffd643, CI 49071434984, reader/Docker job 150945696067, ten fixtures 150945695888, scan 49071434947, Review clean. H5F initial HEAD 3dd73fdc06322a9b8c6363f5ee27fb282e78d693 CI 49071523239 passed four applicable jobs; job 150945977841 actual reader/Docker receipt. Both four-client runs 6/8/66 HTTP 200/202/503; reasons H5E 54 rate limited/8 other cursor/4 write priority; H5F 50/8/8. Both reopen 16/16 in each 0/4-client trial. No observed ready-rate improvement in write-heavy fixture; independent runners not controlled paired performance. Fresh H5F gates required.

H5G ABBA (1/4/4/1 entries) in one Hosted test process, identical V2 stores with 16 real persisted rows, 40 paced alternating requests per trial across two cursors, per-cursor status/reason/read counts, independent readback. Only entry cap differs; production 1s interval, 2s TTL, 128 KiB and write priority unchanged. No mocked database or clock. Capacity comparison in new implementation, not old-versus-new binary or concurrent HTTP/production LLM. Stable read phase. No numerical threshold or improvement claim until results. No runtime policy changes. History OFF, physical UAT and activation pending.


## H5H real browser user-action observation (candidate)

Extend the existing required Chromium/service/SQLite fixture, not production code. Two separate owned ChromeDriver processes and temporary Chrome profiles use the same disposable authorized loopback dashboard; one remains on the one-row continuation, one on the 256-row first page. Both are initially proven ready, then two rounds of simultaneous manual reload clicks (four actions) with the existing UI retry/abort behavior, no external retry of actions. Measure terminal visible outcome and elapsed time per action, validate exact row count and last ID for ready, require empty result DOM for busy/failure, preserve both credential-clearing checks, existing IPC completion and independent SQLite reopen. No raw bearer, link, request or browser profile data in receipt. This is a stable read-phase observation, not physical Windows, concurrent LLM load, HTTP poll success rate, or guaranteed latency. No numerical success threshold or production policy change. H5F/G accepted parents and fresh full Hosted CI/review required. History remains OFF.
