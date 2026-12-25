import { useState } from "react";
import { useTranslation } from "react-i18next";
import { hostName, sharedHosts } from "../../lib/otherHosts";
import { Icon, ic } from "../icons";
import { switchHost } from "../switchHost";
import type { DownloadWithHistory } from "../types";
import { ActionMenu } from "../ui/ActionMenu";

/** "Use Pixeldrain instead", and a menu when more hosts have the file. Nothing when no other host does. */
export function OtherHosts({ tasks }: { tasks: DownloadWithHistory[] }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const [best, ...more] = sharedHosts(tasks);
  if (!best) return null;

  const use = (host: string) => {
    setBusy(true);
    void switchHost(tasks, host).finally(() => setBusy(false));
  };
  const label = (host: string) => t("shellExt.useHostInstead", { host: hostName(host) });
  return (
    <span className="inline-flex items-center gap-1 shrink-0" onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
      <button type="button" className="ui-link" style={{ fontSize: "10px" }} disabled={busy} title={best} onClick={() => use(best)}>
        {label(best)}
      </button>
      {more.length > 0 && (
        <button type="button" className="ui-link" disabled={busy} aria-haspopup="menu" title={t("shellExt.moreHosts")} aria-label={t("shellExt.moreHosts")}
          onClick={(e) => { const at = e.currentTarget.getBoundingClientRect(); setMenu({ x: at.left, y: at.bottom + 2 }); }}>
          <Icon d={ic.chevronDown} size={10} />
        </button>
      )}
      {menu && (
        <ActionMenu x={menu.x} y={menu.y} label={t("shellExt.moreHosts")} onClose={() => setMenu(null)}
          items={more.map((host) => ({ label: label(host), onSelect: () => use(host) }))} />
      )}
    </span>
  );
}
