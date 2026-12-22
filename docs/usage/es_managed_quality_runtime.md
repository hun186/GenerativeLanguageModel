# GLM ES 品質管理與實機驗收

## 範圍與啟用條件

GLM 預設維持原 ES 選取、派工和批次寫回方式。品質管理候選使用正常 ES 入口、Producer、Queue、Worker、Consumer 和 Row Merger。受管列使用單次樂觀寫回及獨立即時讀回。在現行發布限制下，只在隔離驗收環境使用下列設定。

首階段支援同一個具體索引、`_id`、單一輸出、內建 `multidim_event`、既有 mapping 及直接合併結果。需要 ES 7 SDK、驗證憑證與主機名的單一 HTTPS 端點、非路由索引與 `rerun.execution_fingerprint: auto`。受管模式在來源連線與獨立寫回連線都驗證 hostname，來源設定若要求例外，會在連線前拒絕。多階段、語意切片合併、flatten、多欄寫回及重置輸出與此模式互斥。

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

## H100 隔離驗收

### 沿用已完成的實機唯讀證據

2026-12-21～22 操作員檢查了 5 種 Mapping 日期格式、42 種葉欄位型別與 7 個 nested path，回報零問題。 `news_test` 總數 44,796，nested MultiDim 候選 33,457。抽樣 150/150 通過，含 7 筆合法 Unknown。149 筆有事件文件共 305 個 block-local ID，均有非空 evidence 引用。該次用指定 CA 確認 IP SAN 不符，使用的 hostname 例外僅限診斷，因此嚴格 TLS 仍待驗收。樣本也無法確認全索引品質、來源忠實度或實際 rerun 範圍。私有 YAML 與連線設定的靜態檢查確認有 Event-first validator 和舊式 rerun 設定，有效執行政策待查。[#313 實機紀錄](https://github.com/hun186/GenerativeLanguageModel/issues/313#issuecomment-7932148662)

### 操作員入口

管理員先準備獨立 ES 7 叢集、自己的 `czjllm-e2e-*` 具體索引與合成資料、既有映射、經核准的自有 H100 模型 HTTPS 端點、兩張 CA 憑證，以及受限目錄內的帳本金鑰。將實際可驗證的主機名、叢集 UUID、索引 UUID 與本次候選完整 SHA 寫入一份外部 JSON。帳密由既有私有環境注入 `GLM_H100_ES_READ_USER`／`GLM_H100_ES_READ_PASSWORD`，需要模型認證時使用 `GLM_H100_MODEL_BEARER`。唯讀帳號需能讀取 ES 版本、叢集 UUID 和該隔離索引的設定。

```json
{
  "revision": "<候選完整 SHA>",
  "es_url": "https://<隔離 ES 憑證主機名>:9200",
  "es_index": "czjllm-e2e-quality",
  "es_cluster_uuid": "<已核對的隔離叢集 UUID>",
  "es_index_uuid": "<已核對的隔離索引 UUID>",
  "es_ca_file": "es-ca.pem",
  "model_url": "https://<H100 憑證主機名>/v1",
  "model_name": "<供應商模型 ID>",
  "model_ca_file": "h100-ca.pem",
  "ledger_file": "private/managed.db",
  "key_file": "private/ledger.key"
}
```

在 H100 主機的乾淨候選 checkout，首次只需執行以下一條。路徑以 JSON 所在目錄為基準。只有空閒且核准做合成推論的 H100 端點才使用 `--chat`，會送一個固定 ping，最多要求一個輸出 token。移除 `--chat` 即只查模型清單。重新檢查帳本時省略 `--prepare-ledger`。既存帳本拒絕重新建立。

```sh
python -m czjLLM.cli_tools.quality_h100_acceptance "<隔離設定.json>" --prepare-ledger --chat
```

保留輸出的 JSON。 `preflight_pass` 表示候選版本、H100 本機 inventory、嚴格 HTTPS、隔離 ES 身分、模型觀測與本地帳本符合本次檢查。工具只向 ES 發送 GET，並帶著明確 CA 驗證鏈與 hostname。JSON 會持續標示 ES 寫回 ACK、實際 GPU 與模型端點的對應未驗證，正式人工解除阻擋。

### 另行核准的隔離寫回

實際寫回驗收另用一個只能寫到該測試索引的帳號，核對來源／目的地均為上述具體索引、同一 H100 模型、CA、`es_verify_certs: true` 與 `es_ssl_assert_hostname: null`。檢查有效 `quality_retry`、`execution_fingerprint` 和 #293 規則後，用原有 GLM ES 入口載入一份已準備的隔離 YAML。僅在這個驗收程序設定 `GLM_ES_MANAGED_QUALITY=1`。可從桌面品質面板查看次數及稽核，或重跑同一操作員入口取得帳本摘要。

| 觀測 | 保留的實機證據 |
| --- | --- |
| 首次抽取、修復、合法 Unknown | 首次拒絕用 0 次、後續兩次有效品質拒絕才進入待審查，合法 Unknown 仍完成。429／逾時另行歸類。 |
| 受管寫回、失聯重啟 | 同次工作的保留、ES ACK、同版本即時讀回；丟失 ACK 後重啟及切換 Pipeline 仍阻擋重送。要求兩個 Producer 的競爭紀錄及本地磁碟／ACL 查證。 |
| 現場與發布 | 確認模型實際在 H100 執行、Windows 桌面操作、儲存復原、正式身分及解除授權。正式環境啟用、正式寫入與發布各自仍需核准。中央 Web #536 維持固定候選。 |

[既有 v5 離線操作與驗收證據](quality_retry_offline_operator.md)
