import {createBrowserAdapter, callApi} from './browserApi.ts';
export interface Preferences {mediaOverlays:boolean;interceptDownloads:boolean;cleanTracking:boolean;streamSniffer:boolean}
export const DEFAULT_PREFERENCES: Preferences = {mediaOverlays:true,interceptDownloads:false,cleanTracking:true,streamSniffer:false};
export async function loadPreferences(adapter = createBrowserAdapter()): Promise<Preferences> {
  const data = await callApi(adapter,adapter.storage.local,'get','preferences');
  const prefs = {...DEFAULT_PREFERENCES};
  for(const key of Object.keys(prefs) as (keyof Preferences)[]) {
    if(typeof data?.preferences?.[key] === 'boolean') prefs[key] = data.preferences[key];
  }
  return prefs;
}
export function cleanTrackingUrl(raw:string,enabled:boolean):string {
  const url = new URL(raw);
  if(!['https:','http:'].includes(url.protocol) || url.username || url.password) throw new Error('Use an HTTP or HTTPS link without embedded credentials.');
  // Signed URLs must remain byte-for-byte intact, including order and encoding.
  if(!enabled || [...url.searchParams.keys()].some(key=>/^(sig(nature)?|token|auth|expir|x-amz-|x-goog-|__cf_chl_|policy$|key-pair-id$|hmac$|hash$|jwt$|access_token$|hdnea$|hdnts$|awsaccesskeyid$|googleaccessid$)/i.test(key))) return raw;
  if(!url.search) return raw;
  const [beforeFragment, ...fragment] = raw.split('#');
  const queryStart = beforeFragment.indexOf('?');
  const fields = beforeFragment.slice(queryStart + 1).split('&');
  const kept = fields.filter(field => {
    const key = new URLSearchParams('k=' + field.split('=', 1)[0]).get('k') || '';
    return !/^(utm_(source|medium|campaign|id|term|content|source_platform|creative_format|marketing_tactic)|fbclid|gclid)$/i.test(key);
  });
  if(kept.length === fields.length) return raw;
  const base = beforeFragment.slice(0, queryStart);
  return [base + (kept.length ? '?' + kept.join('&') : ''), ...fragment].join('#');
}
