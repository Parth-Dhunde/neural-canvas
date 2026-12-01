import { Camera, Check, ChevronDown } from "lucide-react";
import { useId, useState } from "react";
import { CAPTURE_TIPS, CAPTURE_VIEWS, photoProgress } from "@/lib/photoRules";
import { cn } from "@/lib/utils";

/**
 * Suggested directions for a capture session, ticked off as photos are added (the count is a
 * guide, not a check of what each photo shows), plus the advice that matters most.
 */
export function CaptureGuide({
  count,
  minimum,
  defaultOpen = true,
}: {
  count: number;
  minimum: number;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
  const progress = photoProgress(count, minimum);
  const next = Math.min(count, CAPTURE_VIEWS.length);

  return (
    <section aria-label="Capture guide" className="rounded-sm border border-border bg-surface-2/60">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 px-3 py-2.5 text-left pointer-coarse:min-h-11"
      >
        <Camera className="h-4 w-4 shrink-0 text-bronze" strokeWidth={1.7} aria-hidden />
        <span className="min-w-0 flex-1">
          <span className="block text-[12px] font-medium text-ivory">
            Photograph the object from every side
          </span>
          <span
            className={cn(
              "mono block text-[11px]",
              progress.ready ? "text-success" : "text-warning",
            )}
            aria-live="polite"
          >
            {progress.label}
          </span>
        </span>
        <ChevronDown
          className={cn("h-4 w-4 shrink-0 text-subtle transition-transform", open && "rotate-180")}
          aria-hidden
        />
      </button>
      {open && (
        <div id={bodyId} className="hairline-t space-y-3 px-3 py-3">
          <p className="text-[12px] leading-relaxed text-muted-foreground">
            A reconstruction needs at least {progress.minimum} overlapping photos of the same
            object, taken from different directions — not several shots from one spot. Suggested
            views:
          </p>
          <ol className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
            {CAPTURE_VIEWS.map((view, index) => {
              const done = index < count;
              const current = index === next;
              return (
                <li
                  key={view.id}
                  className={cn(
                    "flex items-start gap-2 rounded-sm border px-2 py-1.5",
                    done
                      ? "border-success/40 bg-success/8"
                      : current
                        ? "border-selected/60 bg-selected/8"
                        : "border-border bg-surface-3/40",
                  )}
                >
                  <span
                    aria-hidden
                    className={cn(
                      "mono mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full text-[9px]",
                      done
                        ? "bg-success text-background"
                        : "border border-border-strong text-subtle",
                    )}
                  >
                    {done ? <Check className="h-2.5 w-2.5" strokeWidth={3} /> : index + 1}
                  </span>
                  <span className="min-w-0">
                    <span className="block text-[11.5px] font-medium text-ivory">
                      {view.label}
                      <span className="sr-only">
                        {done ? " (taken)" : current ? " (next)" : ""}
                      </span>
                    </span>
                    <span className="block text-[10.5px] leading-snug text-muted-foreground">
                      {view.hint}
                    </span>
                  </span>
                </li>
              );
            })}
          </ol>
          <ul className="list-disc space-y-1 pl-4 text-[11.5px] leading-relaxed text-muted-foreground">
            {CAPTURE_TIPS.map((tip) => (
              <li key={tip}>{tip}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
