import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { isProxyAddress } from "../../../lib/proxyAddress";
import { SettingRow, Toggle } from "../../ui/SettingsControls";

/** The proxy counts as on only once a usable address is saved with it. */
export function ProxySettings({ on, address, onChange }: {
  on: boolean;
  address: string;
  onChange: (key: "proxy" | "proxyAddr", value: string | boolean) => void;
}) {
  const { t } = useTranslation();
  const [entering, setEntering] = useState(false);
  const [draft, setDraft] = useState(address);
  useEffect(() => setDraft(address), [address]);
  const open = on || entering;
  const valid = isProxyAddress(draft);

  const toggle = () => {
    if (!on && entering && valid) {
      commit();
    } else if (open) {
      setEntering(false);
      setDraft(address);
      if (on) onChange("proxy", false);
    } else if (isProxyAddress(address)) {
      onChange("proxy", true);
    } else {
      setEntering(true);
    }
  };
  const commit = () => {
    if (!valid || (on && draft.trim() === address)) return;
    onChange("proxyAddr", draft.trim());
    // App switches the proxy on in the same save as the address.
    setEntering(false);
  };

  return (
    <>
      <SettingRow settingId="Use proxy server" label={t("settingsExt.useProxyServer")} sub={t("settingsExt.useProxyServerSub")}>
        <Toggle on={on} onToggle={toggle} />
      </SettingRow>
      {open && (
        <SettingRow settingId="Proxy address" label={t("settingsExt.proxyAddress")} sub={t("settingsExt.proxyAddressSub")} indent>
          <input
            type="text"
            className="win-input"
            value={draft}
            autoFocus={entering}
            aria-label={t("settingsExt.proxyAddress")}
            aria-invalid={!valid}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={(e) => { if (e.relatedTarget?.getAttribute("role") !== "switch") commit(); }}
            onKeyDown={(e) => { if (e.key === "Enter") commit(); }}
            placeholder="127.0.0.1:8080"
            style={{ width: "175px", borderColor: draft && !valid ? "var(--danger)" : undefined }}
          />
        </SettingRow>
      )}
    </>
  );
}
