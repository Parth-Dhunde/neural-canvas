import type { ComponentType, ReactNode } from "react";
import { ChevronDown, Info } from "lucide-react";
import { sourceLabel, type MetricsSource } from "@/lib/jobMetrics";
import { cn } from "@/lib/utils";

type Icon = ComponentType<{ className?: string; strokeWidth?: number }>;

export type Accent = "violet" | "bronze" | "teal" | "success" | "warning" | "destructive";

const ACCENT_TEXT: Record<Accent, string> = {
  violet: "text-violet",
  bronze: "text-bronze",
  teal: "text-teal",
  success: "text-success",
  warning: "text-warning",
  destructive: "text-destructive",
};

const ACCENT_CHIP: Record<Accent, string> = {
  violet: "border-violet/35 bg-violet/10",
  bronze: "border-bronze/35 bg-bronze/10",
  teal: "border-teal/30 bg-teal/10",
  success: "border-success/35 bg-success/10",
  warning: "border-warning/40 bg-warning/10",
  destructive: "border-destructive/40 bg-destructive/10",
};

/** A short explanation of a technical metric: a hover tooltip and screen-reader text. */
export function InfoHint({ text, className }: { text: string; className?: string }) {
  return (
    <span
      title={text}
      className={cn("inline-flex shrink-0 cursor-help text-subtle hover:text-ivory", className)}
    >
      <Info className="h-3 w-3" strokeWidth={1.8} aria-hidden />
      <span className="sr-only">{text}</span>
    </span>
  );
}

/**
 * One headline value. `value` null renders `missing` (e.g. "Not recorded") in the subdued ink, so
 * an absent measurement never looks like a real number.
 */
export function MetricTile({
  label,
  value,
  missing = "Not recorded",
  hint,
  sub,
  accent,
  className,
}: {
  label: string;
  value: string | null;
  missing?: string;
  hint?: string;
  sub?: ReactNode;
  accent?: Accent;
  className?: string;
}) {
  const available = value !== null;
  return (
    <div className={cn("nc-tile min-w-0 rounded-sm border border-border p-3", className)}>
      <div className="flex items-center gap-1.5">
        <span className="label-caps truncate">{label}</span>
        {hint && <InfoHint text={hint} />}
      </div>
      <div
        className={cn(
          "mono mt-1 truncate text-xl",
          available ? (accent ? ACCENT_TEXT[accent] : "text-ivory") : "text-base text-subtle",
        )}
        title={available ? value : undefined}
      >
        {available ? value : missing}
      </div>
      {sub && <div className="mt-0.5 text-xs text-subtle">{sub}</div>}
    </div>
  );
}

/** A labelled value in a definition list; missing values say why instead of showing a number. */
export function Kv({
  label,
  value,
  missing = "Not recorded",
  hint,
  kind,
}: {
  label: string;
  value: ReactNode | null;
  missing?: string;
  hint?: string;
  /** "configured": a setting rather than a measurement. */
  kind?: "measured" | "configured";
}) {
  const available = value !== null && value !== undefined;
  return (
    <div className="flex min-w-0 items-baseline justify-between gap-3 py-1.5 text-sm">
      <dt className="flex min-w-0 items-center gap-1.5 text-muted-foreground">
        <span className="truncate">{label}</span>
        {hint && <InfoHint text={hint} />}
        {kind === "configured" && (
          <span className="mono rounded-sm border border-border px-1 text-[0.625rem] uppercase tracking-wider text-subtle">
            Config
          </span>
        )}
      </dt>
      <dd
        className={cn(
          "mono min-w-0 text-right break-words",
          available ? "text-ivory" : "text-subtle",
        )}
      >
        {available ? value : missing}
      </dd>
    </div>
  );
}

export function KvList({ children, className }: { children: ReactNode; className?: string }) {
  return <dl className={cn("divide-y divide-border/60", className)}>{children}</dl>;
}

export function SourceNote({ source, extra }: { source?: MetricsSource | null; extra?: string }) {
  const text = [sourceLabel(source ?? null), extra].filter(Boolean).join(" · ");
  if (!text) return null;
  return <p className="mt-2 text-2xs text-subtle">{text}</p>;
}

export function Callout({
  tone = "teal",
  title,
  children,
}: {
  tone?: Accent;
  title?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("rounded-sm border p-3 text-sm", ACCENT_CHIP[tone])}>
      {title && (
        <div className={cn("label-caps mb-1 !tracking-wider", ACCENT_TEXT[tone])}>{title}</div>
      )}
      <div className="text-muted-foreground">{children}</div>
    </div>
  );
}

/** A collapsible metrics category. Open by default on wide screens; the summary line stays visible. */
export function MetricSection({
  id,
  title,
  icon: IconComponent,
  accent = "teal",
  summary,
  defaultOpen = true,
  children,
}: {
  id: string;
  title: string;
  icon: Icon;
  accent?: Accent;
  summary?: ReactNode;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  return (
    <details id={id} open={defaultOpen} className="group panel scroll-mt-4 overflow-hidden">
      <summary className="nc-panel-header hairline-b flex min-h-12 cursor-pointer list-none items-center gap-3 px-4 py-2.5 select-none [&::-webkit-details-marker]:hidden">
        <span
          className={cn(
            "grid h-7 w-7 shrink-0 place-items-center rounded-sm border",
            ACCENT_CHIP[accent],
          )}
        >
          <IconComponent className={cn("h-3.5 w-3.5", ACCENT_TEXT[accent])} strokeWidth={1.7} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="label-title block">{title}</span>
          {summary && (
            <span className="mono mt-0.5 block truncate text-2xs text-subtle">{summary}</span>
          )}
        </span>
        <ChevronDown
          className="h-4 w-4 shrink-0 text-subtle transition-transform duration-150 group-open:rotate-180"
          aria-hidden
        />
      </summary>
      <div className="p-4 sm:p-5">{children}</div>
    </details>
  );
}

export function SubHeading({ children, hint }: { children: ReactNode; hint?: string }) {
  return (
    <div className="mb-1 mt-4 flex items-center gap-1.5 first:mt-0">
      <h3 className="label-caps !text-muted-foreground">{children}</h3>
      {hint && <InfoHint text={hint} />}
    </div>
  );
}
