"""
Tests for sectorforge.backtest.report
"""
import json
import pytest
from pathlib import Path

from sectorforge.backtest.report import aggregate_results, write_report, write_summary_md


# ── Helpers ───────────────────────────────────────────────────────────────────

def _per_symbol_good() -> dict:
    return {
        "CAKE": {"cagr": 45.0, "sharpe": 1.4, "max_drawdown": 0.08, "hit_rate": 0.58,
                 "total_pnl_pct": 52.0, "num_trades": 24, "bars_total": 365},
        "XVS":  {"cagr": 32.0, "sharpe": 1.1, "max_drawdown": 0.12, "hit_rate": 0.54,
                 "total_pnl_pct": 38.0, "num_trades": 18, "bars_total": 365},
    }


def _per_symbol_poor() -> dict:
    return {
        "MBOX": {"cagr": -5.0, "sharpe": 0.1, "max_drawdown": 0.30, "hit_rate": 0.35,
                 "total_pnl_pct": -8.0, "num_trades": 5, "bars_total": 200},
    }


# ── aggregate_results tests ───────────────────────────────────────────────────

class TestAggregateResults:
    def test_returns_dict(self):
        agg = aggregate_results(_per_symbol_good())
        assert isinstance(agg, dict)

    def test_num_symbols(self):
        agg = aggregate_results(_per_symbol_good())
        assert agg["num_symbols"] == 2

    def test_empty_returns_error(self):
        agg = aggregate_results({})
        assert "error" in agg

    def test_mean_cagr_correct(self):
        agg = aggregate_results(_per_symbol_good())
        assert agg["mean_cagr_pct"] == pytest.approx((45.0 + 32.0) / 2, rel=0.01)

    def test_mean_sharpe_correct(self):
        agg = aggregate_results(_per_symbol_good())
        assert agg["mean_sharpe"] == pytest.approx((1.4 + 1.1) / 2, rel=0.01)

    def test_edge_confirmed_for_good_results(self):
        agg = aggregate_results(_per_symbol_good())
        assert agg["edge_confirmed"] is True

    def test_edge_not_confirmed_for_poor_results(self):
        agg = aggregate_results(_per_symbol_poor())
        assert agg["edge_confirmed"] is False

    def test_cagr_stats_present(self):
        agg = aggregate_results(_per_symbol_good())
        assert "cagr_stats" in agg
        assert "mean" in agg["cagr_stats"]
        assert "min" in agg["cagr_stats"]
        assert "max" in agg["cagr_stats"]

    def test_edge_criteria_dict(self):
        agg = aggregate_results(_per_symbol_good())
        criteria = agg["edge_criteria"]
        assert isinstance(criteria, dict)
        assert "mean_sharpe_gt_0.5"  in criteria
        assert "mean_cagr_gt_10pct"  in criteria
        assert "mean_hit_gt_45pct"   in criteria
        assert "mean_max_dd_lt_25pct" in criteria


# ── write_report tests ────────────────────────────────────────────────────────

class TestWriteReport:
    def test_writes_json(self, tmp_path, monkeypatch):
        from sectorforge.backtest import report as report_module
        monkeypatch.setattr(report_module, "REPORTS_DIR", tmp_path)

        backtest = {"per_symbol": _per_symbol_good(), "symbols_tested": 2}
        json_path, md_path = write_report(backtest, cost_bps=140)

        assert json_path.exists()
        with open(json_path) as f:
            data = json.load(f)
        assert "aggregate" in data
        assert "per_symbol" in data

    def test_writes_markdown(self, tmp_path, monkeypatch):
        from sectorforge.backtest import report as report_module
        monkeypatch.setattr(report_module, "REPORTS_DIR", tmp_path)

        backtest = {"per_symbol": _per_symbol_good(), "symbols_tested": 2}
        json_path, md_path = write_report(backtest, cost_bps=140)

        assert md_path.exists()
        content = md_path.read_text()
        assert "SectorForge" in content
        assert "CAGR" in content

    def test_insufficient_data_in_report(self, tmp_path, monkeypatch):
        from sectorforge.backtest import report as report_module
        monkeypatch.setattr(report_module, "REPORTS_DIR", tmp_path)

        backtest = {"error": "insufficient_data", "per_symbol": {}, "symbols_tested": 0}
        json_path, md_path = write_report(backtest, cost_bps=140)

        assert json_path.exists()
        md = md_path.read_text()
        # Should mention data warning
        assert "Data Warning" in md or "insufficient" in md.lower() or "WARNING" in md

    def test_report_has_cost_model(self, tmp_path, monkeypatch):
        from sectorforge.backtest import report as report_module
        monkeypatch.setattr(report_module, "REPORTS_DIR", tmp_path)

        backtest = {"per_symbol": _per_symbol_good(), "symbols_tested": 2}
        json_path, _ = write_report(backtest, cost_bps=140)

        with open(json_path) as f:
            data = json.load(f)
        assert data["cost_model_bps"] == 140
        assert data["cost_model_pct"] == pytest.approx(1.4)
