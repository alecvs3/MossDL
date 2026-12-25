import React, { useEffect, useRef, useState } from "react";
import type { ArchivePreview } from "../../api";
import { emitLog } from "../../lib/telemetry";
import { isLonePart, previewProblem } from "../archivePreview";
import { Icon, ic } from "../icons";
import { fmtBytes } from "../types";

const size = (bytes: number) => fmtBytes(bytes / 1048576);

export function ArchiveFileList({
  name,
  entries,
  total,
  selected,
  onToggle,
}: {
  name: string;
  entries: { path: string; size: number }[];
  total: number;
  selected?: ReadonlySet<string>;
  onToggle?: (path: string) => void;
}) {
  return (
    <ul aria-label={`Files in ${name}`} tabIndex={0} className="text-xs overflow-auto" style={{ maxHeight: 260, border: "1px solid var(--ink-10)", borderRadius: 6, padding: "6px 8px" }}>
      {entries.map((e, i) => (
        <li key={i} className="flex items-center justify-between gap-3">
          {onToggle ? (
            <label className="flex items-center gap-2 cursor-pointer min-w-0">
              <input type="checkbox" checked={selected?.has(e.path) ?? false} onChange={() => onToggle(e.path)} />
              <span className="break-all">{e.path}</span>
            </label>
          ) : (
            <span className="break-all">{e.path}</span>
          )}
          <span className="flex-shrink-0" style={{ color: "var(--ink-45)" }}>{size(e.size)}</span>
        </li>
      ))}
      {total > entries.length && <li style={{ color: "var(--ink-45)" }}>and {total - entries.length} more</li>}
    </ul>
  );
}

export interface PreviewRequest {
  name: string;
  load: () => Promise<ArchivePreview>;
  /** Offered when the archive is not in Downloads yet. */
  download?: () => void;
  /** Optional selective extraction handler for remote ZIP archives. */
  extractSelected?: (paths: string[]) => Promise<{ extracted: number; bytes_fetched: number; total_archive_bytes: number } | null>;
}

export function ArchivePreviewDialog({ request, close }: { request: PreviewRequest; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [found, setFound] = useState<ArchivePreview>();
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [extracting, setExtracting] = useState(false);
  const [extractNote, setExtractNote] = useState<string>();
  const [extractError, setExtractError] = useState<string>();
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    let active = true;
    setFound(undefined);
    setSelected(new Set());
    setExtracting(false);
    setExtractNote(undefined);
    setExtractError(undefined);
    void request.load().then(
      (result) => { if (active) setFound(result); },
      (reason: unknown) => {
        void emitLog("WARNING", "ui:archive-preview", "Archive preview failed", {}, reason);
        if (active) setFound({ error: "unreachable", parts: 1, read_bytes: 0 });
      });
    return () => { active = false; element.close(); };
  }, [request]);
  const togglePath = (path: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };
  const runExtractSelected = () => {
    if (!request.extractSelected || selected.size === 0 || extracting) return;
    setExtracting(true);
    setExtractError(undefined);
    setExtractNote(undefined);
    void request.extractSelected([...selected]).then(
      (result) => {
        setExtracting(false);
        if (!result) return;
        const saved = Math.max(0, result.total_archive_bytes - result.bytes_fetched);
        setExtractNote(
          `Extracted ${result.extracted} file${result.extracted === 1 ? "" : "s"} (${size(result.bytes_fetched)} fetched${saved > 0 ? `, saved ${size(saved)}` : ""}).`,
        );
      },
      (reason: unknown) => {
        setExtracting(false);
        void emitLog("WARNING", "ui:archive-preview", "Selective remote extraction failed", {}, reason);
        setExtractError(reason instanceof Error ? reason.message : "Could not extract the selected files.");
      },
    );
  };
  const partial = found?.entries && (!found.complete || isLonePart(request.name, found.parts));
  const canSelect = Boolean(request.extractSelected && found?.entries?.length);
  return (
    <dialog ref={dialog} aria-labelledby="archive-preview-title" aria-modal="true"
      className="modal-panel m-auto p-0 backdrop:bg-black/50" style={{ width: 520, color: "var(--ink-90)" }}
      onCancel={(e) => { e.preventDefault(); close(); }} onKeyDown={(e) => e.stopPropagation()}>
      <div className="flex flex-col gap-3 px-5 py-4">
        <h2 id="archive-preview-title" className="flex items-center gap-2 text-sm font-semibold"><Icon d={ic.kindArchive} size={15} /> Preview contents</h2>
        <p className="text-xs break-all">{request.name}{found && found.parts > 1 ? ` · ${found.parts} parts` : ""}</p>
        {!found && <p role="status" className="text-xs" style={{ color: "var(--ink-70)" }}>Reading the list of files…</p>}
        {found?.error && <p role="alert" className="text-xs" style={{ color: "var(--warning)" }}>{previewProblem(found.error)}</p>}
        {found?.entries && (
          <>
            <ArchiveFileList
              name={request.name}
              entries={found.entries}
              total={found.files ?? 0}
              selected={canSelect ? selected : undefined}
              onToggle={canSelect ? togglePath : undefined}
            />
            <p className="text-xs" style={{ color: "var(--ink-70)" }}>
              {found.files} file{found.files === 1 ? "" : "s"} · {size(found.unpacked_size ?? 0)} unpacked{found.encrypted ? " · needs a password to unpack" : ""}
            </p>
            {partial && <p className="text-xs" style={{ color: "var(--warning)" }}>Only the first part of the list could be read. There may be more files.</p>}
          </>
        )}
        {extractNote && <p role="status" className="text-xs" style={{ color: "var(--success)" }}>{extractNote}</p>}
        {extractError && <p role="alert" className="text-xs" style={{ color: "var(--warning)" }}>{extractError}</p>}
        {found && found.read_bytes > 0 && <p className="text-xs" style={{ color: "var(--ink-45)" }}>Read {size(found.read_bytes)} from the site. Nothing was saved.</p>}
      </div>
      <div className="dlg-footer flex items-center justify-end gap-2">
        <button type="button" className="dlg-button" onClick={close}>Close</button>
        {canSelect && (
          <button type="button" className="dlg-button" disabled={selected.size === 0 || extracting} onClick={runExtractSelected}>
            {extracting ? "Extracting…" : `Extract selected${selected.size ? ` (${selected.size})` : ""}`}
          </button>
        )}
        {request.download && <button type="button" className="dlg-button primary" onClick={() => { request.download!(); close(); }}>Add to Downloads</button>}
      </div>
    </dialog>
  );
}
