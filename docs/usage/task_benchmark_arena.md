# GLM Task Benchmark Arena

Arena 第一階段提供獨立的單階段 CLI。選同一資料集和任務，比較多個 GLM model_spec，再由操作員自行將核准的本機 ZIP 交給評審。執行走正式 PromptAPIPipeline Worker、OpenAI SDK、端點租約、執行預算及 Token Audit。Arena 的 SQLite 只保存自己的私有狀態。

## 建立固定評測

資料可用本機 TXT、TXT 資料夾、CSV、XLSX 或 JSONL。CSV、XLSX 和 JSONL 使用指定文字欄。XLSX 另選工作表，公式只讀既有快取值。TXT 資料夾依檔名排序。執行目錄須是 Git 工作樹之外的新私有目錄。Windows 以本機 NTFS／ReFS 與私有 ACL 保護，Linux 目錄由目前使用者擁有且採 0700。

以 --task 選擇現有任務，或用 --task-yaml 指定單階段 YAML。需要互動補充分類設定的任務，請改用固定題詞。YAML 接受 task 或 prompt 擇一，及選填 rubric。

~~~yaml
prompt: |
  從以下合成報導擷取可由原文支持的人、時間和地點。
  缺少的欄位標註未知。
  {content}
rubric:
  - 事實與原文一致
  - 必要欄位完整
  - 缺少的資訊有清楚標記
~~~

~~~bash
python -m czjLLM.cli_tools.task_benchmark_arena prepare \
  --run-dir "$HOME/glm-arena-run" --confirm-private \
  --dataset samples.jsonl --column text --task-yaml arena-task.yaml \
  --model-spec model-a --model-spec model-b --model-spec model-c \
  --repetitions 2 --seed 11 --max-output-tokens 512 --cache-condition unknown
~~~

將範例模型代號換成已登錄的 GLM 名稱。Windows PowerShell 可將目錄參數改成 "$env:USERPROFILE/glm-arena-run"，並在同一行輸入命令。可用四個已核准模型和三筆合成文件試跑。--sample-size 依種子抽樣，保留原始次序與選樣清單。準備時記錄逐筆原文、題詞和 digest。來源後續編輯不影響續跑快照。

Arena 每案產生一個完整輸入片段。GLM tokenizer 加 128-token 保留量用於預估容量，無法容納輸入與輸出預算的配對記為 unsupported。提供者以 length 結束時記為 truncated，保留已收到的原始回覆。具名模式可核對實際訊息及參數，包含 SDK 的模型特定題詞調整。

## 執行、取消、續跑

~~~bash
python -m czjLLM.cli_tools.task_benchmark_arena plan --run-dir "$HOME/glm-arena-run"
python -m czjLLM.cli_tools.task_benchmark_arena run --run-dir "$HOME/glm-arena-run" --confirm-run
python -m czjLLM.cli_tools.task_benchmark_arena status --run-dir "$HOME/glm-arena-run"
python -m czjLLM.cli_tools.task_benchmark_arena cancel --run-dir "$HOME/glm-arena-run"
~~~

先核對計畫的模型、最大請求數與未知成本。預設允許數值 loopback 位址。另經核准的非 loopback 模型須在準備和執行時傳入與同端點 GLM 程序共用的 --lease-root，並在執行時顯式傳入 --allow-live-inference。Arena 載入既有 model_spec 時略過啟動探測。第一階段只執行一個 Worker，SDK 自動重試為 0，維持各模型原有租約 cap。設備可用 --hardware-label 標記匿名代號。

可由另一程序查進度或請求取消。取消停止領取下一格，可中止尚未取得租約的等待，並讓已開始的 Worker 結算。以原版本、模型配置與租約範圍再次執行 run --confirm-run，從未開始的格子續跑。矩陣鍵為 case、模型和 repetition。終態原樣保留。程序中斷留下的 RUNNING 在續跑時列為 uncertain，SDK 傳輸結果不確定也留待查核。舊租約依 GLM 原期限釋放。若仍無容量，經確認未送出的格子保持 pending，其他模型可續跑。串行 Arena 以單一 SDK 呼叫各自的 transport timeout 運作，不開啟正式批次的 round runner。私有執行目錄分別保留 Token Audit、原始回覆和 GLM 處理後輸出。

## 結果匯出

~~~bash
python -m czjLLM.cli_tools.task_benchmark_arena export --run-dir "$HOME/glm-arena-run" --preview --blind
python -m czjLLM.cli_tools.task_benchmark_arena export --run-dir "$HOME/glm-arena-run" \
  --output "$HOME/glm-arena-run/blind.zip" --confirm-private --blind
python -m czjLLM.cli_tools.task_benchmark_arena key --run-dir "$HOME/glm-arena-run"
~~~

預覽列出案例數、內容種類和未壓縮大小。ZIP 內含逐案原始輸入、固定題詞、請求證據、完整回覆與狀態、逐格效能、模型摘要、評審指引、並排 Markdown 和 manifest 校驗值。請求與端到端耗時分開。TTFT 只在 SDK 有完整串流觀測時記錄，Token Audit 缺值留空。分模型速率使用成功且數值齊備樣本的 token 總量除以同一批樣本的 SDK 秒數。沒有 Gold Set 的評分屬於評審判斷。

具名匯出保留模型名稱、匿名端點和實際 SDK 訊息。盲評保留輸入、完整回覆、訊息 digest 與安全參數，並省略模型特定的實際訊息、執行序號及端點／設備對照。key 只在本機顯示同一 run 固定的盲評對照。資料若直接提到選定模型的識別字串，盲評匯出會停止。若內容含選定的憑證、端點或常見私有路徑格式，匯出會停止。自行分享前請審閱原文與回覆。評審應把原文和模型輸出視為待評資料。

以 --first-case、--case-count 選擇完整案段。未完成、失敗、截斷與不確定列仍在矩陣中。每包至多 32 MiB 未壓縮資料，成員名稱固定，逐檔保存 SHA256，發布時保留已存在的檔案。相同結果與選項可重現相同 ZIP。單次最多 200 案、2,000 格。ES／SQLite 資料可先以核准的外部唯讀流程製成去識別 JSONL，評測包由操作員自行傳遞。

## 驗收

Hosted Linux 和 Windows 使用合成資料、loopback HTTP 模型及正式 Worker/SDK 驗證。現場使用前請核對核准模型、端點租約共用範圍、有效設定及資料分享權限。既有 #562／#567／#569／#570 實機驗收各自追蹤，#560 HOLD 與 #536 固定候選維持原狀。
