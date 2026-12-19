import { useEffect, useRef, useState } from "react";
import { formatLoss } from "@/lib/dashboardStats";
import { logTicks } from "@/lib/jobMetrics";

const HEIGHT = 220;
const PAD = { top: 14, right: 72, bottom: 30, left: 54 };

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    setWidth(el.getBoundingClientRect().width);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

function stepLabel(step: number): string {
  return step >= 1000 ? `${Math.round(step / 1000)}K` : String(step);
}

function tickLabel(value: number): string {
  const exponent = Math.round(Math.log10(value));
  return exponent >= -2 && exponent <= 0 ? String(value) : `1e${exponent}`;
}

/**
 * Instant-NGP training loss against training step, on a log scale (the loss falls by orders of
 * magnitude). One series, so no legend: the heading names it. Hover shows the nearest point;
 * the data table below lists every plotted point.
 */
export function LossChart({ points, title }: { points: [number, number][]; title: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const [showTable, setShowTable] = useState(false);

  const losses = points.map(([, loss]) => loss);
  const ticks = logTicks(Math.min(...losses), Math.max(...losses));
  const yMin = Math.log10(ticks[0] ?? 1e-4);
  const yMax = Math.log10(ticks[ticks.length - 1] ?? 1);
  const xMax = Math.max(...points.map(([step]) => step), 1);
  const plotW = Math.max(width - PAD.left - PAD.right, 10);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const x = (step: number) => PAD.left + (step / xMax) * plotW;
  const y = (loss: number) => PAD.top + ((yMax - Math.log10(loss)) / (yMax - yMin || 1)) * plotH;
  const path = points
    .map(([s, l], i) => `${i ? "L" : "M"}${x(s).toFixed(1)},${y(l).toFixed(1)}`)
    .join("");
  // Fewer step ticks on narrow charts so the labels never run into each other.
  const xFractions = plotW < 420 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1];
  const xTicks = xFractions.map((f) => Math.round(f * xMax));
  const last = points[points.length - 1];
  const hovered = hover !== null ? points[hover] : null;

  function onMove(event: React.PointerEvent<SVGSVGElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    const step = ((event.clientX - rect.left - PAD.left) / plotW) * xMax;
    let best = 0;
    for (let i = 1; i < points.length; i += 1) {
      if (Math.abs(points[i][0] - step) < Math.abs(points[best][0] - step)) best = i;
    }
    setHover(best);
  }

  return (
    <figure className="min-w-0">
      <figcaption className="sr-only">{title}</figcaption>
      <div ref={ref} className="relative w-full">
        {width > 0 && (
          <svg
            width={width}
            height={HEIGHT}
            role="img"
            aria-label={`${title}: ${points.length} points from step ${points[0][0]} to ${last[0]}, final loss ${formatLoss(last[1])}`}
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
            className="block touch-pan-y"
          >
            {ticks.map((tick) => (
              <g key={tick}>
                <line
                  x1={PAD.left}
                  x2={PAD.left + plotW}
                  y1={y(tick)}
                  y2={y(tick)}
                  stroke="var(--border)"
                  strokeWidth={1}
                />
                <text
                  x={PAD.left - 8}
                  y={y(tick)}
                  dy="0.32em"
                  textAnchor="end"
                  className="mono fill-subtle text-[10px]"
                  style={{ fontVariantNumeric: "tabular-nums" }}
                >
                  {tickLabel(tick)}
                </text>
              </g>
            ))}
            {xTicks.map((step, i) => {
              const last = i === xTicks.length - 1;
              return (
                <text
                  key={step}
                  x={x(step)}
                  y={HEIGHT - 10}
                  textAnchor={last ? "end" : i === 0 ? "start" : "middle"}
                  className="mono fill-subtle text-[10px]"
                >
                  {last ? `${stepLabel(step)} steps` : stepLabel(step)}
                </text>
              );
            })}
            <path
              d={path}
              fill="none"
              stroke="var(--teal)"
              strokeWidth={2}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            <circle
              cx={x(last[0])}
              cy={y(last[1])}
              r={4}
              fill="var(--teal)"
              stroke="var(--panel)"
              strokeWidth={2}
            />
            <text
              x={x(last[0]) + 8}
              y={y(last[1])}
              dy="0.32em"
              className="mono fill-ivory text-[11px]"
            >
              {formatLoss(last[1])}
            </text>
            {hovered && (
              <g pointerEvents="none">
                <line
                  x1={x(hovered[0])}
                  x2={x(hovered[0])}
                  y1={PAD.top}
                  y2={PAD.top + plotH}
                  stroke="var(--border-strong)"
                  strokeWidth={1}
                />
                <circle
                  cx={x(hovered[0])}
                  cy={y(hovered[1])}
                  r={4}
                  fill="var(--teal)"
                  stroke="var(--panel)"
                  strokeWidth={2}
                />
              </g>
            )}
          </svg>
        )}
        {hovered && (
          <div
            className="pointer-events-none absolute top-1 z-10 rounded-sm border border-border-strong bg-popover px-2 py-1 text-xs shadow-md"
            style={{
              left: Math.min(Math.max(x(hovered[0]) - 60, 0), Math.max(width - 130, 0)),
            }}
          >
            <div className="mono text-ivory">loss {formatLoss(hovered[1])}</div>
            <div className="mono text-subtle">step {hovered[0].toLocaleString("en-US")}</div>
          </div>
        )}
      </div>
      <button
        type="button"
        onClick={() => setShowTable((v) => !v)}
        className="mt-1 text-2xs text-violet underline-offset-2 hover:underline"
        aria-expanded={showTable}
      >
        {showTable ? "Hide data table" : `Show data table (${points.length} points)`}
      </button>
      {showTable && (
        <div className="mt-2 max-h-56 overflow-y-auto rounded-sm border border-border">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-surface-2 text-2xs uppercase tracking-widest text-subtle">
              <tr>
                <th className="px-3 py-1.5 text-left">Step</th>
                <th className="px-3 py-1.5 text-right">Training loss</th>
              </tr>
            </thead>
            <tbody className="mono" style={{ fontVariantNumeric: "tabular-nums" }}>
              {points.map(([step, loss]) => (
                <tr key={step} className="hairline-b">
                  <td className="px-3 py-1 text-muted-foreground">
                    {step.toLocaleString("en-US")}
                  </td>
                  <td className="px-3 py-1 text-right text-ivory">{formatLoss(loss)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </figure>
  );
}
