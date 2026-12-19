import React, { useState, useRef, useEffect } from "react";
import { useTranslation } from "react-i18next";
import type { Page, MenuId } from "../types";
import { Icon, ic } from "../icons";
import { openPath } from "../../api";
import { APP_VERSION } from "../tours/registry";

export interface MenuBarProps {
  setPage: (p: Page) => void;
  onAddUrl: () => void;
  onPauseAll: () => void;
  onResumeAll: () => void;
  onClearCompleted?: () => void;
  onToggleClipboard?: () => void;
  clipboardWatcherEnabled?: boolean;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onZoomReset: () => void;
  onQuit?: () => void;
  onToggleDevLogs?: () => void;
  onOpenSetupWizard?: () => void;
  onStartTour?: (tourId: string) => void;
  onStartWhatsNew?: () => void;
  pauseAllEnabled?: boolean;
  resumeAllEnabled?: boolean;
}

export function MenuBar({
  setPage,
  onAddUrl,
  onPauseAll,
  onResumeAll,
  onClearCompleted,
  onToggleClipboard,
  clipboardWatcherEnabled = false,
  onZoomIn,
  onZoomOut,
  onZoomReset,
  onQuit,
  onToggleDevLogs,
  onOpenSetupWizard,
  onStartTour,
  onStartWhatsNew,
  pauseAllEnabled = true,
  resumeAllEnabled = true,
}: MenuBarProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState<MenuId | null>(null);
  const [modalDialog, setModalDialog] = useState<"about" | "shortcuts" | null>(null);
  const barRef = useRef<HTMLDivElement>(null);

  const IS_DEV = import.meta.env.DEV;

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (barRef.current && !barRef.current.contains(e.target as Node)) setOpen(null);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  const toggle = (id: MenuId) => setOpen((prev) => (prev === id ? null : id));

  const Item = ({
    icon,
    label,
    kbd,
    onClick,
    check,
    disabled = false,
  }: {
    icon?: string;
    label: string;
    kbd?: string;
    onClick?: () => void;
    check?: boolean;
    disabled?: boolean;
  }) => (
    <button
      type="button"
      className={`menu-item${disabled ? " disabled" : ""}`}
      aria-disabled={disabled}
      role="menuitem"
      data-tauri-drag-region="false"
      title={disabled ? t("shellExt.actionNotAvailableYet") : undefined}
      onMouseDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        if (!disabled && onClick) {
          onClick();
          setOpen(null);
        }
      }}
    >
      <span className="menu-item-icon w-3.5 flex justify-center">
        {check !== undefined ? (
          <span style={{ width: 14 }}>
            {check ? <Icon d={ic.check} size={12} style={{ color: "var(--accent-light)" }} /> : null}
          </span>
        ) : icon ? (
          <Icon d={icon} size={12} />
        ) : (
          <span style={{ width: 14 }} />
        )}
      </span>
      <span className="flex-1">{label}</span>
      {kbd && <span className="menu-item-kbd">{kbd}</span>}
    </button>
  );
  const Sep = () => <div className="menu-sep" />;

  const menus: { id: MenuId; label: string }[] = [
    { id: "file", label: t("shellExt.menuFile") },
    { id: "view", label: t("shellExt.menuView") },
    { id: "tools", label: t("shellExt.menuTools") },
    ...(IS_DEV ? [{ id: "dev" as MenuId, label: t("shellExt.menuDev") }] : []),
    { id: "help", label: t("shellExt.menuHelp") },
  ];

  useEffect(() => {
    if (!open && !modalDialog) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        if (modalDialog) setModalDialog(null);
        else setOpen(null);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open, modalDialog]);

  return (
    <>
      <div ref={barRef} className="menu-bar" data-tauri-drag-region="false" role="menubar">
        {menus.map((m) => (
          <div key={m.id} style={{ position: "relative" }} role="none">
            <button
              type="button"
              className={`menu-trigger ${open === m.id ? "open" : ""}`}
              data-tauri-drag-region="false"
              aria-haspopup="menu"
              aria-expanded={open === m.id}
              onClick={() => toggle(m.id)}
            >
              {m.label}
            </button>
            {open === m.id && (
              <div
                className="menu-dropdown"
                role="menu"
                data-tauri-drag-region="false"
                onMouseDown={(e) => e.stopPropagation()}
              >
                {m.id === "file" && (
                  <>
                    <Item icon={ic.plus} label={t("nav.tray.addUrl")} kbd="Ctrl+N" onClick={onAddUrl} />
                    <Item
                      icon={ic.clipboardList}
                      label={t("shellExt.explore")}
                      kbd="Ctrl+2"
                      onClick={() => setPage("explore")}
                    />
                    <Sep />
                    <Item
                      icon={ic.pause}
                      label={t("nav.pauseAll")}
                      onClick={onPauseAll}
                      disabled={!pauseAllEnabled}
                    />
                    <Item
                      icon={ic.play}
                      label={t("nav.resumeAll")}
                      onClick={onResumeAll}
                      disabled={!resumeAllEnabled}
                    />
                    <Sep />
                    <Item icon={ic.history} label={t("nav.history")} kbd="Ctrl+3" onClick={() => setPage("history")} />
                    <Sep />
                    <Item icon={ic.close} label={t("nav.tray.quit")} kbd="Alt+F4" onClick={onQuit} disabled={!onQuit} />
                  </>
                )}
                {m.id === "view" && (
                  <>
                    <Item icon={ic.download} label={t("nav.downloads")} onClick={() => setPage("downloads")} />
                    <Item icon={ic.history} label={t("nav.history")} onClick={() => setPage("history")} />
                    <Item icon={ic.settings} label={t("nav.settings")} onClick={() => setPage("settings")} />
                    <Item icon={ic.terminal} label={t("shellExt.devLogsConsole")} kbd="Ctrl+`" onClick={() => onToggleDevLogs?.()} />
                    <Sep />
                    <Item icon={ic.plus} label={t("shellExt.zoomIn")} kbd="Ctrl++" onClick={onZoomIn} />
                    <Item icon={ic.minimize} label={t("shellExt.zoomOut")} kbd="Ctrl+−" onClick={onZoomOut} />
                    <Item icon={ic.refreshCw} label={t("shellExt.resetZoom")} kbd="Ctrl+0" onClick={onZoomReset} />
                  </>
                )}
                {m.id === "tools" && (
                  <>
                    <Item
                      icon={ic.clipboardList}
                      label={t("shellExt.explore")}
                      onClick={() => setPage("explore")}
                    />
                    <Item
                      check={clipboardWatcherEnabled}
                      label={t("shellExt.clipboardWatcher")}
                      onClick={onToggleClipboard}
                      disabled={!onToggleClipboard}
                    />
                    <Sep />
                    <Item
                      icon={ic.trash}
                      label={t("shellExt.clearCompleted")}
                      onClick={onClearCompleted}
                      disabled={!onClearCompleted}
                    />
                    <Sep />
                    <Item icon={ic.cpu} label={t("shellExt.diagnostics")} onClick={() => setPage("settings")} />
                    <Item
                      icon={ic.terminal}
                      label={t("shellExt.devLogsConsole")}
                      kbd="Ctrl+`"
                      onClick={() => onToggleDevLogs?.()}
                    />
                  </>
                )}
                {m.id === "dev" && IS_DEV && (
                  <>
                    <Item
                      icon={ic.play}
                      label={t("shellExt.launchSetupWizard")}
                      onClick={() => onOpenSetupWizard?.()}
                      disabled={!onOpenSetupWizard}
                    />
                    <Item
                      icon={ic.refreshCw}
                      label={t("shellExt.resetWizardStateRerun")}
                      onClick={() => {
                        localStorage.removeItem("onboarding_dismissed");
                        onOpenSetupWizard?.();
                      }}
                      disabled={!onOpenSetupWizard}
                    />
                    <Sep />
                    <Item
                      icon={ic.terminal}
                      label={t("shellExt.devLogsConsole")}
                      kbd="Ctrl+`"
                      onClick={() => onToggleDevLogs?.()}
                    />
                    <Sep />
                    <Item
                      icon={ic.alertTriangle}
                      label={t("shellExt.triggerTestDiagnosticError")}
                      onClick={() => { throw new Error("[DEV] Test diagnostic error from menu"); }}
                    />
                  </>
                )}
                {m.id === "help" && (
                  <>
                    <Item
                      icon={ic.sparkles}
                      label={t("tours.menu.interactiveTutorial")}
                      onClick={() => onStartTour?.("onboarding")}
                      disabled={!onStartTour}
                    />
                    <Item
                      icon={ic.routes}
                      label={t("tours.menu.advancedTour")}
                      onClick={() => onStartTour?.("advanced")}
                      disabled={!onStartTour}
                    />
                    <Item
                      icon={ic.star}
                      label={t("tours.menu.whatsNew", { version: APP_VERSION })}
                      onClick={() => onStartWhatsNew?.()}
                      disabled={!onStartWhatsNew}
                    />
                    <Sep />
                    <Item icon={ic.info} label={t("shellExt.aboutMossdl")} onClick={() => setModalDialog("about")} />
                    <Sep />
                    <Item
                      icon={ic.externalLink}
                      label={t("shellExt.documentation")}
                      onClick={() => void openPath("https://github.com/alecvs3/MossDL#readme").catch((error: unknown) =>
                        window.alert(t("settingsExt.pluginOpenGithubError", { error: String(error) })),
                      )}
                    />
                    <Item
                      icon={ic.alertTriangle}
                      label={t("shellExt.reportBug")}
                      onClick={() => void openPath(
                        `https://github.com/alecvs3/MossDL/issues/new?template=bug_report.yml&version=${encodeURIComponent(APP_VERSION)}`,
                      ).catch((error: unknown) => window.alert(
                        t("settingsExt.pluginOpenGithubError", { error: String(error) }),
                      ))}
                    />
                    <Sep />
                    <Item
                      icon={ic.checkSquare}
                      label={t("shellExt.keyboardShortcuts")}
                      onClick={() => setModalDialog("shortcuts")}
                    />
                  </>
                )}
              </div>
            )}
          </div>
        ))}
      </div>

      {modalDialog === "about" && (
        <div
          className="modal-overlay"
          role="dialog"
          aria-modal="true"
          data-interactive="true"
          data-tauri-drag-region="false"
          onMouseDown={(e) => e.stopPropagation()}
          onDoubleClick={(e) => e.stopPropagation()}
          onClick={() => setModalDialog(null)}
        >
          <div className="modal-panel" style={{ maxWidth: 440 }} onClick={(e) => e.stopPropagation()}>
            <div
              className="flex items-center justify-between px-5 py-4 shrink-0"
              style={{ borderBottom: "1px solid var(--line-07)" }}
            >
              <div className="flex items-center gap-2.5">
                <div
                  className="w-3 h-3 rounded-full"
                  style={{ background: "var(--accent)", boxShadow: "0 0 8px var(--accent-glow)" }}
                />
                <h3 style={{ fontSize: "14px", fontWeight: 600, color: "var(--text-primary)" }}>
                  {t("shellExt.aboutMossdl")}
                </h3>
              </div>
              <button
                type="button"
                className="dlg-close"
                aria-label={t("shellExt.close")}
                onClick={() => setModalDialog(null)}
              >
                <Icon d={ic.close} size={14} />
              </button>
            </div>
            <div
              className="px-5 py-4 space-y-3"
              style={{ fontSize: "12px", color: "var(--text-secondary)", lineHeight: 1.6 }}
            >
              <p>
                <strong style={{ color: "var(--text-primary)" }}>{t("shellExt.aboutVersionLabel", { version: APP_VERSION })}</strong> {t("shellExt.aboutTagline")}
              </p>
              <p>
                {t("shellExt.aboutArchitectureDesc")}
              </p>
              <div
                className="rounded-md p-3 space-y-1"
                style={{
                  background: "var(--surface-03)",
                  border: "1px solid var(--line-06)",
                  fontSize: "11px",
                }}
              >
                <div>
                  <strong>{t("shellExt.aboutAccelerationLabel")}</strong> {t("shellExt.aboutAccelerationValue")}
                </div>
                <div>
                  <strong>{t("shellExt.aboutEngineCoreLabel")}</strong> {t("shellExt.aboutEngineCoreValue")}
                </div>
                <div>
                  <strong>{t("shellExt.aboutProvidersLabel")}</strong> {t("shellExt.aboutProvidersValue")}
                </div>
              </div>
            </div>
            <div
              className="flex justify-end px-5 py-3 shrink-0"
              style={{ borderTop: "1px solid var(--line-07)" }}
            >
              <button
                type="button"
                className="dlg-button primary"
                onClick={() => setModalDialog(null)}
              >
                {t("shellExt.close")}
              </button>
            </div>
          </div>
        </div>
      )}

      {modalDialog === "shortcuts" && (
        <div
          className="modal-overlay"
          role="dialog"
          aria-modal="true"
          data-interactive="true"
          data-tauri-drag-region="false"
          onMouseDown={(e) => e.stopPropagation()}
          onDoubleClick={(e) => e.stopPropagation()}
          onClick={() => setModalDialog(null)}
        >
          <div className="modal-panel" style={{ maxWidth: 480 }} onClick={(e) => e.stopPropagation()}>
            <div
              className="flex items-center justify-between px-5 py-4 shrink-0"
              style={{ borderBottom: "1px solid var(--line-07)" }}
            >
              <h3 style={{ fontSize: "14px", fontWeight: 600, color: "var(--text-primary)" }}>
                {t("shellExt.keyboardShortcuts")}
              </h3>
              <button
                type="button"
                className="dlg-close"
                aria-label={t("shellExt.close")}
                onClick={() => setModalDialog(null)}
              >
                <Icon d={ic.close} size={14} />
              </button>
            </div>
            <div className="px-5 py-3 space-y-2" style={{ fontSize: "12px" }}>
              {[
                { key: "Ctrl + N", desc: t("shellExt.shortcutOpenAddUrl") },
                { key: "Ctrl + F", desc: t("common.search") },
                { key: "Ctrl + +", desc: t("shellExt.zoomIn") },
                { key: "Ctrl + −", desc: t("shellExt.zoomOut") },
                { key: "Ctrl + 0", desc: t("shellExt.resetZoom") },
                { key: "Alt + F4", desc: t("shellExt.shortcutQuitApp") },
              ].map((s, i) => (
                <div
                  key={i}
                  className="flex items-center justify-between py-1.5"
                  style={{ borderBottom: "1px solid var(--line-05)" }}
                >
                  <span style={{ color: "var(--text-secondary)" }}>{s.desc}</span>
                  <span className="shortcut-chip">{s.key}</span>
                </div>
              ))}
            </div>
            <div
              className="flex justify-end px-5 py-3 shrink-0"
              style={{ borderTop: "1px solid var(--line-07)" }}
            >
              <button
                type="button"
                className="dlg-button primary"
                onClick={() => setModalDialog(null)}
              >
                {t("shellExt.close")}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
