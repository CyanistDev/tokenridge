// Page tabs kept in the address hash.
import { ReactNode, useState } from "react";
import { Tabs as TabsRoot, TabsList, TabsTrigger } from "@/components/ui/tabs";

/**
 * The tab shown on a page, kept in the address hash ("#groups") so links and reloads open it.
 * `fallback` = the tab without a hash (its address has no hash); null = no fixed default (the page
 * picks one), then every tab writes its own hash.
 */
export function useHashTab<T extends string>(ids: readonly T[], fallback: T): [T, (next: T) => void];
export function useHashTab<T extends string>(ids: readonly T[], fallback: null): [T | null, (next: T) => void];
export function useHashTab<T extends string>(ids: readonly T[], fallback: T | null): [T | null, (next: T) => void] {
  const [tab, setTab] = useState<T | null>(() => ids.find((id) => "#" + id === window.location.hash) ?? fallback);
  const choose = (next: T) => {
    setTab(next);
    window.history.replaceState(null, "", next === fallback ? "#" : "#" + next);
  };
  return [tab, choose];
}

/** A row of page tabs (shadcn/ui Tabs): one trigger per tab, the active one raised. Pair with useHashTab. */
export function Tabs<T extends string>({
  tabs,
  active,
  onChange,
  label,
}: {
  tabs: { id: T; label: ReactNode; hidden?: boolean }[];
  active: T | null;
  onChange: (id: T) => void;
  label?: string;
}) {
  return (
    <TabsRoot value={active ?? ""} onValueChange={(id) => onChange(id as T)} className="page-tabs mb-3">
      <TabsList aria-label={label} className="h-auto flex-wrap">
        {tabs
          .filter((t) => !t.hidden)
          .map((t) => (
            <TabsTrigger key={t.id} value={t.id} className="px-3 py-1.5 data-[state=active]:bg-card">
              {t.label}
            </TabsTrigger>
          ))}
      </TabsList>
    </TabsRoot>
  );
}
