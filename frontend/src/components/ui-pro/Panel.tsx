import { cn } from "@/lib/utils";
import { forwardRef, type ReactNode } from "react";

export function Panel({
  title,
  action,
  children,
  className,
  bodyClassName,
  dense,
}: {
  title?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  dense?: boolean;
}) {
  return (
    <div className={cn("panel flex flex-col overflow-hidden", className)}>
      {title !== undefined && (
        <div className="hairline-b flex min-h-11 shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-1.5 nc-panel-header px-4 py-2">
          <h2 className="label-title">{title}</h2>
          {action}
        </div>
      )}
      <div className={cn(dense ? "" : "p-4 sm:p-5", "min-h-0 flex-1", bodyClassName)}>
        {children}
      </div>
    </div>
  );
}

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="hairline-b flex flex-wrap items-end justify-between gap-4 bg-surface/40 nc-page-header px-4 py-5 sm:px-6 sm:py-6">
      <div className="min-w-0">
        {eyebrow && <div className="label-caps mb-2 !text-violet">{eyebrow}</div>}
        <h1 className="text-3xl font-semibold tracking-tight text-ivory">{title}</h1>
        {description && (
          <p className="mt-1.5 max-w-2xl text-md text-muted-foreground">{description}</p>
        )}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Metric({
  label,
  value,
  hint,
  tone,
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  tone?: "bronze" | "violet" | "teal" | "success" | "warning" | "destructive";
}) {
  const toneMap = {
    bronze: "text-bronze",
    violet: "text-violet",
    teal: "text-teal",
    success: "text-success",
    warning: "text-warning",
    destructive: "text-destructive",
  } as const;
  const barMap = {
    bronze: "from-bronze to-warm",
    violet: "from-violet to-violet-deep",
    teal: "from-teal to-success",
    success: "from-success to-teal",
    warning: "from-warning to-bronze",
    destructive: "from-destructive to-bronze",
  } as const;
  return (
    <div className="nc-tile relative overflow-hidden rounded-sm border border-border p-3.5">
      {tone && (
        <span
          aria-hidden
          className={cn("absolute inset-x-0 top-0 h-[3px] bg-gradient-to-r", barMap[tone])}
        />
      )}
      <div className="label-caps">{label}</div>
      <div
        className={cn(
          "mono mt-2 text-2xl font-medium tracking-tight text-ivory tabular-nums",
          tone && toneMap[tone],
        )}
      >
        {value}
      </div>
      {hint && <div className="mt-1 text-xs text-subtle">{hint}</div>}
    </div>
  );
}

type ButtonProProps = React.ButtonHTMLAttributes<HTMLButtonElement> & {
  /** "bronze" is the copper secondary action (gradient tint); "warm" is reserved for the primary call to action;
   * "danger" is for destructive actions. */
  variant?: "default" | "bronze" | "warm" | "ghost" | "outline" | "danger";
  size?: "sm" | "md";
  /** Shows a spinner, disables the button and sets aria-busy. */
  loading?: boolean;
  /** Why the button is unavailable; disables it and shows the reason on hover. */
  reason?: string | null;
};

export const ButtonPro = forwardRef<HTMLButtonElement, ButtonProProps>(function ButtonPro(
  {
    children,
    variant = "default",
    size = "md",
    loading = false,
    reason,
    className,
    disabled,
    type = "button",
    ...props
  },
  ref,
) {
  const variants = {
    default:
      "bg-surface-2 border border-border text-ivory hover:border-border-strong hover:bg-surface-3 active:bg-surface-3",
    bronze:
      "bg-gradient-to-b from-bronze/24 to-bronze/8 border border-bronze/60 text-bronze hover:from-bronze/32 hover:to-bronze/14 hover:border-bronze/85 active:from-bronze/40 active:to-bronze/20",
    warm: "nc-cta border border-warm/80 text-warm-foreground shadow-sm hover:brightness-105 active:brightness-95",
    ghost: "text-muted-foreground hover:bg-surface-2 hover:text-ivory active:bg-surface-3",
    outline:
      "border border-border-strong text-ivory hover:bg-surface-2 hover:border-selected/45 active:bg-surface-3",
    danger:
      "bg-destructive/12 border border-destructive/55 text-destructive hover:bg-destructive/20 hover:border-destructive/75 active:bg-destructive/25",
  };
  // Touch screens get 44 px targets; mouse layouts keep the compact desktop sizes.
  const sizes = {
    sm: "h-8 px-3 text-xs pointer-coarse:h-11 pointer-coarse:px-3.5",
    md: "h-9 px-3.5 text-sm pointer-coarse:h-11 pointer-coarse:px-4",
  };
  const button = (
    <button
      {...props}
      ref={ref}
      type={type}
      disabled={disabled || loading || Boolean(reason)}
      aria-busy={loading || undefined}
      className={cn(
        "inline-flex items-center gap-2 rounded-sm font-semibold whitespace-nowrap uppercase tracking-[0.07em] transition-[color,background-color,border-color,filter,box-shadow,transform] duration-150 ease-out active:scale-[0.97] motion-reduce:active:scale-100 disabled:pointer-events-none",
        // Disabled: a distinct neutral look (not a faded copy of the enabled colours).
        variant === "ghost"
          ? "disabled:text-subtle/70"
          : "disabled:border-border disabled:bg-surface-3/55 disabled:bg-none disabled:text-subtle disabled:shadow-none",
        variants[variant],
        sizes[size],
        className,
      )}
    >
      {loading && (
        <span
          aria-hidden
          className="h-3.5 w-3.5 animate-spin rounded-full border-[1.5px] border-current border-r-transparent"
        />
      )}
      {children}
    </button>
  );
  if (!reason) return button;
  // Disabled buttons receive no pointer events, so the tooltip lives on a wrapper.
  return (
    <span title={reason} className="inline-flex cursor-not-allowed">
      {button}
      <span className="sr-only">({reason})</span>
    </span>
  );
});
