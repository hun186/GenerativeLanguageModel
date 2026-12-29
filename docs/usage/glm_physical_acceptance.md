# GLM 實機驗收手冊

本手冊合併 [#562 舊 PoC 多階段 Workflow](legacy_multistage_workflow_acceptance.md)、[#570 Windows 端點容量](endpoint_admission_contention.md)與 [#569 Linux ES 寫回及文件協調](es_peer_writeback.md)的操作步驟。三案各自記錄實機結果。GitHub Hosted CI、原生 Windows runner 與合成雙程序結果都是離線回歸證據。實機 PASS 由操作員在核准目標環境中取得並依 AARM 登錄。

## 共用準備

1. 核對兩個程序實際載入的 GLM SHA、Python 和依賴、OS／檔案系統，以及設定載入後的 mode、單／多階段、Worker 數、端點租約 cap、round 與 timeout。以匿名代號記錄端點、資料來源、主鍵、工作目錄、租約檔及文件協調檔範圍。
2. 複製現場 YAML，使用合成或去識別輸入、專用 Queue、專用租約及文件帳本、隔離的寫回目標和獨立讀取客戶端。使用已核准的本機或隔離端點及既有資源。正式資料、現行批次和部署保持原狀。
3. 開始前記錄兩個進程的識別、Queue／Meter 初值、現存 HOLD、隔離讀回基準和共同時鐘。隔離輸入使用可逐筆識別的測試代號。只在操作環境保留原始 YAML、私有路徑、請求內容和憑證。

## A. 舊 PoC Workflow #562

1. 從正式 CLI 或操作員平常使用的入口載入複製的舊 YAML。用 1–3 列涵蓋兩個路由，保留原階段選擇器、路由覆寫與寫回欄位。核對每階段的輸入來源、實際模型與任務、Queue 路徑、Success 和 manifest。
2. 確認前一階段結果確實傳給下一階段，輸出合併自正確路由。以另一個程序重新開啟 SQLite、Table 檔案，或以獨立 ES 客戶端讀回實際核准目標。記錄模式、合併結果、寫回確認與完成數。Windows Desktop 若是現場主要入口，同時核對 GUI 顯示。
3. 在隔離目標測一次可控寫回失敗，確認該列保留階段證據且完成數保持原值。解除故障後再用正常入口補跑，確認已寫回列略過，只有補回列新增完成數。各模式分別記錄；其它來源沿用其離線證據與待驗收狀態。

## B. Windows 雙主程序租約 #570

1. 同機啟動兩個獨立 CLI，使用相同隔離租約檔與端點、各自 Queue／輸入／輸出。用可控回應佔滿現有 cap，使第二程序跨過原 admission deadline。保存兩個 PID、同一租約範圍、實際持有量、等待原因及隔離端點請求數。
2. 在持有期間，第二程序應顯示 `ENDPOINT_ADMISSION_DEFERRED`，已驗證的切片回到 TODO，第二程序的 HTTP 請求數和完成數都保持 0。釋放容量後，第二程序自行續跑。核對兩個輸出獨立讀回、確認成功才增加完成數，以及正常結束時無孤兒 RUNNING。
3. 再執行一次等待中取消及重啟，核對已確認列可寫回、候選 TODO 保留、後續完成僅計一次。以隔離服務測實際 HTTP 回應超時時，確認 `WORKER_TRANSPORT_UNCERTAIN` 保留 RUNNING 與人工復原證據。

## C. Linux 雙主程序 ES #569

1. 使用 legacy 單階段 ES 模式。在同一主機、PID namespace 和本機磁碟下以兩個 CLI 共用隔離文件協調範圍，並核對來源、目標、主鍵、任務及輸出設定一致。各程序使用自己的 Queue。至少安排兩列快速回應以及一列受控慢回應。
2. 依序保存 Worker 結果、`queue_worker_ack_at`、`es_sink_ack_at` 與獨立讀回時間。確認兩筆快列在慢 Worker 結束前已成功合併、逐列取得 ES ACK 並可透過獨立客戶端讀回。完成數對應到已確認的不同主鍵。
3. 讓另一程序競爭同一主鍵。活躍 owner 超過既有等待窗時，等候程序應記錄延後與待處理結果，對該文件的模型請求和完成數維持 0。owner 寫回確認後再重啟等候程序，核對已完成重查會略過。分別執行 `_id` 和業務主鍵。業務主鍵要核對具體 `_id` 的 realtime 讀回，另記錄搜尋可見時間。沿用現場 refresh 政策。
4. 以隔離目標模擬 Bulk ACK 遺失或業務主鍵查詢部分回傳，確認沒有提前計數、新的模型呼叫或以推測 ID 建立文件。保存留存的來源、合併輸出、owner 收據及獨立讀回。用不同輸出欄位驗證互不阻塞，並確認兩組輸出均成功讀回。

## 收據與復原

| 欄位 | 紀錄 |
| --- | --- |
| 版本與環境 | Issue、執行 SHA、OS／檔案系統、模式、兩個程序代號與隔離範圍 |
| 時序與計數 | 已驗證的 Queue 轉換、LLM 請求、Worker ACK、sink ACK、完成／略過／未確認及獨立讀回 |
| 異常與收尾 | 第一個固定錯誤碼、證據位置、是否保留 HOLD、重啟結果及清理範圍 |
| 驗收 | 案例、PASS／FAIL／待驗證、操作員紀錄及去識別證據連結 |

遇到不確定的 HTTP 或 Bulk ACK 時先保存 Queue、Meter 和 owner 證據，再核對端點與每個必要寫回目標。僅在確認 owner 已安全釋放並完成既有復原審查後，才安排重播。待確認的列保持未完成。原始日誌留在操作端，將去識別的收據登錄至 [#562](https://github.com/hun186/GenerativeLanguageModel/issues/562)、[#570](https://github.com/hun186/GenerativeLanguageModel/issues/570) 或 [#569](https://github.com/hun186/GenerativeLanguageModel/issues/569)。

[#560](https://github.com/hun186/GenerativeLanguageModel/pull/560) 維持 HOLD（`ed6c15fa`），[#536](https://github.com/hun186/GenerativeLanguageModel/pull/536) 固定在 `eda3d730`。本手冊不授權部署、正式寫回或解除 HOLD。
