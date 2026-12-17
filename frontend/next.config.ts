import type { NextConfig } from "next";

// 開発時だけ、同一オリジンの /api を FastAPI に転送する（ブラウザは常に同一オリジンの /api だけを呼ぶ）。
// 本番（Docker Compose）は Caddy が /api を backend に振り分けるため、ここでは転送しない。
const isDevelopment = process.env.NODE_ENV !== "production";
const backendOrigin = process.env.BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  async rewrites() {
    if (!isDevelopment) {
      return [];
    }
    return [{ source: "/api/:path*", destination: `${backendOrigin}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
