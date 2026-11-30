import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { resolve } from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": resolve(__dirname, "./src"),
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
