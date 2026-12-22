import {createBrowserAdapter,callApi} from './browserApi.ts';
import {loadPreferences} from './preferences.ts';
import {report} from './diagnostics.ts';
import {KNOWN_HOSTER_DOMAINS} from './sources.ts';

const api=createBrowserAdapter();
const ATTRIBUTE='data-mossdl-capture';
const FILE=/\.(zip|rar|7z|tar|gz|xz|bz2|iso|dmg|exe|msi|apk|bin|mp4|mkv|webm|avi|mov|mp3|flac|wav|aac|ogg|m3u8|mpd|pdf|torrent)$/i;
const DOWNLOAD_PATH_HINT=/\/(download|releases\/download|attachment)\b|[?&](download|attachment|file)=/i;

function valid(raw:string):boolean {try{return ['http:','https:'].includes(new URL(raw).protocol);}catch{return false;}}

function isKnownHoster(hostname:string):boolean {
  const host=hostname.toLowerCase();
  for(const domain of KNOWN_HOSTER_DOMAINS) {
    if(host===domain || host.endsWith('.'+domain)) return true;
  }
  return false;
}

function links():string[] {
  const direct=new Set<string>();
  const hinted=new Set<string>();
  for(const anchor of document.querySelectorAll<HTMLAnchorElement>('a[href]')) {
    if(!valid(anchor.href)) continue;
    const url=new URL(anchor.href);
    if(anchor.hasAttribute('download') || FILE.test(url.pathname) || isKnownHoster(url.hostname)) {
      direct.add(url.href);
    } else if(DOWNLOAD_PATH_HINT.test(url.pathname + url.search)) {
      hinted.add(url.href);
    }
  }
  return [...(direct.size ? direct : hinted)];
}

async function capture(urls:string[]):Promise<any> {
  if(!urls.length) throw new Error('No direct HTTP/HTTPS download links found.');
  const result=await callApi(api,api.runtime,'sendMessage',{type:'capture_batch',candidates:urls.map(url=>({url,method:'GET',documentUrl:location.href,download:true}))});
  if(!result?.success) throw new Error(result?.message || 'MossDL did not acknowledge the capture.');
  return result;
}

async function captureMediaElement(element:HTMLMediaElement):Promise<any> {
  const src=element.currentSrc || element.src;
  if(src && valid(src)) return await capture([src]);
  const result=await callApi(api,api.runtime,'sendMessage',{type:'capture_tab_media',pageUrl:location.href});
  if(!result?.success) throw new Error(result?.message || 'Enable Find streams, play the media, then try Grab media.');
  return result;
}

function media():HTMLMediaElement[] {return [...document.querySelectorAll<HTMLMediaElement>('video,audio')];}

function mediaUrl():string|undefined {
  const elements=media();const active=elements.find(item=>!item.paused) || elements[0];
  const url=active?.currentSrc || active?.src;
  return url && valid(url)?url:undefined;
}

api.addListener(api.runtime.onMessage,(message:any,sender:any,respond:(data:any)=>void)=> {
  if(sender.id!==api.runtime.id || !message || !['inspect_tab','scan_and_capture','capture_active_media','confirm_session_share'].includes(message.type)) return false;
  void (async()=> {
    if(message.type==='inspect_tab') return {success:true,mediaElementsCount:media().length,downloadLinksCount:links().length};
    if(message.type==='confirm_session_share') return {confirmed:window.confirm(`Share ${location.hostname}'s cookies with the local MossDL app? They can grant access to your signed-in session.`)};
    if(message.type==='scan_and_capture') return await capture(links());
    const url=mediaUrl();
    if(url) return await capture([url]);
    return await callApi(api,api.runtime,'sendMessage',{type:'capture_tab_media',pageUrl:location.href});
  })().then(respond,error=>respond({success:false,message:error instanceof Error?error.message:'Capture failed.'}));
  return true;
});

const overlays=new Map<HTMLMediaElement,HTMLButtonElement>();
let hostContainer:HTMLDivElement|undefined;
let shadowRoot:ShadowRoot|HTMLElement|undefined;
let observer:MutationObserver|undefined;
let positionScheduled=false;
let domScheduled=false;

function ensureOverlayRoot():ShadowRoot|HTMLElement {
  if(hostContainer?.isConnected && shadowRoot) return shadowRoot;
  hostContainer=document.createElement('div');
  hostContainer.setAttribute(ATTRIBUTE,'overlay-root');
  Object.assign(hostContainer.style,{position:'fixed',inset:'0',pointerEvents:'none',zIndex:'2147483647'});
  if(typeof hostContainer.attachShadow==='function') {
    const shadow=hostContainer.attachShadow({mode:'open'});
    const style=document.createElement('style');
    style.textContent=`
      .mossdl-pill {
        position: fixed;
        pointer-events: auto;
        padding: 5px 10px;
        font: 600 12px/1.2 system-ui, -apple-system, sans-serif;
        color: #e8f3ec;
        background: rgba(20, 38, 28, 0.92);
        border: 1px solid rgba(143, 209, 79, 0.55);
        border-radius: 999px;
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
        cursor: pointer;
        opacity: 0.92;
        transition: opacity 0.12s, background 0.12s;
      }
      .mossdl-pill:hover { opacity: 1; background: rgba(28, 52, 38, 0.98); }
      .mossdl-pill:disabled { opacity: 0.65; cursor: progress; }
    `;
    shadow.appendChild(style);
    shadowRoot=shadow;
  } else {
    shadowRoot=hostContainer;
  }
  document.documentElement.appendChild(hostContainer);
  return shadowRoot;
}

function positionOverlays():void {
  for(const [element,button] of overlays) {
    if(!element.isConnected) {button.remove();overlays.delete(element);continue;}
    const rect=element.getBoundingClientRect();
    const minHeight=element.tagName==='AUDIO' ? 24 : 80;
    const inViewport=rect.width>=120 && rect.height>=minHeight && rect.bottom>0 && rect.top<window.innerHeight && rect.right>0 && rect.left<window.innerWidth;
    if(!inViewport) {button.style.display='none';continue;}
    button.style.display='block';
    const top=Math.max(8,Math.min(window.innerHeight-34,rect.top+8));
    const left=Math.max(8,Math.min(window.innerWidth-156,rect.right-152));
    button.style.top=`${Math.round(top)}px`;
    button.style.left=`${Math.round(left)}px`;
  }
}

function schedulePosition():void {
  if(positionScheduled || !overlays.size) return;
  positionScheduled=true;
  requestAnimationFrame(()=>{positionScheduled=false;positionOverlays();});
}

export function installMediaOverlay():void {
  const root=ensureOverlayRoot();
  for(const [element,button] of overlays) if(!element.isConnected) {button.remove();overlays.delete(element);}
  for(const element of media()) {
    if(overlays.has(element)) continue;
    const rect=element.getBoundingClientRect();
    if(rect.width<120 || rect.height<(element.tagName==='AUDIO' ? 24 : 80)) continue;
    const button=document.createElement('button');
    button.type='button';
    button.className='mossdl-pill';
    button.textContent='Send media to MossDL';
    button.setAttribute(ATTRIBUTE,'pill');
    button.addEventListener('click',async(event)=> {
      event.preventDefault();event.stopPropagation();
      if(!event.isTrusted) return; // A page script must not start downloads.
      button.disabled=true;
      try {await captureMediaElement(element);button.textContent='Accepted by MossDL';}
      catch(error) {button.textContent=error instanceof Error?error.message:'Capture failed. Try again.';}
      finally {button.disabled=false;}
    });
    root.appendChild(button);
    overlays.set(element,button);
  }
  positionOverlays();
}

function clearOverlays():void {
  for(const button of overlays.values()) button.remove();
  overlays.clear();
  hostContainer?.remove();
  hostContainer=undefined;
  shadowRoot=undefined;
}

async function updateOverlays():Promise<void> {
  const prefs=await loadPreferences(api);observer?.disconnect();observer=undefined;
  window.removeEventListener('scroll',schedulePosition,true);
  window.removeEventListener('resize',schedulePosition);
  if(!prefs.mediaOverlays) {clearOverlays();return;}
  installMediaOverlay();
  window.addEventListener('scroll',schedulePosition,true);
  window.addEventListener('resize',schedulePosition);
  observer=new MutationObserver(()=> {
    if(domScheduled) return;domScheduled=true;
    requestAnimationFrame(()=>{domScheduled=false;if(observer) installMediaOverlay();});
  });
  observer.observe(document.documentElement,{childList:true,subtree:true});
}

api.addListener(api.storage.onChanged,(changes:any,area:string)=> {if(area==='local' && changes.preferences) void updateOverlays().catch(()=>report('overlay_update_failed','browser_storage'));});
void updateOverlays().catch(()=>report('overlay_initialization_failed','browser_storage'));
