// Loading data for a page (TanStack Query).
import { useCallback, useEffect, useId, useState } from "react";
import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";

/** How long a shared list counts as fresh: a window opened right after its page uses the page's copy. */
const SHARED_FRESH_MS = 10_000;

/** Load data, with reload() and optional polling. */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[], pollMs = 0, share?: string) {
  // Built on TanStack Query: the data of this component, kept under a key made
  // from its own id and `deps`. pollMs > 0 = read again every pollMs; the last data stays shown
  // while new data loads; no automatic retries (an error shows at once, as before); the page also
  // reads again when the browser tab gets the focus back.
  // share: a name for a list several parts of a page load (e.g. "endpoints"): they then share one copy,
  // read once and kept for SHARED_FRESH_MS; reload() in any of them reads it again for all.
  const id = useId();
  const query = useQuery({
    queryKey: share ? ["shared", share, ...deps] : ["load", id, ...deps],
    staleTime: share ? SHARED_FRESH_MS : 0,
    queryFn: loader,
    refetchInterval: pollMs || false,
    placeholderData: keepPreviousData,
    retry: false,
  });
  // (setError is also returned so pages can show the error of a failed action in the same place)
  const [ownError, setError] = useState("");
  useEffect(() => {
    if (query.isSuccess) setError("");
    // eslint-disable-next-line react-hooks/exhaustive-deps -- clears the error when a load finishes, which is when dataUpdatedAt changes
  }, [query.dataUpdatedAt]); // a fresh load clears it
  // eslint-disable-next-line react-hooks/exhaustive-deps -- refetch stays the same; the query object is new on every render
  const reload = useCallback(() => query.refetch().then(() => undefined), [query.refetch]);
  return {
    data: (query.data ?? null) as T | null,
    error: ownError || (query.error ? (query.error as Error).message : ""),
    reload,
    setError,
  };
}

/** A save, delete or other action started by a click (TanStack Query's useMutation): run(work)
 * resolves true when the work succeeded; error holds the last failure's message, cleared when the next
 * run starts; busy is true while it runs. */
export function useAction() {
  const mutation = useMutation({ mutationFn: (work: () => Promise<unknown>) => work() });
  const run = (work: () => Promise<unknown>) =>
    mutation.mutateAsync(work).then(
      () => true,
      () => false,
    );
  return { run, error: mutation.error ? mutation.error.message : "", busy: mutation.isPending };
}
