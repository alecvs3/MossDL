export const BROWSER_TARGETS = ["chrome", "edge", "firefox"] as const;

export function nativeHostErrorCode(message=''):string {
  if(/forbidden/i.test(message)) return 'host_forbidden';
  if(/not found|no such native application/i.test(message)) return 'host_not_found';
  return 'disconnected';
}

function namespace(): Record<string, any> {
  const root = globalThis as any;
  // Prefer chrome for callback-based compatibility (supported in both Chrome and Firefox),
  // falling back to browser (WebExtensions standard).
  const api = root.chrome ?? root.browser;
  if (!api) throw new Error("browser extension API is unavailable");
  return api;
}

export function createBrowserAdapter(target?: string): Record<string, any> {
  const root = globalThis as any;
  const api = namespace();
  const isFirefox = Boolean(root.browser?.runtime?.getBrowserInfo || api.runtime?.getBrowserInfo);
  const resolvedTarget = target ?? (isFirefox ? "firefox" : "chromium");
  if (resolvedTarget !== "chromium" && !BROWSER_TARGETS.includes(resolvedTarget as any)) {
    throw new Error(`unsupported browser adapter: ${resolvedTarget}`);
  }
  return {
    target: resolvedTarget,
    runtime: api.runtime,
    storage: api.storage,
    tabs: api.tabs,
    webRequest: api.webRequest,
    downloads: api.downloads,
    contextMenus: api.contextMenus,
    cookies: api.cookies,
    notifications: api.notifications,
    permissions: api.permissions,
    connectNative: (hostName: string) => api.runtime.connectNative(hostName),
    extensionOrigin: () => String(api.runtime.getURL("")).replace(/\/$/, ""),
    addListener: (event: any, listener: (...args: any[]) => void, ...extra: any[]) => event?.addListener?.(listener, ...extra),
  };
}

/** Direct-call helper so static store analyzers see explicit API member calls (e.g. cookies.getAll). */
export function invokeApi<T = any>(
  adapter: Record<string, any>,
  invoke: (callback: (value: T) => void) => any,
): Promise<T> {
  return new Promise((resolve, reject) => {
    try {
      let settled = false;
      const maybePromise = invoke((value: T) => {
        if (settled) return;
        settled = true;
        const error = adapter.runtime?.lastError;
        if (error) reject(new Error(error.message || "Browser API call failed"));
        else resolve(value);
      });
      if (maybePromise && typeof maybePromise.then === "function") {
        maybePromise.then(
          (val: T) => { if (!settled) { settled = true; resolve(val); } },
          (err: any) => { if (!settled) { settled = true; reject(err); } },
        );
      }
    } catch (error) {
      reject(error);
    }
  });
}

/** chrome namespace callbacks work in Chrome and Firefox; consume lastError exactly once. */
export function callApi(adapter: Record<string, any>, owner: any, method: string, ...args: any[]): Promise<any> {
  if (typeof owner?.[method] !== "function") {
    return Promise.reject(new Error(`Browser capability unavailable: ${method}`));
  }
  return invokeApi(adapter, (callback) => owner[method](...args, callback));
}

export function detectBrowserTarget(): "chrome" | "edge" | "firefox" {
  const root = globalThis as any;
  if (root.browser?.runtime?.getBrowserInfo || root.chrome?.runtime?.getBrowserInfo) return "firefox";
  const ua = String(root.navigator?.userAgent ?? "").toLowerCase();
  return ua.includes("edg/") ? "edge" : "chrome";
}
