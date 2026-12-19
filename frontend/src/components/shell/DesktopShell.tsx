import { type ReactNode, useEffect, useState } from "react";
import { useRouterState } from "@tanstack/react-router";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { Terminal } from "./Terminal";
import { BackendOfflineBanner, CloudUsageBanner, WorkerOfflineBanner } from "./BackendNotices";
import { useBackendHealth } from "@/hooks/useBackendHealth";
import { useBackendRules, useWorkerStatus } from "@/hooks/useBackendRules";
import { useJobQueue } from "@/hooks/useJobQueue";
import { useHardwareView } from "@/hooks/useHardwareView";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { apiIndicator, TONE_DOT, workerIndicator, type Indicator } from "@/lib/statusIndicators";
import { usePersistedSettings } from "@/hooks/usePersistedSettings";
import { useJobsSync } from "@/hooks/useJobsSync";
import { usePipelineActivity } from "@/hooks/usePipelineActivity";
import { useSidebarLayout } from "@/hooks/useSidebarLayout";
import { useAppStore } from "@/store/useAppStore";
import { cn } from "@/lib/utils";
import { Toaster } from "@/components/ui/sonner";

// Fixed rather than `new Date().getFullYear()`, so server and client render the same text.
const COPYRIGHT_YEAR = 2026;

export function DesktopShell({ children }: { children: ReactNode }) {
  usePersistedSettings();
  useBackendHealth();
  useBackendRules();
  useWorkerStatus();
  useJobQueue();
  useJobsSync();
  usePipelineActivity();
  const terminalOpen = useAppStore((s) => s.terminal.open);
  const terminalHeight = useAppStore((s) => s.terminal.height);
  const setTerminal = useAppStore((s) => s.setTerminal);
  const selectedEngine = useAppStore((s) => s.selectedEngine);
  const backendHealth = useAppStore((s) => s.backendHealth);
  const worker = useAppStore((s) => s.worker);
  const hardware = useHardwareView().summary;
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const [navOpen, setNavOpen] = useState(false);
  const sidebarLayout = useSidebarLayout();

  // The drawer (below lg) closes on navigation and on Escape.
  useEffect(() => setNavOpen(false), [pathname]);
  useEffect(() => {
    if (!navOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navOpen]);

  return (
    <div className="flex h-dvh w-full flex-col overflow-hidden bg-background text-foreground select-none">
      <Topbar navOpen={navOpen} onToggleNav={() => setNavOpen((open) => !open)} />
      <div className="relative flex min-h-0 flex-1">
        <Sidebar mobileOpen={navOpen} onClose={() => setNavOpen(false)} layout={sidebarLayout} />
        <div className="flex min-w-0 flex-1 flex-col">
          <BackendOfflineBanner />
          <WorkerOfflineBanner />
          <CloudUsageBanner />
          <main className={cn("relative min-h-0 flex-1 overflow-auto", "nc-ambient nc-noise")}>
            {/* Keyed by path so each page fades in on navigation (search changes do not remount). */}
            <div key={pathname} className="nc-page-enter h-full">
              {children}
            </div>
          </main>
          <Terminal
            open={terminalOpen}
            onToggle={() => setTerminal({ open: !terminalOpen })}
            height={terminalHeight}
            onResize={(h) => setTerminal({ height: h })}
          />
        </div>
      </div>
      <StatusBar
        engine={selectedEngine}
        api={apiIndicator(backendHealth, CLOUD_MODE)}
        gpu={workerIndicator(worker, backendHealth.status, CLOUD_MODE)}
        hardwareStatus={hardware.status}
        hardwareMemory={hardware.memory}
      />
      <Toaster />
    </div>
  );
}

function StatusBar({
  engine,
  api,
  gpu,
  hardwareStatus,
  hardwareMemory,
}: {
  engine: string;
  api: Indicator;
  gpu: Indicator | null;
  hardwareStatus: string;
  hardwareMemory: string;
}) {
  return (
    // Below sm the credit wraps onto a second line instead of being clipped; from sm up the
    // bar keeps its single 24px row.
    <footer className="nc-safe-x nc-safe-footer hairline-t nc-topbar nc-chrome nc-chrome-footer flex min-h-7 shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-0.5 overflow-hidden px-3 py-1 text-2xs tracking-[0.1em] whitespace-nowrap text-subtle uppercase sm:h-7 sm:flex-nowrap sm:py-0">
      <div className="flex min-w-0 items-center gap-4">
        <span className="flex items-center gap-1.5">
          <span className={cn("inline-block h-1.5 w-1.5 rounded-full", TONE_DOT[api.tone])} />
          {api.label}
        </span>
        {gpu && (
          <span className="flex items-center gap-1.5">
            <span className={cn("inline-block h-1.5 w-1.5 rounded-full", TONE_DOT[gpu.tone])} />
            {gpu.label}
          </span>
        )}
        <span className="hidden sm:inline">Engine — {engine}</span>
        <span className="hidden md:inline">{hardwareStatus}</span>
      </div>
      <div className="flex min-w-0 items-center gap-3">
        {/* Local: live /api/hardware telemetry; cloud: the workstation's own report. */}
        <div className="hidden min-w-0 truncate md:block">{hardwareMemory}</div>
        <span aria-hidden className="hairline-l hidden h-3 md:block" />
        <Attribution />
      </div>
    </footer>
  );
}

/** Creator credit; sentence case so it reads as a signature, not another status readout. */
function Attribution() {
  return (
    <p className="shrink-0 text-xs tracking-normal text-muted-foreground normal-case">
      © {COPYRIGHT_YEAR} Parth Dhunde
    </p>
  );
}
