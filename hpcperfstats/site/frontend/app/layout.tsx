import type { Metadata, Viewport } from "next";
import AppProviders from "./providers";
import "@fontsource/inter/latin-400.css";
import "@fontsource/inter/latin-500.css";
import "@fontsource/inter/latin-600.css";
import "@fontsource/inter/latin-700.css";
import "@/globals.css";
import { SITE_GIT_COMMIT } from "@/config/site-identity";
import { siteBuildMetaContent } from "@/utils/site-git-commit";

export const metadata: Metadata = {
  title: "HPCPerfStats",
  // Static `<meta name="hpcperfstats-build">` in every exported HTML head (no inline script).
  other: { "hpcperfstats-build": siteBuildMetaContent(SITE_GIT_COMMIT) },
};

export const viewport: Viewport = {
  themeColor: "#09090b",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AppProviders>{children}</AppProviders>
      </body>
    </html>
  );
}
