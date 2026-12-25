import { useCallback, useEffect, useRef, useState } from "react";
import { solverProgress } from "../../liveAdapters";

const searchProgress = (pages: number, best: number) =>
  best > 0 ? `Checked ${pages} page${pages === 1 ? "" : "s"}, best so far ${Math.round(best * 100)}%` : `Checked ${pages} page${pages === 1 ? "" : "s"}…`;

/** Only a live request can update its row. Delayed events may arrive after a retry. */
export function useSolverProgress() {
  const pending = useRef(new Map<string, string>());
  const [progress, setProgress] = useState<Record<string, string>>({});

  useEffect(() => {
    function receive(event: Event) {
      const { request_id, step, engine, pages, best } = (event as CustomEvent).detail ?? {};
      const row = pending.current.get(request_id);
      const label = step === "search" ? searchProgress(pages, best) : solverProgress(step, engine);
      if (row && label) setProgress((prev) => ({ ...prev, [row]: label }));
    }
    window.addEventListener("mossdl:explore-solver", receive);
    return () => window.removeEventListener("mossdl:explore-solver", receive);
  }, []);

  const track = useCallback(async <T>(row: string, action: (request: string) => Promise<T>) => {
    const request = crypto.randomUUID();
    pending.current.set(request, row);
    try {
      return await action(request);
    } finally {
      pending.current.delete(request);
      setProgress((prev) => {
        if (!(row in prev)) return prev;
        const next = { ...prev };
        delete next[row];
        return next;
      });
    }
  }, []);

  /** Request ids still running for a row. */
  const requestsFor = useCallback((row: string) =>
    [...pending.current].filter(([, r]) => r === row).map(([request]) => request), []);

  return { progress, track, requestsFor };
}
