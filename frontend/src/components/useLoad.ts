// Loading data for a page (TanStack Query).
import { useCallback, useEffect, useId, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";

/** Load data, with reload() and optional polling. */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[], pollMs = 0) {
  // Built on TanStack Query (owner, 2026-11-24): the data of this component, kept under a key made
  // from its own id and `deps`. pollMs > 0 = read again every pollMs; the last data stays shown
  // while new data loads; no automatic retries (an error shows at once, as before); the page also
  // reads again when the browser tab gets the focus back.
  const id = useId();
  const query = useQuery({
    queryKey: ["load", id, ...deps],
    queryFn: loader,
    refetchInterval: pollMs || false,
    placeholderData: keepPreviousData,
    retry: false,
  });
  // (setError is also returned so pages can show the error of a failed action in the same place)
  const [ownError, setError] = useState("");
  useEffect(() => {
    if (query.isSuccess) setError("");
  }, [query.dataUpdatedAt]); // a fresh load clears it
  const reload = useCallback(() => query.refetch().then(() => undefined), [query.refetch]);
  return {
    data: (query.data ?? null) as T | null,
    error: ownError || (query.error ? (query.error as Error).message : ""),
    reload,
    setError,
  };
}
