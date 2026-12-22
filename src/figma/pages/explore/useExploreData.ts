// Engine work behind Explore: page crawls and following links further.
// Results are kept exactly as the engine returned them; the tree is derived.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelExploreSearch,
  crawlPageMatrix,
  followDownload,
  resolveShortlink,
  type CrawlPageMatrixResponse,
  type ExploreAuthPayload,
  type FollowButtonHint,
  type ShortlinkResolutionResult,
} from "../../../api";
import { useSolverProgress } from "./useSolverProgress";
import { emitLog } from "../../../lib/telemetry";
import type { CrawlRecord, ExploreNode } from "./exploreModel";
import { searchNotice } from "./exploreRated";
import { belongsToCrawl, maxCrawlSeq, readExploreSession, writeExploreSession } from "./exploreSession";

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));
const normalizeUrl = (u?: string | null) => (u || "").trim().split("#")[0].replace(/\/+$/, "");

export interface ExploreBanner {
  text: string;
  tone: "info" | "warn";
  verificationUrl?: string;
  gateType?: string;
  retryFollow?: { node: ExploreNode; autoExploreFinal: boolean };
  retry?: { crawlId: string; url: string; sourceUrl?: string; wanted?: string };
}

export function useExploreData() {
  const [initialSession] = useState(() => readExploreSession());
  const [crawls, setCrawls] = useState<CrawlRecord[]>(() => initialSession.crawls);
  const [resolutions, setResolutions] = useState<Record<string, ShortlinkResolutionResult>>(() => initialSession.resolutions);
  const [resolveErrors, setResolveErrors] = useState<Record<string, string>>({});
  const [resolving, setResolving] = useState<Set<string>>(new Set());
  const [terminalNodes, setTerminalNodes] = useState<Record<string, string>>(() => initialSession.terminalNodes);
  const [banner, setBanner] = useState<ExploreBanner | null>(null);
  const seq = useRef(maxCrawlSeq(initialSession.crawls));
  const hasMountedRef = useRef(false);
  const { progress, track, requestsFor } = useSolverProgress();

  // Persist Explore state across dev reloads & restarts; never clear on unmount.
  useEffect(() => {
    if (!hasMountedRef.current) {
      hasMountedRef.current = true;
      return;
    }
    writeExploreSession({ crawls, resolutions, terminalNodes });
  }, [crawls, resolutions, terminalNodes]);

  const dismissBanner = useCallback(() => setBanner(null), []);
  const showBanner = useCallback((text: string, tone: "info" | "warn" = "info") => setBanner({ text, tone }), []);
  const markTerminal = useCallback((nodeId: string, label: string, reason: string) => {
    setTerminalNodes((all) => ({ ...all, [nodeId]: reason }));
    setBanner({ text: `“${label}” is the final item — ${reason}`, tone: "info" });
  }, []);

  const runCrawl = useCallback(async (id: string, url: string, headless: boolean, auth?: ExploreAuthPayload, sourceUrl?: string, wanted?: string) => {
    try {
      const response = await track(id, (request) => crawlPageMatrix(url, headless, auth, sourceUrl, request, wanted));
      setCrawls((all) => all.map((c) => (c.id === id ? { ...c, response, loading: false, error: undefined } : c)));
      if (response.gated && response.terminal_reason) {
        setBanner({
          text: response.terminal_reason, tone: "warn", verificationUrl: response.verification_url || response.url || url,
          gateType: response.gate_type ?? "verification_gate", retry: { crawlId: id, url, sourceUrl, wanted },
        });
      } else if (wanted) {
        const notice = searchNotice(response);
        if (notice) setBanner(notice);
      }
      return response;
    } catch (error) {
      void emitLog("WARNING", "ui:explore", "Crawl failed", { url, headless }, error);
      setCrawls((all) => all.map((c) => (c.id === id ? { ...c, loading: false, error: message(error) } : c)));
      return null;
    }
  }, [track]);

  // Mirror of `crawls` so explore() can decide the id synchronously.
  const crawlsRef = useRef<CrawlRecord[]>([]);
  crawlsRef.current = crawls;
  const inflightCrawlsRef = useRef<Map<string, Promise<CrawlPageMatrixResponse | null>>>(new Map());

  const collectDescendantCrawlIds = useCallback((crawlId: string) => {
    const doomed = new Set([crawlId]);
    const inside = (parentId: string) => [...doomed].some((d) => parentId === `crawl:${d}` || parentId.includes(`:${d}:`) || parentId.startsWith(`${d}/`));
    for (let grew = true; grew;) {
      grew = false;
      for (const c of crawlsRef.current) {
        if (!doomed.has(c.id) && c.parentId && inside(c.parentId)) { doomed.add(c.id); grew = true; }
      }
    }
    return doomed;
  }, []);

  const clearCrawlDerivedState = useCallback((crawlIds: Set<string>) => {
    const isDoomedNode = (nodeId: string) => [...crawlIds].some((d) => belongsToCrawl(nodeId, d));
    setResolutions((all) => Object.fromEntries(Object.entries(all).filter(([k]) => !isDoomedNode(k))));
    setResolveErrors((all) => Object.fromEntries(Object.entries(all).filter(([k]) => !isDoomedNode(k))));
    setTerminalNodes((all) => Object.fromEntries(Object.entries(all).filter(([k]) => !isDoomedNode(k))));
  }, []);

  /** Explores a page. Exploring the same URL from the same place refreshes it in place. */
  const explore = useCallback((url: string, options: { headless?: boolean; parentId?: string; sourceUrl?: string; auth?: ExploreAuthPayload; request?: string } = {}) => {
    const headless = Boolean(options.headless);
    const dedupeKey = `${options.parentId ?? ""}::${url}::${headless ? 1 : 0}::${options.request ?? ""}`;
    const inflight = inflightCrawlsRef.current.get(dedupeKey);
    if (inflight) {
      return inflight;
    }
    const existing = crawlsRef.current.find((c) => c.url === url && c.parentId === options.parentId);
    const id = existing?.id ?? `x${++seq.current}`;
    const record: CrawlRecord = { id, url, parentId: options.parentId, loading: true, headless, startedAt: Date.now(), request: options.request };
    let next: CrawlRecord[];
    if (existing) {
      const stale = collectDescendantCrawlIds(id);
      clearCrawlDerivedState(stale);
      // Drop stale child crawls under the refreshed parent while keeping `id` in place.
      next = crawlsRef.current
        .filter((c) => c.id === id || !stale.has(c.id))
        .map((c) => (c.id === id ? {
          ...c, loading: true, headless, error: undefined, request: options.request,
          // An answer to a different question must not stay on screen while the new one is worked out.
          response: c.request === options.request ? c.response : undefined,
        } : c));
    } else {
      next = [...crawlsRef.current, record];
    }
    crawlsRef.current = next;
    setCrawls(next);
    const promise = runCrawl(id, url, headless, options.auth, options.sourceUrl, options.request).finally(() => {
      inflightCrawlsRef.current.delete(dedupeKey);
    });
    inflightCrawlsRef.current.set(dedupeKey, promise);
    return promise;
  }, [clearCrawlDerivedState, collectDescendantCrawlIds, runCrawl]);

  /** Asks the engine to stop; the running call then returns what it had found. */
  const stopSearch = useCallback(async (crawlId: string) => {
    for (const request of requestsFor(crawlId)) {
      try {
        await cancelExploreSearch(request);
      } catch (error) {
        void emitLog("WARNING", "ui:explore", "Could not stop the search", { crawlId }, error);
        setBanner({ text: `Could not stop the search — ${message(error)}`, tone: "warn" });
      }
    }
  }, [requestsFor]);

  const removeCrawl = useCallback((crawlId: string) => {
    const doomed = collectDescendantCrawlIds(crawlId);
    setCrawls((all) => all.filter((c) => !doomed.has(c.id)));
    clearCrawlDerivedState(doomed);
  }, [clearCrawlDerivedState, collectDescendantCrawlIds]);

  /** Follows a row further, using whichever engine path fits it: the resolver
   *  for shortlinks and form posts, the browser for buttons (clicking through
   *  mirrors and countdowns to the file), a page crawl for plain links. */
  const follow = useCallback(async (n: ExploreNode, headless = false, auth?: ExploreAuthPayload, autoExploreFinal = true) => {
    if (terminalNodes[n.id]) {
      setBanner({ text: `“${n.label}” is the final item — ${terminalNodes[n.id]}`, tone: "info" });
      return;
    }
    const el = n.origin.kind === "matrix" ? n.origin.element : null;
    // A script-only button has no URL: start from its page; the follower finds it.
    const pageUrl = n.type === "button" && el?.found_on ? el.found_on : n.origin.kind === "matrix" ? crawlsRef.current.find((c) => c.id === (n.origin as { crawlId: string }).crawlId)?.url : undefined;
    const target = n.url || pageUrl;
    if (!target) {
      void emitLog("WARNING", "ui:explore", "Follow skipped: no target URL", { nodeId: n.id, label: n.label });
      markTerminal(n.id, n.label, "no destination URL to follow.");
      return;
    }
    const isFinalChild = n.id.endsWith("/final");
    const viaResolver = Boolean(el && !isFinalChild && (el.is_shortlink || el.method === "POST") && !headless);
    const viaBrowser = !viaResolver && (headless || n.type === "button");
    if (!viaResolver && !viaBrowser) {
      const response = await explore(target, { parentId: n.id, sourceUrl: pageUrl, headless, auth });
      if (response && !response.gated) {
        const hasUseful = response.elements.some((item) => item.followable !== false || (item.file_kind && item.file_kind !== "other"));
        if (response.terminal || response.elements.length === 0 || !hasUseful) {
          const deadCrawl = crawlsRef.current.find((c) => c.url === target && c.parentId === n.id);
          if (deadCrawl) removeCrawl(deadCrawl.id);
          markTerminal(n.id, n.label, response.terminal_reason || "no further links or downloads found.");
        }
      }
      return;
    }
    setResolving((s) => new Set(s).add(n.id));
    try {
      const buttonHint: FollowButtonHint | undefined = viaBrowser && el && el.multipart_format !== "declared_text_link" && !isFinalChild && pageUrl
        ? {
            text: el.text || n.label,
            ...(el.form_data?.link_key ? { link_key: el.form_data.link_key } : {}),
            ...(el.tag === "a" && el.target_url ? { href: el.target_url } : {}),
            ...(el.element_id ? { element_id: el.element_id } : {}),
            tag: el.tag,
            ...(el.element_classes && el.element_classes.length > 0 ? { classes: el.element_classes } : {}),
          }
        : undefined;
      const sameOrigin = (a: string, b: string) => {
        try { return new URL(a).origin === new URL(b).origin; } catch { return false; }
      };
      const browserStart = buttonHint && pageUrl ? pageUrl : target;
      const result: ShortlinkResolutionResult = await track(n.id, (request) => viaBrowser
        ? followDownload(browserStart, sameOrigin(browserStart, target) ? auth : undefined, buttonHint, request)
        : resolveShortlink(isFinalChild ? target : el!.target_url, undefined, isFinalChild ? "GET" : el!.method, isFinalChild ? undefined : el!.form_data, true, request));
      if (result.captcha) {
        const verificationUrl = result.final_url || target;
        if (!viaBrowser) {
          const page = await explore(verificationUrl, { parentId: n.id, headless: true, auth: sameOrigin(verificationUrl, target) ? auth : undefined });
          if (page && (!page.terminal || page.gated)) return;
        }
        setBanner({ text: "Complete verification in your browser, then retry Explore with the verified session.", tone: "warn", verificationUrl,
          retryFollow: { node: n, autoExploreFinal } });
        return;
      }
      if (!result.direct_url && !result.filename && result.error) {
        setResolveErrors((all) => ({ ...all, [n.id]: result.error! }));
        setBanner({
          text: `Could not follow “${n.label}” — ${result.error}`,
          tone: "warn",
          verificationUrl: (result.gated && result.final_url) ? result.final_url : (el?.method === "POST" ? pageUrl : undefined),
          gateType: result.gated ? (result.outcome ?? "monetized_ad_gate") : undefined,
        });
        return;
      }
      const reachedDeadEnd =
        !result.direct_url &&
        !result.filename &&
        !result.captcha &&
        normalizeUrl(result.final_url) === normalizeUrl(target);
      if (reachedDeadEnd) {
        markTerminal(n.id, n.label, "no further links or downloads found.");
      } else {
        setResolutions((all) => ({ ...all, [n.id]: result }));
        setResolveErrors(({ [n.id]: _cleared, ...rest }) => rest);
        const destUrl = result.direct_url || result.final_url;
        if (autoExploreFinal && viaResolver && !result.direct_url && !result.filename && result.final_url && normalizeUrl(result.final_url) !== normalizeUrl(target)) {
          const sameOrigin = (() => {
            try { return new URL(result.final_url).origin === new URL(target).origin; } catch { return false; }
          })();
          void explore(result.final_url, { parentId: `${n.id}/final`, sourceUrl: target, headless: false, auth: sameOrigin ? auth : undefined });
        }
        return destUrl;
      }
    } catch (error) {
      void emitLog("WARNING", "ui:explore", viaBrowser ? "Following in the browser failed" : "Shortlink resolution failed", { url: target }, error);
      setResolveErrors((all) => ({ ...all, [n.id]: message(error) }));
    } finally {
      setResolving((s) => { const next = new Set(s); next.delete(n.id); return next; });
    }
  }, [explore, markTerminal, removeCrawl, terminalNodes, track]);

  const retryVerification = useCallback(async () => {
    const retry = banner?.retry;
    setBanner(null);
    if (banner?.retryFollow) {
      const { node, autoExploreFinal } = banner.retryFollow;
      await follow(node, true, { use_saved: true }, autoExploreFinal);
      return;
    }
    if (!retry) {
      if (banner?.verificationUrl) await explore(banner.verificationUrl, { headless: true });
      return;
    }
    if (!crawlsRef.current.some((c) => c.id === retry.crawlId)) {
      showBanner("This page was removed. Explore it again to continue.", "info");
      return;
    }
    setCrawls((all) => all.map((c) => c.id === retry.crawlId
      ? { ...c, loading: true, headless: true, error: undefined } : c));
    // Resolve saved access in the engine for this URL. Never carry the toolbar's
    // credentials from the previous site into a redirect or a child crawl.
    await runCrawl(retry.crawlId, retry.url, true, { use_saved: true }, retry.sourceUrl, retry.wanted);
  }, [banner, explore, follow, runCrawl, showBanner]);

  return { crawls, progress, resolutions, resolveErrors, resolving, terminalNodes, banner, dismissBanner, showBanner, explore, stopSearch, follow, removeCrawl, retryVerification };
}
