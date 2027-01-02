# Linux 中控臺啟動與診斷

SQL、ES、SQLite、Excel 或 CSV 分析可沿用既有 GLM 主程式命令。一次設定開啟中央模式後，主程式會請求或加入同一 UID、同一 runtime 命名空間的中央服務。完成數仍由既有 sink 寫回確認決定。Windows auto 繼續選擇桌面模式。TXT 與單純 SQL 匯出使用原有入口，目前沒有中央 Registry 的逐列計數。

## 本機設定

在與主程式相同的安裝目錄和 Python 環境執行。先預覽，再核准寫入。

    python -m czjLLM.cli_tools.central_monitor setup local
    python -m czjLLM.cli_tools.central_monitor setup local --apply
    python -m czjLLM.czjLLM_TextProcessing --config <既有工作設定>

預設 listener 為本機 127.0.0.1:9010。可用 --port 選擇已查核的埠。設定工具只寫入該安裝目錄的私有 .glm-central.env。既有 .env、.env.<環境>、.env.local 和程序環境有較高優先序。若已有 GLM_UI_MODE=central，照原方式啟動即可，doctor 會顯示生效來源。停用一次性設定用 setup off --apply。較高優先序的設定須在原來源調整。

## LAN 與 Docker

LAN 設定要由操作員明確選擇 HTTPS。Native Linux 可指定一個已核准的本機內網 IPv4。也可用 --host auto，只有在目前命名空間能確定唯一內網 IPv4 時才通過。多介面或既有部署身分檔時，請使用明確位址或沿用已審核的 LAN 設定。

    python -m czjLLM.cli_tools.central_monitor setup lan --topology native --host auto

Docker bridge 須區分外部使用的主機身分與容器實際綁定。可用 --host 或由管理員提供的 --host-file 指定身分，以 --bind 明確指定容器端位址，再用 --confirm-port-mapping 確認已有核准的映射。設定工具沿用既有映射。先用同一組參數預覽，再加 --apply。原有 LAN HTTPS、mTLS、CA 與 Docker 設定方式見 [LAN 手冊](web_monitor_central_lan_https.md) 及 [mTLS 手冊](web_monitor_central_manual_mtls.md)。歷史儲存仍預設關閉。

## 狀態與復原

    python -m czjLLM.cli_tools.central_monitor status
    python -m czjLLM.cli_tools.central_monitor doctor
    python -m czjLLM.cli_tools.central_monitor doctor --json --redact-address
    ss -ltn

status 讀取設定與 Registry 回報，doctor 另驗證本機 HTTP 或 LAN 憑證及 HTTPS 回應。已知 run ID 可加 --run-id 查詢該 run 的 Registry 狀態。模式、設定來源、註冊與 listener 是各自的證據。埠已占用時先用 ss -ltn 查核。設定不符時核對相同 UID、工作環境和所有程序的設定。PKI 問題檢查既有 CA 和實際廣告位址。請保留現有服務，待操作員決定是否安排停機。診斷遇到舊服務不支援 listener 回報時，也會明確顯示未確認。

本機 probe 通過後，啟動通知與 doctor 才顯示基礎網址。到同 UID 的私人終端執行以下命令取得私密連結，避免把輸出寫入共享日誌或 CI。Windows 可用 Test-NetConnection <主機位址> -Port <連線埠> 檢查實際連線，再用瀏覽器核對 CA 信任。實機驗收另做此步驟。

    python -m czjLLM.job_manager.central_dashboard "/tmp/glm-central-$(id -u)" --link

若啟動輸出不可用、stderr 已滿，或任務已迅速收尾，用獨立的 doctor 查核。現場 ES 註冊與 Windows／LAN 操作員驗收仍待 #523 及既有實機流程。
