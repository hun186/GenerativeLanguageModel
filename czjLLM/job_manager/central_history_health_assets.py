"""Manual, authenticated history health panel; no persistent credentials."""
_PANEL = """<section id="history-health-panel" aria-label="歷史儲存健康狀態" hidden>
<h2>歷史儲存健康狀態</h2><button id="history-health-refresh" type="button">查詢儲存狀態</button>
<p id="history-health-status" role="status">尚未查詢</p><div id="history-health-data"></div>
<p class="note">僅本次中央服務生命週期的觀測，非所有歷史紀錄。入列不等於保存；保存回應非獨立資料庫讀回證明。兩組計數可能因進行中工作而不同步。</p></section>"""
_STYLE = "#history-health-panel{border-top:1px solid GrayText;margin-top:24px;padding-top:12px}#history-health-data dl{display:grid;grid-template-columns:minmax(120px,1fr) 2fr;gap:8px}#history-health-data dd{margin:0}"
_SCRIPT = r'''
const healthPanel=document.getElementById("history-health-panel"),healthStatus=document.getElementById("history-health-status"),healthData=document.getElementById("history-health-data"),healthButton=document.getElementById("history-health-refresh");
let healthEpoch=0,healthController=null;
function resetHistoryHealth(){
 healthEpoch++;if(healthController)healthController.abort();healthController=null;
 healthData.replaceChildren();healthStatus.textContent="尚未查詢";healthPanel.hidden=true;healthButton.disabled=false;
}
function revealHistoryHealth(){healthPanel.hidden=false;}
async function queryHistoryHealth(){
 if(healthPanel.hidden||!/^[A-Za-z0-9_-]{43}$/.test(key))return;
 const epoch=++healthEpoch;
 if(healthController)healthController.abort();
 const controller=new AbortController();healthController=controller;
 const current=()=>epoch===healthEpoch&&!healthPanel.hidden;
 healthData.replaceChildren();healthStatus.textContent="查詢中…";healthButton.disabled=true;
 const timer=setTimeout(()=>controller.abort(),5000);
 try{
  const res=await fetch("/api/history-health",{headers:{Authorization:"Bearer "+key},cache:"no-store",credentials:"omit",signal:controller.signal});
  if(!current())return;
  if(res.status===401||res.status===403){clear("歷史儲存授權失效；資料已清除。");return;}
  if(!res.ok)throw Error("unavailable");
  const d=await res.json();if(!current())return;
  if(d.schema!==1||d.scope!=="current_service_generation"||d.independent_readback_verified!==false)throw Error("invalid health");
  const states={accepting:"可承接歷史寫入（非磁碟健康檢查）",refusals_observed:"本服務曾發生拒絕或容量限制",halted_uncertain:"寫入結果不確定，已停止承接",closing:"正在關閉",unsupported_version:"資料庫版本不支援",session_unavailable:"無法取得歷史工作者",unavailable:"歷史儲存初始化／檢查未通過"};
  if(!Object.prototype.hasOwnProperty.call(states,d.status))throw Error("invalid state");
  const fields=node("dl"),fmt=v=>Number.isSafeInteger(v)&&v>=0?v.toLocaleString():"未知";
  const add=(label,v)=>fields.append(node("dt",label),node("dd",fmt(v)));
  const a=d.admission,w=d.writer,r=w&&w.results;
  add("已觀察終止通知",a&&a.terminal_accepted);add("缺少統計紀錄",a&&a.missing_metrics);
  add("成功入列",a&&a.admission.queued);
  for(const [k,label] of [["busy","忙碌拒絕"],["closed","關閉拒絕"],["queue_full","佇列滿"],["submission_limit","提交次數上限"],["invalid_request","無效提交"],["batch_too_large","批次過大"],["unavailable","入列不可用"]])add(label,a&&a.admission[k]);
  add("待處理批次",w&&w.queued);add("處理中批次",w&&w.in_flight);
  for(const [k,label] of [["accepted","已回報保存成功批次"],["duplicate","重複批次"],["storage_budget_exceeded","磁碟空間門檻拒絕"],["capacity_exceeded","容量拒絕"],["identity_conflict","身分衝突"],["invalid_request","無效保存請求"],["unsupported_version","版本拒絕"],["uncertain","結果不確定"],["discarded","未執行即捨棄"]])add(label,r&&r[k]);
  const q=w&&w.query;
  if(q){
   fields.append(node("dt","查詢觀測範圍"),node("dd","本服務世代 API 呼叫次數，非使用者查詢成功率"));
   for(const [k,label] of [["scheduled","排入新查詢"],["same_cursor_pending","相同頁面等待"],["other_cursor_busy","不同頁面忙碌"],["write_priority","寫入優先"],["rate_limited","查詢頻率限制"],["lock_contention","短暫鎖競爭"],["cache_hit","快取命中"],["cache_unavailable","快取不可用"],["closed","已關閉"],["invalid_request","無效查詢"]])add(label,q.request_reasons[k]);
   for(const [k,label] of [["ready","實際讀取就緒"],["unavailable","實際讀取不可用"],["invalidated","讀取結果已失效"]])add(label,q.read_results[k]);
   add("單一計數飽和上限",q.counter_limit);
  }
  healthData.replaceChildren(fields);healthStatus.textContent=states[d.status];
 }catch(_){if(current())healthStatus.textContent="儲存狀態未知，請手動重試。";}
 finally{clearTimeout(timer);if(current()){healthController=null;healthButton.disabled=false;}}
}
healthButton.addEventListener("click",queryHistoryHealth);
'''


def history_health_assets(html,css,js):
    return (html.replace("</main>",_PANEL+"</main>",1),css+_STYLE,
            js.replace("function clear(message){",_SCRIPT+"\nfunction clear(message){\n resetHistoryHealth();",1)
              .replace("function render(data){","function render(data){\n revealHistoryHealth();",1)
              .replace("resetHistoryPanel();return;","resetHistoryPanel();resetHistoryHealth();return;",1))
