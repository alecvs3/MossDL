import React, { useEffect, useState, type ComponentProps, type ComponentType } from "react";
import { useTranslation } from "react-i18next";

/**
 * Start the page chunk only on its first visit. Publish it as an ordinary
 * update so React need not hold a newly mounted Suspense fallback on screen
 * after a fast local import. Keep the module, never the page instance.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type LoadOnVisitComponent<T extends ComponentType<any>> = ComponentType<ComponentProps<T>> & {
  preload: () => Promise<void>;
};

export function loadOnVisit<T extends ComponentType<any>>(load: () => Promise<{ default: T }>): LoadOnVisitComponent<T> {
  let ready: T | undefined;
  let pending: ReturnType<typeof load> | undefined;

  const preload = (): Promise<void> => {
    if (ready) return Promise.resolve();
    pending ??= load();
    return pending.then(
      module => {
        ready = module.default;
      },
      error => {
        pending = undefined;
        throw error;
      },
    );
  };

  function OnDemandPage(props: ComponentProps<T>) {
    const { t } = useTranslation();
    const [Page, setPage] = useState<T | undefined>(() => ready);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
      if (Page || failed) return;
      let active = true;
      void preload().then(() => {
        if (active && ready) setPage(() => ready);
      }, error => {
        if (active) {
          console.error("Could not load page", error);
          setFailed(true);
        }
      });
      return () => { active = false; };
    }, [Page, failed]);

    if (Page) return <Page {...props} />;
    return (
      <div role="status" className="grid h-full place-items-center text-xs" style={{ color: "var(--ink-60)" }}>
        {failed
          ? <button type="button" className="dlg-button" onClick={() => setFailed(false)}>{t("common.retry", "Retry")}</button>
          : t("common.loading", "Loading…")}
      </div>
    );
  }

  OnDemandPage.preload = preload;
  return OnDemandPage;
}
