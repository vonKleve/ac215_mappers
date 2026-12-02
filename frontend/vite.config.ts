import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { resolve } from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": resolve(__dirname, "./src"),
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    coverage: {
      provider: "v8",
      reporter: ["text-summary"],
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/test/**", "src/**/*.test.{ts,tsx}", "src/main.tsx"],
    },
  },
  server: {
    port: 5173,
    // Proxy API calls to the backend in dev: the local app by default, or the cloud app through
    // `gcloud run services proxy` with API_UPSTREAM=http://localhost:8090 (as nginx's API_UPSTREAM)
    proxy: {
      "/api": {
        target: process.env.API_UPSTREAM || "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
});
