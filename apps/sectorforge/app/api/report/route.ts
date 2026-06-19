import { NextResponse } from "next/server";
import path from "path";
import fs from "fs";

export async function GET() {
  try {
    const buildRoot = path.resolve(process.cwd(), "..", "..");
    const specPath = path.join(buildRoot, "packages", "sectorforge", "reports", "strategy_spec.json");
    const wfPath = path.join(buildRoot, "packages", "sectorforge", "reports", "walk_forward_report.json");
    const mdPath = path.join(buildRoot, "packages", "sectorforge", "reports", "walk_forward_summary.md");

    const strategySpec = JSON.parse(fs.readFileSync(specPath, "utf8"));
    const walkForwardReport = JSON.parse(fs.readFileSync(wfPath, "utf8"));
    let walkForwardMd = "";
    try { walkForwardMd = fs.readFileSync(mdPath, "utf8"); } catch { walkForwardMd = ""; }

    return NextResponse.json({ strategySpec, walkForwardReport, walkForwardMd });
  } catch (err) {
    console.error("[sectorforge/api/report] failed to read reports:", err);
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
