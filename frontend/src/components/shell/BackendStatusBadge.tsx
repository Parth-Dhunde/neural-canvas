import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { clockTime } from "@/lib/jobRecovery";
import {
  apiIndicator,
  effectiveSystemHealth,
  TONE_DOT,
  workerIndicator,
  type Indicator,
  type Tone,
} from "@/lib/statusIndicators";
import { useAppStore } from "@/store/useAppStore";
import type { ComponentStatus } from "@/types";
import { cn } from "@/lib/utils";

const COMPONENT_LABELS: Record<ComponentStatus, string> = {
  ready: "Ready",
  missing: "Missing",
  compiling: "Compiling",
  unavailable: "Unavailable",
  disconnected: "Disconnected",
  waiting: "Waiting for workstation",
};

const COMPONENT_DOTS: Record<ComponentStatus, string> = {
  ready: "bg-success",
  missing: "bg-subtle",
  compiling: "bg-warning nc-live-dot",
  unavailable: "bg-destructive",
  disconnected: "bg-subtle",
  waiting: "bg-warning",
};

export function BackendStatusBadge() {
  const [open, setOpen] = useState(false);
  const backendHealth = useAppStore((s) => s.backendHealth);
  const worker = useAppStore((s) => s.worker);
  const api = apiIndicator(backendHealth, CLOUD_MODE);
  const gpu = workerIndicator(worker, backendHealth.status, CLOUD_MODE);
  // Cloud mode: "waiting" while the workstation is not reporting; nothing while the API is down.
  const system = effectiveSystemHealth(
    backendHealth.system,
    worker,
    backendHealth.status,
    CLOUD_MODE,
  );
  const summary = gpu ? `${api.label}; ${gpu.label}` : api.label;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`Status: ${summary}. Open details`}
          title={gpu ? `${api.detail} ${gpu.detail}` : api.detail}
          className="flex shrink-0 items-center gap-2.5 rounded-sm border border-border bg-surface-2 px-2.5 py-1 text-[11px] hover:border-border-strong pointer-coarse:min-h-10"
        >
          <StatusChip indicator={api} />
          {gpu && (
            <>
              <span aria-hidden className="hairline-l h-3.5" />
              <StatusChip indicator={gpu} />
            </>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        className="w-80 max-w-[calc(100vw-1rem)] border-border bg-popover p-0"
      >
        <div className="hairline-b px-3 py-2">
          <div className="label-caps">System Status</div>
        </div>
        <div className="mono space-y-2 p-3 text-[11px]">
          <Row label={CLOUD_MODE ? "API" : "Backend"} value={api.label} tone={api.tone} />
          {!CLOUD_MODE && <Row label="Backend URL" value={backendHealth.url} />}
          <Row
            label="Last success"
            value={clockTime(backendHealth.lastConnectedAt ?? backendHealth.lastHeartbeat) ?? "—"}
          />
          <Row label="API version" value={backendHealth.apiVersion ?? "—"} />
          <p className="font-sans text-[11px] leading-snug text-muted-foreground">{api.detail}</p>
        </div>
        {gpu && (
          <div className="hairline-t mono space-y-2 px-3 py-2 text-[11px]">
            <div className="label-caps">GPU workstation</div>
            <Row label="State" value={gpu.label} tone={gpu.tone} />
            <Row label="Last contact" value={clockTime(worker.lastSeen) ?? "—"} />
            <p className="font-sans text-[11px] leading-snug text-muted-foreground">{gpu.detail}</p>
          </div>
        )}
        {system && (
          <div className="hairline-t px-3 py-2">
            <div className="label-caps mb-2">Components</div>
            <div className="mono space-y-1.5 text-[11px]">
              <ComponentRow label="Workspace" status={system.workspace} />
              <ComponentRow label="Instant-NGP" status={system.instantNgp} />
              <ComponentRow label="Backend" status={system.backend} />
            </div>
          </div>
        )}
        <div className="hairline-t px-3 py-2">
          <div className="label-caps mb-2">API endpoints</div>
          <ul className="mono max-h-32 space-y-1 overflow-y-auto text-[10px] text-muted-foreground">
            {backendHealth.endpoints.map((endpoint) => (
              <li key={endpoint}>{endpoint}</li>
            ))}
          </ul>
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** Dot + text: the short tag ("API", "GPU") on phones, the full label from sm up. */
function StatusChip({ indicator }: { indicator: Indicator }) {
  return (
    <span className="flex items-center gap-1.5">
      <span aria-hidden className={cn("h-2 w-2 shrink-0 rounded-full", TONE_DOT[indicator.tone])} />
      <span className="mono text-ivory sm:hidden">{indicator.short}</span>
      <span className="mono hidden whitespace-nowrap text-ivory sm:inline">{indicator.label}</span>
    </span>
  );
}

function Row({ label, value, tone }: { label: string; value: string; tone?: Tone }) {
  return (
    <div className="grid grid-cols-[110px_1fr] gap-2">
      <span className="text-subtle">{label}</span>
      <span className="flex min-w-0 items-center gap-1.5 text-ivory">
        {tone && (
          <span aria-hidden className={cn("h-1.5 w-1.5 shrink-0 rounded-full", TONE_DOT[tone])} />
        )}
        <span className="truncate">{value}</span>
      </span>
    </div>
  );
}

function ComponentRow({ label, status }: { label: string; status: ComponentStatus }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-subtle">{label}</span>
      <span className="flex items-center gap-1.5 text-ivory">
        <span className={cn("h-1.5 w-1.5 rounded-full", COMPONENT_DOTS[status])} />
        {COMPONENT_LABELS[status]}
      </span>
    </div>
  );
}
