# 舊版多階段 Workflow 驗收

GitHub [#562](https://github.com/hun186/GenerativeLanguageModel/issues/562) 的合成資料重現確認，舊流程把同一列各階段的切片送到同一個 Worker Success 路徑。分類先發布 `Success/0.txt` 後，抽取呼叫已收到 LLM 回應，卻在發布時遭遇 `FileExistsError`。Worker 報 `WORKER_PERSIST_EXCEPTION`，抽取切片仍待處理。基線仍可產生空抽取欄位的 manifest，並把失敗列計入完成進度。

- 從 GitHub `main` 的 `3b4e68ef4268f7fd804c6367c46e19caa41d6f44` 經正式 CLI 重現 SQLite 的錯誤。兩列分類成功，抽取發布失敗，完成條到 2/2，寫回重查判定未完成。
- 以實際 Worker、localhost SDK 和同一切片目的路徑驗證歷史邊界。 `310975868cd00eb4b735a0d9a53a6f09a82703db` 的兩個階段均回報成功，後一次寫入取代前一個結果。緊接的 `9af997458bb8267735a4cd1fe793263eb0a8d2b0` 保留第一個 Success，第二個 Worker 回報失敗並保留待處理檔。這組驗證定位合成碰撞的變更邊界。現場的版本和原始 traceback 仍待核對。
- 修正後，每個階段使用自己的 TODO、RUNNING、Success 與切片憑證，只有完整階段輸出才會交付 manifest 和最終結果。明確多階段的 SDK 切片批次使用執行緒，避免在已啟動其他執行緒的 Producer 中 fork。路由重跑按可重播的路由不匹配次序切換結果空間。先前的 Worker 重試不改變這個次序。驗證既有輸出時也核對 Worker 實際使用的任務，包含適用的回應處理。相同文件工作區重啟後，可重新驗證先前已成功的階段。在新一輪 ES、SQLite 或 Table 批次中，已確認寫回的列由正常 pending 檢查跳過，失敗列由新一輪排程補處理。
- SQL 只有在該列必要寫入已 commit 時計入完成。Excel 在替換完整暫存活頁簿後才計入。ES 等待該列全部 action 的 ACK。完成、失敗與略過另列，失敗列的階段證據留在工作區。

## 離線驗證

使用 `requirements-e2e.txt` 的 Python 3.10 或 3.11 環境執行。

```text
python -m pytest -q tests/e2e/test_legacy_multistage_workflow_e2e.py -m e2e
```

離線測試在載入模組時停用預設模型清單的探測。實際 Workflow 請求送往執行器本機的 OpenAI 相容 HTTP fixture。ES 連接記憶體 fixture，SQLite 與 Excel 使用暫存資料。測試核對進入 RUNNING、階段輸入、請求次數、模型覆寫、階段合併、寫回計數、獨立讀回和資源釋放。Windows Hosted CI 執行同一測試檔，Linux Hosted CI 在整套離線 E2E 中執行。

## 最小實機驗收

共用環境準備、異常復原與收據欄位見[統一實機驗收手冊](glm_physical_acceptance.md)。

1. 由操作員核對候選 SHA 和舊 PoC YAML 使用的來源模式、階段選擇器與已授權模型。複製 YAML，將來源、目的地、工作區和日誌指向隔離環境。選取能覆蓋該 YAML 兩個路由的 1–3 筆去識別資料，使用已授權的本機或內部模型。
2. 從平時使用的入口執行一次。核對各必要階段的輸入和輸出、manifest 的切片數、最終完成分子，以及另一個 SQLite 連線、Excel 讀取程序或 ES 讀取客戶端所見的各欄位。若現場主要用 Windows Desktop GUI，同時比對 GUI 與 CLI 的完成列數。
3. 保存候選 SHA、來源模式、OS／檔案系統、配置形狀、完成數和獨立讀回數。若仍能重現錯誤，保留去識別化的第一個錯誤碼、例外類型和最短相關堆疊。原文、私有路徑、完整 YAML 和憑證留在操作環境。

[#560](https://github.com/hun186/GenerativeLanguageModel/pull/560) 保持 HOLD，固定候選 [#536](https://github.com/hun186/GenerativeLanguageModel/pull/536) 保持 `eda3d730`。
