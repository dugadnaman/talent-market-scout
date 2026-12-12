import { PHASE_DEVELOPMENT_SERVER } from "next/constants.js";

/** @type {import("next").NextConfig | ((phase: string) => import("next").NextConfig)} */
export default function configure(phase) {
  const shared = { agentRules: false, experimental: { agentUpgrade: false } };
  if (phase === PHASE_DEVELOPMENT_SERVER) {
    return {
      ...shared,
      devIndicators: false,
      async rewrites() {
        return [{ source: "/api/:path*", destination: "http://127.0.0.1:8000/api/:path*" }];
      },
    };
  }
  return { ...shared, output: "export", poweredByHeader: false };
}
