import React, { useState, useRef, useEffect, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { SiteIcon } from "../ui/SiteIcon";
import { createPortal } from "react-dom";
import type { DownloadWithHistory } from "../types";
import { fmtBytes, pct } from "../types";
import { Icon, ic, detectProvider, providerLabel } from "../icons";
import { shouldRenderNowPlaying } from "../../lib/layout";
import { partitionMultiPartItems } from "../../lib/multipart";
import { canPerformTransferAction, normalizeTaskStatus } from "../commands";
import { isPausablePart, isResumablePart, isRunningPart } from "../packageActions";

export const NowPlayingBar = React.memo(function NowPlayingBar({
  downloads,
  onTaskAction,
  onBulkAction,
  onOpenSheet,
  statusText,
}: {
  downloads: DownloadWithHistory[];
  onTaskAction?: (task: DownloadWithHistory, action: "pause" | "resume" | "stop" | "restart") => void;
  onBulkAction?: (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => void;
  onOpenSheet: (id: string) => void;
  statusText?: string;
}) {
  const { t } = useTranslation();
  const [focusId, setFocusId] = useState<string | null>(null);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [recentlyStopped, setRecentlyStopped] = useState<DownloadWithHistory | null>(null);
  const [menuPosition, setMenuPosition] = useState<{ left: number; bottom: number } | null>(null);
  const titleRef = useRef<HTMLDivElement>(null);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const timeoutRef = useRef<number | null>(null);

  const active = useMemo(
    () => downloads.filter((d) => ["downloading", "paused", "queued"].includes(d.status)),
    [downloads]
  );
  const defaultFocused = useMemo(
    () => [...active].reverse().find((d) => d.status === "downloading") ?? active[active.length - 1] ?? null,
    [active]
  );
  const focused =
    recentlyStopped ??
    (focusId ? active.find((d) => d.id === focusId) : null) ??
    defaultFocused;

  const focusedId = focused?.id ?? null;
  const focusedPackage = useMemo(() => {
    if (!focusedId) return undefined;
    return partitionMultiPartItems(downloads).packages.find((pkg) =>
      pkg.items.some((t) => t.id === focusedId)
    );
  }, [downloads, focusedId]);

  useEffect(() => {
    if (focusId && !active.find((d) => d.id === focusId) && !recentlyStopped) {
      setFocusId(null);
    }
  }, [active, focusId, recentlyStopped]);

  useEffect(
    () => () => {
      if (timeoutRef.current) window.clearTimeout(timeoutRef.current);
    },
    []
  );

  useEffect(() => {
    if (!dropdownOpen) return;
    const handler = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        titleRef.current &&
        !titleRef.current.contains(target) &&
        dropdownRef.current &&
        !dropdownRef.current.contains(target)
      ) {
        setDropdownOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDropdownOpen(false);
    };
    document.addEventListener("mousedown", handler);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", handler);
      document.removeEventListener("keydown", onKey);
    };
  }, [dropdownOpen]);

  if (!focused || !shouldRenderNowPlaying(focused.status, Boolean(recentlyStopped))) return null;

  const p = pct(focused);
  const provider = detectProvider(focused.url, focused.provider);
  const canExpand = active.length > 1;
  const commandStatus = normalizeTaskStatus(focused.status);
  const packagePeers = focusedPackage ? focusedPackage.items : [focused];
  const pausablePeers = packagePeers.filter(isPausablePart);
  const resumablePeers = packagePeers.filter(isResumablePart);
  const canPause = packagePeers.some(isRunningPart) || canPerformTransferAction(commandStatus, "pause");
  const canResume = (!canPause && resumablePeers.length > 0) || canPerformTransferAction(commandStatus, "resume");
  const showRestart = recentlyStopped?.id === focused.id && canPerformTransferAction(commandStatus, "restart");

  const runForFocusedScope = (action: "pause" | "resume", targets: DownloadWithHistory[]) => {
    if (targets.length > 1 && onBulkAction) {
      onBulkAction(action, targets.map((t) => t.id));
    } else if (targets.length === 1) {
      onTaskAction?.(targets[0], action);
    } else {
      onTaskAction?.(focused, action);
    }
  };

  const toggleFocused = () => {
    if (canPause) {
      runForFocusedScope("pause", pausablePeers);
    } else if (canResume) {
      runForFocusedScope("resume", resumablePeers);
    }
  };
  const stopFocused = () => {
    // Stop concretely pauses the transfer (or every active/queued part of a multi-part package).
    setRecentlyStopped(null);
    runForFocusedScope("pause", pausablePeers);
  };
  const runRestart = () => {
    setRecentlyStopped(null);
    onTaskAction?.(focused, "restart");
  };
  const openFromBackground = (event: React.MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    if (target.closest("button, a, input, select, textarea, [role='button'], [data-interactive-control='true']"))
      return;
    onOpenSheet(focused.id);
  };
  const toggleDropdown = () => {
    if (!titleRef.current || !canExpand) return;
    const rect = titleRef.current.getBoundingClientRect();
    setMenuPosition({ left: rect.left, bottom: window.innerHeight - rect.top + 8 });
    setDropdownOpen((open) => !open);
  };

  return (
    <div className="now-playing-bar" onClick={openFromBackground}>
      {statusText && (
        <div
          className="ui-pulse-slow"
          style={{
            display: "flex",
            alignItems: "center",
            gap: "8px",
            padding: "0 14px",
            height: "100%",
            color: "#60a5fa",
            fontSize: "11px",
            fontWeight: 600,
          }}
        >
          <span style={{ fontSize: "13px" }}>⟳</span>
          {statusText}
        </div>
      )}
      {!statusText && (
      <>
      {/* title pill — doubles as dropdown trigger when multiple active */}
      <div ref={titleRef} className="now-playing-title" style={{ position: "relative" }}>
        <div
          onClick={toggleDropdown}
          data-interactive-control="true"
          style={{
            display: "flex",
            alignItems: "center",
            gap: "8px",
            padding: "4px 8px 4px 6px",
            borderRadius: "7px",
            cursor: canExpand ? "pointer" : "default",
            transition: "background 0.12s",
            width: "100%",
          }}
          onMouseEnter={(e) => {
            if (canExpand) e.currentTarget.style.background = "var(--surface-08)";
          }}
          onMouseLeave={(e) => {
            e.currentTarget.style.background = "transparent";
          }}
        >
          <SiteIcon url={focused.url} size={14} />
          <div className="min-w-0">
            <p
              className="truncate"
              style={{
                fontSize: "11.5px",
                fontWeight: 600,
                color: "var(--ink-90)",
                lineHeight: 1.2,
                maxWidth: "160px",
              }}
              title={focused.name}
            >
              {focused.name}
            </p>
            <p style={{ fontSize: "10px", color: "var(--ink-45)", marginTop: "1px", lineHeight: 1.1 }}>
              {providerLabel(provider)}
            </p>
          </div>
          {canExpand && (
            <Icon
              d={ic.chevronDown}
              size={9}
              style={{
                flexShrink: 0,
                color: "var(--ink-45)",
                transform: dropdownOpen ? "rotate(180deg)" : "rotate(0deg)",
                transition: "transform 0.18s",
              }}
            />
          )}
        </div>

        {/* dropdown — opens upward above the bar */}
        {dropdownOpen &&
          createPortal(
            <div
              ref={dropdownRef}
              onMouseDown={(e) => e.stopPropagation()}
              style={{
                position: "fixed",
                bottom: menuPosition?.bottom ?? 60,
                left: menuPosition?.left ?? 8,
                background: "var(--surface-menu)",
                backdropFilter: "blur(24px) saturate(160%)",
                border: "1px solid var(--border-strong)",
                borderRadius: "10px",
                padding: "5px",
                minWidth: "300px",
                maxWidth: "400px",
                zIndex: 60,
                boxShadow: "0 12px 40px rgba(0,0,0,0.45)",
              }}
              className="now-playing-dropdown"
            >
              {active.map((dl) => {
                const dlP = pct(dl);
                const isFocused = dl.id === focused.id;
                return (
                  <button
                    key={dl.id}
                    type="button"
                    onClick={() => {
                      setRecentlyStopped(null);
                      setFocusId(dl.id);
                      setDropdownOpen(false);
                    }}
                    style={{
                      display: "flex",
                      alignItems: "flex-start",
                      gap: "9px",
                      width: "100%",
                      padding: "8px 10px",
                      borderRadius: "6px",
                      border: "none",
                      cursor: "pointer",
                      background: isFocused ? "var(--accent-soft)" : "transparent",
                      color: "var(--ink-85)",
                      textAlign: "left",
                      transition: "background 0.1s",
                    }}
                    onMouseEnter={(e) => {
                      if (!isFocused) e.currentTarget.style.background = "var(--surface-06)";
                    }}
                    onMouseLeave={(e) => {
                      if (!isFocused) e.currentTarget.style.background = "transparent";
                    }}
                  >
                    <span style={{ marginTop: "2px", flexShrink: 0, display: "flex" }}>
                      <SiteIcon url={dl.url} size={12} />
                    </span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: "8px",
                          marginBottom: "5px",
                        }}
                      >
                        <span
                          className="truncate"
                          style={{ fontSize: "11px", fontWeight: 600, color: "var(--ink-85)" }}
                          title={dl.name}
                        >
                          {dl.name}
                        </span>
                        <span
                          style={{
                            fontSize: "10px",
                            color: "var(--ink-50)",
                            fontFamily: "var(--font-mono)",
                            fontVariantNumeric: "tabular-nums",
                            flexShrink: 0,
                          }}
                        >
                          {dlP}%
                        </span>
                      </div>
                      <div
                        style={{
                          height: "2px",
                          borderRadius: "1px",
                          background: "var(--surface-10)",
                          overflow: "hidden",
                          marginBottom: "4px",
                        }}
                      >
                        <div
                          style={{
                            height: "100%",
                            width: `${dlP}%`,
                            background: isFocused ? "var(--accent-light)" : "color-mix(in srgb, var(--accent-light) 65%, transparent)",
                            borderRadius: "1px",
                            transition: "width 0.4s linear",
                          }}
                        />
                      </div>
                      <div style={{ display: "flex", gap: "8px" }}>
                        <span
                          style={{
                            fontSize: "10px",
                            color: "var(--accent-light)",
                            fontFamily: "var(--font-mono)",
                            fontVariantNumeric: "tabular-nums",
                          }}
                        >
                          {fmtBytes(dl.speed)}/s
                        </span>
                        <span
                          style={{
                            fontSize: "10px",
                            color: "var(--ink-45)",
                            fontFamily: "var(--font-mono)",
                            fontVariantNumeric: "tabular-nums",
                          }}
                        >
                          {dl.eta}
                        </span>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>,
            document.body
          )}
      </div>

      {/* progress bar + stats */}
      <div
        className="now-playing-progress"
        style={{ display: "flex", alignItems: "center", gap: "8px", position: "relative" }}
      >
        <div
          style={{
            flex: 1,
            height: "3px",
            borderRadius: "2px",
            background: "var(--surface-10)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              height: "100%",
              width: `${p}%`,
              background: "var(--accent-light)",
              borderRadius: "2px",
              transition: "width 0.4s linear",
            }}
          />
        </div>
        <span
          style={{
            fontSize: "10px",
            color: "var(--ink-50)",
            fontFamily: "var(--font-mono)",
            fontVariantNumeric: "tabular-nums",
            flexShrink: 0,
          }}
        >
          {p}%
        </span>
        <span
          className="now-playing-speed"
          style={{ fontSize: "10px", color: "var(--accent-light)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums", flexShrink: 0 }}
        >
          {fmtBytes(focused.speed)}/s
        </span>
        <span
          className="now-playing-eta"
          style={{ fontSize: "10px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums", flexShrink: 0 }}
        >
          {focused.eta}
        </span>
      </div>

      {/* controls */}
      <div className="now-playing-actions" style={{ display: "flex", alignItems: "center", gap: "4px" }}>
        {showRestart ? (
          <button onClick={runRestart} className="now-playing-btn restart-control" title={t("shellExt.restartDownload")}>
            <Icon d={ic.refreshCw} size={11} />
            <span>{t("shellExt.restart")}</span>
          </button>
        ) : (
          <>
            <button
              onClick={toggleFocused}
              className={`now-playing-btn ${canResume ? "resume-control" : "pause-control"}`}
              title={canPause ? t("shellExt.toolbarPause") : t("shellExt.toolbarResume")}
            >
              <Icon d={canPause ? ic.pauseAll : ic.playAll} size={11} />
            </button>
            <button onClick={stopFocused} className="now-playing-btn stop-control" title={t("shellExt.toolbarStop")}>
              <Icon d={ic.stopAll} size={11} />
            </button>
          </>
        )}
        <button
          onClick={() => onOpenSheet(focused.id)}
          className="now-playing-btn"
          title={t("shellExt.viewDetails")}
          style={{
            fontSize: "13px",
            fontWeight: 500,
            letterSpacing: "-0.5px",
            color: "var(--ink-35)",
          }}
        >
          ···
        </button>
      </div>
      </>
      )}
    </div>
  );
});
