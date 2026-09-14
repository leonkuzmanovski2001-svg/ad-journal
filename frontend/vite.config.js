import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The API serves the built frontend from the same origin in production,
// so there is no base path and no CORS in the deployed shape. The proxy
// below exists only for `npm run dev`, where Vite serves the bundle on
// its own port -- and it forwards rather than pointing the browser at a
// second origin, so the session cookie behaves in development the way
// it does in production.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", emptyOutDir: true },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/healthz": { target: "http://127.0.0.1:8000", changeOrigin: false },
    },
  },
});
