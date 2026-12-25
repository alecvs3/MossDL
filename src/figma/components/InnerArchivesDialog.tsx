import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import { extractInnerArchive, listInnerArchives, type InnerArchive } from "../../api";
import { emitLog } from "../../lib/telemetry";
import { Icon, ic } from "../icons";
import { ArchiveFileList } from "./ArchivePreviewDialog";
import { innerArchiveCount, innerArchiveLabel, innerArchiveOwner } from "../innerArchives";
import { fmtBytes, type DownloadWithHistory } from "../types";

export const InnerArchivesPrompt = createContext<(task: DownloadWithHistory) => void>(() => {
  throw new Error("Missing inner archives provider");
});

const size = (bytes: number) => fmtBytes(bytes / 1048576);

export function InnerArchivesButton({ tasks }: { tasks: DownloadWithHistory[] }) {
  const open = useContext(InnerArchivesPrompt);
  const owner = innerArchiveOwner(tasks);
  if (!owner) return null;
  const label = innerArchiveLabel(innerArchiveCount(owner));
  return (
    <button type="button" title="Unpacked, but there is another archive inside. See what it holds." className="inline-flex items-center gap-1 max-w-full"
      style={{ color: "var(--accent-text, var(--ink-90))", fontSize: 10, fontWeight: 600 }}
      onDoubleClick={event => event.stopPropagation()}
      onClick={event => { event.stopPropagation(); open(owner); }}>
      <Icon d={ic.layers} size={11} /><span className="truncate">{label}</span>
    </button>
  );
}

export function InnerArchivesDialog({ task, close }: { task: DownloadWithHistory; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [found, setFound] = useState<{ archives: InnerArchive[]; deletes_archives: boolean }>();
  const [chosen, setChosen] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    let active = true;
    void listInnerArchives(task.id).then(
      result => { if (active) { setFound(result); setChosen(result.archives.find(a => !a.missing.length)?.path); } },
      (reason: unknown) => {
        void emitLog("WARNING", "ui:downloads", "Could not list inner archives", { task_id: task.id }, reason);
        if (active) setError("Could not read the extracted folder.");
      });
    return () => { active = false; element.close(); };
  }, [task.id]);
  async function unpack() {
    if (!chosen || busy) return;
    setBusy(true);
    setError("");
    try {
      await extractInnerArchive(task.id, chosen);
      close();
    } catch (reason) {
      void emitLog("WARNING", "ui:downloads", "Could not unpack an inner archive", { task_id: task.id }, reason);
      setError("Could not start unpacking. The archive may have been moved or deleted.");
      setBusy(false);
    }
  }
  const shown = found?.archives.find(a => a.path === chosen);
  return (
    <dialog ref={dialog} aria-labelledby="inner-archives-title" aria-modal="true"
      className="modal-panel m-auto p-0 backdrop:bg-black/50" style={{ width: 520, color: "var(--ink-90)" }}
      onCancel={e => { e.preventDefault(); if (!busy) close(); }} onKeyDown={e => e.stopPropagation()}>
      <div className="flex flex-col gap-3 px-5 py-4">
        <h2 id="inner-archives-title" className="flex items-center gap-2 text-sm font-semibold"><Icon d={ic.layers} size={15} /> Archives inside this download</h2>
        {!found && !error && <p className="text-xs" style={{ color: "var(--ink-70)" }}>Reading…</p>}
        {found?.archives.length === 0 && <p className="text-xs" style={{ color: "var(--ink-70)" }}>There are no archives left in the extracted folder.</p>}
        {found?.archives.map(a => (
          <label key={a.path} className="flex items-start gap-2 text-xs">
            <input type="radio" name="inner-archive" checked={a.path === chosen} disabled={busy || a.missing.length > 0} onChange={() => setChosen(a.path)} />
            <span className="min-w-0">
              <span className="break-all">{a.name}</span>
              <span className="block" style={{ color: "var(--ink-45)" }}>
                {[a.parts > 1 ? `${a.parts} parts` : "", size(a.size), a.files === null ? "" : `${a.files} file${a.files === 1 ? "" : "s"}, ${size(a.unpacked_size ?? 0)} unpacked`,
                  a.missing.length ? `Part ${a.missing[0]} is missing` : ""].filter(Boolean).join(" · ")}
              </span>
            </span>
          </label>
        ))}
        {shown && shown.entries.length > 0 && (
          <ArchiveFileList name={shown.name} entries={shown.entries} total={shown.files ?? 0} />
        )}
        {shown?.error && !shown.missing.length && (
          <p className="text-xs" style={{ color: "var(--warning)" }}>{shown.encrypted ? "The file names are locked. You can enter the password after you choose Unpack." : "The contents could not be read. Unpacking may fail."}</p>
        )}
        {shown && <p className="text-xs" style={{ color: "var(--ink-45)" }}>
          {found?.deletes_archives ? "The archive is deleted once it has unpacked, as your extraction setting says." : "The archive is kept after it has unpacked."}
        </p>}
        {error && <p role="alert" className="text-xs" style={{ color: "var(--danger)" }}>{error}</p>}
      </div>
      <div className="dlg-footer flex items-center justify-end gap-2">
        <button type="button" className="dlg-button" disabled={busy} onClick={close}>Close</button>
        <button type="button" className="dlg-button primary" disabled={busy || !chosen} onClick={() => void unpack()}>{busy ? "Starting…" : "Unpack"}</button>
      </div>
    </dialog>
  );
}
