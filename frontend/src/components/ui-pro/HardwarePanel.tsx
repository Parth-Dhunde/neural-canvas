import { Cpu, HardDrive, MemoryStick, Thermometer } from "lucide-react";
import { useHardwareView } from "@/hooks/useHardwareView";
import type { HardwareInfo } from "@/types";
import { cn } from "@/lib/utils";

const ICONS: Record<keyof HardwareInfo, typeof Cpu> = {
  status: Cpu,
  gpu: Cpu,
  driver: HardDrive,
  cuda: MemoryStick,
  memory: MemoryStick,
  temperature: Thermometer,
};

/** Real telemetry where available; otherwise what is going on, never a placeholder value. */
export function HardwarePanel() {
  const view = useHardwareView();

  return (
    <div className="space-y-3">
      {view.rows.map((row) => (
        <HardwareRow
          key={row.key}
          icon={ICONS[row.key]}
          label={row.label}
          value={row.value}
          muted={row.kind === "muted"}
        />
      ))}
      <p className="text-xs text-muted-foreground">{view.note}</p>
    </div>
  );
}

function HardwareRow({
  icon: Icon,
  label,
  value,
  muted,
}: {
  icon: React.ComponentType<{ className?: string; strokeWidth?: number }>;
  label: string;
  value: string;
  muted: boolean;
}) {
  return (
    <div className="nc-tile rounded-sm border border-border p-3.5">
      <div className="flex items-center gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-sm border border-teal/30 bg-teal/10">
          <Icon className="h-4 w-4 text-teal" strokeWidth={1.6} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="label-caps">{label}</div>
          <div
            className={cn(
              "mt-0.5 truncate text-base",
              muted ? "text-muted-foreground" : "mono text-ivory",
            )}
            title={value}
          >
            {value}
          </div>
        </div>
      </div>
    </div>
  );
}
