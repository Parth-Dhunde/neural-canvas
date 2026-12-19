import { cn } from "@/lib/utils";

export interface BarRow {
  key: string | number;
  label: string;
  /** Bar length relative to the row set's maximum (0–1); null draws no bar. */
  share: number | null;
  /** The value at the bar's end, or why there is no value. */
  valueText: string;
  /** Extra hover text (start/end times, notes). */
  tooltip?: string;
  /** Emphasised row (e.g. the slowest stage), named in `badge` so it is not colour alone. */
  highlight?: boolean;
  badge?: string;
}

/**
 * Horizontal bars in one hue: the label names each row, the bar grows from a common baseline
 * with a rounded data end, and the value sits at the tip. A highlighted row uses copper and a
 * text badge. Rows without a value show the reason in place of a bar.
 */
export function BarRows({
  rows,
  ariaLabel,
  labelWidth = "9.5rem",
}: {
  rows: BarRow[];
  ariaLabel: string;
  labelWidth?: string;
}) {
  return (
    <ul aria-label={ariaLabel} className="space-y-1.5">
      {rows.map((row) => (
        <li
          key={row.key}
          title={row.tooltip ?? `${row.label}: ${row.valueText}`}
          className="group grid items-center gap-3 rounded-sm px-1 py-0.5 hover:bg-surface-2/60"
          style={{ gridTemplateColumns: `minmax(0, ${labelWidth}) minmax(0, 1fr)` }}
        >
          <span className="flex min-w-0 items-center gap-1.5 text-sm">
            <span className="truncate text-muted-foreground group-hover:text-ivory">
              {row.label}
            </span>
            {row.badge && (
              <span className="mono shrink-0 rounded-sm border border-bronze/45 bg-bronze/10 px-1 text-[0.625rem] uppercase tracking-wider text-bronze">
                {row.badge}
              </span>
            )}
          </span>
          <span className="flex min-w-0 items-center gap-2">
            {row.share !== null && (
              <span
                aria-hidden
                className={cn(
                  "h-3 shrink-0 rounded-r-[4px]",
                  row.highlight ? "bg-bronze" : "bg-teal/75",
                )}
                style={{ width: `max(2px, calc(${(row.share * 100).toFixed(2)}% - 5.5rem))` }}
              />
            )}
            <span
              className={cn(
                "mono shrink-0 text-xs",
                row.share !== null ? "text-ivory" : "text-subtle",
              )}
              style={{ fontVariantNumeric: "tabular-nums" }}
            >
              {row.valueText}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}
