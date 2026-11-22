import { tanstackStart } from "@tanstack/react-start/plugin/vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import tsconfigPaths from "vite-tsconfig-paths";
import { defineConfig, type PluginOption } from "vite";

// Vercel builds (VERCEL=1, set by Vercel and by `vercel build`) emit the Build Output API
// through Nitro; local dev and local builds are unchanged.
async function deploymentPlugins(): Promise<PluginOption[]> {
  if (process.env.VERCEL !== "1" && !process.env.NITRO_PRESET) return [];
  const { nitro } = await import("nitro/vite");
  return [nitro()];
}

export default defineConfig(async () => ({
  plugins: [
    tanstackStart({
      server: { entry: "server" },
    }),
    react(),
    tailwindcss(),
    tsconfigPaths(),
    ...(await deploymentPlugins()),
  ],
}));
