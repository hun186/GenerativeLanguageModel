# #313 離線品質帳本與 H100 驗收清單

v5 一次性 SQLite 帳本沿用既有修復額度、失敗收據、寫回保留與成功收據。建立 v5 時明確提供獨立的測試授權金鑰。舊 v1–v4 檔案保持原格式。帳本、測試授權與診斷均獨立於正式派工。

## 離線操作

1. 使用私有本地目錄建立全新的 v5 fixture。呼叫 `DisposableQualityLedger` 並明確啟用 `receipt_history`、`accepted_receipt_history`、`send_reservation_history`、`manual_reset_audit`。只在新建時提供 `reset_authority_key`。由可信本地呼叫端保管獨立的帳本金鑰與授權金鑰。
2. 呼叫 `inspect_status(identity)` 查看精確範圍的階段、修訂、已失敗修復次數、解除世代與保留狀態。`UNASSESSED` 代表指定範圍沒有本地狀態。初次品質失敗仍為零，只有已完成且明確遭拒絕的修復才扣除額度。
3. 只有 `NEEDS_REVIEW` 能以 `manual_reset_target(identity)` 取得授權範圍。測試授權方在核對範圍後使用 `ManualResetApproval.issue` 簽發，填入獨立 UUIDv4 操作 ID、經授權方識別的 UUIDv4 操作者代號及固定原因代碼。
4. 在測試帳本提交 `transition(identity, operation="manual_reset", expected_revision=…, approval=…, authority_key=…)`。狀態轉為 `READY`、失敗數歸零、修訂及解除世代各增一，最後失敗碼保留。這一步只改本地帳本。未結算或已有寫回保留的嘗試仍需原本的查證流程。
5. 呼叫失敗或程序中斷時，用原操作 ID 執行 `read_manual_reset_audit(identity, action_id=…)`，並對照目前修訂。已提交收據保留於歷史；重新提交舊授權或以舊操作 ID 簽發另一筆操作會拒絕。復原尚未提交的 SQLite rollback journal 由私有帳本原有寫入端執行。唯讀工具遇到熱 journal、忙碌或驗證失敗時回報不可用。

## 唯讀診斷與 GUI

使用私有工具以 stdin 傳入單一 JSON。欄位為 `secret_hex`、`identity`（`source_document_id`、`output_col`、`verified_pipeline_sha256`、`quality_rule_version`）。需要檢查特定寫回嘗試時，加入 `attempt`（`attempt_id`、`claim_revision`）。保護輸入與帳本存取權限，勿將請求或金鑰上傳為驗收附件。

```sh
python -m czjLLM.cli_tools.quality_retry_status /path/to/private/fixture.db --schema 5 < /path/to/private/query.json
```

加入 `--gui` 可用 Tk 開啟該次唯讀快照。GUI 提供狀態查詢，解除功能透過離線授權與交易 API 測試。在正式桌面程式接線前，需要登入身分、角色判定、確認畫面、過期修訂處理、已提交收據查回以及現場 ACL 驗收。中央 Web #536 依既有發布閘門維持固定候選。

診斷以 SQLite `mode=ro` 和 `query_only` 查詢，可指定 v4 或 v5。輸出 JSON 或 Tk 欄位只有狀態、計數、修訂及已驗證的本地分類。退出碼 2 表示資料不可用。寫回保留缺席仍無法判定 ES 是否收到請求，`LOCAL_ACCEPTED_RECEIPT` 只表明本地收據已提交。

## H100 實機驗收待辦

| 階段 | 要留存的證據 | 條件 |
| --- | --- | --- |
| 前置 | 已核准的候選 SHA、私有有效 YAML／Output Profile／rule version、H100 型號與 driver（`nvidia-smi --query-gpu=name,driver_version --format=csv,noheader`）、模型版本、SQLite 版本與本地儲存型態 | #293 確認，正式旗標保持停用 |
| 唯讀影響估算 | `news_test` 既有合格／Unknown／明確失敗／無法判定的分類與分母、完整性、來源索引 UUID 與 scope 變動的檢查結果 | 核准的唯讀帳號與查詢窗口，留存去識別化結果 |
| 實際首次抽取與修復 | 以實機執行指定測試索引與模型，保存 0→1→2、Unknown 通過、無效時間、併發與重複 recheck、pipeline/rule 變更、force 路徑、GPU busy／ES 429／timeout 不扣額度的紀錄 | 單獨核准的隔離寫入與硬體額度 |
| 寫回及中斷 | 原嘗試的 CAS revision、寫回前保留、ES ACK 及獨立 GET 讀回；程序中斷與重啟後核對佔用、額度、收據和無重送 | 核准隔離資料、真實 ES 路由／TLS／來源綁定及可靠收據 |
| 人工審查與解除 | 授權／拒絕、雙人競爭、跨範圍／跨帳本／歷史操作重播、稽核留存、稽核提交後 ACK 遺失與原操作查回 | 真實身份與角色、金鑰生命週期、ACL、稽核與備份保留已核准 |
| 儲存與回復 | 本地持久性及備份還原 drill、回滾與刪除偵測、跨主機一致性或單主機部署限制、實機桌面操作 | 各目標平台個別驗收，含 Windows NTFS 權限 |
| 發布 | 對所有實機證據另行簽核，獨立審查、啟用授權、明確回退與觀測窗口 | 現有發布限制持續生效 |

離線測試證據適用於本地 SQLite、模擬模型及模擬 ES。私有有效配置、實際營運角色、外部寫回、實機可靠性與發布各自保留驗收紀錄。
