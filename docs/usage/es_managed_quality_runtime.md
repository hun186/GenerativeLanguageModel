# GLM ES 品質管理與實機驗收

## 範圍與啟用條件

GLM 預設維持原 ES 選取、派工和批次寫回方式。品質管理候選使用正常 ES 入口、Producer、Queue、Worker、Consumer 和 Row Merger。受管列使用單次樂觀寫回及獨立即時讀回。在現行發布限制下，只在隔離驗收環境使用下列設定。

首階段支援同一個具體索引、`_id`、單一輸出、內建 `multidim_event`、既有 mapping 及直接合併結果。需要 ES 7 SDK、驗證憑證與主機名的單一 HTTPS 端點、非路由索引與 `rerun.execution_fingerprint: auto`。多階段、語意切片合併、flatten、多欄寫回及重置輸出與此模式互斥。啟動檢查失敗時會停止受管作業。

同一 Elasticsearch 目的地只使用一個經核准、同機私有本地 SQLite 帳本。請先在已建立的私有目錄準備 32-byte 金鑰的十六進位檔，再明確新建帳本。v5 fixture 可保留原狀，受管帳本在 v5 資料結構上附加目的地寫回保留及稽核表。現有檔案不會隱式轉換。

```sh
python -m czjLLM.cli_tools.quality_runtime_ledger private/managed.db --key-file private/ledger.key --provision
```

受管模式同時讀取程序環境 `GLM_ES_MANAGED_QUALITY=1` 及 ES 設定的 `quality_retry`。以下維持未啟用，並保留同一本帳本的降級檢查。

```yaml
quality_retry:
  enabled: false
  ledger_file: private/managed.db
  key_file: private/ledger.key
rerun:
  enable: true
  execution_fingerprint: auto
```

## 行為與回復

- 初次抽取可產生品質失敗，但使用零次修復額度。後續發現仍為 pending 時，兩次具有完整 Worker、合併與驗證證據的失敗才消耗額度並進入 `NEEDS_REVIEW`。舊的服務端連線、HTTP 重試及合法 Unknown 日期沿用原語意。未取得完整品質判定時，程序會區分受管作業未結算與寫回保留。
- 輸入、有效執行指紋、`pipeline_hash` 或版本化品質規則改變會建立獨立額度。寫回保留綁定具體叢集、索引、文件和輸出欄位，會跨上述版本有效。既有 ES 判定明確標記的 `force_since` 可執行一次同目的地同時間條件的額外強制工作。額度與原審查歷史保留，寫回保留仍優先。
- 寫回前 SQLite 先提交保留，再使用獨立 TLS 連線執行一次更新，要求 ES ACK、完全成功的 shards、同版本即時 GET 以及輸入與寫入欄位逐一相符。任何不確定結果保留 `WRITE_UNCERTAIN`。同一帳本在重啟後持續阻擋。程序退出時的 `ACTIVE` 則代表工作未結算，保留原資料供查證。
- 桌面 Processing Quality 區域提供異常計數、匿名識別碼／原因搜尋、狀態篩選、剩餘次數與最近稽核。正式身份來源、群組角色及伺服器確認與稽核的整合尚須驗收，人工解除按鈕目前顯示為停用。
- 降級前先停止所有寫入程序，保留帳本和檔案，再檢查 `NEEDS_REVIEW`、`ACTIVE` 及 `WRITE_UNCERTAIN`。使用上例保留帳本設定並改為 `enabled: false` 時，有任一待查證狀態即停止啟動舊路徑。移除設定或回退到舊版之前，須先完成受管記錄查證及外部作業協調。保留狀態需現場以授權的獨立 ES 讀回處理，勿以重建、替換或還原舊帳本解套。

診斷命令使用唯讀 SQLite。列表顯示至多 2,000 筆，計數仍涵蓋整個帳本。傳入匿名識別碼可從完整持久化歷史分頁查詢。

```sh
python -m czjLLM.cli_tools.quality_runtime_ledger private/managed.db --key-file private/ledger.key
python -m czjLLM.cli_tools.quality_runtime_ledger private/managed.db --key-file private/ledger.key --history DESTINATION
```

## H100 與正式驗收待辦

| 項目 | 驗收證據 |
| --- | --- |
| 前置與唯讀影響 | 鎖定候選 SHA、#293、有效私有設定、TLS hostname、端點所屬叢集、索引 UUID、映射、ES SDK、驅動與模型版本。唯讀估算 `news_test` 的合格、Unknown、明確失敗與無法判定分母。 |
| H100 隔離測試 | 在另行核准的隔離索引執行首次抽取、重跑額度 0→1→2、合法 Unknown、低階 429／逾時、強制條件及 Pipeline 版本變更。保存佇列、ACK、即時讀回及負載數據。 |
| 中斷、併發與儲存 | H100 上兩個同機 Producer 競爭、程序終止前後的持久化保留、重啟後拒絕重送、SQLite 備份還原演練、實體檔案 ACL 及防回滾流程。多主機儲存單獨驗收。 |
| 正式身份與桌面 | 決定可信身分提供者、角色及解除核准流程。確認操作員拒絕、過期修訂、真實身份稽核與 Windows 桌面可用性，再評估解除接線。 |
| 發布 | 明確核准啟用與切回。中央 Web #536 適用既有固定候選與其發布閘門。 |

[既有 v5 離線操作與驗收證據](quality_retry_offline_operator.md)
