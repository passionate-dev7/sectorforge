"use client";

import { useEffect, useState } from "react";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Cell,
} from "recharts";

interface SectorScore {
  name: string;
  roc_7d: number;
  roc_z: number;
  breadth: number;
  breadth_z: number;
  sector_score: number;
  volume_24h: number;
  selected: boolean;
}

interface TokenSignal {
  symbol: string;
  cmc_id: number;
  sector_name: string;
  momentum_7d: number;
  momentum_24h: number;
  volume_24h: number;
  token_score: number;
  allocation_pct: number;
  action: string;
  confidence: string;
  lag_guard_hit: boolean;
  rationale: string;
}

interface Regime {
  fear_greed_value: number;
  fear_greed_label: string;
  regime_mode: string;
  size_multiplier: number;
  rotation_allowed: boolean;
}

interface PortfolioTargets {
  max_positions: number;
  max_total_deployed_pct: number;
  cash_reserve_pct: number;
  active_signal_count: number;
  total_deployed_pct: number;
}

interface StrategySpec {
  generated_at: string;
  regime: Regime;
  sector_scores: SectorScore[];
  token_signals: TokenSignal[];
  portfolio_targets: PortfolioTargets;
}

interface WalkForwardReport {
  strategy_id: string;
  generated_at: string;
  cost_model_bps: number;
  symbols_tested: number;
  error?: string;
  note?: string;
}

interface ReportData {
  strategySpec: StrategySpec;
  walkForwardReport: WalkForwardReport;
  walkForwardMd: string;
}

function fmtNum(v: number | undefined | null, d = 2): string {
  if (v == null || isNaN(Number(v))) return "N/A";
  return Number(v).toFixed(d);
}

function fmtPct(v: number | undefined | null, d = 2): string {
  if (v == null || isNaN(Number(v))) return "N/A";
  return (Number(v) > 0 ? "+" : "") + Number(v).toFixed(d) + "%";
}

function fmtVol(v: number): string {
  if (v >= 1e9) return "$" + (v / 1e9).toFixed(1) + "B";
  if (v >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
  if (v >= 1e3) return "$" + (v / 1e3).toFixed(0) + "K";
  return "$" + v.toFixed(0);
}

const ACCENT = "#4f46e5";
const GRAY = "#d1d5db";

export default function ReportClient() {
  const [data, setData] = useState<ReportData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [specOpen, setSpecOpen] = useState(false);

  useEffect(() => {
    fetch("/api/report")
      .then((r) => r.json())
      .then((d: ReportData & { error?: string }) => {
        if (d.error) {
          setError(d.error);
        } else {
          setData(d);
        }
        setLoading(false);
      })
      .catch((err: unknown) => {
        console.error("[ReportClient] fetch failed:", err);
        setError(String(err));
        setLoading(false);
      });
  }, []);

  if (loading) {
    return (
      <div className="py-20 text-center text-[#6b7280] font-mono text-sm">
        Loading report...
      </div>
    );
  }

  if (error) {
    return (
      <div className="bg-red-50 border border-red-200 rounded-xl p-6 text-sm text-red-900">
        <strong className="font-mono">Error loading report:</strong> {error}
      </div>
    );
  }

  if (!data) return null;

  const { strategySpec, walkForwardReport } = data;
  const { regime, sector_scores, token_signals, portfolio_targets } = strategySpec;

  const topSectors = [...sector_scores]
    .sort((a, b) => b.sector_score - a.sector_score)
    .slice(0, 12);

  const chartData = topSectors.map((s) => ({
    name: s.name.length > 22 ? s.name.slice(0, 20) + "..." : s.name,
    fullName: s.name,
    score: parseFloat(s.sector_score.toFixed(2)),
    selected: s.selected,
  }));

  const regimeColor =
    regime.regime_mode === "FEAR"
      ? "#f59e0b"
      : regime.regime_mode === "GREED"
      ? "#10b981"
      : "#6b7280";

  return (
    <div className="space-y-8">
      {/* Data Caveat */}
      <div className="bg-amber-50 border border-amber-200 rounded-xl p-5 text-sm text-amber-900">
        <strong className="font-mono">Data source note:</strong> CMC OHLCV historical returns 403 on our API tier.
        Walk-forward backtest used CoinGecko free daily OHLCV as a documented fallback. CoinGecko rate-limited
        during this run. The live sector signal (sector_scores, token_signals, StrategySpec) is real and valid.
        Only the rolling IS/OOS backtest is affected by the data gap.
      </div>

      {/* Regime Panel */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="bg-white border border-[#e5e7eb] rounded-xl p-5">
          <div className="text-xs text-[#6b7280] font-mono uppercase tracking-wide mb-2">Fear &amp; Greed</div>
          <div className="text-4xl font-bold font-mono tabular-nums" style={{ color: regimeColor }}>
            {regime.fear_greed_value}
          </div>
          <div className="text-sm font-medium mt-1" style={{ color: regimeColor }}>
            {regime.fear_greed_label}
          </div>
        </div>
        <div className="bg-white border border-[#e5e7eb] rounded-xl p-5">
          <div className="text-xs text-[#6b7280] font-mono uppercase tracking-wide mb-2">Regime Mode</div>
          <div className="text-2xl font-bold font-mono text-[#111827] mt-1">{regime.regime_mode}</div>
        </div>
        <div className="bg-white border border-[#e5e7eb] rounded-xl p-5">
          <div className="text-xs text-[#6b7280] font-mono uppercase tracking-wide mb-2">Size Multiplier</div>
          <div className="text-4xl font-bold font-mono tabular-nums text-[#4f46e5]">
            {regime.size_multiplier.toFixed(1)}x
          </div>
        </div>
        <div
          className={`border rounded-xl p-5 ${
            regime.rotation_allowed ? "bg-indigo-50 border-indigo-200" : "bg-red-50 border-red-200"
          }`}
        >
          <div className="text-xs text-[#6b7280] font-mono uppercase tracking-wide mb-2">Rotation</div>
          <div
            className={`text-2xl font-bold font-mono mt-1 ${
              regime.rotation_allowed ? "text-[#4f46e5]" : "text-[#ef4444]"
            }`}
          >
            {regime.rotation_allowed ? "Allowed" : "Blocked"}
          </div>
        </div>
      </div>

      {/* Sector Rankings Chart */}
      <div className="bg-white border border-[#e5e7eb] rounded-xl p-6">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-lg font-semibold text-[#111827]">Sector Rankings</h2>
          <div className="flex items-center gap-4 text-xs text-[#6b7280] font-mono">
            <span className="flex items-center gap-1.5">
              <span className="inline-block w-3 h-3 rounded-sm bg-[#4f46e5]"></span> Selected
            </span>
            <span className="flex items-center gap-1.5">
              <span className="inline-block w-3 h-3 rounded-sm bg-[#d1d5db]"></span> Not selected
            </span>
          </div>
        </div>
        <p className="text-xs text-[#6b7280] font-mono mb-4">
          Top 12 of {sector_scores.length} CMC categories &middot; score = z(ROC_7d) + z(breadth)
        </p>
        <ResponsiveContainer width="100%" height={320}>
          <BarChart
            data={chartData}
            layout="vertical"
            margin={{ top: 0, right: 40, bottom: 0, left: 10 }}
          >
            <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="#f3f4f6" />
            <XAxis
              type="number"
              tick={{ fontSize: 10 }}
              stroke="#e5e7eb"
              domain={["auto", "auto"]}
            />
            <YAxis
              type="category"
              dataKey="name"
              tick={{ fontSize: 10 }}
              stroke="transparent"
              width={160}
            />
            <Tooltip
              formatter={(val) => [String(val != null ? Number(val).toFixed(2) : "N/A"), "Score"]}
              contentStyle={{ border: "1px solid #e5e7eb", borderRadius: "8px", fontSize: "12px" }}
            />
            <Bar dataKey="score" radius={[0, 4, 4, 0]}>
              {chartData.map((entry, index) => (
                <Cell key={`cell-${index}`} fill={entry.selected ? ACCENT : GRAY} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>

      {/* Token Signals */}
      <div className="bg-white border border-[#e5e7eb] rounded-xl overflow-hidden">
        <div className="px-6 pt-6 pb-4 border-b border-[#e5e7eb] flex items-center justify-between">
          <h2 className="text-lg font-semibold text-[#111827]">Active Token Signals</h2>
          <span className="text-xs font-mono text-[#6b7280]">
            {token_signals.length} signal{token_signals.length !== 1 ? "s" : ""} &middot;{" "}
            {portfolio_targets.total_deployed_pct.toFixed(2)}% deployed
          </span>
        </div>
        {token_signals.length === 0 ? (
          <div className="px-6 py-10 text-center text-[#6b7280] text-sm font-mono">
            No active signals. Rotation may be suppressed by regime gate or lag guard.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-[#f9fafb]">
                <tr>
                  {["Symbol", "Sector", "Action", "Momentum 7d", "Volume 24h", "Allocation", "Confidence", "Rationale"].map(
                    (h) => (
                      <th
                        key={h}
                        className="px-4 py-3 text-left text-xs text-[#6b7280] uppercase tracking-wide font-mono"
                      >
                        {h}
                      </th>
                    )
                  )}
                </tr>
              </thead>
              <tbody>
                {token_signals.map((t, i) => (
                  <tr key={t.symbol} className={i % 2 === 0 ? "bg-white" : "bg-[#f9fafb]"}>
                    <td className="px-4 py-4 font-mono font-bold text-[#111827]">{t.symbol}</td>
                    <td className="px-4 py-4 text-[#6b7280] text-xs">{t.sector_name}</td>
                    <td className="px-4 py-4">
                      <span
                        className={`text-xs font-mono font-medium px-2 py-0.5 rounded ${
                          t.action === "BUY"
                            ? "bg-indigo-50 text-[#4f46e5]"
                            : "bg-red-50 text-[#ef4444]"
                        }`}
                      >
                        {t.action}
                      </span>
                    </td>
                    <td
                      className={`px-4 py-4 font-mono tabular-nums text-sm ${
                        t.momentum_7d >= 0 ? "text-[#10b981]" : "text-[#ef4444]"
                      }`}
                    >
                      {fmtPct(t.momentum_7d)}
                    </td>
                    <td className="px-4 py-4 font-mono tabular-nums text-sm text-[#6b7280]">
                      {fmtVol(t.volume_24h)}
                    </td>
                    <td className="px-4 py-4 font-mono tabular-nums text-sm text-[#111827] font-medium">
                      {fmtNum(t.allocation_pct, 2)}%
                    </td>
                    <td className="px-4 py-4">
                      <span
                        className={`text-xs font-mono ${
                          t.confidence === "HIGH"
                            ? "text-[#10b981]"
                            : t.confidence === "MEDIUM"
                            ? "text-[#f59e0b]"
                            : "text-[#6b7280]"
                        }`}
                      >
                        {t.confidence}
                      </span>
                    </td>
                    <td className="px-4 py-4 text-xs text-[#6b7280] max-w-xs leading-relaxed">
                      {t.rationale}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Portfolio Targets */}
      <div className="bg-white border border-[#e5e7eb] rounded-xl p-6">
        <h2 className="text-lg font-semibold text-[#111827] mb-5">Portfolio Targets</h2>
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
          {[
            { label: "Max Positions", val: String(portfolio_targets.max_positions) },
            { label: "Max Deployed", val: portfolio_targets.max_total_deployed_pct.toFixed(0) + "%" },
            { label: "Cash Reserve", val: portfolio_targets.cash_reserve_pct.toFixed(0) + "%" },
            { label: "Active Signals", val: String(portfolio_targets.active_signal_count) },
            { label: "Total Deployed", val: portfolio_targets.total_deployed_pct.toFixed(2) + "%" },
          ].map((s) => (
            <div key={s.label} className="bg-[#f9fafb] border border-[#e5e7eb] rounded-lg p-4">
              <div className="text-xs text-[#6b7280] uppercase tracking-wide mb-1 font-mono">{s.label}</div>
              <div className="text-2xl font-bold font-mono tabular-nums text-[#111827]">{s.val}</div>
            </div>
          ))}
        </div>
      </div>

      {/* Walk-Forward Status */}
      <div className="bg-white border border-[#e5e7eb] rounded-xl p-6">
        <h2 className="text-lg font-semibold text-[#111827] mb-4">Walk-Forward Validation</h2>
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 text-sm text-amber-900 mb-4">
          <strong className="font-mono">Status: {walkForwardReport.error ?? "ok"}</strong>
          {walkForwardReport.note && (
            <p className="mt-2 text-amber-800">{walkForwardReport.note}</p>
          )}
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {[
            { label: "Strategy ID", val: walkForwardReport.strategy_id },
            { label: "Cost Model", val: walkForwardReport.cost_model_bps + " bps" },
            { label: "Symbols Tested", val: String(walkForwardReport.symbols_tested) },
            { label: "Data Source", val: "CoinGecko daily (fallback)" },
          ].map((s) => (
            <div key={s.label} className="bg-[#f9fafb] border border-[#e5e7eb] rounded-lg p-4">
              <div className="text-xs text-[#6b7280] uppercase tracking-wide mb-1 font-mono">{s.label}</div>
              <div className="text-sm font-mono text-[#111827] font-medium">{s.val}</div>
            </div>
          ))}
        </div>
        <p className="text-xs text-[#6b7280] mt-4 font-mono">
          Walk-forward requires at least 60 days of daily OHLCV per symbol. CoinGecko free tier
          rate-limited during this run. Re-run{" "}
          <code className="bg-[#f9fafb] px-1 rounded">python -m sectorforge.run</code> to populate.
          The sector signal above is live and unaffected.
        </p>
      </div>

      {/* StrategySpec JSON */}
      <div className="bg-white border border-[#e5e7eb] rounded-xl overflow-hidden">
        <button
          onClick={() => setSpecOpen((v) => !v)}
          className="w-full px-6 py-4 flex items-center justify-between text-left hover:bg-[#f9fafb] transition-colors"
        >
          <span className="text-base font-semibold text-[#111827]">StrategySpec JSON</span>
          <span className="text-xs font-mono text-[#6b7280]">{specOpen ? "collapse" : "expand"}</span>
        </button>
        {specOpen && (
          <pre className="border-t border-[#e5e7eb] px-6 py-6 overflow-x-auto text-xs font-mono text-[#111827] leading-relaxed bg-[#f9fafb]">
            {JSON.stringify(strategySpec, null, 2)}
          </pre>
        )}
      </div>
    </div>
  );
}
