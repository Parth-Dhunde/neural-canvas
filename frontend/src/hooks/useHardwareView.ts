import { CLOUD_MODE } from "@/lib/cloudMode";
import { clockTime } from "@/lib/jobRecovery";
import { hardwareView, type HardwareView } from "@/lib/statusIndicators";
import { useAppStore } from "@/store/useAppStore";

/**
 * What the hardware panel, sidebar tile and status bar show: live local telemetry in local
 * mode; in cloud mode the GPU workstation's own report while it is online, and an honest
 * message (waiting / unavailable) otherwise. No requests of its own: the data comes from the
 * existing hardware poll (local) and worker-status poll (cloud).
 */
export function useHardwareView(): HardwareView {
  const apiStatus = useAppStore((s) => s.backendHealth.status);
  const localHardware = useAppStore((s) => s.hardware);
  const worker = useAppStore((s) => s.worker);
  return hardwareView({
    cloudMode: CLOUD_MODE,
    apiStatus,
    localHardware,
    worker,
    lastSeenLabel: clockTime(worker.lastSeen),
  });
}
