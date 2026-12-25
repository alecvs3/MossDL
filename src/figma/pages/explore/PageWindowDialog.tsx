// A site's page shown inside MossDL, so the user can press its download button themselves.
// The engine sends pictures of the page and presses where the user clicked. It blocks
// adverts, and nothing can be typed, so no password passes through here.
import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { actOnPageWindow, lookAtPageWindow, openPageWindow, type PageWindowView } from "../../../api";
import { clickShare } from "../../../lib/clickPicture";
import { emitLog } from "../../../lib/telemetry";
import { OVERLAY_ID } from "../../ui/ActionMenu";
import type { PageToShow } from "./pageToShow";
import "./pageWindow.css";

const LOOK_EVERY_MS = 350;
const SCROLL_EVERY_MS = 150;
const ENDED = ["found", "closed", "failed"];
const NOTICES = { changed: "exploreExt.pageChanged", advert_closed: "exploreExt.pageAdvertClosed" } as const;

export function PageWindowDialog({ page, onFound, onClose, openExternal }: {
  page: PageToShow;
  onFound: (found: { url: string; page: string }) => void;
  onClose: () => void;
  openExternal: (url: string) => void;
}) {
  const { t } = useTranslation();
  const [view, setView] = useState<PageWindowView | null>(null);
  const [image, setImage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const dialog = useRef<HTMLDivElement>(null);
  const picture = useRef<HTMLImageElement>(null);
  const session = useRef("");
  const shown = useRef(0);
  const wheel = useRef<{ by: number; x: number; y: number; timer?: number }>({ by: 0, x: 0.5, y: 0.5 });
  const found = useRef(onFound);
  found.current = onFound;

  useEffect(() => {
    let live = true;
    let timer: number | undefined;
    const fail = (e: unknown) => {
      void emitLog("WARNING", "ui:explore", "The page could not be shown", { url: page.url }, e);
      if (live) setError(e instanceof Error ? e.message : String(e));
    };
    const look = async (known: number): Promise<void> => {
      const next = await lookAtPageWindow(session.current, known);
      if (!live) return;
      if (next.image) { setImage(next.image); shown.current = next.version; }
      setView(next);
      if (next.state === "found" && next.found) found.current(next.found);
      if (!ENDED.includes(next.state)) timer = window.setTimeout(() => void look(next.version).catch(fail), LOOK_EVERY_MS);
    };
    dialog.current?.focus();
    openPageWindow(page.url, page.sourceUrl).then(({ session: id }) => {
      session.current = id;
      if (live) return look(0);
      return actOnPageWindow(id, "close").then(() => undefined);
    }).catch(fail);
    return () => {
      live = false;
      window.clearTimeout(timer);
      window.clearTimeout(wheel.current.timer);
      if (session.current) actOnPageWindow(session.current, "close").catch(fail);
    };
  }, [page.url, page.sourceUrl]);

  const open = view?.state === "open" && !error;
  const act = (action: "press" | "scroll" | "back", details: { x?: number; y?: number; by?: number } = {}) => {
    if (!open) return;
    actOnPageWindow(session.current, action, { version: shown.current, ...details })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  };
  const scroll = (by: number, at = { x: 0.5, y: 0.5 }) => {
    const w = wheel.current;
    Object.assign(w, at, { by: w.by + by });
    w.timer ??= window.setTimeout(() => {
      act("scroll", { x: w.x, y: w.y, by: w.by });
      w.by = 0;
      w.timer = undefined;
    }, SCROLL_EVERY_MS);
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    e.stopPropagation();
    const by = { ArrowDown: 80, ArrowUp: -80, PageDown: 600, PageUp: -600 }[e.key];
    if (e.key === "Escape") onClose();
    else if (by) { e.preventDefault(); scroll(by); }
  };

  const ended = error ?? (view?.state === "failed"
    ? t(view.reason === "own_browser_only" ? "exploreExt.pageOwnBrowser" : "exploreExt.pageNotLoaded")
    : view?.state === "closed" ? t("exploreExt.pageClosed") : null);
  const notice = view?.notice ? NOTICES[view.notice] : null;
  const title = view?.host || new URL(page.url).hostname;

  const stop = (e: React.SyntheticEvent) => e.stopPropagation(); // events still reach the React parent
  return createPortal(
    <div className="modal-overlay" onMouseDown={stop} onClick={stop} onContextMenu={stop}>
      <div ref={dialog} className="modal-panel pw-dialog" role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} onKeyDown={onKeyDown}>
        <h2>{title}</h2>
        <p role="status">{ended ?? (notice ? t(notice) : t("exploreExt.pageHint"))}</p>
        <div className="pw-page">
          {image ? (
            <img ref={picture} src={image} alt={title} draggable={false} aria-disabled={!open}
              onClick={(e) => { const at = clickShare(e, e.currentTarget.getBoundingClientRect()); if (at) act("press", at); }}
              onWheel={(e) => { const at = clickShare(e, e.currentTarget.getBoundingClientRect()); if (at) scroll(e.deltaMode === 1 ? e.deltaY * 32 : e.deltaY, at); }} />
          ) : !ended && <span>{t("exploreExt.pageOpening")}</span>}
        </div>
        <div className="pw-foot">
          <button type="button" className="ui-btn sm" disabled={!open || !view?.can_go_back} onClick={() => act("back")}>{t("common.back")}</button>
          <span className="grow" />
          <button type="button" className="ui-btn sm" onClick={() => { openExternal(page.url); onClose(); }}>{t("routesExt.openInBrowser")}</button>
          <button type="button" className="ui-btn sm" onClick={onClose}>{t("common.close")}</button>
        </div>
      </div>
    </div>,
    document.getElementById(OVERLAY_ID) ?? document.body
  );
}
