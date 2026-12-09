# 中央 Web 歷史統計：操作與正式啟用驗收（候選）

本文件是 H5C 操作驗收候選，並不構成 H6 正式啟用授權。既有正常 GLM 工作不得因本文件而中斷。所有工程閘門與工作站驗收完成前，維持歷史功能關閉。

## 1. Linux 工作站設定

使用既有 `.env.local`（先核對環境覆寫優先序），中央 Web 區網模式：

```ini
GLM_UI_MODE=central
GLM_WEB_REMOTE=lan
GLM_WEB_HOST=192.168.1.100
GLM_WEB_PORT=9010
GLM_CENTRAL_HISTORY=off
# 啟用需另行核准：GLM_CENTRAL_HISTORY=on
# 選填：GLM_CENTRAL_HISTORY_DIR=/absolute/private/persistent/history
```

IP 僅示例，必須是服務網路命名空間實際配置的 IPv4。Docker bridge 內外位址不同不得直接套用；依既有 LAN 指南核對 host network 或規劃拓樸，不使用 0.0.0.0 或開放公網。確認持久化目錄與 CA 位置跨容器重建仍可保留、UID 一致、本機可信檔案系統，避免 SMB/NFS。預設歷史位置 ~/.glm-central-history/terminal-history.sqlite3；自訂位置要求既有可信父目錄，系統僅建立缺少的最末層私有目錄。不可與 runtime、checkout 或 PKI 重疊。不手動刪除資料庫或 journal，不任意 chmod 既有不安全目錄。

## 2. 升級與實機驗收順序

1. 核准版本、完整 CI/Review 與實機維護時段；記錄 commit、非秘密設定、Linux/Docker 網路與持久化路徑策略。不要輸出存取碼或私鑰。
2. 等原有任務正常結束及既有 daemon 正常關閉，再使用已核准版本與一致設定啟動。舊版未綁定設定的 reporter 不可寫入 history-on daemon。不強制殺現行服務、不自動降級或切換目錄。
3. 依 LAN 指南執行唯讀診斷，Windows 瀏覽器先透過獨立管道核對 CA fingerprint，再匯入公開 CA（依 IT 政策）；不忽略 TLS 錯誤、不分發私鑰。
4. 兩個 Windows 瀏覽器使用正確 URL 與存取碼，驗證未授權及錯碼拒絕、正確授權後即時監控、手動歷史查詢、健康狀態。由已核准的隔離測試任務比較 live terminal 與讀回；正式 SQL/ES 寫回驗收另列。
5. 在核准正常重啟後，核對 CA 不變、新碼生效、舊碼失效、歷史資料保留、新世代健康計數歸零；若舊服務曾使用不同 socket reuse 策略，可能需等 TCP TIME_WAIT 消退，不強制接管埠。
6. 比較同一 workload 之 history off/on 的 CPU、RSS、磁碟 I/O、IPC 延遲與實際 sink readback。不能用 Hosted 小型 fixture 宣稱 H100 生產效能等同。
7. 若需關閉功能，正常維護時段一致地設定 off，保留資料庫；不自動刪除或遷移。

## 3. 健康狀態及容量

健康面板為本次服務世代計數，不是全庫計數。入列、保存回報、獨立讀回是不同層次。未知不是零；保存不確定停止歷史工作者，先人工核對資料庫而非自動 replay。初始化不可用時仍可顯示 live registry。容量初始界線 4096 rows / 16 MiB main file / advisory 64 MiB free space，另有每世代 admission 上限。沒有自動 retention、eviction、備份或清理授權；journal 空間並非硬性配額。容量用盡不能默認刪舊資料。備份與長期保留政策必須在 H6 另行決策。

## 4. 工程資源證據

隔離 Hosted 比較採 OFF/ON/ON/OFF 順序，每次新服務、16 個相同任務、每個三次 IPC（register/diagnostic/terminal）、相同 .15 秒節奏與 0.75 秒固定 settle；四次相同 live snapshot。採 ready 後至 idle exit 前的 CPU 秒、RSS 取樣值、procfs I/O、IPC nearest-rank P50/P95/max，獨立重開 SQLite 檢查 ON 的全部 16 筆與 audit；OFF 不建立 store。RSS 是取樣最大值，不是 OS 真正 peak；未量測 browser、GPU、實體 LAN、整個 GLM pipeline 或 SQL/ES sink；不制定硬性效能門檻或從小樣本外推正式吞吐。實際數值需以 CI receipt 為準。

參考既有文件：web_monitor_central_lan_https.md、web_monitor_central_operator_acceptance.md、web_monitor_central_history_activation_plan.md。


初次 Hosted 實測證據已保存於 [web_monitor_central_history_resource_evidence.md](web_monitor_central_history_resource_evidence.md)，包括逐輪原始 receipt、計算方法與限制。工作負載固定節奏，不能把耗時差異視為正式推論吞吐損失。正式版本及資源門檻仍待核准。
