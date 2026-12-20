import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import { getArchivePasswordSuggestions, listArchiveJobs, putSecret, retryArchiveJob, type ArchivePasswordSuggestions } from "../../api";
import { archiveTargets, type ArchiveTarget } from "../archiveTargets";
import type { DownloadWithHistory } from "../types";
import { Icon, ic } from "../icons";

export type PasswordRequest = { jobs: ArchiveTarget[]; directory?: string };
export const ArchivePrompt = createContext<(request: PasswordRequest) => void>(() => {
  throw new Error("Missing archive prompt provider");
});

export function ArchivePasswordButton({ tasks }: { tasks: DownloadWithHistory[] }) {
  const open = useContext(ArchivePrompt);
  const jobs = archiveTargets(tasks).filter(target => target.password);
  const label = jobs[0]?.password === "wrong" ? "Retry password…" : "Enter password…";
  return (
    <button type="button" title={label} className="inline-flex items-center gap-1 max-w-full"
      style={{ color: "var(--warning)", fontSize: 10, fontWeight: 600 }}
      onDoubleClick={event => event.stopPropagation()}
      onClick={event => { event.stopPropagation(); open({ jobs }); }}>
      <Icon d={ic.key} size={11} /><span className="truncate">{label}</span>
    </button>
  );
}

export function ArchivePasswordDialog({ request, close }: { request: PasswordRequest; close: () => void }) {
  const [index, setIndex] = useState(0);
  const target = request.jobs[index];
  return <Prompt key={target.jobId} target={target} directory={request.directory}
    count={request.jobs.length} index={index} close={close}
    advance={() => index + 1 === request.jobs.length ? close() : setIndex(index + 1)} />;
}

function Prompt({ target, directory, count, index, close, advance }: {
  target: ArchiveTarget; directory?: string; count: number; index: number; close: () => void; advance: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [revision, setRevision] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [suggestions, setSuggestions] = useState<ArchivePasswordSuggestions | null>(null);
  const [remember, setRemember] = useState(false);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    input.current?.focus();
    let active = true;
    void listArchiveJobs(target.taskId).then(jobs => {
      if (!active) return;
      const job = jobs.find(j => j.id === target.jobId && j.state === "needs_user");
      if (job?.revision == null) setError("This job has changed. Close this window and check its status.");
      else setRevision(job.revision);
    }, () => { if (active) setError("Could not load this extraction. Close and try again."); });
    void getArchivePasswordSuggestions(target.jobId).then(res => {
      if (active) setSuggestions(res);
    }, () => { /* suggestions are optional */ });
    return () => { active = false; element.close(); };
  }, [target]);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const field = input.current;
    if (busy || !field?.value || revision == null) return;
    setBusy(true);
    setError("");
    try {
      const secret = putSecret(undefined, field.value, "archive_password");
      field.value = "";
      const { credential_ref } = await secret;
      await retryArchiveJob(target.jobId, directory, { ref: credential_ref, revision, rememberForOrigin: remember });
      advance();
    } catch {
      setError("Could not start extraction. Check the job status and try again.");
      setBusy(false);
      field.focus();
    }
  }
  return (
    <dialog ref={dialog} aria-labelledby="archive-password-title" aria-modal="true"
      className="modal-panel m-auto p-0 backdrop:bg-black/50" style={{ width: 420, color: "var(--ink-90)" }}
      onCancel={e => { e.preventDefault(); if (!busy) close(); }}
      onKeyDown={e => e.stopPropagation()}>
      <form onSubmit={submit}>
        <div className="flex flex-col gap-3 px-5 py-4">
          <h2 id="archive-password-title" className="flex items-center gap-2 text-sm font-semibold">
            <Icon d={ic.key} size={15} /> Archive password {count > 1 && `(${index + 1} of ${count})`}
          </h2>
          <p className="text-xs break-all" style={{ color: "var(--ink-70)" }}>{target.name}</p>
          {target.password === "wrong" && <p className="text-xs" style={{ color: "var(--warning)" }}>Incorrect password. Try again.</p>}
          {suggestions && suggestions.hints.length > 0 && (
            <div className="flex flex-wrap gap-1.5" aria-label="Suggested passwords">
              {suggestions.hints.map((hint, idx) => (
                <button key={`${idx}-${hint.length}`} type="button" className="dlg-button text-xs"
                  style={{ padding: "2px 8px" }} disabled={busy}
                  onClick={() => { if (input.current) { input.current.value = hint; input.current.focus(); } }}>
                  {idx === 0 && suggestions.saved_for_origin ? `Saved: ${hint}` : hint}
                </button>
              ))}
            </div>
          )}
          <input className="ui-input w-full" type="password" autoComplete="off" aria-label="Archive password"
            ref={input} required readOnly={busy} placeholder="Enter password" />
          {suggestions?.source_origin && (
            <label className="flex items-center gap-2 text-xs" style={{ color: "var(--ink-70)" }}>
              <input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} disabled={busy} />
              <span>
                Remember for {suggestions.source_origin}
                {!suggestions.persistent && " (session only — OS keyring unavailable)"}
              </span>
            </label>
          )}
          {error && <p role="alert" className="text-xs" style={{ color: "var(--danger)" }}>{error}</p>}
        </div>
        <div className="dlg-footer flex items-center justify-end gap-2">
          <button type="button" className="dlg-button" disabled={busy} onClick={close}>Cancel</button>
          {count > 1 && <button type="button" className="dlg-button" disabled={busy} onClick={advance}>Skip</button>}
          <button type="submit" className="dlg-button primary" disabled={busy || revision == null}>{busy ? "Starting…" : "Extract"}</button>
        </div>
      </form>
    </dialog>
  );
}
