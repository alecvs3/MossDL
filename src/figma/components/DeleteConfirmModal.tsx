import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../icons";

interface DeleteConfirmModalProps {
  isOpen: boolean;
  itemNames: string[];
  onConfirm: (deleteFilesFromDisk: boolean) => void;
  onCancel: () => void;
}

export const DeleteConfirmModal: React.FC<DeleteConfirmModalProps> = ({
  isOpen,
  itemNames,
  onConfirm,
  onCancel,
}) => {
  const { t } = useTranslation();
  const [deleteFiles, setDeleteFiles] = useState(true);

  useEffect(() => {
    if (!isOpen) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      } else if (e.key === "Enter") {
        // Enter on a focused button (Cancel) presses that button, not the default.
        if ((e.target as HTMLElement | null)?.closest?.("[aria-modal='true'] button")) return;
        e.preventDefault();
        onConfirm(deleteFiles);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, deleteFiles, onConfirm, onCancel]);

  if (!isOpen || itemNames.length === 0) return null;

  const count = itemNames.length;
  const isSingle = count === 1;
  const displayName = isSingle ? itemNames[0] : t("shellExt.selectedDownloadsCount", { count });

  return (
    <div
      className="modal-overlay"
      onClick={onCancel}
    >
      <div
        className="modal-panel"
        role="alertdialog"
        aria-modal="true"
        aria-label={isSingle ? t("shellExt.deleteDownloadAria") : t("shellExt.deleteDownloadsAria", { count })}
        style={{ width: "420px" }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          className="dlg-header"
          style={{
            display: "flex",
            alignItems: "center",
            gap: "12px",
            padding: "16px 20px",
            borderBottom: "1px solid var(--line-07)",
          }}
        >
          <div
            style={{
              width: "32px",
              height: "32px",
              borderRadius: "6px",
              background: "rgba(239, 68, 68, 0.15)",
              color: "var(--danger)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              flexShrink: 0,
            }}
          >
            <Icon d={ic.alertTriangle} size={18} />
          </div>

          <div style={{ flex: 1, minWidth: 0 }}>
            <h2
              style={{
                margin: 0,
                fontSize: "13px",
                fontWeight: 700,
                color: "var(--ink-90)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {isSingle ? t("shellExt.deleteDownloadTitle") : t("shellExt.deleteDownloadsTitle", { count })}
            </h2>
            <p
              style={{
                margin: "2px 0 0 0",
                fontSize: "11px",
                color: "var(--ink-45)",
              }}
            >
              {t("shellExt.deleteSubtitle")}
            </p>
          </div>

          <button
            type="button"
            className="dlg-close"
            onClick={onCancel}
            aria-label={t("shellExt.close")}
            title={t("shellExt.closeEsc")}
          >
            <Icon d={ic.close} size={13} />
          </button>
        </div>

        {/* Content Body */}
        <div style={{ padding: "16px 20px", display: "flex", flexDirection: "column", gap: "12px" }}>
          {isSingle ? (
            <p
              style={{
                margin: 0,
                fontSize: "12px",
                color: "var(--ink-80)",
                lineHeight: 1.5,
                wordBreak: "break-word",
              }}
            >
              {t("shellExt.deleteConfirmSinglePrefix")} <strong style={{ color: "var(--ink-90)" }}>"{displayName}"</strong>{t("shellExt.deleteConfirmSingleSuffix")}
            </p>
          ) : (
            <>
              <p
                style={{
                  margin: 0,
                  fontSize: "12px",
                  color: "var(--ink-80)",
                  lineHeight: 1.5,
                }}
              >
                {t("shellExt.deleteConfirmMultiPrefix")} <strong style={{ color: "var(--ink-90)" }}>{count}</strong> {t("shellExt.deleteConfirmMultiSuffix")}
              </p>

              <div
                style={{
                  maxHeight: "100px",
                  overflowY: "auto",
                  background: "var(--surface-03)",
                  border: "1px solid var(--line-06)",
                  borderRadius: "4px",
                  padding: "6px 10px",
                  display: "flex",
                  flexDirection: "column",
                  gap: "4px",
                }}
              >
                {itemNames.slice(0, 5).map((name, idx) => (
                  <span
                    key={idx}
                    style={{
                      fontSize: "10.5px",
                      color: "var(--ink-60)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                      fontFamily: "var(--font-mono)",
                    }}
                    title={name}
                  >
                    • {name}
                  </span>
                ))}
                {count > 5 && (
                  <span style={{ fontSize: "10px", color: "var(--ink-40)", fontStyle: "italic" }}>
                    {t("shellExt.andMoreFiles", { count: count - 5 })}
                  </span>
                )}
              </div>
            </>
          )}

          {/* Delete files from disk toggle */}
          <label
            style={{
              display: "flex",
              alignItems: "center",
              gap: "8px",
              fontSize: "11.5px",
              color: "var(--ink-70)",
              cursor: "pointer",
              userSelect: "none",
              marginTop: "4px",
            }}
          >
            <input
              type="checkbox"
              checked={deleteFiles}
              onChange={(e) => setDeleteFiles(e.target.checked)}
              style={{
                width: "14px",
                height: "14px",
                accentColor: "var(--danger)",
                cursor: "pointer",
              }}
            />
            {t("shellExt.alsoDeleteFromDisk")}
          </label>
        </div>

        {/* Footer Actions */}
        <div
          className="dlg-footer flex items-center justify-end gap-2.5"
          style={{
            background: "var(--surface-02)",
            borderTop: "1px solid var(--line-06)",
          }}
        >
          <button
            type="button"
            onClick={onCancel}
            className="dlg-button"
          >
            {t("shellExt.cancel")}
          </button>

          <button
            type="button"
            onClick={() => onConfirm(deleteFiles)}
            className="dlg-button danger"
          >
            <Icon d={ic.trash} size={12} />
            {t("shellExt.delete")}
          </button>
        </div>
      </div>
    </div>
  );
};
