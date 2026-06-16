"""
shared — production Python library for BNB Hack AI Trading Agent Edition.

All 3 Track-1 agents (aegis, polymath, agenthires) import from this package.

Modules:
    config    — env loading + TWAK env-var mapping
    cmc       — CMC Agent Hub + REST client
    universe  — 149 eligible BEP-20 tokens
    twak      — TWAK CLI executor (the ONLY valid swap path)
    x402      — x402 pay-per-request client
    risk      — convex position sizing + RiskManager
    portfolio — NAV / drawdown / PnL tracking
    logbook   — append-only JSONL decision log (GlassBox reads this)
    backtest  — walk-forward backtester for Track-2 skills
"""
from .config import Settings, load_env
from .cmc import CMCClient, SkillInfo
from .universe import ELIGIBLE, ELIGIBLE_RESOLVED, UNCONFIRMED, is_eligible, quote_assets
from .twak import TwakExecutor, Quote, SwapResult, TxResult
from .x402 import X402Client, X402PaymentRequired
from .risk import (
    RiskManager,
    RiskConfig,
    RiskDecision,
    Order,
    Decision,
    convex_risk_fraction,
)
from .portfolio import Portfolio, Position
from .logbook import log_decision, read_decisions
from .backtest import walk_forward, StrategySpec, BacktestResult, Action, ActionType

__all__ = [
    # config
    "Settings", "load_env",
    # cmc
    "CMCClient", "SkillInfo",
    # universe
    "ELIGIBLE", "ELIGIBLE_RESOLVED", "UNCONFIRMED", "is_eligible", "quote_assets",
    # twak
    "TwakExecutor", "Quote", "SwapResult", "TxResult",
    # x402
    "X402Client", "X402PaymentRequired",
    # risk
    "RiskManager", "RiskConfig", "RiskDecision", "Order", "Decision",
    "convex_risk_fraction",
    # portfolio
    "Portfolio", "Position",
    # logbook
    "log_decision", "read_decisions",
    # backtest
    "walk_forward", "StrategySpec", "BacktestResult", "Action", "ActionType",
]
