import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "VITE_");

  return {
    plugins: [react()],
    server: {
      host: true,
      port: 5173,
      allowedHosts: true,
      proxy: {
        "^/api(?:/|$)": {
          target: env.VITE_API_TARGET || "http://127.0.0.1:8000",
          changeOrigin: true,
          timeout: 1_800_000,
          proxyTimeout: 1_800_000,
        },
        // The harness cookie is bound to the host it sees and is SameSite=Strict.
        // Present it as loopback while the browser stays on this site.
        "^/dsh(?:/|$)": {
          target: process.env.VITE_HARNESS_TARGET || "http://harness:3080",
          ws: true,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/dsh/, "") || "/",
          configure: (proxy) => {
            const presentAsLoopback = (proxyReq: { setHeader: (name: string, value: string) => void; removeHeader: (name: string) => void }) => {
              // changeOrigin replaces Host with the Docker name, which the harness treats as untrusted.
              proxyReq.setHeader("host", "127.0.0.1:3080");
              proxyReq.removeHeader("origin");
              proxyReq.removeHeader("sec-fetch-site");
            };
            proxy.on("proxyReq", presentAsLoopback);
            proxy.on("proxyReqWs", presentAsLoopback);
          },
        },
      },
    },
  };
});
