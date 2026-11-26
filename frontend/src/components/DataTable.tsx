// The list table used by every list: sort, filter, pager, tick boxes, set rows (TanStack Table).
import { Fragment, ReactNode, useMemo, useState } from "react";
import {
  ColumnDef,
  ExpandedState,
  getCoreRowModel,
  getExpandedRowModel,
  getFilteredRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
} from "@tanstack/react-table";
import { Modal } from "./Modal";
import { SearchSelect } from "./SearchSelect";

// ---------------------------------------------------------------- sortable, filterable table

export type Column<T> = {
  key: string;
  label: ReactNode;
  /** Value used for sorting (numbers sort as numbers). */
  value: (row: T) => string | number | null | undefined;
  /** Text the filter box searches in. Default: the value as text. */
  filterText?: (row: T) => string;
  render?: (row: T) => ReactNode;
  num?: boolean; // right-aligned number column
  className?: string; // extra class for the header and cells (e.g. a fixed width)
  wrap?: boolean; // allow line breaks
  noFilter?: boolean; // no filter box (e.g. a checkbox column)
  noSort?: boolean;
  stop?: boolean; // clicks in this cell do not open the row
};

/**
 * Table where every column can be sorted (click the header; again to reverse) and
 * filtered (box under the header, "contains", not case sensitive).
 */
// ─── Paging ─────────────────────────────────────────────────────────────────

/** Rows-per-page choices used everywhere; 0 = all rows. Paging shows only when a list has more than 15. */
export const PAGE_SIZES = [15, 25, 50, 0];

/** Pager under a list: rows per page, "1–15 of 32", first / previous / next / last. */
function Pager({
  total,
  size,
  page,
  pageCount,
  sizes,
  onSize,
  onPage,
}: {
  total: number;
  size: number;
  page: number;
  pageCount: number;
  sizes: number[];
  onSize: (size: number) => void;
  onPage: (page: number) => void;
}) {
  const first = size ? page * size : 0;
  return (
    <div className="row small pager">
      <label className="row gap-6">
        <span className="muted">Rows per page</span>
        <SearchSelect
          compact
          ariaLabel="Rows per page"
          value={size}
          onChange={(v: number) => onSize(v)}
          options={sizes.map((s) => ({ value: s, label: s ? String(s) : "All" }))}
        />
      </label>
      <span className="muted">
        {total === 0 ? "0 rows" : `${first + 1}–${size ? Math.min(first + size, total) : total} of ${total}`}
      </span>
      <span className="row gap-4">
        <button type="button" onClick={() => onPage(0)} disabled={page === 0} aria-label="First page">
          «
        </button>
        <button type="button" onClick={() => onPage(page - 1)} disabled={page === 0} aria-label="Previous page">
          ‹
        </button>
        <span className="muted">
          Page {page + 1} of {pageCount}
        </span>
        <button type="button" onClick={() => onPage(page + 1)} disabled={page >= pageCount - 1} aria-label="Next page">
          ›
        </button>
        <button
          type="button"
          onClick={() => onPage(pageCount - 1)}
          disabled={page >= pageCount - 1}
          aria-label="Last page"
        >
          »
        </button>
      </span>
    </div>
  );
}

/** Paging state for a list; the page size is remembered per list in this browser. */
function usePaging(storageKey: string | undefined, sizes: number[]) {
  const [size, setSize] = useState(() => savedPageSize(storageKey, sizes));
  const [page, setPage] = useState(0);
  const chooseSize = (next: number) => {
    setSize(next);
    setPage(0);
    try {
      if (storageKey) localStorage.setItem(`pageSize:${storageKey}`, String(next));
    } catch {
      /* not remembered */
    }
  };
  /** The page to show for `total` rows (the current one may no longer exist after deletes). */
  const view = (total: number) => {
    const pageCount = size ? Math.max(1, Math.ceil(total / size)) : 1;
    const current = Math.min(page, pageCount - 1);
    return { pageCount, current, first: size ? current * size : 0 };
  };
  return { size, page, setPage, chooseSize, view };
}

/** Remembered page size of a list (per browser). Reading or writing can fail (private mode): then the default is used. */
function savedPageSize(storageKey: string | undefined, sizes: number[]): number {
  try {
    const text = storageKey ? localStorage.getItem(`pageSize:${storageKey}`) : null;
    // Nothing saved -> the default. (Number(null) would be 0, which means "All".)
    const saved = text === null ? NaN : Number(text);
    return sizes.includes(saved) ? saved : sizes[0];
  } catch {
    return sizes[0];
  }
}

// ─── Selection and mass delete ──────────────────────────────────────────────

/** Ticked rows of a DataTable, by row key. */
export type Selection<T> = {
  selected: Set<string | number>;
  onChange: (next: Set<string | number>) => void;
  canSelect?: (row: T) => boolean;
};

/** "Delete selected (N)" for a list with tick boxes. Opens a window with every ticked item in a
 *  scrollable list and a "Confirm delete" button; items are deleted one by one with the list's
 *  own delete call, so the server's rules still apply (an item it refuses is reported, the rest
 *  are deleted). */
export function MassDelete({
  items,
  remove,
  onDone,
  what,
}: {
  items: { id: string | number; label: ReactNode }[];
  remove: (id: string | number) => Promise<unknown>;
  onDone: (deleted: (string | number)[]) => void;
  what: string; // e.g. "run", "endpoint"; used in the texts
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  async function confirm() {
    setBusy(true);
    const deleted: (string | number)[] = [],
      failed: string[] = [];
    for (const item of items) {
      try {
        await remove(item.id);
        deleted.push(item.id);
      } catch (e) {
        failed.push(`${typeof item.label === "string" ? item.label : "#" + item.id}: ${(e as Error).message}`);
      }
    }
    setBusy(false);
    setProblems(failed);
    if (!failed.length) setOpen(false);
    onDone(deleted);
  }
  return (
    <>
      <button
        type="button"
        className="danger"
        disabled={!items.length}
        onClick={() => {
          setProblems([]);
          setOpen(true);
        }}
      >
        Delete selected{items.length > 0 && ` (${items.length})`}
      </button>
      {open && (
        <Modal title={`Delete ${what}s`} onClose={() => !busy && setOpen(false)}>
          <div className="stack">
            {problems.length > 0 ? (
              <div className="alert error">
                Some could not be deleted:
                <ul className="delete-list">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </div>
            ) : (
              <>
                <div>
                  These {items.length} {what}(s) are deleted. This cannot be undone.
                </div>
                <ul className="delete-list">
                  {items.map((item) => (
                    <li key={item.id}>{item.label}</li>
                  ))}
                </ul>
              </>
            )}
            <div className="modal-foot">
              <button type="button" disabled={busy} onClick={() => setOpen(false)}>
                {problems.length ? "Close" : "Cancel"}
              </button>
              {!problems.length && (
                <button type="button" className="primary danger-fill" disabled={busy} onClick={confirm}>
                  {busy ? "Deleting…" : "Confirm delete"}
                </button>
              )}
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

// ─── The table ──────────────────────────────────────────────────────────────

export function DataTable<T>({
  rows,
  columns,
  rowKey,
  defaultSort,
  onRowClick,
  empty,
  pageSizes,
  storageKey,
  tableClassName,
  subRows,
  selection,
}: {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  defaultSort: { key: string; desc: boolean };
  onRowClick?: (row: T) => void;
  empty?: ReactNode;
  /** Extra class on the <table>, e.g. "live" for steady number columns. */
  tableClassName?: string;
  /** Rows that belong under a row (e.g. the variants of a set). A ▸ button opens them. They use
   *  the same columns, follow their parent through filtering, sorting and paging, and are not
   *  counted on their own. */
  subRows?: (row: T) => T[] | undefined;
  /** Choices of rows per page, first one is the default; 0 = all rows. */
  pageSizes?: number[];
  /** Name under which the chosen page size is remembered in this browser. */
  storageKey?: string;
  /** Tick boxes in a first column (for mass delete). The header box ticks every row that passes
   *  the filters; rows that `canSelect` refuses (e.g. built-in ones) get no box. */
  selection?: Selection<T>;
}) {
  const sizes = pageSizes ?? PAGE_SIZES;
  const [sort, setSort] = useState(defaultSort);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const paging = usePaging(storageKey, sizes); // page size remembered per list in this browser
  const setPage = paging.setPage;
  const active = Object.values(filters).some((f) => f.trim());
  const [expanded, setExpanded] = useState<ExpandedState>({});
  // With sub rows, a narrow first column holds the open / close button.
  const expandCell = subRows ? 1 : 0;

  // ---- The table model: TanStack Table (owner, 2026-11-24) does the sorting, filtering, paging,
  // ticking and opening of sub rows; the markup below stays ours.
  const textOf = (column: Column<T>, row: T) =>
    (column.filterText ? column.filterText(row) : String(column.value(row) ?? "")).toLowerCase();
  const tableColumns = useMemo<ColumnDef<T>[]>(
    () =>
      columns.map((column) => ({
        id: column.key,
        // Empty values become undefined, which TanStack keeps last in both directions.
        accessorFn: (row: T) => {
          const v = column.value(row);
          return v === null || v === "" ? undefined : v;
        },
        sortUndefined: "last",
        // Numbers as numbers; text by its numbers too ("run 9" before "run 10").
        sortingFn: (a, b, id) => {
          const x = a.getValue(id),
            y = b.getValue(id);
          return typeof x === "number" && typeof y === "number"
            ? x - y
            : String(x).localeCompare(String(y), undefined, { numeric: true });
        },
        enableSorting: !column.noSort,
        filterFn: (row, _id, wanted: string) => textOf(column, row.original).includes(wanted.trim().toLowerCase()),
      })),
    [columns],
  );
  const keyOf = useMemo(() => new Map<string, string | number>(), [rows]); // TanStack id -> our row key
  // The table state, kept as the same objects while nothing changes, so TanStack can reuse its
  // sorted, filtered and selected rows instead of working them out again on every render.
  const sorting = useMemo(
    () => (columns.some((c) => c.key === sort.key) ? [{ id: sort.key, desc: sort.desc }] : []),
    [columns, sort],
  );
  const columnFilters = useMemo(
    () =>
      Object.entries(filters)
        .filter(([, v]) => v.trim())
        .map(([id, value]) => ({ id, value })),
    [filters],
  );
  const rowSelection = useMemo(
    () => Object.fromEntries([...(selection?.selected ?? [])].map((k) => [String(k), true])),
    [selection?.selected],
  );
  const table = useReactTable<T>({
    data: rows,
    columns: tableColumns,
    getRowId: (row) => {
      const key = rowKey(row);
      keyOf.set(String(key), key);
      return String(key);
    },
    getSubRows: subRows ? (row) => subRows(row) : undefined,
    state: {
      sorting,
      columnFilters,
      pagination: { pageIndex: paging.page, pageSize: paging.size || Math.max(1, rows.length) },
      rowSelection,
      expanded,
    },
    onExpandedChange: setExpanded,
    enableRowSelection: (row) => row.depth === 0 && !!selection && (selection.canSelect?.(row.original) ?? true),
    onRowSelectionChange: (updater) => {
      const after = typeof updater === "function" ? updater(rowSelection) : updater;
      selection?.onChange(
        new Set(
          Object.keys(after)
            .filter((id) => after[id])
            .map((id) => keyOf.get(id) ?? id),
        ),
      );
    },
    maxLeafRowFilterDepth: 0, // sub rows follow their parent through the filters
    paginateExpandedRows: false, // and do not count as rows of a page
    autoResetPageIndex: false,
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    getExpandedRowModel: getExpandedRowModel(),
  });

  const allSorted = useReactTable<T>({
    data: rows,
    columns: tableColumns,
    getRowId: (row) => String(rowKey(row)),
    state: { sorting },
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  // Rows that pass the filters, sorted; the page shown; every row of the list.
  const matchingRows = table.getSortedRowModel().rows; // sorted after filtering
  const matching = matchingRows.map((row) => row.original);
  const shownCount = matching.length;
  const { pageCount, current: currentPage } = paging.view(matching.length);
  const onPage = new Set(
    table
      .getPaginationRowModel()
      .rows.filter((row) => row.depth === 0)
      .map((row) => row.original),
  );
  // Every row in its sorted place, filtered-out rows too (collapsed in place), so the columns keep
  // the width they need for all data and the rows do not move while typing in a filter. TanStack
  // sorts only the rows that pass the filters, so a second table without filters gives this order.
  const ordered = allSorted.getSortedRowModel().rows.map((row) => table.getRow(row.id, true));

  // Tick boxes: TanStack's row selection; "tick all" covers every row that passes the filters.
  const allTicked = table.getIsAllRowsSelected();
  const anyTickable = matchingRows.some((row) => row.getCanSelect());
  const selectCell = selection ? 1 : 0;

  const clickHeader = (column: Column<T>) => {
    if (column.noSort) return;
    setSort(sort.key === column.key ? { key: column.key, desc: !sort.desc } : { key: column.key, desc: false });
    setPage(0);
  };

  return (
    <>
      <div className="row small table-count">
        <span className="muted">{active ? `${shownCount} of ${rows.length} shown` : `${rows.length} in total`}</span>
        {active && (
          <button
            className="link"
            onClick={() => {
              setFilters({});
              setPage(0);
            }}
          >
            Clear filters
          </button>
        )}
      </div>
      <div className="table-wrap list-scroll">
        <table className={"data-table" + (tableClassName ? " " + tableClassName : "")}>
          <thead>
            <tr>
              {subRows && <th className="expand-col" aria-label="Open" />}
              {selection && (
                <th className="select-col">
                  <input
                    type="checkbox"
                    checked={allTicked}
                    disabled={!anyTickable}
                    onChange={table.getToggleAllRowsSelectedHandler()}
                    aria-label="Tick every row shown"
                    title="Tick every row that passes the filters"
                  />
                </th>
              )}
              {columns.map((column) => (
                <th
                  key={column.key}
                  className={[column.num && "num", column.className].filter(Boolean).join(" ") || undefined}
                  aria-sort={sort.key === column.key ? (sort.desc ? "descending" : "ascending") : undefined}
                >
                  {column.noSort ? (
                    column.label
                  ) : (
                    <button
                      type="button"
                      className="sort-head"
                      onClick={() => clickHeader(column)}
                      title="Sort by this column"
                    >
                      {column.label}
                      <span className="sort-mark">{sort.key === column.key ? (sort.desc ? "▼" : "▲") : "↕"}</span>
                    </button>
                  )}
                </th>
              ))}
            </tr>
            <tr className="filter-row">
              {subRows && <th className="expand-col" />}
              {selection && <th className="select-col" />}
              {columns.map((column) => (
                // The column's class here too, so a column that stays at the edge (actions-col) covers this row as well.
                <th key={column.key} className={column.className}>
                  {!column.noFilter && (
                    <input
                      value={filters[column.key] ?? ""}
                      placeholder="Filter…"
                      aria-label={`Filter ${typeof column.label === "string" ? column.label : column.key}`}
                      onChange={(e) => {
                        setFilters({ ...filters, [column.key]: e.target.value });
                        setPage(0);
                      }}
                    />
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ordered.map((tableRow) => {
              const row = tableRow.original;
              const key = rowKey(row);
              const children = subRows?.(row) ?? []; // in their own order, as before
              const isOpen = tableRow.getIsExpanded();
              const cells = (item: T) =>
                columns.map((column) => (
                  <td
                    key={column.key}
                    className={
                      [column.num && "num", column.wrap && "wrap", column.className].filter(Boolean).join(" ") ||
                      undefined
                    }
                    onClick={column.stop ? (e) => e.stopPropagation() : undefined}
                  >
                    {column.render ? column.render(item) : (column.value(item) ?? "–")}
                  </td>
                ));
              // Sub rows stay in the table collapsed while closed, like rows of other pages.
              const shown = (visible: boolean) => (visible ? undefined : { visibility: "collapse" as const });
              return (
                <Fragment key={key}>
                  <tr
                    className={onRowClick ? "clickable" : undefined}
                    onClick={onRowClick ? () => onRowClick(row) : undefined}
                    style={shown(onPage.has(row))}
                    aria-hidden={!onPage.has(row) || undefined}
                  >
                    {subRows && (
                      <td className="expand-col" onClick={(e) => e.stopPropagation()}>
                        {children.length > 0 && (
                          <button
                            type="button"
                            className="expand-btn"
                            onClick={() => tableRow.toggleExpanded()}
                            aria-expanded={isOpen}
                            aria-label={isOpen ? "Hide the rows inside" : `Show the ${children.length} rows inside`}
                          >
                            {isOpen ? "▾" : "▸"}
                          </button>
                        )}
                      </td>
                    )}
                    {selection && (
                      <td className="select-col" onClick={(e) => e.stopPropagation()}>
                        {tableRow.getCanSelect() && (
                          <input
                            type="checkbox"
                            checked={tableRow.getIsSelected()}
                            onChange={tableRow.getToggleSelectedHandler()}
                            aria-label="Tick this row"
                          />
                        )}
                      </td>
                    )}
                    {cells(row)}
                  </tr>
                  {children.map((child) => (
                    <tr
                      key={rowKey(child)}
                      className={"sub-row" + (onRowClick ? " clickable" : "")}
                      onClick={onRowClick ? () => onRowClick(child) : undefined}
                      style={shown(onPage.has(row) && isOpen)}
                      aria-hidden={!(onPage.has(row) && isOpen) || undefined}
                    >
                      <td className="expand-col" />
                      {selection && <td className="select-col" />}
                      {cells(child)}
                    </tr>
                  ))}
                </Fragment>
              );
            })}
            {shownCount === 0 && (
              <tr>
                <td colSpan={columns.length + expandCell + selectCell} className="empty">
                  {rows.length === 0 ? (empty ?? "Nothing here yet.") : "Nothing matches the filters."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {rows.length > sizes[0] && (
        <Pager
          total={matching.length}
          size={paging.size}
          page={currentPage}
          pageCount={pageCount}
          sizes={sizes}
          onSize={paging.chooseSize}
          onPage={setPage}
        />
      )}
    </>
  );
}
