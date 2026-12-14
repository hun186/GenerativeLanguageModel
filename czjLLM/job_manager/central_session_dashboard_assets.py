"""LAN-only session browser assets, applied after optional history composition."""

_BOOT = r'''
let initialCode=location.hash.slice(1);history.replaceState(null,"",location.pathname);
const lanForm=document.getElementById("lan-access"),lanCode=document.getElementById("lan-code");
const lanLogout=document.getElementById("lan-logout"),lanState=document.getElementById("lan-auth-state");
let sessionReady=false,authBusy=false,logoutPending=false,sessionEpoch=0,sessionTimer=null,sessionRequest=null;
function stopSessionView(){
 sessionEpoch++;sessionReady=false;
 if(sessionTimer!==null){clearTimeout(sessionTimer);sessionTimer=null;}
 if(sessionRequest){sessionRequest.abort();sessionRequest=null;}
 selected="";
}
function requestAccess(message){
 stopSessionView();clear(message);lanCode.value="";lanLogout.hidden=true;
 lanState.textContent="尚未登入";lanForm.hidden=false;lanCode.focus();
}
async function authPost(path,code){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);
 try{
  const headers=code===undefined?{}:{Authorization:"Bearer "+code};
  const result=await fetch(path,{method:"POST",headers,mode:"same-origin",referrerPolicy:"same-origin",credentials:"same-origin",cache:"no-store",signal:controller.signal});
  return result.status;
 }finally{clearTimeout(timer);}
}
async function beginLogin(value){
 if(authBusy)return;
 if(!/^[A-Za-z0-9_-]{43}$/.test(value)){requestAccess("存取碼格式不正確，請向管理者確認。");return;}
 authBusy=true;stopSessionView();clear("正在驗證存取碼…");
 lanForm.hidden=true;lanLogout.hidden=true;lanState.textContent="驗證中";
 let accepted=false;
 try{
  const result=await authPost("/api/auth/login",value);
  if(result===204)accepted=true;
  else requestAccess(result===401?"存取碼無效，請重新輸入。":"登入暫時不可用，請稍後重試。");
 }catch(_){requestAccess("登入結果未確認，請重新輸入。");}
 finally{value="";authBusy=false;}
 if(accepted)refresh();
}
lanForm.addEventListener("submit",event=>{
 event.preventDefault();
 if(lanForm.hidden||authBusy)return;
 const value=lanCode.value.trim();lanCode.value="";
 beginLogin(value);
});
lanLogout.addEventListener("click",async()=>{
 if(authBusy)return;
 authBusy=true;logoutPending=true;lanLogout.disabled=true;
 stopSessionView();clear("正在登出…");lanForm.hidden=true;lanState.textContent="登出中";
 try{
  const result=await authPost("/api/auth/logout");
  if(result!==204)throw Error("logout not confirmed");
  logoutPending=false;
  requestAccess("已登出，請重新輸入中央 Web 存取碼。");
 }catch(_){
  clear("登出未確認，請重試；目前已隱藏資料。");
  lanState.textContent="登出未確認";lanLogout.hidden=false;
 }finally{authBusy=false;lanLogout.disabled=false;}
});
'''

_REFRESH = r'''
async function refresh(){
 if(authBusy||logoutPending||sessionRequest!==null)return;
 const epoch=sessionEpoch,controller=new AbortController();
 sessionRequest=controller;
 const timer=setTimeout(()=>controller.abort(),5000);
 const current=()=>epoch===sessionEpoch&&sessionRequest===controller;
 try{
  const res=await fetch("/api/runs",{cache:"no-store",credentials:"same-origin",signal:controller.signal});
  if(!current())return;
  if(res.status===401||res.status===403){requestAccess("登入已失效或尚未登入，請輸入中央 Web 存取碼。");return;}
  if(!res.ok)clear("中控目前不可用或快照無法驗證；Run 狀態未知。");
  else{
   const data=await res.json();if(!current())return;
   sessionReady=true;lanForm.hidden=true;lanLogout.hidden=false;
   lanState.textContent="已登入";render(data);
  }
 }catch(_){if(current())clear("查詢失敗；Run 狀態未知。");}
 finally{
  clearTimeout(timer);
  if(current()){sessionRequest=null;sessionTimer=setTimeout(refresh,5000);}
 }
}
window.addEventListener("pagehide",()=>{
 stopSessionView();
 clear(logoutPending?"登出未確認，請重試；目前已隱藏資料。":"登入狀態待確認。");
});
window.addEventListener("pageshow",event=>{
 if(!event.persisted)return;
 if(logoutPending){
  clear(authBusy?"正在登出…":"登出未確認，請重試；目前已隱藏資料。");
  lanForm.hidden=true;lanLogout.hidden=false;lanLogout.disabled=authBusy;
  lanState.textContent=authBusy?"登出中":"登出未確認";return;
 }
 if(!authBusy){lanLogout.hidden=true;lanForm.hidden=true;lanState.textContent="確認登入狀態";refresh();}
});
// An operator may paste the private link into the already-open dashboard.
// Same-document fragment navigation does not reload the startup script.
window.addEventListener("hashchange",()=>{
 const value=location.hash.slice(1);
 history.replaceState(null,"",location.pathname);
 if(!authBusy&&/^[A-Za-z0-9_-]{43}$/.test(value)){
  logoutPending=false;beginLogin(value);
 }
});
if(/^[A-Za-z0-9_-]{43}$/.test(initialCode)){
 const value=initialCode;initialCode="";beginLogin(value);
}else{initialCode="";refresh();}
'''


def session_assets(html, css, js):
    """Reuse composed LAN live/history views; never modify non-LAN assets."""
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
