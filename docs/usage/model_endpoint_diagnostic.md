# GLM 模型端點診斷（#558）

在執行 GLM 的內網主機上開啟專案終端機。從私有設定核對實際 `base_url`（含原有 API 路由前綴，例如 `/v1`）及供應商 `model_name`（含標籤）。以下的值請手動替換。帶認證的同一個端點，加上 `--ask-key` 後在終端機提示中輸入 Bearer key。

```sh
python -m czjLLM.cli_tools.model_endpoint_diagnostic --base-url "<GLM_BASE_URL>" --model "<MODEL_A>"
```

第一條指令只查 `GET <base_url>/models`。確認模型端點允許合成推論且空閒後，才用 `--chat` 執行下一條指令。它會多送一次 `POST <base_url>/chat/completions`，只包含固定的 `ping`，最多要求一個輸出 token。冷啟動可能載入模型，請使用核准的內網端點。

```sh
python -m czjLLM.cli_tools.model_endpoint_diagnostic --base-url "<GLM_BASE_URL>" --model "<MODEL_A>" --chat --timeout 60
python -m czjLLM.cli_tools.model_endpoint_diagnostic --base-url "<GLM_BASE_URL>" --model "<MODEL_B>" --chat --timeout 60
```

| 觀測 | 判讀 |
| --- | --- |
| `catalog_readable`、`listed=true`、`completion_probe: not_run` | 清單可查，列有模型，推論未驗證。這是正常的冷模型派工候選狀態。 |
| `completion_validated` | 該模型的一次合成請求取得 2xx 及可解析的 chat completion。 |
| `model_not_found` | 端點對當前模型和權限回報模型不存在。向供應商或代理核對模型標籤及可見範圍。 |
| `route_or_resource_not_found`（404） | 回應缺少足以辨識模型不存在的訊號。核對 API 前綴、代理是否轉送 POST，以及後端存取紀錄。 |
| `authentication_required`（401）、`permission_denied`（403）、`rate_limited`（429） | 分別查核憑證、權限及限流。 |
| `model_loading`、`timeout`、`service_error` | 僅在供應商明示時判為模型載入。逾時、其他 5xx 或連線失敗各保留獨立原因。 |

開啟 GLM 前，可在該次終端機設定 `CZJLLM_MODEL_ENDPOINT_DIAGNOSTICS=1`。PowerShell 使用 `$env:CZJLLM_MODEL_ENDPOINT_DIAGNOSTICS = '1'`，POSIX shell 使用 `export CZJLLM_MODEL_ENDPOINT_DIAGNOSTICS=1`。這會顯示既有啟動探測的安全摘要，不增加請求。正式推論另以 `phase=inference` 記錄，HTTP 狀態無法觀測時為 `null`。可保存階段、模型、端點 origin、狀態碼及原因。完整 URL、金鑰、請求內容與供應商原文留在各自受控的一端。

如遇任務停滯，先在同一次 Run 核對 Windows GUI 的文件列與 Worker 派工／實際呼叫，再到該 Run 的終端機比對正式推論紀錄。可用下列唯讀指令確認 Queue、租約及 Audit 狀態。

```sh
python scripts/diagnose_llm_dispatch_idle.py --logs-dir "<本次 GLM Log 目錄>" --human
```

若 A 的推論有正式紀錄，B 的探測 404 應獨立列記。要確認 404 是否影響該任務，須取得同一時間窗、同一 Run、同一模型與路由的 Worker／代理紀錄，並比對當次派工結果。若手動請求與 Worker 行為不同，先逐一比對完整路由、認證方式與模型 ID，再查看代理和供應商的狀態。#558 的歷史內網 404 與任務停滯目前仍待這項核對。
