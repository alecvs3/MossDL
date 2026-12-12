import React from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../icons";
import type { TourDefinition } from "./types";

export interface WhatsNewBannerProps {
  tour: TourDefinition | null;
  onStartTour: () => void;
  onDismiss: () => void;
}

export function WhatsNewBanner({ tour, onStartTour, onDismiss }: WhatsNewBannerProps) {
  const { t } = useTranslation();
  if (!tour) return null;

  return (
    <div role="status" className="shell-banner ok" data-tauri-drag-region="false">
      <Icon d={ic.sparkles} size={13} style={{ color: "var(--accent-light)", flexShrink: 0 }} />
      <span className="flex-1 truncate">
        {t("tours.banner.whatsNew", { version: tour.version ?? "0.4.0" })}
        {tour.summaryKey ? ` — ${t(tour.summaryKey as never)}` : ""}
      </span>
      <button
        type="button"
        className="ui-primary shrink-0"
        style={{ height: 24, fontSize: 11 }}
        onClick={onStartTour}
      >
        {t("tours.banner.takeTour")}
      </button>
      <button
        type="button"
        className="ui-btn ghost sm shrink-0"
        onClick={onDismiss}
        aria-label={t("tours.banner.dismiss")}
      >
        {t("tours.banner.dismiss")}
      </button>
    </div>
  );
}
