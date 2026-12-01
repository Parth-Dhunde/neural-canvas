import { useEffect } from "react";
import {
  SETTINGS_STORAGE_KEY,
  parseStoredSettings,
  serializeSettings,
} from "@/lib/settingsStorage";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { DEFAULT_SETTINGS, useAppStore } from "@/store/useAppStore";

/**
 * Load settings saved in this browser once on startup (backend URL, default engine, dense
 * tables, terminal on launch), apply them, and save every later change.
 */
export function usePersistedSettings() {
  useEffect(() => {
    let raw: string | null = null;
    try {
      raw = window.localStorage.getItem(SETTINGS_STORAGE_KEY);
    } catch {
      // Storage blocked (private mode): fall back to defaults for this session.
    }
    const loaded = parseStoredSettings(raw, DEFAULT_SETTINGS);
    if (CLOUD_MODE) loaded.backendUrl = DEFAULT_SETTINGS.backendUrl;
    const state = useAppStore.getState();
    state.setSettings(loaded);
    state.setSelectedEngine(loaded.defaultEngine);
    // Phones start with the terminal collapsed (it would cover most of the page); one tap opens it.
    const narrow = window.matchMedia?.("(max-width: 767px)").matches ?? false;
    state.setTerminal({ open: loaded.terminalOnLaunch && !narrow });

    let last = serializeSettings(useAppStore.getState().settings);
    return useAppStore.subscribe((next) => {
      const serialized = serializeSettings(next.settings);
      if (serialized === last) return;
      last = serialized;
      try {
        window.localStorage.setItem(SETTINGS_STORAGE_KEY, serialized);
      } catch {
        // Not persisted; the change still applies for this session.
      }
    });
  }, []);
}
