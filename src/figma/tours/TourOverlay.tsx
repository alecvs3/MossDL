import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../icons";
import type { TourDefinition, TourDemoAction, TourDemoState, TourStep } from "./types";
import "./tourOverlay.css";

interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
}

interface CardSize {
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
const GAP = 14;
const EDGE = 16;
const DEFAULT_CARD_W = 400;
const DEFAULT_CARD_H = 220;

function isFullPaneRect(rect: Rect): boolean {
  return rect.width >= window.innerWidth * 0.65 && rect.height >= window.innerHeight * 0.55;
}

function computeCardPosition(
  rect: Rect | null,
  step: TourStep,
  cardSize: CardSize,
): React.CSSProperties {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const cardW = Math.min(cardSize.width || DEFAULT_CARD_W, vw - EDGE * 2);
  const cardH = Math.min(cardSize.height || DEFAULT_CARD_H, vh - EDGE * 2);

  const clampX = (x: number) => Math.max(EDGE, Math.min(vw - cardW - EDGE, Math.round(x)));
  const clampY = (y: number) => Math.max(EDGE, Math.min(vh - cardH - EDGE, Math.round(y)));

  const placement = step.placement ?? (rect ? "bottom" : "center");

  // Dock mode keeps the active workspace completely unobstructed & clickable.
  if (placement === "dock" || (rect && isFullPaneRect(rect) && placement !== "center")) {
    return {
      top: clampY(vh - cardH - 28),
      left: clampX(vw - cardW - 24),
    };
  }

  if (!rect || placement === "center") {
    return {
      top: clampY((vh - cardH) / 2),
      left: clampX((vw - cardW) / 2),
    };
  }

  const alignedX =
    step.align === "end"
      ? rect.left + rect.width - cardW
      : rect.left;

  if (placement === "right" && rect.left + rect.width + GAP + cardW <= vw - EDGE) {
    return {
      top: clampY(rect.top + rect.height / 2 - cardH / 2),
      left: clampX(rect.left + rect.width + GAP),
    };
  }
  if (placement === "left" && rect.left - GAP - cardW >= EDGE) {
    return {
      top: clampY(rect.top + rect.height / 2 - cardH / 2),
      left: clampX(rect.left - GAP - cardW),
    };
  }
  if (placement === "top" && rect.top - GAP - cardH >= EDGE) {
    return {
      top: clampY(rect.top - GAP - cardH),
      left: clampX(alignedX),
    };
  }
  if (rect.top + rect.height + GAP + cardH <= vh - EDGE) {
    return {
      top: clampY(rect.top + rect.height + GAP),
      left: clampX(alignedX),
    };
  }
  if (rect.top - GAP - cardH >= EDGE) {
    return {
      top: clampY(rect.top - GAP - cardH),
      left: clampX(alignedX),
    };
  }
  return {
    top: clampY(vh - cardH - 28),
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
  const [cardSize, setCardSize] = useState<CardSize>({ width: DEFAULT_CARD_W, height: DEFAULT_CARD_H });
  const cardRef = useRef<HTMLDivElement | null>(null);

  // Measure the card itself so positioning stays accurate across locales and demo banners.
  useLayoutEffect(() => {
    const el = cardRef.current;
    if (!el) return;
    const update = () => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        setCardSize((prev) =>
          Math.abs(prev.width - r.width) < 1 && Math.abs(prev.height - r.height) < 1
            ? prev
            : { width: r.width, height: r.height },
        );
      }
    };
    update();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [step?.id, demoState.statusText, demoState.error, demoState.busy]);

  useLayoutEffect(() => {
    if (!step?.anchor || step.placement === "dock" || step.placement === "center") {
      setAnchorRect(null);
      return;
    }

    let cancelled = false;
    let rafId = 0;
    let retryTimer = 0;
    let ro: ResizeObserver | null = null;

    const measure = () => {
      if (cancelled || !step.anchor) return false;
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
      // Allow route transitions to mount before settling on fallback position.
      rafId = requestAnimationFrame(() => {
        if (!measure()) {
          retryTimer = window.setTimeout(() => {
            measure();
          }, 120);
        }
      });
    }

    const onViewportChange = () => measure();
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
  }, [step?.id, step?.anchor, step?.route, step?.placement]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isTyping = Boolean(
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable),
      );
      if (e.key === "Escape") {
        e.preventDefault();
        onSkip();
      } else if (!isTyping && e.key === "ArrowRight") {
        e.preventDefault();
        if (isLast) onFinish();
        else onNext();
      } else if (!isTyping && e.key === "ArrowLeft" && !isFirst) {
        e.preventDefault();
        onPrev();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isFirst, isLast, onFinish, onNext, onPrev, onSkip]);

  if (!step) return null;

  const isDocked = step.placement === "dock" || (anchorRect ? isFullPaneRect(anchorRect) : false);
  const showSpotlight = Boolean(anchorRect && !isDocked && !step.interactive);
  const showBackdrop = !isDocked && !step.interactive && !showSpotlight && step.placement === "center";
  const cardStyle = computeCardPosition(anchorRect, step, cardSize);
  const actionRan = step.action ? Boolean(demoState.ranActions[step.action.kind]) : false;

  return (
    <div className="tour-layer" role="dialog" aria-modal="false" aria-label={tr(tour.titleKey)}>
      {showSpotlight && anchorRect && (
        <div
          className="tour-spotlight-ring"
          style={{
            top: anchorRect.top,
            left: anchorRect.left,
            width: anchorRect.width,
            height: anchorRect.height,
          }}
        />
      )}
      {showBackdrop && <div className="tour-backdrop" onClick={onSkip} />}

      <div
        ref={cardRef}
        key={step.id}
        className={`tour-card${isDocked ? " is-docked" : ""}`}
        style={cardStyle}
        data-tauri-drag-region="false"
      >
        <div className="tour-card-header">
          <div className="tour-header-meta">
            <span className={`tour-badge${step.action ? " is-live" : ""}`}>
              <Icon d={ic.sparkles} size={11} />
              {step.badgeKey ? tr(step.badgeKey) : tr(tour.titleKey)}
            </span>
            <span className="tour-step-counter">
              {t("tours.common.stepOf", { current: stepIndex + 1, total: tour.steps.length })}
            </span>
          </div>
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
            <div className="tour-demo-row">
              <button
                type="button"
                className="ui-primary tour-action-btn"
                disabled={demoState.busy}
                onClick={() => onRunAction(step.action!.kind)}
              >
                {demoState.busy
                  ? tr(step.action.runningLabelKey ?? "tours.common.runningDemo")
                  : actionRan && step.action.doneLabelKey
                    ? tr(step.action.doneLabelKey)
                    : tr(step.action.labelKey)}
              </button>
              <span className="tour-demo-note">{t("tours.common.autoCleaned")}</span>
            </div>
            {demoState.statusText && (
              <div className="tour-demo-status" role="status">
                <span className={`tour-status-dot${demoState.busy ? " is-busy" : ""}`} />
                <span>{demoState.statusText}</span>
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
            <span className="tour-secondary-text">{t("tours.onboarding.advancedHint")}</span>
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
          <div
            className="tour-progress"
            aria-label={t("tours.common.stepOf", { current: stepIndex + 1, total: tour.steps.length })}
          >
            {tour.steps.map((s, idx) => (
              <span
                key={s.id}
                className={`tour-dot${idx === stepIndex ? " active" : idx < stepIndex ? " done" : ""}`}
              />
            ))}
          </div>

          <div className="tour-actions">
            {!isLast && (
              <button type="button" className="ui-btn ghost sm" onClick={onSkip}>
                {t("tours.common.skip")}
              </button>
            )}
            {!isFirst && (
              <button type="button" className="ui-btn sm" onClick={onPrev}>
                {t("tours.common.back")}
              </button>
            )}
            {isLast ? (
              <button type="button" className="ui-primary tour-action-btn" onClick={onFinish}>
                {t("tours.common.done")}
              </button>
            ) : (
              <button type="button" className="ui-primary tour-action-btn" onClick={onNext}>
                {t("tours.common.next")}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
