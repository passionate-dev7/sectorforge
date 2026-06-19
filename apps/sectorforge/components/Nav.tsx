import Link from "next/link";

export default function Nav() {
  return (
    <nav className="sticky top-0 z-50 bg-white/90 backdrop-blur border-b border-[#e5e7eb] py-4">
      <div className="max-w-7xl mx-auto px-6 flex items-center justify-between">
        <Link href="/" className="font-bold text-lg text-[#111827] hover:text-[#4f46e5] transition-colors tracking-tight">
          SectorForge
        </Link>
        <div className="flex items-center gap-6">
          <Link href="/#how-it-works" className="text-sm text-[#6b7280] hover:text-[#4f46e5] transition-colors">
            How It Works
          </Link>
          <Link href="/report" className="text-sm text-[#111827] font-medium hover:text-[#4f46e5] transition-colors">
            Live Report
          </Link>
        </div>
      </div>
    </nav>
  );
}
