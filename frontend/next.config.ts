import type { NextConfig } from "next";

// NEXT_PUBLIC_ values are inlined at build time, so a Vercel build without the API URL would
// ship a UI that can't reach anything. Local builds and CI don't need it.
if (process.env.VERCEL && !process.env.NEXT_PUBLIC_DOCQA_API_URL?.startsWith("https://")) {
  throw new Error("Set NEXT_PUBLIC_DOCQA_API_URL (https) for this Vercel environment");
}

const nextConfig: NextConfig = {
  poweredByHeader: false,
};

export default nextConfig;
