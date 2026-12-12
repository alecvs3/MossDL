import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { CaptureCandidate, MediaPlan } from "../api";

export type MediaCaptureOverlayProps = {
  candidate: CaptureCandidate | null;
  open: boolean;
  onClose: () => void;
  onPlan: (url: string) => Promise<MediaPlan>;
  onImport: (candidate: CaptureCandidate, url: string) => Promise<Record<string, unknown>>;
};

function variantUrl(variant: Record<string, unknown> | null | undefined): string | null {
  const value = variant?.url ?? variant?.manifest_url;
  return typeof value === "string" && value ? value : null;
}

export function isEligibleMediaCandidate(candidate: CaptureCandidate | null): boolean {
  if (!candidate) return false;
  const mime = String(candidate.mime ?? "").toLowerCase();
  const path = candidate.url.split("?", 1)[0].toLowerCase();
  return mime.startsWith("audio/") || mime.startsWith("video/") || /\.(m3u8|mpd|mp4|webm|m4a|mp3|aac|ts|m4s)$/.test(path);
}

export default function MediaCaptureOverlay({ candidate, open, onClose, onPlan, onImport }: MediaCaptureOverlayProps) {
  const { t } = useTranslation();
  const [plan, setPlan] = useState<MediaPlan | null>(null);
  const [selectedUrl, setSelectedUrl] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open || !candidate || !isEligibleMediaCandidate(candidate)) return;
    let cancelled = false;
    setPlan(null); setError(null); setBusy(true);
    void onPlan(candidate.url).then((next) => {
      if (cancelled) return;
      setPlan(next);
      setSelectedUrl(variantUrl(next.selected_variant) ?? candidate.url);
    }).catch((reason: unknown) => {
      if (!cancelled) setError(reason instanceof Error ? reason.message : t("exploreExt.mediaManifestInspectError"));
    }).finally(() => { if (!cancelled) setBusy(false); });
    return () => { cancelled = true; };
  }, [candidate, onPlan, open, t]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const variants = useMemo(() => plan?.variants ?? [], [plan]);
  if (!open || !candidate) return null;
  const unsupported = Boolean(plan?.encrypted) || Boolean(error && /drm|encrypt|unsupported/i.test(error));

  return <div className="fixed inset-0 z-[110] flex items-start justify-end p-5 bg-black/20" role="presentation" onClick={onClose}>
    <aside className="w-[min(440px,calc(100vw-40px))] max-h-[calc(100vh-40px)] overflow-auto rounded-lg border border-[var(--border-strong)] bg-[var(--surface-strong)] shadow-2xl p-4" role="dialog" aria-modal="true" aria-label={t("exploreExt.mediaCaptureOptionsAria")} onClick={(event) => event.stopPropagation()}>
      <div className="flex items-start justify-between gap-3"><div className="min-w-0 flex-1"><p className="eyebrow">{t("exploreExt.mediaCaptureEyebrow")}</p><h3 className="font-semibold">{t("exploreExt.mediaChooseVariant")}</h3><p className="text-xs text-[var(--text-muted)] truncate max-w-[340px]" title={candidate.filename || candidate.url}>{candidate.filename || candidate.url}</p></div><button type="button" className="dlg-close shrink-0" onClick={onClose} aria-label={t("exploreExt.mediaCloseOptionsAria")} title={t("exploreExt.mediaCloseTitle")}>×</button></div>
      {busy && <p className="text-xs text-[var(--text-muted)] mt-4">{t("exploreExt.mediaInspecting")}</p>}
      {unsupported && <div className="mt-4 rounded-md border border-[var(--warning)] px-3 py-2 text-xs text-[var(--warning)]">{t("exploreExt.mediaDrmUnsupported")}</div>}
      {error && !unsupported && <div className="mt-4 rounded-md border border-[var(--danger)] px-3 py-2 text-xs text-[var(--danger)]">{error}</div>}
      {!busy && !unsupported && <div className="mt-4 space-y-2">
        <p className="text-xs text-[var(--text-muted)]">{t("exploreExt.mediaRecommended")}</p>
        <label className="flex items-center gap-2 rounded-md border border-[var(--accent-line)] bg-[var(--accent-soft)] px-3 py-2 text-sm cursor-pointer transition-colors hover:bg-[var(--surface-06)]"><input type="radio" name="media-variant" className="shrink-0" checked={selectedUrl === candidate.url || selectedUrl === variantUrl(plan?.selected_variant)} onChange={() => setSelectedUrl(variantUrl(plan?.selected_variant) ?? candidate.url)} /><span className="min-w-0 truncate" title={candidate.filename || t("exploreExt.mediaSourceFallback")}>{candidate.filename || t("exploreExt.mediaSourceFallback")}</span><span className="ml-auto shrink-0 text-xs text-[var(--text-muted)]">{t("exploreExt.mediaRecommendedLower")}</span></label>
        {variants.filter((variant) => variantUrl(variant) && variantUrl(variant) !== selectedUrl).map((variant, index) => { const url = variantUrl(variant)!; const labelText = String(variant.RESOLUTION ?? variant.resolution ?? variant.height ? `${variant.RESOLUTION ?? variant.resolution ?? `${variant.height}p`}` : t("exploreExt.mediaAlternative", { index: index + 1 })); return <label key={`${url}-${index}`} className="flex items-center gap-2 rounded-md border border-[var(--border)] px-3 py-2 text-sm cursor-pointer transition-colors hover:bg-[var(--surface-05)]"><input type="radio" name="media-variant" className="shrink-0" checked={selectedUrl === url} onChange={() => setSelectedUrl(url)} /><span className="min-w-0 truncate" title={labelText}>{labelText}</span><span className="ml-auto shrink-0 text-xs text-[var(--text-muted)]">{String(variant.BANDWIDTH ?? variant.bandwidth ?? "")}</span></label>; })}
        <button type="button" className="btn-accent w-full rounded-md px-3 py-2 text-xs mt-3" disabled={!selectedUrl || busy} onClick={() => { setBusy(true); void onImport(candidate, selectedUrl).finally(() => setBusy(false)); }}>{t("exploreExt.mediaAddSelected")}</button>
        <p className="text-[11px] text-[var(--text-subtle)]">{t("exploreExt.mediaEngineOwnershipNote")}</p>
      </div>}
    </aside>
  </div>;
}
