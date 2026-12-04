import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Precision Desk — Solana paper trading pipeline",
  description:
    "Veto-based multi-agent paper desk with adaptive volume, wallet-cluster checks, and TWAP stops.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="" />
        <link
          href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=Manrope:wght@400;600;700&family=Syne:wght@700;800&display=swap"
          rel="stylesheet"
        />
      </head>
      <body>{children}</body>
    </html>
  );
}
