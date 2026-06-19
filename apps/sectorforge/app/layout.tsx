import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import Nav from "@/components/Nav";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });

export const metadata: Metadata = {
  title: "SectorForge | CMC Category Rotation Strategy Skill",
  description:
    "SectorForge mines CoinMarketCap category market-cap flows for cross-sectional sector rotation. The only Track-2 skill using CMC category ROC as a backtestable signal.",
  openGraph: {
    title: "SectorForge | CMC Category Rotation Strategy Skill",
    description:
      "Rotate into the strongest CMC sector before the market catches up.",
    type: "website",
  },
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={inter.variable}>
      <body className="bg-[#fafafa] text-[#111827] font-sans antialiased">
        <Nav />
        {children}
      </body>
    </html>
  );
}
