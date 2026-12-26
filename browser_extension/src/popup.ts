import {createBrowserAdapter,callApi} from './browserApi.ts';
import {loadPreferences,type Preferences} from './preferences.ts';
import {report} from './diagnostics.ts';

let cachedApi:Record<string,any>|undefined;
function getApi():Record<string,any> {
  if(!cachedApi) cachedApi=createBrowserAdapter();
  return cachedApi;
}
function element<T extends HTMLElement>(id:string):T {return document.getElementById(id) as T;}

function show(message:string,tone:'info'|'ok'|'error'='info'):void {
  const box=element('toast-message');
  box.textContent=message;
  box.className=tone==='error' ? 'toast is-error' : tone==='ok' ? 'toast is-ok' : 'toast';
  box.style.display='block';
}

export function friendlyConnectionError(rawError?:string,code?:string):string {
  const raw=String(rawError || '').trim();
  if(code==='host_forbidden' || /forbidden/i.test(raw)) {
    return 'Browser bridge needs repair: open MossDL (v0.3.2+) or Settings → Repair browser connection.';
  }
  if(code==='host_not_found' || /not found|no such native application/i.test(raw)) {
    return 'MossDL bridge is not registered yet. Open MossDL to connect automatically.';
  }
  if(code==='engine_offline' || /not running/i.test(raw)) {
    return "MossDL isn't running. Open MossDL, then click Reconnect.";
  }
  return raw || 'Open MossDL, then click Reconnect.';
}

function showNotice(text:string,options:{warn?:boolean;actionLabel?:string;onAction?:()=>void}={}):void {
  const banner=element('notice-banner');
  const label=element('notice-text');
  const btn=element<HTMLButtonElement>('notice-action');
  banner.className=options.warn ? 'notice is-warn' : 'notice';
  label.textContent=text;
  if(options.actionLabel && options.onAction) {
    btn.textContent=options.actionLabel;
    btn.hidden=false;
    btn.onclick=options.onAction;
  } else {
    btn.hidden=true;
    btn.onclick=null;
  }
  banner.hidden=false;
}

function hideNotice():void {
  element('notice-banner').hidden=true;
}

function connection(state:string,lastError?:string,lastErrorCode?:string):void {
  const pill=element('connection-status');pill.className=`status status-${state}`;
  element('connection-label').textContent=state==='connected'?'Connected':state==='reconnecting'?'Connecting…':'Offline';
  const bridgeStat=element('stat-bridge-status');
  const openBtn=element<HTMLButtonElement>('btn-open-desktop');
  if(state==='connected') {
    bridgeStat.textContent='Connected';
    openBtn.textContent='Reconnect';
    hideNotice();
  } else if(state==='reconnecting') {
    bridgeStat.textContent='Connecting…';
  } else {
    const code=lastErrorCode || (/forbidden/i.test(String(lastError)) ? 'host_forbidden' : /not found|no such native application/i.test(String(lastError)) ? 'host_not_found' : '');
    bridgeStat.textContent=code==='host_forbidden' ? 'Bridge needs repair' : code==='host_not_found' ? 'Not registered' : 'Open MossDL to connect';
    openBtn.textContent=lastError ? 'Reconnect' : 'Connect to MossDL';
    if(lastError) showNotice(friendlyConnectionError(lastError,lastErrorCode));
  }
}

async function request(message:Record<string,unknown>):Promise<any> {
  const api=getApi();
  const response=await callApi(api,api.runtime,'sendMessage',message);
  if(!response?.success) throw new Error(response?.message || 'MossDL did not respond.');
  return response;
}

async function activeTab():Promise<any> {
  const api=getApi();
  const tabs=await callApi(api,api.tabs,'query',{active:true,currentWindow:true});
  const tab=tabs?.[0];
  if(typeof tab?.id!=='number' || !/^https?:/.test(String(tab.url))) throw new Error('Open a regular web page first. Browser settings and store pages cannot be captured.');
  return tab;
}

async function refreshState():Promise<void> {
  const state=await request({type:'get_state'});
  connection(state.state,state.lastError,state.lastErrorCode);
  element('stat-captured-count').textContent=String(state.capturedCount || 0);
}

function action(id:string,run:()=>Promise<void>):void {
  element<HTMLButtonElement>(id).addEventListener('click',async()=> {
    const button=element<HTMLButtonElement>(id);button.disabled=true;
    try {await run();} catch(error) {show(error instanceof Error?error.message:'Action failed.','error');}
    finally {button.disabled=false;}
  });
}

async function checkFirefoxHostAccess():Promise<void> {
  const api=getApi();
  if(api.target!=='firefox' || !api.permissions?.contains) return;
  try {
    const granted=await callApi(api,api.permissions,'contains',{origins:['http://*/*','https://*/*']});
    if(!granted) {
      showNotice('Firefox needs site access permission so MossDL Capture can scan pages.',{
        warn:true,
        actionLabel:'Grant access',
        onAction:()=>{
          void callApi(api,api.permissions,'request',{origins:['http://*/*','https://*/*']})
            .then((ok)=>{
              if(ok) {hideNotice();show('Site access granted. Reload the tab to capture.','ok');}
            })
            .catch(()=>show('Could not request site access permission.','error'));
        },
      });
    }
  } catch { /* ignore if unsupported */ }
}

async function initPopup():Promise<void> {
  const api=getApi();
  const prefs=await loadPreferences(api);
  const fields:Record<keyof Preferences,string>={mediaOverlays:'pref-media-overlays',interceptDownloads:'pref-intercept-downloads',cleanTracking:'pref-clean-tracking',streamSniffer:'pref-stream-sniffer'};
  for(const [key,id] of Object.entries(fields)) {
    const input=element<HTMLInputElement>(id);input.checked=prefs[key as keyof Preferences];
    input.addEventListener('change',async()=> {
      const updated=Object.fromEntries(Object.entries(fields).map(([name,field])=>[name,element<HTMLInputElement>(field).checked]));
      try {await callApi(api,api.storage.local,'set',{preferences:updated});show('Preferences saved.','ok');}
      catch {input.checked=!input.checked;show('Could not save preferences. Try again.','error');}
    });
  }
  api.addListener(api.runtime.onMessage,(message:any)=>{
    if(message?.type==='capture_state') connection(message.state,message.lastError,message.lastErrorCode);
  });
  await refreshState();
  await checkFirefoxHostAccess();

  try {
    const tab=await activeTab();element('page-host').textContent=new URL(tab.url).hostname;
    const [info,detected]=await Promise.all([
      callApi(api,api.tabs,'sendMessage',tab.id,{type:'inspect_tab'},{frameId:0}).catch(()=>null),
      request({type:'get_streams',tabId:tab.id}).catch(()=>({candidates:[]})),
    ]);
    const streamCount=Array.isArray(detected?.candidates) ? detected.candidates.length : 0;
    const mediaCount=Math.max(Number(info?.mediaElementsCount || 0),streamCount);
    element('scan-badge').textContent=String(info?.downloadLinksCount || 0);
    element('media-badge').textContent=String(mediaCount);
    if(!info) element('page-host').textContent=`${new URL(tab.url).hostname} (reload tab)`;
  } catch {element('page-host').textContent='Reload a web page to capture';}

  const reconnect=async()=> {
    connection('reconnecting');
    try {await request({type:'reconnect'});show('Connected to MossDL.','ok');}
    finally {await refreshState();}
  };
  action('connection-status',reconnect);action('btn-open-desktop',reconnect);
  action('btn-scan-page',async()=> {
    const tab=await activeTab();show('Sending links to MossDL…');
    const result=await callApi(api,api.tabs,'sendMessage',tab.id,{type:'scan_and_capture'},{frameId:0});
    if(!result?.success) throw new Error(result?.message || 'Reload this page to enable capture.');
    show(`${result.capturedCount} links accepted by MossDL.`,'ok');await refreshState();
  });
  action('btn-capture-media',async()=> {
    const tab=await activeTab();
    const detected=await request({type:'get_streams',tabId:tab.id});
    let result;
    if(detected.candidates?.length) result=await request({type:'capture_batch',candidates:detected.candidates});
    else result=await callApi(api,api.tabs,'sendMessage',tab.id,{type:'capture_active_media'},{frameId:0});
    if(!result?.success) throw new Error(result?.message || 'No direct media URL found. Enable Find streams, play the media, then try again.');
    show('Media accepted by MossDL.','ok');await refreshState();
  });

  const confirmBar=element('confirm-bar');
  const confirmText=element('confirm-text');
  const confirmYes=element<HTMLButtonElement>('confirm-yes');
  const confirmNo=element<HTMLButtonElement>('confirm-no');
  let pendingSyncTab:any=null;

  confirmNo.addEventListener('click',()=>{pendingSyncTab=null;confirmBar.hidden=true;});
  confirmYes.addEventListener('click',async()=>{
    if(!pendingSyncTab) return;
    const tab=pendingSyncTab;
    pendingSyncTab=null;confirmBar.hidden=true;confirmYes.disabled=true;
    try {
      show('Sharing site login…');
      const res=await request({type:'sync_session',page_url:tab.url,store_id:tab.cookieStoreId});
      show(`Shared ${res.count ?? 0} cookies for ${res.domain || new URL(tab.url).hostname} with MossDL.`,'ok');
    } catch(error) {
      show(error instanceof Error?error.message:'Could not share site login.','error');
    } finally {
      confirmYes.disabled=false;
    }
  });

  action('btn-sync-session',async()=> {
    const tab=await activeTab();const host=new URL(tab.url).hostname;
    pendingSyncTab=tab;
    confirmText.textContent=`Share ${host}'s login cookies with MossDL? Only cookies for ${host} are sent to your local app.`;
    confirmBar.hidden=false;
  });
}

if(typeof document!=='undefined') document.addEventListener('DOMContentLoaded',()=>{
  void initPopup().catch(()=>{report('popup_initialization_failed','browser_api');show('Could not initialize MossDL. Reopen this popup or reload the extension.','error');});
});
