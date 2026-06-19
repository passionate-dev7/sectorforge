import Link from "next/link";
import path from "path";
import fs from "fs";

interface SectorRow {
  name: string;
  score: number;
  roc24h: number;
  selected: boolean;
}

interface ReportMeta {
  generatedAt: string;
  fgValue: number | null;
  fgLabel: string | null;
  regimeMode: string | null;
  sectors: SectorRow[];
}

function loadReportMeta(): ReportMeta {
  const defaultMeta: ReportMeta = {
    generatedAt: "",
    fgValue: null,
    fgLabel: null,
    regimeMode: null,
    sectors: [],
  };
  try {
    const buildRoot = path.resolve(process.cwd(), "..", "..");
    const specPath = path.join(buildRoot, "packages", "sectorforge", "reports", "strategy_spec.json");
    if (!fs.existsSync(specPath)) return defaultMeta;
    const spec = JSON.parse(fs.readFileSync(specPath, "utf8"));
    const regime = spec.regime || {};
    const sectorScores: SectorRow[] = (spec.sector_scores || [])
      .map((sc: { name: string; sector_score: number; roc_7d: number; roc_24h?: number; selected: boolean }) => ({
        name: sc.name,
        score: sc.sector_score,
        roc24h: sc.roc_24h ?? sc.roc_7d,  // prefer roc_24h (accurate label) over roc_7d alias
        selected: sc.selected,
      }))
      .sort((a: SectorRow, b: SectorRow) => b.score - a.score)
      .slice(0, 10);
    return {
      generatedAt: spec.generated_at || "",
      fgValue: regime.fear_greed_value ?? null,
      fgLabel: regime.fear_greed_label ?? null,
      regimeMode: regime.regime_mode ?? null,
      sectors: sectorScores,
    };
  } catch {
    return defaultMeta;
  }
}

export default function Home() {
  const meta = loadReportMeta();
  const sectors = meta.sectors;
  const maxScore = sectors.length > 0 ? Math.max(...sectors.map((s) => Math.abs(s.score)), 0.01) : 1;
  const hasLiveData = sectors.length > 0;
  const generatedLabel = meta.generatedAt
    ? `Live data as of ${meta.generatedAt.replace("T", " ").slice(0, 16)} UTC`
    : "Run python -m sectorforge.run to populate live data";

  return (
    <main className="bg-[#fafafa]">
      {/* Hero */}
      <section className="py-28">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <p className="text-xs font-mono tracking-widest text-[#4f46e5] uppercase mb-4">
            Track 2 &middot; CMC Strategy Skill &middot; Category Rotation
          </p>
          <h1 className="text-5xl md:text-6xl font-semibold text-[#111827] mb-6 leading-tight max-w-3xl">
            Capital rotates between sectors. SectorForge finds it first.
          </h1>
          <p className="max-w-2xl text-lg text-[#6b7280] mb-10 leading-relaxed">
            The only Track-2 skill mining CMC category market-cap flows for
            cross-sectional rotation. Z-score sector ROC, gate by Fear &amp; Greed,
            rotate into the leading BEP-20 tokens before the broad market follows.
          </p>
          <div className="flex items-center gap-4 flex-wrap">
            <Link
              href="/report"
              className="bg-[#4f46e5] text-white px-6 py-3 rounded-lg hover:bg-indigo-600 transition-colors font-medium"
            >
              View Live Report
            </Link>
            <Link
              href="#how-it-works"
              className="border border-[#e5e7eb] text-[#111827] px-6 py-3 rounded-lg hover:bg-[#f9fafb] transition-colors font-medium"
            >
              How It Works
            </Link>
          </div>
        </div>
      </section>

      {/* Sector Rankings */}
      <section className="pb-24">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <div className="flex items-center justify-between mb-8 flex-wrap gap-4">
            <div>
              <h2 className="text-xl font-semibold text-[#111827]">
                Current Sector Rankings
              </h2>
              <p className="text-sm text-[#6b7280] mt-1">
                CMC category market-cap 24h ROC, z-scored cross-sectionally &middot; {generatedLabel}
              </p>
            </div>
            <div className="flex items-center gap-3">
              {meta.fgValue !== null && (
                <div className="border border-[#e5e7eb] rounded-lg px-4 py-2 bg-white">
                  <span className="text-xs text-[#6b7280] font-mono uppercase tracking-wide">Fear &amp; Greed</span>
                  <div className="flex items-center gap-2 mt-1">
                    <span className="text-2xl font-bold font-mono tabular-nums text-[#f59e0b]">{meta.fgValue}</span>
                    {meta.fgLabel && (
                      <span className="text-sm text-[#f59e0b] font-medium">{meta.fgLabel}</span>
                    )}
                  </div>
                </div>
              )}
              {meta.regimeMode && (
                <div className="border border-indigo-200 bg-[#eef2ff] rounded-lg px-4 py-2">
                  <span className="text-xs text-[#4f46e5] font-mono uppercase tracking-wide">Rotation</span>
                  <div className="text-sm font-semibold text-[#4f46e5] mt-1">{meta.regimeMode}</div>
                </div>
              )}
            </div>
          </div>

          <div className="bg-white border border-[#e5e7eb] rounded-2xl p-8">
            {hasLiveData ? (
              <>
                <div className="flex items-center gap-6 mb-6 text-xs text-[#6b7280] font-mono">
                  <div className="flex items-center gap-2">
                    <div className="w-3 h-3 rounded-sm bg-[#4f46e5]"></div>
                    <span>Selected for rotation</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="w-3 h-3 rounded-sm bg-[#e5e7eb]"></div>
                    <span>Not selected</span>
                  </div>
                </div>
                <div className="space-y-4">
                  {sectors.map((s) => (
                    <div key={s.name}>
                      <div className="flex items-center justify-between mb-1.5">
                        <div className="flex items-center gap-3">
                          <span className={`text-sm font-medium ${s.selected ? "text-[#111827]" : "text-[#6b7280]"}`}>
                            {s.name}
                          </span>
                          {s.selected && (
                            <span className="text-xs font-mono bg-[#eef2ff] text-[#4f46e5] px-2 py-0.5 rounded">
                              ACTIVE
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-4 text-xs font-mono tabular-nums">
                          <span className="text-[#6b7280]">24h ROC</span>
                          <span className={`font-medium ${s.roc24h >= 0 ? "text-[#10b981]" : "text-[#ef4444]"}`}>
                            {s.roc24h >= 0 ? "+" : ""}{s.roc24h.toFixed(2)}%
                          </span>
                          <span className="text-[#6b7280] w-12 text-right">{s.score.toFixed(2)}</span>
                        </div>
                      </div>
                      <div className="h-2 bg-[#f3f4f6] rounded-full overflow-hidden">
                        <div
                          className={`h-full rounded-full transition-all ${s.selected ? "bg-[#4f46e5]" : "bg-[#d1d5db]"}`}
                          style={{ width: `${Math.max((Math.abs(s.score) / maxScore) * 100, 2)}%` }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
                <p className="text-xs text-[#6b7280] mt-6 font-mono">
                  Score = z(ROC_24h) + z(breadth). Top-2 sectors with positive composite score selected.
                  Data source: CMC /v1/cryptocurrency/categories.
                </p>
              </>
            ) : (
              <div className="text-center py-12">
                <p className="text-[#6b7280] text-sm mb-2">No live sector data available yet.</p>
                <p className="text-[#9ca3af] text-xs font-mono">
                  Run <code className="bg-[#f3f4f6] px-1 py-0.5 rounded">python -m sectorforge.run</code> to populate live data.
                </p>
                <Link href="/report" className="mt-6 inline-block text-sm text-[#4f46e5] underline">
                  Check the report page for details
                </Link>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Stats strip */}
      <section className="py-12 border-y border-[#e5e7eb] bg-white">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-8 text-center">
            {[
              { val: "50+", label: "CMC categories scored" },
              { val: "11.67%", label: "Portfolio per signal" },
              { val: "1.40%", label: "Round-trip cost modeled" },
              { val: "96h", label: "Max hold period" },
            ].map((s) => (
              <div key={s.label}>
                <div className="text-4xl font-bold font-mono tabular-nums text-[#4f46e5]">{s.val}</div>
                <div className="text-sm text-[#6b7280] mt-1">{s.label}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* How It Works */}
      <section className="py-24" id="how-it-works">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <h2 className="text-2xl font-semibold text-[#111827] mb-14">How It Works</h2>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-6">
            {[
              {
                step: "01",
                title: "Fetch CMC Categories",
                body: "Pull all CMC categories via /v1/cryptocurrency/categories. Each returns market-cap, 24h ROC, and token breadth.",
                detail: "CMC REST confirmed",
              },
              {
                step: "02",
                title: "Z-Score Cross-Sectionally",
                body: "Compute z(ROC_24h) and z(breadth) for every sector simultaneously. Sector score = ROC z + breadth z.",
                detail: "~50 sectors ranked",
              },
              {
                step: "03",
                title: "Gate by Fear and Greed",
                body: "F&G from CMC /v3/fear-and-greed/latest. Suppress rotation above 80, boost size below 40.",
                detail: meta.fgValue !== null ? `F&G = ${meta.fgValue} (${meta.fgLabel ?? "—"})` : "F&G live from CMC",
              },
              {
                step: "04",
                title: "Emit StrategySpec",
                body: "Select top-2 sectors. Within each, pick top-6 BEP-20 by 24h momentum x log(volume). Apply lag-entry guard and break-even filter.",
                detail: "ERC-8183 format",
              },
            ].map((item) => (
              <div key={item.step} className="bg-white border border-[#e5e7eb] rounded-xl p-8 hover:border-indigo-200 hover:-translate-y-[2px] transition-all">
                <div className="text-xs font-mono text-[#6b7280] mb-4">{item.step}</div>
                <h3 className="font-semibold text-base text-[#111827] mb-3">{item.title}</h3>
                <p className="text-sm text-[#6b7280] leading-relaxed mb-4">{item.body}</p>
                <span className="text-xs font-mono text-[#4f46e5]">{item.detail}</span>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Position Rules */}
      <section className="py-20 bg-white">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <h2 className="text-2xl font-semibold text-[#111827] mb-10">Position Rules</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-8 items-start">
            <div className="space-y-4">
              {([
                ["Take profit", "+12%"],
                ["Stop loss", "-11%"],
                ["Break-even filter", "1.7% min expected move"],
                ["Max hold", "96 hours"],
                ["Max positions", "6 concurrent"],
                ["Max deployed", "70% (30% cash reserve)"],
                ["Cost model", "1.40% round-trip"],
              ] as [string, string][]).map(([k, v]) => (
                <div key={k} className="flex items-center justify-between py-3 border-b border-[#e5e7eb] last:border-0">
                  <span className="text-sm text-[#6b7280]">{k}</span>
                  <span className="text-sm font-mono font-medium text-[#111827] tabular-nums">{v}</span>
                </div>
              ))}
            </div>
            <div className="bg-[#f9fafb] border border-[#e5e7eb] rounded-xl p-6">
              <div className="text-xs font-mono text-[#6b7280] uppercase tracking-wide mb-4">Entry Gate</div>
              <div className="space-y-3">
                {[
                  "Top-2 sectors by composite z-score",
                  "Sector score must be positive",
                  "Token 24h momentum positive",
                  "Expected move above 1.7% break-even",
                  "24h price move below +5% lag guard",
                  "F&G not in extreme greed (above 80)",
                ].map((rule, i) => (
                  <div key={i} className="flex items-start gap-3">
                    <div className="w-1.5 h-1.5 rounded-full bg-[#4f46e5] mt-1.5 flex-shrink-0" />
                    <span className="text-sm text-[#111827] leading-relaxed">{rule}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* CTA */}
      <section className="py-24">
        <div className="max-w-7xl mx-auto px-6 lg:px-8">
          <div className="border border-[#e5e7eb] rounded-2xl p-14 text-center max-w-3xl mx-auto">
            <h2 className="text-2xl font-semibold text-[#111827] mb-4">
              Walk-Forward Validation Report
            </h2>
            <p className="text-[#6b7280] mb-8 leading-relaxed max-w-xl mx-auto">
              Live sector signal, the emitted StrategySpec JSON, walk-forward
              metrics, and the data-availability notes that keep this honest.
            </p>
            <Link
              href="/report"
              className="bg-[#4f46e5] text-white px-8 py-3 rounded-lg hover:bg-indigo-600 transition-colors font-medium inline-block"
            >
              View Live Report
            </Link>
          </div>
        </div>
      </section>
    </main>
  );
}
