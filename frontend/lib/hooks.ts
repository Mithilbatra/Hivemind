"use client";
import { useCallback, useEffect, useRef, useState } from "react";

/** Load on mount, then every `ms` (or never if ms is 0). Errors are kept, not thrown. */
export function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const sent = useRef(0), shown = useRef(0);  // request numbers
  const reload = useCallback(async () => {
    const n = ++sent.current;
    let answer: T | undefined, problem: string | null = null;
    try { answer = await fnRef.current(); } catch (e) { problem = (e as Error).message; }
    if (n < shown.current) return;  // slower than a later request, whose answer is already on screen
    shown.current = n;
    if (answer !== undefined) setData(answer);
    setError(problem);
  }, []);
  useEffect(() => {
    reload();
    if (!ms) return;
    const id = setInterval(() => { if (!document.hidden) reload(); }, ms);  // a background tab costs nothing
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, reload, ...deps]);
  return { data, error, reload };
}

/** Sets the browser tab's title. The pages are client components, so they can't export Next's `metadata`. */
export function useTitle(title: string) {
  useEffect(() => { document.title = `${title} · Hivemind`; }, [title]);
}

export function ago(iso: string | null): string {
  if (!iso) return "–";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}
