import {PROTOCOL_VERSION,MAX_CANDIDATES,createOpaqueRef,createRequestId,createBatchId,frameHello,frameBatch,isEligibleRequest,normalizeCandidate} from './protocol.ts';
import {createBrowserAdapter,detectBrowserTarget,callApi,nativeHostErrorCode} from './browserApi.ts';
import {cleanTrackingUrl,loadPreferences} from './preferences.ts';
import {report} from './diagnostics.ts';

export type ConnectionState = 'disconnected'|'reconnecting'|'connected';

class ControllerError extends Error {
  constructor(message:string, readonly code='') {
    super(message);
  }
}

type Pending = {resolve:(value:any)=>void;reject:(reason:Error)=>void;timer:ReturnType<typeof setTimeout>;type:string};

export class CaptureController {
  readonly sessionRef=createOpaqueRef('session');
  state:ConnectionState='disconnected';
  lastError='Open MossDL to connect.';
  lastErrorCode='';
  private port:any;
  private connecting?:{ready:Promise<void>;launchApp:boolean};
  private pending=new Map<string,Pending>();
  private statsTail:Promise<void>=Promise.resolve();

  constructor(readonly adapter=createBrowserAdapter(detectBrowserTarget()),private hostName='ai.transfer.manager.browser') {}

  private publish(state:ConnectionState):void {
    this.state=state;
    // A closed popup is expected; never overwrite the actual native-host error.
    void callApi(this.adapter,this.adapter.runtime,'sendMessage',{type:'capture_state',state,lastError:this.lastError,lastErrorCode:this.lastErrorCode})
      .catch(()=>report('state_notification_unavailable','popup_closed'));
  }

  async connect(launchApp=false):Promise<void> {
    if(this.state==='connected' && this.port) return;
    if(this.connecting) {
      const current=this.connecting;
      if(!launchApp || current.launchApp) return current.ready;
      // A quiet startup handshake can race a click. Only retry the handshake,
      // never a batch that may already have reached the engine.
      try {return await current.ready;}
      catch(error) {
        if(!(error instanceof ControllerError) || !['engine_offline','disconnected'].includes(error.code)) throw error;
        report('capture_connect_retry',error.code);
        return this.connect(true);
      }
    }
    this.publish('reconnecting');
    this.connecting={ready:this.open(launchApp),launchApp};
    try {await this.connecting.ready;} finally {this.connecting=undefined;}
  }

  private async open(launchApp:boolean):Promise<void> {
    try {
      const port=this.adapter.connectNative(this.hostName);
      this.port=port;
      this.adapter.addListener(port.onMessage,(message:any)=>this.receive(message));
      this.adapter.addListener(port.onDisconnect,(disconnectedPort?:any)=> {
        const error=disconnectedPort?.error || port?.error || this.adapter.runtime?.lastError;
        if(this.port!==port) return;
        const raw=error?.message || 'MossDL disconnected. Open the app and try again.';
        this.disconnect(raw,nativeHostErrorCode(raw));
      });
      await this.request(frameHello(this.adapter.extensionOrigin(),'',this.sessionRef,launchApp),'hello_ack');
      this.lastError=''; this.lastErrorCode=''; this.publish('connected');
    } catch(error) {
      const message=error instanceof Error ? error.message : 'Could not connect to MossDL.';
      const code=error instanceof ControllerError ? error.code : nativeHostErrorCode(message);
      this.disconnect(message,code);
      throw new ControllerError(this.lastError,this.lastErrorCode);
    }
  }

  private disconnect(reason:string,code=''):void {
    const port=this.port; this.port=undefined; this.lastError=reason; this.lastErrorCode=code;
    for(const pending of this.pending.values()) {clearTimeout(pending.timer);pending.reject(new ControllerError(reason,code));}
    this.pending.clear();
    try {port?.disconnect();} catch {report('port_cleanup_failed','already_disconnected');}
    this.publish('disconnected');
  }

  private request(frame:Record<string,unknown>,type:string):Promise<any> {
    return new Promise((resolve,reject)=> {
      if(!this.port) {reject(new ControllerError('MossDL is not connected.','disconnected'));return;}
      if(this.pending.size>=64) {reject(new ControllerError('MossDL is busy. Wait for current requests to finish.','busy'));return;}
      const id=String(frame.request_id);
      // Bounded acknowledgement deadline, not a delay used to guess readiness.
      const deadlineMs=frame.launch_app===true ? 20000 : type==='ack' ? 30000 : 10000;
      const timer=setTimeout(()=> {this.pending.delete(id);reject(new ControllerError('MossDL did not acknowledge the request. Try again in the app.','timeout'));},deadlineMs);
      this.pending.set(id,{resolve,reject,timer,type});
      try {this.port.postMessage(frame);} catch(error) {
        clearTimeout(timer);this.pending.delete(id);reject(error);
      }
    });
  }

  private receive(message:any):void {
    if(message?.version!==PROTOCOL_VERSION) {report('native_message_rejected','protocol_version');return;}
    const pending=this.pending.get(String(message.request_id));
    if(!pending) {report('native_message_ignored','unknown_request');return;}
    if(message.type!==pending.type && message.type!=='error') {report('native_message_rejected','unexpected_response_type');return;}
    clearTimeout(pending.timer);this.pending.delete(String(message.request_id));
    if(message.type==='error') {
      const code=String(message.error?.code ?? message.code ?? 'rejected');
      const detail=String(message.error?.message ?? message.message ?? 'MossDL rejected the request. Check the application for details.');
      pending.reject(new ControllerError(detail,code));
      if(code==='engine_offline') this.disconnect(detail,code);
    } else {
      pending.resolve(message);
    }
  }

  async captureMany(items:Record<string,unknown>[],{explicit}={explicit:true}):Promise<number> {
    if(items.length>2048) throw new Error('Select fewer than 2,049 links at a time.');
    const prefs=await loadPreferences(this.adapter);
    const unique=new Map<string,Record<string,unknown>>();
    for(const item of items) {
      if(!isEligibleRequest(item,{explicit})) {report('capture_rejected','unsupported_url_or_method');continue;}
      const candidate=normalizeCandidate(item,this.sessionRef);
      candidate.url=cleanTrackingUrl(String(item.url),prefs.cleanTracking);
      unique.set(String(candidate.url),candidate);
    }
    if(!unique.size) throw new Error('No supported HTTP or HTTPS download links were found.');
    try {await this.connect(explicit);}
    catch(error) {
      if(error instanceof ControllerError && ['host_forbidden','host_not_found'].includes(error.code)) {
        throw new Error('Native host unavailable. Open MossDL and repair the browser connection in Settings.');
      }
      throw error;
    }
    const candidates=[...unique.values()];let count=0;
    for(let offset=0;offset<candidates.length;offset+=MAX_CANDIDATES) {
      const chunk=candidates.slice(offset,offset+MAX_CANDIDATES);
      const pageUrl=String(chunk[0].page_url || chunk[0].url);
      const frame=frameBatch({request_id:createRequestId(),batch_id:createBatchId(),
        origin:{extension_origin:this.adapter.extensionOrigin(),page_origin:new URL(pageUrl).origin},
        page:{url:pageUrl},session_ref:this.sessionRef,candidates:chunk},explicit && offset===0);
      try {
        const ack=await this.request(frame,'ack');
        if(ack.batch_id!==frame.batch_id || !['accepted','replayed'].includes(ack.status) || ack.result?.accepted===false) throw new Error('MossDL declined the capture.');
        count+=chunk.length;
      } catch(error) {throw new Error(`${count ? `${count} links were accepted; the remaining links were not confirmed. ` : ''}${error instanceof Error?error.message:'Capture failed.'}`);}
    }
    this.statsTail=this.statsTail.then(async()=> {
      const data=await callApi(this.adapter,this.adapter.storage.local,'get','stats');
      await callApi(this.adapter,this.adapter.storage.local,'set',{stats:{capturedCount:Number(data?.stats?.capturedCount || 0)+count}});
    }).catch(()=>report('stats_update_failed','browser_storage'));
    await this.statsTail;
    return count;
  }

  async syncSession(session:{domain:string;page_url:string;cookies:Record<string,unknown>[]}):Promise<Record<string,any>> {
    await this.connect();
    const ack=await this.request({version:PROTOCOL_VERSION,type:'session_sync',request_id:createRequestId(),
      origin:{extension_origin:this.adapter.extensionOrigin(),page_origin:new URL(session.page_url).origin},
      session:{...session,user_agent:globalThis.navigator?.userAgent || ''}},'session_sync_ack');
    return ack?.result ?? {domain:session.domain,cookie_count:session.cookies.length};
  }

  async returnChallenge(handoff:Record<string,unknown>):Promise<void> {
    await this.connect();
    const ack=await this.request({version:PROTOCOL_VERSION,type:'challenge_return',request_id:createRequestId(),handoff},'challenge_return_ack');
    if(ack.result?.outcome!=='accepted') throw new Error('MossDL rejected or expired this browser handoff.');
  }
}
