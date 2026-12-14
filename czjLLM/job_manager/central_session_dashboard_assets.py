"""LAN-only session browser assets, applied after optional history composition."""

_BOOT = r'''
let initialCode=location.hash.slice(1);history.replaceState(null,"",location.pathname);
const lanForm=document.getElementById("lan-access"),lanCode=document.getElementById("lan-code");
const lanLogout=document.getElementById("lan-logout"),lanState=document.getElementById("lan-auth-state");
let sessionReady=false,authBusy=false,logoutPending=false,loginUncertain=false,pageActive=true,priorRevocationUnknown=false,sessionEpoch=0,sessionTimer=null,sessionRequest=null;
function stopSessionView(){
 sessionEpoch++;sessionReady=false;
 if(sessionTimer!==null){clearTimeout(sessionTimer);sessionTimer=null;}
 if(sessionRequest){sessionRequest.abort();sessionRequest=null;}
 selected="";
}
function requestAccess(message){
 stopSessionView();clear(message);lanCode.value="";lanLogout.hidden=true;
 lanState.textContent="尚未登入";lanForm.hidden=false;if(pageActive)lanCode.focus();
}
function cookieRecovery(){
 priorRevocationUnknown=true;
 uncertainAccess("Cookie 異常；已要求清除本服務 Cookie，但舊 Session 撤銷未確認。請重新登入；若仍異常，清除此站台的 Cookie 或聯絡管理者。");
}
function uncertainAccess(message){
 loginUncertain=true;stopSessionView();
 clear(logoutPending?message+" 請勿以重新整理或關閉瀏覽器代替確認登出。":message);lanCode.value="";
 lanState.textContent=logoutPending?"登出未確認":"登入未確認";
 lanLogout.disabled=false;lanLogout.hidden=false;lanForm.hidden=false;if(pageActive)lanCode.focus();
}
async function sessionRead(path,options){
 const epoch=sessionEpoch;
 const result=await fetch(path,options);
 if(pageActive&&epoch===sessionEpoch&&!options.signal?.aborted
    &&(result.status===401||result.status===403)){
  uncertainAccess("授權已失效或未確認；資料已隱藏，請重新登入或登出。");
 }
 return result;
}
async function authPost(path,code){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);
 try{
  const headers=code===undefined?{}:{Authorization:"Bearer "+code};
  const result=await fetch(path,{method:"POST",headers,mode:"same-origin",referrerPolicy:"same-origin",credentials:"same-origin",cache:"no-store",signal:controller.signal});
  return result.status;
 }finally{clearTimeout(timer);}
}
function staleAuthResult(){
 // The server may already have acted; never interpret a stale acknowledgement
 // as current authorization or confirmed revocation.
 loginUncertain=true;
 if(pageActive)uncertainAccess("認證結果未確認；請重新登入或重試登出。");
}
async function beginLogin(value){
 if(authBusy||!pageActive)return;
 if(!/^[A-Za-z0-9_-]{43}$/.test(value)){uncertainAccess("存取碼格式不正確，請向管理者確認。");return;}
 authBusy=true;stopSessionView();clear("正在驗證存取碼…");
 lanForm.hidden=true;lanLogout.hidden=true;lanState.textContent="驗證中";
 const epoch=sessionEpoch;
 let result=null;
 try{result=await authPost("/api/auth/login",value);}
 catch(_){}
 finally{value="";authBusy=false;}
 if(!pageActive||epoch!==sessionEpoch){staleAuthResult();return;}
 if(result===204){logoutPending=false;loginUncertain=false;refresh();}
 else if(result===409)cookieRecovery();
 else uncertainAccess(result===401?"存取碼無效；先前 Session 未確認，請重新登入或登出。":result===null?"登入結果未確認，請重新登入或登出。":"登入暫時不可用；先前 Session 未確認，請重新登入或登出。");
}
lanForm.addEventListener("submit",event=>{
 event.preventDefault();
 if(lanForm.hidden||authBusy)return;
 const value=lanCode.value.trim();lanCode.value="";
 beginLogin(value);
});
lanLogout.addEventListener("click",async()=>{
 if(authBusy||!pageActive)return;
 authBusy=true;logoutPending=true;lanLogout.disabled=true;
 stopSessionView();clear("正在登出…");lanForm.hidden=true;lanState.textContent="登出中";
 const epoch=sessionEpoch;
 let result=null;
 try{result=await authPost("/api/auth/logout");}
 catch(_){}
 finally{authBusy=false;}
 if(!pageActive||epoch!==sessionEpoch){staleAuthResult();return;}
 lanLogout.disabled=false;
 if(result===409){cookieRecovery();return;}
 if(result===204){
  logoutPending=false;loginUncertain=false;
  requestAccess(priorRevocationUnknown?"目前瀏覽器已登出；先前異常 Session 撤銷仍未確認。":"已登出，請重新輸入中央 Web 存取碼。");
 }else uncertainAccess("登出未確認，請重試或重新登入；目前已隱藏資料。");
});
'''

_REFRESH = r'''
async function refresh(){
 if(!pageActive||authBusy||logoutPending||loginUncertain||sessionRequest!==null)return;
 const epoch=sessionEpoch,controller=new AbortController();
 sessionRequest=controller;
 const timer=setTimeout(()=>controller.abort(),5000);
 const current=()=>epoch===sessionEpoch&&sessionRequest===controller;
 try{
  const res=await sessionRead("/api/runs",{cache:"no-store",credentials:"same-origin",signal:controller.signal});
  if(!current())return;
  if(!res.ok)clear("中控目前不可用或快照無法驗證；Run 狀態未知。");
  else{
   const data=await res.json();if(!current())return;
   sessionReady=true;lanForm.hidden=true;lanLogout.hidden=false;
   lanState.textContent="已登入";render(data);
   if(priorRevocationUnknown)lanState.textContent="已登入（先前異常 Session 撤銷未確認）";
  }
 }catch(_){if(current())clear("查詢失敗；Run 狀態未知。");}
 finally{
  clearTimeout(timer);
  if(current()){sessionRequest=null;sessionTimer=setTimeout(refresh,5000);}
 }
}
window.addEventListener("pagehide",()=>{
 pageActive=false;stopSessionView();
 if(authBusy)loginUncertain=true;
 clear(logoutPending?"登出未確認，請重試；目前已隱藏資料。":"登入狀態待確認。");
});
window.addEventListener("pageshow",event=>{
 if(!event.persisted)return;
 pageActive=true;
 if(authBusy)return;
 if(logoutPending||loginUncertain){
  uncertainAccess(logoutPending?"登出未確認，請重試或重新登入；目前已隱藏資料。":"登入未確認，請重新登入或登出。");return;
 }
 lanLogout.hidden=true;lanForm.hidden=true;lanState.textContent="確認登入狀態";refresh();
});
// Background timers can be throttled. Revalidate when returning to the
// visible tab, but never treat visibility as permission to resume a pending auth.
document.addEventListener("visibilitychange",()=>{
 if(document.visibilityState!=="visible"||!pageActive||authBusy||logoutPending||loginUncertain)return;
 stopSessionView();clear("確認登入狀態…");
 lanLogout.hidden=true;lanForm.hidden=true;lanState.textContent="確認登入狀態";
 refresh();
});
// An operator may paste the private link into the already-open dashboard.
// Same-document fragment navigation does not reload the startup script.
window.addEventListener("hashchange",()=>{
 const value=location.hash.slice(1);
 history.replaceState(null,"",location.pathname);
 if(!authBusy&&/^[A-Za-z0-9_-]{43}$/.test(value)){
  beginLogin(value);
 }
});
if(/^[A-Za-z0-9_-]{43}$/.test(initialCode)){
 const value=initialCode;initialCode="";beginLogin(value);
}else{initialCode="";refresh();}
'''


def session_assets(html, css, js):
    """Reuse composed LAN live/history views; never modify non-LAN assets."""
    # Route only existing authenticated reads through one LAN-only guard.
    # Auth POSTs are injected afterwards and keep their own acknowledgement.
    js = js.replace("await fetch(", "await sessionRead(")
    start = js.index("let key=location.hash.slice(1);")
    end = js.index("const labels=", start)
    js = js[:start] + _BOOT + js[end:]
    start = js.index("async function refresh(){")
    # The base refresh/boot is always last, including after history extension.
    js = js[:start] + _REFRESH
    js = js.replace('headers:{Authorization:"Bearer "+key},cache:"no-store",credentials:"omit"',
                    'cache:"no-store",credentials:"same-origin"')
    js = js.replace('||!/^[A-Za-z0-9_-]{43}$/.test(key)', '||!sessionReady')
    if 'Authorization:"Bearer "+key' in js or '.test(key)' in js:
        raise ValueError("unexpected LAN credential asset")
    html = html.replace('<section id="summary"',
                        '<div class="selection"><span id="lan-auth-state" role="status">確認登入狀態</span>'
                        '<button id="lan-logout" type="button" hidden>登出</button></div><section id="summary"', 1)
    return html, css, js
