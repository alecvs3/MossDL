import {CaptureController} from './controller.ts';
import {callApi,invokeApi} from './browserApi.ts';
import {loadPreferences,DEFAULT_PREFERENCES, type Preferences} from './preferences.ts';
import {isMediaCandidate,isMediaMime} from './protocol.ts';
import {report} from './diagnostics.ts';
import {menuAction,notify,registerMenus,shareSession} from './captureActions.ts';
export {CaptureController} from './controller.ts';

const STREAMS_KEY='detectedStreams';
const MAX_STREAM_TABS=24;

export function installBackgroundCapture(controller=new CaptureController()):CaptureController {
  const api=controller.adapter;
  let preferences:Preferences={...DEFAULT_PREFERENCES};
  const streams=new Map<number,Map<string,Record<string,unknown>>>();
  let persistScheduled=false;

  const persistStreams=()=>{
    if(!api.storage?.session || persistScheduled) return;
    persistScheduled=true;
    queueMicrotask(()=>{
      persistScheduled=false;
      const serialized:Record<string,Record<string,unknown>[]>={};
      for(const [tabId,tabMap] of streams.entries()) {
        if(tabMap.size) serialized[String(tabId)]=[...tabMap.values()];
      }
      void callApi(api,api.storage.session,'set',{[STREAMS_KEY]:serialized}).catch(()=>{});
    });
  };

  const restoreStreams=async()=>{
    if(!api.storage?.session) return;
    try {
      const data=await callApi(api,api.storage.session,'get',STREAMS_KEY);
      const raw=data?.[STREAMS_KEY];
      if(!raw || typeof raw!=='object') return;
      for(const [tabKey,entries] of Object.entries(raw)) {
        const tabId=Number(tabKey);
        if(!Number.isInteger(tabId) || !Array.isArray(entries)) continue;
        const map=streams.get(tabId) || new Map<string,Record<string,unknown>>();
        for(const item of entries) {
          if(item && typeof item==='object' && typeof (item as any).url==='string') map.set((item as any).url,item as Record<string,unknown>);
        }
        if(map.size) streams.set(tabId,map);
      }
    } catch { /* storage.session optional across browsers/tests */ }
  };

  const recordStream=(tabId:number,candidate:Record<string,unknown>)=>{
    if(tabId<0) return;
    let tabStreams=streams.get(tabId);
    if(!tabStreams) {
      if(streams.size>=MAX_STREAM_TABS) {
        const oldest=streams.keys().next().value;
        if(typeof oldest==='number') streams.delete(oldest);
      }
      tabStreams=new Map();
      streams.set(tabId,tabStreams);
    }
    if(tabStreams.size>=128) {report('stream_candidate_skipped','tab_limit');return;}
    const url=String(candidate.url || '');
    if(!url) return;
    tabStreams.set(url,candidate);
    persistStreams();
  };

  const ready=Promise.all([
    loadPreferences(api).then(value=>{preferences=value;}).catch(()=>report('preferences_unavailable','defaults_used')),
    restoreStreams(),
  ]);

  api.addListener(api.storage.onChanged,(changes:any,area:string)=> {
    if(area==='local' && changes.preferences) {
      void loadPreferences(api).then(value=>{
        preferences=value;
        if(!value.streamSniffer) {streams.clear();persistStreams();}
      }).catch(()=>report('preferences_unavailable','change_event'));
    }
  });
  api.addListener(api.tabs.onRemoved,(id:number)=>{if(streams.delete(id)) persistStreams();});
  api.addListener(api.tabs.onUpdated,(id:number,change:any)=>{if(change.status==='loading' && streams.delete(id)) persistStreams();});

  api.addListener(api.webRequest.onBeforeRequest,(details:any)=> {
    if(details.tabId<0 || !/^https?:/i.test(String(details.url || ''))) return;
    if(!isMediaCandidate(details)) return;
    void ready.then(()=>{
      if(!preferences.streamSniffer) return;
      recordStream(details.tabId,{url:details.url,documentUrl:details.documentUrl,method:details.method || 'GET',type:'media'});
    });
  },{urls:['http://*/*','https://*/*']});

  if(api.webRequest?.onHeadersReceived) {
    api.addListener(api.webRequest.onHeadersReceived,(details:any)=> {
      if(details.tabId<0 || !/^https?:/i.test(String(details.url || ''))) return;
      const contentType=(details.responseHeaders || []).find((h:any)=>String(h?.name || '').toLowerCase()==='content-type')?.value;
      if(!isMediaMime(contentType)) return;
      void ready.then(()=>{
        if(!preferences.streamSniffer) return;
        recordStream(details.tabId,{url:details.url,documentUrl:details.documentUrl,method:details.method || 'GET',mimeType:String(contentType).split(';')[0].trim(),type:'media'});
      });
    },{urls:['http://*/*','https://*/*']},['responseHeaders']);
  }

  api.addListener(api.downloads.onCreated,(details:any)=> {
    void (async()=> {
      await ready;
      // Never cancel or copy downloads when capture is off or the native app is unavailable.
      if(!preferences.interceptDownloads || !/^https?:/.test(String(details.finalUrl || details.url))) return;
      try {
        const size=Number(details.fileSize);
        await controller.captureMany([{
          ...details,
          url:details.finalUrl || details.url,
          method:'GET',
          download:true,
          size:Number.isFinite(size) && size>0 ? size : undefined,
        }]);
        const current=await callApi(api,api.downloads,'search',{id:details.id});
        if(current?.[0]?.state==='in_progress') await callApi(api,api.downloads,'cancel',details.id);
        await notify(controller,'Download accepted by MossDL. The browser history entry is kept.');
      } catch {report('download_handoff_failed','browser_download_preserved');await notify(controller,'MossDL could not accept this download. The browser download was left untouched.');}
    })();
  });

  api.addListener(api.runtime.onInstalled,()=>registerMenus(controller));
  api.addListener(api.runtime.onStartup,()=>registerMenus(controller));
  api.addListener(api.contextMenus.onClicked,(info:any,tab:any)=> {
    void menuAction(controller,info,tab).then(message=>notify(controller,message))
      .catch(error=>notify(controller,error instanceof Error?error.message:'Capture failed.'));
  });

  api.addListener(api.runtime.onMessage,(message:any,sender:any,respond:(data:any)=>void)=> {
    if(!message || typeof message.type!=='string' || sender.id!==api.runtime.id) return false;
    if(message.type==='capture_state') return false;
    // Privileged controls can only originate in our own extension pages.
    const privileged=['get_state','reconnect','sync_session','open_desktop','get_streams'];
    const extensionPage=String(sender.url || '').startsWith(api.runtime.getURL(''));
    if(privileged.includes(message.type) && !extensionPage) {
      respond({success:false,message:'This action must be started from the MossDL popup.'});return false;
    }
    void (async()=> {
      await ready;
      switch(message.type) {
        case 'get_state': {
          const data=await callApi(api,api.storage.local,'get','stats');
          return {success:true,state:controller.state,lastError:controller.lastError,lastErrorCode:controller.lastErrorCode,capturedCount:Number(data?.stats?.capturedCount || 0)};
        }
        case 'open_desktop':
        case 'reconnect': await controller.connect();return {success:true,state:controller.state};
        case 'get_streams': return {success:true,candidates:[...(streams.get(Number(message.tabId))?.values() || [])]};
        case 'capture_tab_media': {
          const tabId=sender.tab?.id;
          const tabStreams=typeof tabId==='number' ? [...(streams.get(tabId)?.values() || [])] : [];
          const pageUrl=String(message.pageUrl || sender.url || '');
          const items=tabStreams.length ? tabStreams : (pageUrl && /^https?:/.test(pageUrl) ? [{url:pageUrl,documentUrl:pageUrl,method:'GET',type:'media'}] : []);
          if(!items.length) throw new Error('No direct media URL found. Enable Find streams, play the media, then try again.');
          const count=await controller.captureMany(items);
          return {success:true,status:'captured',capturedCount:count,count};
        }
        case 'capture_candidate':
        case 'capture_batch': {
          const raw=message.type==='capture_batch'?message.candidates:[message.details];
          if(!Array.isArray(raw) || raw.some(item=>!item || typeof item!=='object')) throw new Error('Invalid capture request.');
          const pageUrl=sender.tab && !extensionPage ? sender.url : undefined;
          const count=await controller.captureMany(raw.map(item=>({...item,...(pageUrl?{documentUrl:pageUrl,pageUrl,originUrl:pageUrl}:{})})));
          return {success:true,status:'captured',capturedCount:count,count};
        }
        case 'sync_session': return await shareSession(controller,String(message.page_url),message.store_id);
        case 'challenge_solved': {
          if(!sender.tab || typeof message.ticket!=='string' || typeof message.token!=='string') throw new Error('Invalid browser handoff.');
          const origin=new URL(sender.url).origin;
          if(typeof api.cookies?.getAll!=='function') throw new Error('Browser capability unavailable: getAll');
          const cookies=await invokeApi(api,(cb)=>api.cookies.getAll({url:origin,...(sender.tab.cookieStoreId?{storeId:sender.tab.cookieStoreId}:{})},cb));
          const host=new URL(origin).hostname;
          const scoped=(cookies || []).filter((c:any)=>{const domain=String(c.domain).replace(/^\./,'');return host===domain || host.endsWith('.'+domain);})
            .slice(0,50)
            .map((c:any)=>({name:c.name,value:c.value,domain:c.domain}));
          await controller.returnChallenge({version:'mossdl-handoff/1',ticket:message.ticket,challenge_id:String(message.challengeId),generation:Number(message.generation),origin,profile:'default',token:message.token.slice(0,8192),cookies:scoped,user_agent:navigator.userAgent});
          return {success:true,status:'returned'};
        }
        default: throw new Error('Unknown extension request.');
      }
    })().then(respond,error=>{report('action_failed',message.type);respond({success:false,message:error instanceof Error?error.message:'MossDL action failed.'});});
    return true;
  });
  // Keep listeners registered synchronously, then attempt the native handshake.
  void ready.then(()=>controller.connect()).catch(()=>report('native_connection_unavailable','open_app_and_reconnect'));
  return controller;
}
if((globalThis as any).chrome?.runtime?.onStartup || (globalThis as any).browser?.runtime?.onStartup) installBackgroundCapture();
