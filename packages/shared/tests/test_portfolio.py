"""Tests for shared/portfolio.py — deterministic, no network calls."""
import pytest
from decimal import Decimal

from shared.portfolio import Portfolio, Position


class TestPosition:
    def test_cost_basis(self):
        pos = Position(
            symbol="BNB",
            amount=Decimal("2.0"),
            avg_cost_usd=Decimal("600.0"),
            current_price_usd=Decimal("620.0"),
        )
        assert pos.cost_basis_usd == Decimal("1200.0")
        assert pos.market_value_usd == Decimal("1240.0")
        assert pos.unrealized_pnl_usd == Decimal("40.0")
        assert pytest.approx(pos.unrealized_pnl_pct, abs=0.01) == pytest.approx(
            3.333, abs=0.01
        )


class TestPortfolio:
    def test_initial_nav(self):
        p = Portfolio(initial_nav_usd=1000.0)
        assert float(p.nav_usd) == pytest.approx(0.0)  # no positions yet
        assert float(p._initial_nav_usd) == pytest.approx(1000.0)

    def test_add_position_increases_nav(self):
        p = Portfolio(initial_nav_usd=1000.0)
        p.add_position("USDT", Decimal("500.0"), Decimal("1.0"))
        p.update_price("USDT", Decimal("1.0"))
        assert float(p.nav_usd) == pytest.approx(500.0)

    def test_wbnb_not_in_nav(self):
        p = Portfolio(initial_nav_usd=1000.0)
        p.add_position("WBNB", Decimal("1.0"), Decimal("600.0"))
        p.update_price("WBNB", Decimal("600.0"))
        # WBNB is route-hop only, should not count in NAV
        assert float(p.nav_usd) == pytest.approx(0.0)

    def test_add_position_vwap_cost(self):
        """Adding to an existing position should VWAP the cost."""
        p = Portfolio()
        p.add_position("BNB", Decimal("1.0"), Decimal("600.0"))
        p.add_position("BNB", Decimal("1.0"), Decimal("620.0"))
        pos = p.positions["BNB"]
        assert float(pos.amount) == pytest.approx(2.0)
        assert float(pos.avg_cost_usd) == pytest.approx(610.0)

    def test_reduce_position_records_pnl(self):
        p = Portfolio(initial_nav_usd=1000.0)
        p.add_position("BNB", Decimal("2.0"), Decimal("600.0"))
        # Sell at $620
        pnl = p.reduce_position("BNB", Decimal("1.0"), Decimal("620.0"))
        assert float(pnl) == pytest.approx(20.0)
        assert "BNB" in p.positions
        assert float(p.positions["BNB"].amount) == pytest.approx(1.0)

    def test_reduce_position_closes_fully(self):
        p = Portfolio()
        p.add_position("BNB", Decimal("1.0"), Decimal("600.0"))
        p.reduce_position("BNB", Decimal("1.0"), Decimal("600.0"))
        assert "BNB" not in p.positions

    def test_max_drawdown(self):
        p = Portfolio(initial_nav_usd=1000.0)
        # Simulate equity snapshots: 1000, 900, 800, 900
        p._equity_history = [Decimal("1000"), Decimal("900"), Decimal("800"), Decimal("900")]
        # Peak = 1000, trough = 800 → DD = 20%
        assert pytest.approx(p.max_drawdown(), abs=0.001) == 0.20

    def test_max_drawdown_no_history(self):
        p = Portfolio()
        assert p.max_drawdown() == 0.0

    def test_pnl_pct_positive(self):
        p = Portfolio(initial_nav_usd=1000.0)
        p._realized_pnl_usd = Decimal("100.0")
        p._start_nav = Decimal("1000.0")
        p.add_position("USDT", Decimal("900.0"), Decimal("1.0"))
        p.update_price("USDT", Decimal("1.0"))
        # total PnL = 100 realized + 0 unrealized
        assert pytest.approx(p.pnl_pct(), abs=0.01) == pytest.approx(10.0, abs=0.01)

    def test_snapshot_hourly_updates_peak(self):
        # Use BTCB (a scored token, not in _UNSCORED_SYMBOLS)
        p = Portfolio(initial_nav_usd=0.0)
        p.add_position("BTCB", Decimal("1.0"), Decimal("60000.0"))
        p.update_price("BTCB", Decimal("70000.0"))
        p.snapshot_hourly()
        assert len(p._equity_history) == 1
        # Peak should be the current NAV ($70000)
        assert float(p._peak_nav) == pytest.approx(70000.0)

    def test_snapshot_hourly_keeps_higher_peak(self):
        # Peak should never decrease even if NAV drops
        p = Portfolio(initial_nav_usd=0.0)
        p.add_position("BTCB", Decimal("1.0"), Decimal("60000.0"))
        p.update_price("BTCB", Decimal("100000.0"))
        p.snapshot_hourly()
        p.update_price("BTCB", Decimal("70000.0"))
        p.snapshot_hourly()
        # Peak should still be 100000, not 70000
        assert float(p._peak_nav) == pytest.approx(100000.0)

    def test_to_dict_shape(self):
        p = Portfolio(initial_nav_usd=500.0)
        d = p.to_dict()
        assert "nav_usd" in d
        assert "pnl_pct" in d
        assert "max_drawdown" in d
        assert "positions" in d
        assert "equity_history_count" in d

    def test_deployed_fraction_no_positions(self):
        p = Portfolio(initial_nav_usd=1000.0)
        assert p.deployed_fraction() == 0.0

    def test_record_trade(self):
        p = Portfolio(initial_nav_usd=1000.0)
        p.add_position("USDT", Decimal("500.0"), Decimal("1.0"))
        p.update_price("USDT", Decimal("1.0"))
        p.update_prices({"BNB": 600.0, "USDT": 1.0})
        p.record_trade(
            sell_sym="USDT",
            buy_sym="BNB",
            sell_amount=Decimal("300.0"),
            buy_amount=Decimal("0.5"),
            price_usd=Decimal("600.0"),
        )
        assert "BNB" in p.positions
        assert float(p.positions["USDT"].amount) == pytest.approx(200.0)
