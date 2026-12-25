import React, { useState, useRef, useLayoutEffect, useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { Page } from "../types";
import { Icon, ic } from "../icons";
import { preloadPage } from "./FigmaRouter";

export const Sidebar = React.memo(function Sidebar({
  page,
  setPage,
  captchaCount = 0,
  captureCount = 0,
}: {
  page: Page;
  setPage: (p: Page) => void;
  captchaCount?: number;
  captureCount?: number;
}) {
  const { t, i18n } = useTranslation();

  const items: { id: Page; icon: string; label: string }[] = useMemo(
    () => [
      { id: "downloads", icon: ic.download, label: t("nav.downloads") },
      { id: "explore", icon: ic.globe, label: t("nav.explore") },
      { id: "captchas", icon: ic.captchas, label: t("nav.captchas") },
      { id: "routes", icon: ic.routes, label: t("nav.connections") },
      { id: "history", icon: ic.history, label: t("nav.history") },
      { id: "settings", icon: ic.settings, label: t("nav.settings") },
    ],
    [t],
  );

  // Dynamically hide labels when any localized label overflows the sidebar.
  const [showLabels, setShowLabels] = useState(true);
  const probeRef = useRef<HTMLDivElement>(null);
  const asideRef = useRef<HTMLElement>(null);

  useLayoutEffect(() => {
    const check = () => {
      if (!probeRef.current || !asideRef.current) return;
      const available = asideRef.current.clientWidth - 12;
      let maxWidth = 0;
      for (const child of Array.from(probeRef.current.children)) {
        maxWidth = Math.max(maxWidth, (child as HTMLElement).scrollWidth);
      }
      setShowLabels(maxWidth <= available);
    };
    check();
    const ro = new ResizeObserver(check);
    if (asideRef.current) ro.observe(asideRef.current);
    ro.observe(document.documentElement);
    return () => ro.disconnect();
  }, [i18n.language, items]);

  return (
    <aside
      ref={asideRef}
      className="app-sidebar flex flex-col w-[88px] shrink-0 py-2"
    >
      {/* Hidden probes to measure every localized label's true pixel width */}
      <div
        ref={probeRef}
        aria-hidden="true"
        style={{
          position: "absolute",
          visibility: "hidden",
          pointerEvents: "none",
          display: "flex",
          flexDirection: "column",
        }}
      >
        {items.map((item) => (
          <span
            key={item.id}
            className="nav-item-label"
            style={{
              fontSize: "11px",
              fontWeight: 600,
              letterSpacing: "0.01em",
              whiteSpace: "nowrap",
            }}
          >
            {item.label}
          </span>
        ))}
      </div>

      <div className="flex-1 flex flex-col gap-1 px-1.5">
        {items.map((item) => {
          const active = page === item.id;
          const isCaptchaItem = item.id === "captchas";
          const isCaptureItem = item.id === "explore";
          const showBadge = (isCaptchaItem && captchaCount > 0) || (isCaptureItem && captureCount > 0);
          const badgeCount = isCaptchaItem ? captchaCount : captureCount;
          const badgeClass = isCaptchaItem ? "bg-amber-500 text-black" : "bg-sky-500 text-white";
          const badgeTitle = t("common.itemCount", { count: badgeCount });

          return (
            <button
              key={item.id}
              data-tour={`nav-${item.id}`}
              onClick={() => setPage(item.id)}
              onPointerEnter={() => preloadPage(item.id)}
              onFocus={() => preloadPage(item.id)}
              className={`nav-item ${active ? "active" : ""} ${isCaptchaItem ? "nav-item-captcha" : ""} ${showBadge ? "has-pending" : ""} relative flex flex-col items-center py-3 rounded-md w-full`}
              style={{ gap: showLabels ? "6px" : "0" }}
              title={item.label}
            >
              <div className="relative">
                <Icon d={item.icon} size={showLabels ? 17 : 19} />
                {showBadge && (
                  <span
                    className={`absolute -top-1.5 -end-2 px-1 min-w-[16px] h-[16px] rounded-full ${badgeClass} text-[10px] font-bold flex items-center justify-center animate-pulse`}
                    style={{ fontVariantNumeric: "tabular-nums" }}
                    title={badgeTitle}
                  >
                    {badgeCount}
                  </span>
                )}
              </div>
              {showLabels && (
                <span
                  className="nav-item-label truncate max-w-full px-0.5"
                  style={{
                    fontSize: "11px",
                    fontWeight: 600,
                    letterSpacing: "0.01em",
                    lineHeight: 1.15,
                  }}
                >
                  {item.label}
                </span>
              )}
            </button>
          );
        })}
      </div>
    </aside>
  );
});
