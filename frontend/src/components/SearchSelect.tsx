// The app's one dropdown (react-select).
import { ReactNode } from "react";
import Select, { createFilter } from "react-select";

/** One choice of a SearchSelect: its value, the text shown and searched, an optional second line. */
export type PickOption = {
  value: string | number;
  label: string;
  detail?: string;
  search?: string;
  disabled?: boolean;
  struck?: boolean; // shown struck through: a choice that exists but is not allowed here
  muted?: boolean; // greyed out but still pickable (an offline agent: the test waits for it)
  icon?: ReactNode; // shown before the label, in the list and once picked
};

/** The label, with the option's icon before it when it has one. */
const labelOf = (o: PickOption) =>
  o.icon ? (
    <span className="pick-icon-label">
      {o.icon}
      {o.label}
    </span>
  ) : (
    o.label
  );

/** Lists longer than this get a search box (typing narrows the list); shorter ones only open and pick. */
const SEARCH_FROM = 8;

/**
 * The app's one dropdown (react-select; every pick list uses it,
 * so they all look and work the same). Open it and pick; a list of more than 7 options also lets
 * you type to narrow it (the library's own filter, over the label with its #ID, the second line and
 * `search`). `multi` picks several, kept in the order they were picked. `compact` = as wide as its
 * text, for small pickers inside a line. Looks follow the CSS tokens (classes "pick__…").
 */
export function SearchSelect({
  options,
  value,
  onChange,
  multi = false,
  placeholder,
  ariaLabel,
  required,
  noOptions,
  disabled,
  compact,
  searchable,
  title,
}: {
  options: PickOption[];
  value: string | number | (string | number)[] | null;
  /** Gets the picked value (a list with `multi`, null when cleared). */
  onChange(value: string | number | (string | number)[] | null): void;
  multi?: boolean;
  placeholder?: string;
  ariaLabel: string;
  required?: boolean;
  noOptions?: string;
  disabled?: boolean;
  compact?: boolean;
  searchable?: boolean;
  title?: string;
}) {
  const byValue = new Map(options.map((o) => [o.value, o]));
  const selected = multi
    ? (((value as (string | number)[]) ?? []).map((v) => byValue.get(v)).filter(Boolean) as PickOption[])
    : value === null || value === undefined
      ? null
      : (byValue.get(value as string | number) ?? null);
  return (
    <div className={"pick" + (compact ? " pick-compact" : "")} title={title}>
      <Select<PickOption, boolean>
        unstyled
        classNamePrefix="pick"
        aria-label={ariaLabel}
        required={required}
        isDisabled={disabled}
        options={options}
        value={selected}
        isMulti={multi}
        closeMenuOnSelect={!multi}
        hideSelectedOptions={false}
        isSearchable={searchable ?? (multi || options.length >= SEARCH_FROM)}
        isOptionDisabled={(o) => !!o.disabled}
        placeholder={placeholder ?? "Choose…"}
        noOptionsMessage={() => noOptions ?? "Nothing matches"}
        filterOption={createFilter({ stringify: (o) => `${o.label} ${o.data.detail ?? ""} ${o.data.search ?? ""}` })}
        formatOptionLabel={(o, meta) =>
          meta.context === "menu" && o.detail ? (
            <div className={o.muted ? "pick-muted" : undefined}>
              <div className={o.struck ? "struck" : undefined}>{labelOf(o)}</div>
              <div className="pick-detail">{o.detail}</div>
            </div>
          ) : (
            labelOf(o)
          )
        }
        // In a window the list would be cut off at the window's edge: draw it over the page instead.
        menuPortalTarget={document.body}
        menuPosition="fixed"
        styles={{ menuPortal: (base) => ({ ...base, zIndex: 50 }) }} // above windows (.overlay is 10); set inline by the library
        onChange={(next) =>
          onChange(
            multi ? (next as readonly PickOption[]).map((o) => o.value) : next ? (next as PickOption).value : null,
          )
        }
      />
    </div>
  );
}
