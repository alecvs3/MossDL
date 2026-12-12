import React, { useEffect, useLayoutEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../icons";
import type { TourDefinition, TourDemoAction, TourDemoState } from "./types";
import "./tourOverlay.css";

interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
}

export interface TourOverlayProps {
  tour: TourDefinition;
  stepIndex: number;
  demoState: TourDemoState;
  onNext: () => void;
  onPrev: () => void;
  onSkip: () => void;
  onFinish: () => void;
  onRunAction: (action: TourDemoAction) => void;
  onStartSecondaryTour: (tourId: string) => void;
}

const PAD = 6;
const CARD_W = 390;
const CARD_H_EST = 250;
const GAP = 14;

function computeCardPosition(rect: Rect | null, placement: string | undefined): React.CSSProperties {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const cardW = Math.min(CARD_W, vw - 32);

  if (!rect || placement === "center") {
    return {
      top: Math.max(24, Math.round((vh - CARD_H_EST) / 2)),
      left: Math.max(16, Math.round((vw - cardW) / 2)),
    };
  }

  const clampX = (x: number) => Math.max(16, Math.min(vw - cardW - 16, Math.round(x)));
  const clampY = (y: number) => Math.max(16, Math.min(vh - CARD_H_EST - 16, Math.round(y)));

  const pref = placement ?? "bottom";
  if (pref === "right" && rect.left + rect.width + GAP + cardW < vw - 12) {
    return { top: clampY(rect.top), left: clampX(rect.left + rect.width + GAP) };
  }
  if (pref === "left" && rect.left - GAP - cardW > 12) {
    return { top: clampY(rect.top), left: clampX(rect.left - GAP - cardW) };
  }
  if (pref === "top" && rect.top - GAP - CARD_H_EST > 12) {
    return { top: clampY(rect.top - GAP - CARD_H_EST), left: clampX(rect.left) };
  }
  if (rect.top + rect.height + GAP + CARD_H_EST < vh - 12) {
    return { top: clampY(rect.top + rect.height + GAP), left: clampX(rect.left) };
  }
  // Fallback: place in the open bottom-right corner so the spotlighted area stays visible.
  return {
    top: clampY(vh - CARD_H_EST - 24),
    left: clampX(vw - cardW - 24),
  };
}

export function TourOverlay({
  tour,
  stepIndex,
  demoState,
  onNext,
  onPrev,
  onSkip,
  onFinish,
  onRunAction,
  onStartSecondaryTour,
}: TourOverlayProps) {
  const { t } = useTranslation();
  const tr = (key: string) => t(key as never);
  const step = tour.steps[stepIndex];
  const isFirst = stepIndex === 0;
  const isLast = stepIndex >= tour.steps.length - 1;
  const [anchorRect, setAnchorRect] = useState<Rect | null>(null);

  useLayoutEffect(() => {
    if (!step?.anchor) {
      setAnchorRect(null);
      return;
    }

    let cancelled = false;
    let rafId = 0;
    let retryTimer = 0;
    let ro: ResizeObserver | null = null;

    const measure = () => {
      if (cancelled || !step.anchor) return;
      const el = document.querySelector<HTMLElement>(`[data-tour="${step.anchor}"]`);
      if (!el) {
        setAnchorRect(null);
        return false;
      }
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) {
        setAnchorRect(null);
        return false;
      }
      setAnchorRect({
        top: Math.max(4, r.top - PAD),
        left: Math.max(4, r.left - PAD),
        width: r.width + PAD * 2,
        height: r.height + PAD * 2,
      });
      if (!ro && typeof ResizeObserver !== "undefined") {
        ro = new ResizeObserver(() => measure());
        ro.observe(el);
      }
      return true;
    };

    if (!measure()) {
      // Allow route transitions to mount before settling on centered fallback.
      rafId = requestAnimationFrame(() => {
        if (!measure()) {
          retryTimer = window.setTimeout(() => {
            measure();
          }, 120);
        }
      });
    }

    const onViewportChange = () => {
      measure();
    };
    window.addEventListener("resize", onViewportChange);
    window.addEventListener("scroll", onViewportChange, true);

    return () => {
      cancelled = true;
      if (rafId) cancelAnimationFrame(rafId);
      if (retryTimer) window.clearTimeout(retryTimer);
      ro?.disconnect();
      window.removeEventListener("resize", onViewportChange);
      window.removeEventListener("scroll", onViewportChange, true);
    };
  }, [step?.id, step?.anchor, step?.route]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onSkip();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        if (isLast) onFinish();
        else onNext();
      } else if (e.key === "ArrowLeft" && !isFirst) {
        e.preventDefault();
        onPrev();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isFirst, isLast, onFinish, onNext, onPrev, onSkip]);

  if (!step) return null;

  const cardStyle = computeCardPosition(anchorRect, step.placement);
  const actionRan = step.action ? Boolean(demoState.ranActions[step.action.kind]) : false;

  return (
    <div className="tour-layer" role="dialog" aria-modal="false" aria-label={tr(tour.titleKey)}>
      {anchorRect ? (
        <div
          className="tour-spotlight-ring"
          style={{
            top: anchorRect.top,
            left: anchorRect.left,
            width: anchorRect.width,
            height: anchorRect.height,
          }}
        />
      ) : (
        <div className="tour-backdrop" onClick={onSkip} />
      )}

      <div className="tour-card" style={cardStyle} data-tauri-drag-region="false">
        <div className="tour-card-header">
          <span className="tour-badge">
            <Icon d={ic.sparkles} size={11} />
            {step.badgeKey ? tr(step.badgeKey) : tr(tour.titleKey)}
          </span>
          <button
            type="button"
            className="tour-close-btn"
            onClick={onSkip}
            title={t("tours.common.skip")}
            aria-label={t("tours.common.skip")}
          >
            <Icon d={ic.close} size={14} />
          </button>
        </div>

        <h3 className="tour-title">{tr(step.titleKey)}</h3>
        <p className="tour-body">{tr(step.bodyKey)}</p>

        {step.action && (
          <div className="tour-demo-box">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <button
                type="button"
                className="ui-primary"
                style={{ height: 28, fontSize: 12 }}
                disabled={demoState.busy}
                onClick={() => onRunAction(step.action!.kind)}
              >
                {demoState.busy
                  ? tr(step.action.runningLabelKey ?? "tours.common.runningDemo")
                  : actionRan && step.action.doneLabelKey
                    ? tr(step.action.doneLabelKey)
                    : tr(step.action.labelKey)}
              </button>
              <span style={{ fontSize: 11, color: "var(--text-muted, #94a3b8)" }}>
                {t("tours.common.autoCleaned")}
              </span>
            </div>
            {demoState.statusText && (
              <div className="tour-demo-status" role="status">
                {demoState.statusText}
              </div>
            )}
            {demoState.error && (
              <div className="tour-demo-error" role="alert">
                {demoState.error}
              </div>
            )}
          </div>
        )}

        {step.secondaryTour && (
          <div className="tour-secondary-optin">
            <span style={{ fontSize: 12, color: "var(--text-secondary, #cbd5e1)" }}>
              {t("tours.onboarding.advancedHint")}
            </span>
            <button
              type="button"
              className="ui-btn sm shrink-0"
              onClick={() => onStartSecondaryTour(step.secondaryTour!.tourId)}
            >
              {tr(step.secondaryTour.labelKey)}
            </button>
          </div>
        )}

        <div className="tour-footer">
          <div className="tour-progress" aria-label={t("tours.common.stepOf", { current: stepIndex + 1, total: tour.steps.length })}>
            {tour.steps.map((s, idx) => (
              <span
                key={s.id}
                className={`tour-dot${idx === stepIndex ? " active" : idx < stepIndex ? " done" : ""}`}
              />
            ))}
          </div>

          <div className="tour-actions">
            <button type="button" className="ui-btn ghost sm" onClick={onSkip}>
              {t("tours.common.skip")}
            </button>
            {!isFirst && (
              <button type="button" className="ui-btn sm" onClick={onPrev}>
                {t("tours.common.back")}
              </button>
            )}
            {isLast ? (
              <button type="button" className="ui-primary" style={{ height: 28, fontSize: 12 }} onClick={onFinish}>
                {t("tours.common.done")}
              </button>
            ) : (
              <button type="button" className="ui-primary" style={{ height: 28, fontSize: 12 }} onClick={onNext}>
                {t("tours.common.next")}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
