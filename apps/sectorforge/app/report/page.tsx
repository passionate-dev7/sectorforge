import ReportClient from "./ReportClient";

export default function ReportPage() {
  return (
    <main className="min-h-screen bg-[#fafafa]">
      <div className="max-w-7xl mx-auto px-6 lg:px-8 py-16">
        <div className="mb-12">
          <p className="text-xs font-mono tracking-widest text-[#4f46e5] uppercase mb-3">
            Track 2 &middot; Walk-Forward Validation
          </p>
          <h1 className="text-3xl font-semibold text-[#111827] mb-2">
            SectorForge Live Report
          </h1>
          <p className="text-[#6b7280] font-mono text-sm">
            CMC Category Rotation Strategy Skill &middot; sectorforge-sector-rotation-v1
          </p>
        </div>
        <ReportClient />
      </div>
    </main>
  );
}
