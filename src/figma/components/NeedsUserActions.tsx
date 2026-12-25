import { useTranslation } from "react-i18next";
import { browserPage, explorablePage } from "../../lib/stopReason";
import { openInExplore } from "../exploreDoor";
import { openDownloadPage } from "../fileActions";
import { Icon, ic } from "../icons";
import type { DownloadWithHistory } from "../types";

/** Row buttons for a download that waits for the user: open its page, or try again. */
export function NeedsUserActions({ d, btn, iconSize, onRetry }: {
  d: DownloadWithHistory;
  btn: string;
  iconSize: number;
  onRetry: () => void;
}) {
  const { t } = useTranslation();
  const page = explorablePage(d);
  return (
    <>
      {page ? (
        <button
          type="button"
          onClick={(e) => { e.stopPropagation(); openInExplore(page); }}
          className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-primary`}
          title={t("shellExt.openInExplore")}
          aria-label={`${t("shellExt.openInExplore")}: ${d.name}`}
        >
          <Icon d={ic.search} size={iconSize} />
        </button>
      ) : browserPage(d) && (
        <button
          type="button"
          onClick={(e) => { e.stopPropagation(); void openDownloadPage(d); }}
          className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-primary`}
          title={t("routesExt.openInBrowser")}
          aria-label={`${t("routesExt.openInBrowser")}: ${d.name}`}
        >
          <Icon d={ic.externalLink} size={iconSize} />
        </button>
      )}
      <button
        type="button"
        onClick={(e) => { e.stopPropagation(); onRetry(); }}
        className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-retry`}
        title={t("shellExt.retryDownload")}
        aria-label={t("shellExt.retryItem", { name: d.name })}
      >
        <Icon d={ic.refreshCw} size={iconSize} />
      </button>
    </>
  );
}
