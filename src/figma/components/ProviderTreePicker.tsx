import React, { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { fmtBytes } from "../types";
import { Icon, ic } from "../icons";
import type { PickerNode, ProviderTreeItem } from "../../treePicker";
import { allFileIds, buildPickerTree, descendantFiles, initiallyExpanded } from "../../treePicker";

function fmtDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}

export function ProviderTreePicker({
  items,
  selectedIds,
  onSelectionChange,
  heading,
  itemNoun,
  totalCountHint,
  embedded = false,
}: {
  items: ProviderTreeItem[];
  selectedIds: string[];
  onSelectionChange: (ids: string[]) => void;
  heading?: string;
  itemNoun?: string;
  totalCountHint?: number;
  embedded?: boolean;
}) {
  const { t } = useTranslation();
  const resolvedHeading = heading ?? t("shellExt.filesAndFolders");
  const resolvedItemNoun = itemNoun ?? t("shellExt.filesNoun");
  const roots = useMemo(() => buildPickerTree(items), [items]);
  const [expanded, setExpanded] = useState<Set<string>>(
    () => new Set(initiallyExpanded(roots).map(String))
  );
  const selected = useMemo(() => new Set(selectedIds), [selectedIds]);

  useEffect(() => {
    setExpanded(new Set(initiallyExpanded(roots).map(String)));
  }, [roots]);

  const toggleFiles = (ids: string[]) => {
    if (!ids.length) return;
    const allSelected = ids.every((id) => selected.has(id));
    const next = new Set(selected);
    ids.forEach((id) => (allSelected ? next.delete(id) : next.add(id)));
    onSelectionChange([...next]);
  };

  const toggleExpanded = (id: string) =>
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const renderNode = (node: PickerNode, depth: number): React.ReactNode => {
    const fileIds = descendantFiles(node);
    const isDrm = Boolean(node.drm_protected);
    const blocked = isDrm || Boolean(node.unsupportedReason);
    const checked = !blocked && fileIds.length > 0 && fileIds.every((id) => selected.has(id));
    const partiallyChecked = !blocked && !checked && fileIds.some((id) => selected.has(id));
    const isExpanded = expanded.has(node.id);
    const dur = !node.folder ? fmtDuration(node.duration) : "";
    const badge = !node.folder ? node.quality_badge || (isDrm ? "DRM" : null) : null;
    const trackLabel =
      !node.folder && typeof node.track_number === "number"
        ? String(node.track_number).padStart(2, "0")
        : null;

    return (
      <React.Fragment key={node.id}>
        <div
          className="provider-tree-row"
          style={{
            paddingLeft: `${8 + depth * 16}px`,
            opacity: blocked ? 0.55 : 1,
          }}
          title={isDrm ? t("shellExt.drmProtectedTitle") : node.unsupportedReason}
        >
          {node.folder ? (
            <button
              type="button"
              className="provider-tree-expander"
              onClick={() => toggleExpanded(node.id)}
              aria-label={isExpanded ? t("shellExt.collapseItem", { name: node.display_name }) : t("shellExt.expandItem", { name: node.display_name })}
            >
              <Icon d={isExpanded ? ic.chevronDown : ic.chevronRight} size={11} />
            </button>
          ) : (
            <span className="provider-tree-expander-spacer" />
          )}
          <button
            type="button"
            disabled={blocked}
            className={`provider-tree-check${checked ? " checked" : ""}`}
            onClick={() => !blocked && toggleFiles(fileIds)}
            aria-label={checked ? t("shellExt.deselectItem", { name: node.display_name }) : t("shellExt.selectItem", { name: node.display_name })}
            aria-pressed={checked}
            style={blocked ? { cursor: "not-allowed" } : undefined}
          >
            {checked ? <Icon d={ic.check} size={9} /> : partiallyChecked ? <span className="provider-tree-mixed" /> : null}
          </button>
          <button
            type="button"
            disabled={blocked && !node.folder}
            className="provider-tree-label"
            onClick={() => (node.folder ? toggleExpanded(node.id) : !blocked && toggleFiles(fileIds))}
            style={blocked ? { cursor: "not-allowed" } : undefined}
          >
            <Icon d={node.folder ? ic.folder : ic.fileDown} size={12} />
            {trackLabel && (
              <span
                className="shrink-0"
                style={{
                  fontSize: "10px",
                  color: "var(--ink-40)",
                  fontFamily: "'JetBrains Mono',monospace",
                  minWidth: 18,
                  textAlign: "right",
                }}
              >
                {trackLabel}
              </span>
            )}
            <span className="truncate" title={node.display_name}>{node.display_name}</span>
            {node.folder && <span className="provider-tree-count">{node.fileCount}</span>}
            {badge && (
              <span
                className="shrink-0 px-1.5 py-0.5 rounded text-[9px] font-semibold"
                style={
                  isDrm || badge === "DRM"
                    ? {
                        background: "rgba(245,158,11,0.14)",
                        color: "var(--warning)",
                        border: "1px solid rgba(245,158,11,0.3)",
                        lineHeight: 1,
                      }
                    : {
                        background: "var(--accent-soft)",
                        color: "var(--accent-light)",
                        border: "1px solid var(--accent-line)",
                        lineHeight: 1,
                      }
                }
              >
                {badge}
              </span>
            )}
            {dur && (
              <span
                className="provider-tree-size"
                style={{ fontFamily: "'JetBrains Mono',monospace" }}
              >
                {dur}
              </span>
            )}
            {!node.folder && !dur && node.size != null && (
              <span className="provider-tree-size">{fmtBytes(Number(node.size) / (1024 * 1024))}</span>
            )}
          </button>
        </div>
        {node.folder && isExpanded && node.children.map((child) => renderNode(child, depth + 1))}
      </React.Fragment>
    );
  };

  const fileIds = allFileIds(roots);
  const drmCount = useMemo(
    () => items.filter((item) => item.metadata?.type !== "folder" && item.drm_protected).length,
    [items]
  );
  const allSelected = fileIds.length > 0 && fileIds.every((id) => selected.has(id));
  const selectedDownloadableCount = fileIds.filter((id) => selected.has(id)).length;

  return (
    <div
      className="provider-tree"
      aria-label={t("shellExt.providerFiles")}
      style={embedded ? { border: "none", borderRadius: 0, background: "transparent", padding: "8px 12px" } : undefined}
    >
      <div className="flex items-center justify-between mb-2">
        <p className="provider-tree-heading">{resolvedHeading}</p>
        <button type="button" className="provider-tree-select-all" onClick={() => toggleFiles(fileIds)}>
          {allSelected ? t("shellExt.deselectAll") : t("shellExt.selectAll")}
        </button>
      </div>
      <div className="provider-tree-list">{roots.map((node) => renderNode(node, 0))}</div>
      <p className="provider-tree-summary">
        {t("shellExt.providerSelectionSummary", { selected: selectedDownloadableCount, total: fileIds.length, noun: resolvedItemNoun })}
        {totalCountHint && totalCountHint > fileIds.length + drmCount
          ? ` ${t("shellExt.providerShowingFirst", { shown: fileIds.length + drmCount, total: totalCountHint })}`
          : ""}
        {drmCount > 0 ? ` · ${t("shellExt.providerDrmSkipped", { count: drmCount })}` : ""}
      </p>
    </div>
  );
}
