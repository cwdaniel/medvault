import type { NextConfig } from "next";

// `npm run build` writes a static site to web/out, which the Python server (medvault/app.py)
// serves at http://127.0.0.1:8765 — no Node needed to *run* MedVault, only to rebuild the UI.
// `npm run dev` runs a hot-reloading UI on :3000 that forwards /api to the Python server.
const isDev = process.env.NODE_ENV !== "production";
const API = process.env.MEDVAULT_API ?? "http://127.0.0.1:8765";

const nextConfig: NextConfig = {
  ...(isDev
    ? { rewrites: async () => [{ source: "/api/:path*", destination: `${API}/api/:path*` }] }
    : { output: "export" as const }),
  images: { unoptimized: true },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
