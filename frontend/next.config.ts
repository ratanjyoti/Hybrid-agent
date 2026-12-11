import type { NextConfig } from "next";

// Vercel (ADR 0018): the browser stays on the Vercel origin and `/api/*` is forwarded to the backend server, so the
// session cookie stays first-party. Locally the Caddy proxy does this instead and BACKEND_ORIGIN is unset.
const backend = process.env.BACKEND_ORIGIN?.replace(/\/+$/, "");
const onVercel = Boolean(process.env.VERCEL);
if (onVercel && !backend?.startsWith("https://")) {
  throw new Error("Set BACKEND_ORIGIN to the backend server's https:// address in the Vercel project (ADR 0018).");
}

const nextConfig: NextConfig = {
  // The Docker image runs the standalone server; Vercel builds its own output.
  output: onVercel ? undefined : "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  poweredByHeader: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return backend ? [{ source: "/api/:path*", destination: `${backend}/api/:path*` }] : [];
  },
  async headers() {
    // Caddy adds these locally (proxy/Caddyfile); on Vercel the app sets them itself.
    if (!onVercel) return [];
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
    ];
  },
};

export default nextConfig;
