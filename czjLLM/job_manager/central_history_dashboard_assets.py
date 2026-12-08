"""Explicit disposable history-panel assets. No embedded task data or credentials."""

_PANEL = """<section id="history-panel" aria-label="歷史統計" hidden>
<h2>歷史任務統計</h2>
<p class="note">僅目前選定頁面，依 Run ID 排序，非時間順序或全部歷史。統計為任務終止前最後有效觀察；未知不等於零，亦非資料庫獨立讀回證明。</p>
<div class="selection"><button id="history-first" type="button">查詢首頁</button><button id="history-reload" type="button" disabled>重新查詢本頁</button><button id="history-next" type="button" disabled>下一頁</button></div>
<p id="history-status" role="status">尚未查詢</p><div id="history-data"></div></section>"""
_STYLE = """#history-panel{border-top:1px solid GrayText;margin-top:24px;padding-top:12px}#history-data dl{display:grid;grid-template-columns:minmax(120px,1fr) 2fr;gap:8px}#history-data dd{margin:0;overflow-wrap:anywhere}"""
_SCRIPT = r'''
const historyPanel=document.getElementById("history-panel"),historyStatus=document.getElementById("history-status"),historyData=document.getElementById("history-data");
const historyFirst=document.getElementById("history-first"),historyReload=document.getElementById("history-reload"),historyNext=document.getElementById("history-next");
let historyEpoch=0,historyController=null,historyCursor=null,historyContinuation=null,historyRequested=false;
function historyControls(busy){
 historyFirst.disabled=busy;
 historyReload.disabled=busy||!historyRequested;
 historyNext.disabled=busy||historyContinuation===null;
}
function resetHistoryPanel(){
 historyEpoch++;
 if(historyController)historyController.abort();
 historyController=null;historyCursor=null;historyContinuation=null;historyRequested=false;
 historyData.replaceChildren();historyStatus.textContent="尚未查詢";historyControls(false);historyPanel.hidden=true;
}
function revealHistoryPanel(){historyPanel.hidden=false;}
const historyID=v=>typeof v==="string"&&/^[0-9a-f]{32}$/.test(v);
const historyNumber=v=>Number.isSafeInteger(v)&&v>=0?v.toLocaleString():"未知";
function historyRatio(n,d){
 return Number.isSafeInteger(n)&&n>=0&&Number.isSafeInteger(d)&&d>0
  ?(100*n/d).toFixed(2)+"% ("+historyNumber(n)+"/"+historyNumber(d)+")":"未知／不適用";
}
function renderHistoryPage(data,cursor){
 if(!data||data.schema!==1||data.scope!=="selected_terminal_page"||data.after!==cursor
   ||![1,2].includes(data.store_version)||!Array.isArray(data.records)||data.records.length>256
   ||!data.aggregate||data.aggregate.selected_runs!==data.records.length
   ||(data.next_after!==null&&(!historyID(data.next_after)||data.records.length!==256
       ||data.next_after!==data.records[data.records.length-1].run_id)))throw Error("invalid page");
 let previous=cursor;
 for(const r of data.records){
  if(!r||!historyID(r.run_id)||(previous!==null&&r.run_id<=previous)
    ||!["completed","failed","cancelled","interrupted"].includes(r.state)
    ||r.sink_readback_verified!==false)throw Error("invalid row");
  previous=r.run_id;
 }
 const a=data.aggregate,fields=node("dl"),add=(k,v)=>fields.append(node("dt",k),node("dd",v));
 add("本頁任務",historyNumber(a.selected_runs));
 for(const [k,label] of [["completed","已完成"],["failed","失敗"],["cancelled","已取消"],["interrupted","已中斷"]])add(label,historyNumber(a.terminal_states[k]));
 for(const [k,label] of [["metric_record_runs","統計紀錄涵蓋率"],["quality_runs","品質涵蓋率"],["audit_runs","Audit 涵蓋率"],["performance_runs","效能涵蓋率"],["cache_runs","Cache 涵蓋率"],["repair_method_runs","修復方式涵蓋率"]])add(label,historyRatio(a[k],a.selected_runs));
 const q=a.quality_counts,b=a.audit_counts,c=a.cache_counts;
 add("JSON 初始不合法率",q?historyRatio(q.slice_initial_invalid,q.slice_validation_attempts):"未知");
 add("JSON 修復成功率",q?historyRatio(q.repair_succeeded,q.repair_attempts):"未知");
 add("LLM 已觀測呼叫",b?historyNumber(b.calls):"未知");
 add("LLM 呼叫失敗率",b?historyRatio(b.failures,b.calls):"未知");
 add("Provider Cache Hit Rate",c?historyRatio(c.observed_cached_tokens,c.observed_input_tokens):"未知");
 if(a.repair_methods)for(const [k,label] of [["RULE_BASED","規則式修復成功"],["LLM_BASED","LLM 修復成功"],["UNMARKED","未標記修復成功"]])add(label,historyNumber(a.repair_methods[k]));
 const table=node("table"),head=node("tr"),thead=node("thead"),body=node("tbody");
 for(const label of ["Run ID","狀態","總列數","完成進度列","品質","Audit","效能"])head.append(node("th",label));
 thead.append(head);table.append(thead);
 for(const r of data.records){
  const row=node("tr"),flag=v=>v===true?"已觀測":"未知";
  for(const value of [r.run_id,labels[r.state],historyNumber(r.total),historyNumber(r.completed),flag(r.quality_observed),flag(r.audit_observed),flag(r.performance_observed)])row.append(node("td",value));
  body.append(row);
 }
 table.append(body);const wrap=node("div",undefined,"metric-table");wrap.append(table);
 historyData.replaceChildren(fields,node("p","比例使用已觀測的分子與分母；未合併各 Run 的分位數。","note"),wrap);
 historyContinuation=data.next_after;
 historyStatus.textContent=data.records.length?"本頁查詢完成（"+data.records.length+" 筆）":"本頁已驗證，沒有紀錄。";
}
async function queryHistory(cursor){
 if(historyPanel.hidden||!/^[A-Za-z0-9_-]{43}$/.test(key))return;
 const epoch=++historyEpoch;
 if(historyController)historyController.abort();
 const controller=new AbortController();historyController=controller;
 const current=()=>historyEpoch===epoch&&!historyPanel.hidden;
 historyCursor=cursor;historyRequested=true;
 historyData.replaceChildren();historyContinuation=null;historyControls(true);
 historyStatus.textContent="查詢中…";
 const timeout=setTimeout(()=>controller.abort(),10000);
 try{
  for(let attempt=0;attempt<6;attempt++){
   if(!current())return;
   if(controller.signal.aborted)throw Error("query aborted");
   const path=cursor===null?"/api/history":"/api/history/"+cursor;
   const res=await fetch(path,{headers:{Authorization:"Bearer "+key},cache:"no-store",credentials:"omit",signal:controller.signal});
   if(!current())return;
   if(res.status===401||res.status===403){resetHistoryPanel();return;}
   if(res.status===200){const data=await res.json();if(current())renderHistoryPage(data,cursor);return;}
   if(res.status===404){historyStatus.textContent="歷史功能未啟用。";return;}
   if(res.status!==202&&res.status!==503)break;
   if(attempt<5)await new Promise(resolve=>setTimeout(resolve,1000));
  }
  if(current())historyStatus.textContent="歷史查詢忙碌或不可用，請手動重試。";
 }catch(_){if(current())historyStatus.textContent="歷史查詢失敗或逾時；資料未知。";}
 finally{clearTimeout(timeout);if(current()){historyController=null;historyControls(false);}}
}
historyFirst.addEventListener("click",()=>queryHistory(null));
historyReload.addEventListener("click",()=>queryHistory(historyCursor));
historyNext.addEventListener("click",()=>{if(historyContinuation!==null)queryHistory(historyContinuation);});
'''


def history_assets(html, css, js):
    """Extend only the explicitly enabled dashboard; reuse existing bearer."""
    return (html.replace("</main>", _PANEL + "</main>", 1),
            css + _STYLE,
            js.replace("function clear(message){", _SCRIPT + "\nfunction clear(message){\n resetHistoryPanel();", 1)
              .replace("function render(data){", "function render(data){\n revealHistoryPanel();", 1))
