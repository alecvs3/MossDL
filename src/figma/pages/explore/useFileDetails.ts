import { useCallback, useEffect, useRef, useState } from "react";
import { exploreFileDetails, type FileDetails } from "../../../api";
import { emitLog } from "../../../lib/telemetry";
import { newLinks, pagesOf, readFileDetails, writeFileDetails, type DetailsByUrl } from "./exploreFileDetails";
import type { CrawlRecord, ExploreNode } from "./exploreModel";

/** Real names, types and sizes the engine reported for links, by address. They arrive after the page's own result. */
export function useFileDetails() {
  const [details, setDetails] = useState<DetailsByUrl>(() => readFileDetails(window.localStorage));
  const since = useRef(Date.now());
  const asked = useRef(new Set<string>());

  useEffect(() => {
    function receive(event: Event) {
      const { url, ...found } = (event as CustomEvent<FileDetails & { url: string }>).detail;
      setDetails((all) => ({ ...all, [url]: { ...found, scores: { ...all[url]?.scores, ...found.scores } } }));
    }
    window.addEventListener("mossdl:explore-file-details", receive);
    return () => window.removeEventListener("mossdl:explore-file-details", receive);
  }, []);

  useEffect(() => {
    if (!writeFileDetails(details, window.localStorage)) void emitLog("WARNING", "ui:explore", "File names could not be kept for the next start");
  }, [details]);

  const lookUp = useCallback((tree: ExploreNode[], crawls: CrawlRecord[]) => {
    const urls = newLinks(tree, crawls, since.current, asked.current);
    if (!urls.length) return;
    exploreFileDetails(urls, pagesOf(urls, tree, crawls))
      .then(({ known }) => { if (Object.keys(known).length) setDetails((all) => ({ ...all, ...known })); })
      .catch((error: unknown) => void emitLog("WARNING", "ui:explore", "File names could not be looked up", { links: urls.length }, error));
  }, []);

  return { details, lookUp };
}
