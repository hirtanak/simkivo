import type { NextConfig } from "next";

const API_URL = process.env.SIMKIVO_API_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  experimental: {
    // cloud checks and plans call the Azure CLI several times; the default 30 s cuts them off
    proxyTimeout: 300_000,
  },
  // The browser only talks to this origin; /api is proxied to the FastAPI backend.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_URL}/api/:path*` }];
  },
};

export default nextConfig;
