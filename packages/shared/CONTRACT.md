# `shared` — public API contract (all trading agents import this)

Python 3.12. The `shared` build agent implements these modules for real (no stubs). The 3 Track-1 agents (aegis/polymath/agenthires) import them. Code against these signatures so parallel work integrates cleanly. If a signature must change, update this file + LOG.md.

## `shared/config.py`
- `load_env() -> Settings` — reads `build/.env`. Fails loud listing missing vars. Fields: `cmc_api_key`, `twak_access_id`, `twak_secret` (or `twak_config_path`), `bsc_rpc_url`, `agent_wallet_address`, `x402_*`. Never logs values.

## `shared/cmc.py` — CoinMarketCap Agent Hub client
- `CMCClient(api_key)` 
- `.find_skill(query: str) -> list[SkillInfo]`
- `.execute_skill(unique_name: str, params: dict) -> dict`
- Convenience (use real CMC endpoints; `# CONFIRM:` exact skill names from `_research/BUILD-STACK.md`):
  - `.fear_greed() -> int`
  - `.quotes(symbols: list[str]) -> dict`  (price, 24h%, volume, mcap)
  - `.exchange_flows(symbol: str) -> dict | None`  (inflow/outflow/holders; None if surface unavailable — caller falls back)
  - `.social(symbol: str) -> dict` · `.kol(symbol: str) -> dict` · `.news(symbol: str) -> dict`
  - `.trending() -> list` · `.categories() -> dict`  (category market caps for sector rotation)
  - `.ohlcv(symbol, interval, count) -> list`  (historical for backtests, via free Pro key)

## `shared/universe.py` — eligible-token universe
- `ELIGIBLE: dict[str, Address]` — the 149 tokens by symbol → exact BSC contract address. Built from a committed `universe.json` (resolve addresses; `# CONFIRM:` source). 
- `is_eligible(addr) -> bool` · `quote_assets() -> list` (USDT/USDC/USD1/FDUSD that are in-scope).

## `shared/twak.py` — Trust Wallet Agent Kit execution (the ONLY trade path)
- `TwakExecutor(settings)` 
- `.price(symbol, chain="bsc") -> Decimal`
- `.quote(sell, buy, amount, slippage) -> Quote`  (dry-run quote)
- `.swap(sell, buy, amount, slippage, dry_run: bool) -> SwapResult`  (dry_run=True prints the call, never signs; live path signs locally/self-custody)
- `.compete_register() -> TxResult`  (wraps `twak compete register`)
- `.portfolio() -> dict`
- Must tolerate the known **403 / Amber `code 13`** errors with clear messaging + retry policy (see TG-SIGNAL.md).

## `shared/x402.py` — native x402 pay-per-request
- `X402Client(settings)` · `.paid_get(url, ...) -> (response, receipt)` — handles 402 challenge → pay → retry; returns the payment receipt (tx/id) for GlassBox. Used to gate data/exec in AEGIS.

## `shared/risk.py` — guardrails (shared across agents)
- `convex_risk_fraction(drawdown: float) -> float` = `max(0, 1 - (drawdown/0.26)**2.5)` (zero at 26%, before the 30% gate).
- `RiskManager(config)` — token allowlist (=149), per-trade cap, daily cap, slippage cap, drawdown kill-switch, sub-$1 floor guard, mandatory-daily-trade tracker. `.check(order) -> Decision`.

## `shared/portfolio.py`
- `Portfolio` — positions, NAV in USD (in-scope only), hourly equity log (for drawdown), PnL %. `.max_drawdown()`, `.deployed_fraction()`.

## `shared/logbook.py`
- `log_decision(domain, decision: dict)` — append-only JSONL to `domains/<domain>/metrics/decisions.jsonl` (GlassBox reads this) + a Timeline line. Deterministic collector, not LLM.

## Backtest (used by track-2 skills + agent validation)
- `shared/backtest.py` — `walk_forward(spec, data, cost_bps=140)` → metrics (CAGR, Sharpe, maxDD, hit-rate, turnover-adjusted return). Rolling in-sample/out-of-sample.

## `shared/execution.py` — unified Executor interface (NEW)
Multi-backend executor for all 3 Track-1 agents. Backends selected by `mode`.

```python
from shared.execution import make_executor, ExecutorUnavailableError, Executor

executor = make_executor(mode, settings, profile=None, fork_rpc="http://127.0.0.1:8546")
result  = executor.swap("USDT", "BNB", Decimal("100"), slippage=1.0)  # → SwapResult
bal     = executor.balance("USDT")   # → Decimal (0 on error)
total   = executor.nav()             # → Decimal USD (0 on error)
```

- `class ExecutorUnavailableError(Exception)` — raised when a backend is not available (anvil down, testnet key absent, etc.)
- `class Executor(Protocol)` — `swap(sell, buy, amount, slippage) -> SwapResult`, `balance(token) -> Decimal`, `nav() -> Decimal`

| mode | backend | signing | network |
|------|---------|---------|---------|
| `paper` | `PaperExecutor` — TWAK quote-only, no funds | none | BSC mainnet read-only |
| `fork` | `ForkExecutor` — PancakeSwap V2 via anvil impersonation | anvil auto-sign | local BSC mainnet fork (port 8546) |
| `testnet` | `TestnetExecutor` — PancakeSwap V2 on BSC testnet | local key (TESTNET_PRIVATE_KEY) | BSC testnet chainId=97 |
| `live` | `LiveExecutor` — delegates to `TwakExecutor.swap(dry_run=False)` | TWAK wallet password | BSC mainnet (competition path) |

`ForkExecutor` uses `anvil_impersonateAccount` — no private key ever needed. Raises `ExecutorUnavailableError` if anvil is not reachable.
`TestnetExecutor` raises `ExecutorUnavailableError` if `TESTNET_PRIVATE_KEY` env var is absent. Testnet tokens: WBNB/USDT/CAKE/BUSD.

## `shared/preflight.py` — pre-flight gate (NEW)
Run before going live to assert gas, token balance, and registration.

```python
from shared.preflight import preflight, PreflightReport, PreflightStatus

report = preflight(mode, address, settings, fork_rpc="http://127.0.0.1:8546",
                   min_bnb_gas=0.01, min_token_usd=1.0, twak_profile=None)
if report.is_blocked():
    raise SystemExit(report.summary())   # --live MUST refuse on BLOCK
print(report.summary())
```

- `PreflightStatus` — `PASS | WARN | BLOCK`
- `PreflightCheck` — `name, status, detail` (one per check)
- `PreflightReport` — `mode, address, overall, checks[]`, `.is_blocked() -> bool`, `.summary() -> str`

Checks per mode:

| mode | checks |
|------|--------|
| `live`/`paper` | BNB gas >= 0.01 (BLOCK), in-scope token balance > 0 (BLOCK), registration via `twak compete status` (WARN on error, BLOCK on `not_registered`) |
| `fork` | anvil at fork_rpc (BLOCK), chainId==56 (WARN), BNB gas on fork (WARN), in-scope token on fork (WARN + suggest `fork-fund.sh`) |
| `testnet` | testnet RPC (BLOCK), chainId==97 (WARN), TESTNET_PRIVATE_KEY set (BLOCK), WBNB/USDT balance (WARN + faucet URL) |

## `shared/loop.py` — reusable loop-engineer runner (NEW, advanced)
The loop substrate every project schedules its work on (trigger → run cycle → verify → log → repeat).
- `LoopConfig(domain, interval_s, max_runs=None, jitter_s=0, drawdown_guard=None)`
- `run_loop(cycle: Callable[[LoopState], CycleResult], cfg: LoopConfig) -> None` — runs `cycle` on the interval; persists state to `domains/<domain>/metrics/loop_state.json`; appends each run to `domains/<domain>/metrics/loop.jsonl` + a Timeline line; survives crashes (resume from state); honors a kill-switch (drawdown_guard returns True → stop); graceful SIGINT/SIGTERM. Single-run mode `run_once(cycle, cfg)`.
- `CycleResult(ok, summary, metrics: dict, fatal=False)`.
Used by: T1 agents (trading daemon during the comp week), T2 skills (scheduled signal/validation refresh), GlassBox (poller).

## `shared/twak.py` — profile support (NEW)
- `TwakExecutor(settings, profile: str|None=None)` — when `profile` set, every `twak` subprocess runs with `env["HOME"]="/Users/kamal/twak-profiles/<profile>"` (reads that profile's credentials.json + wallet.json). Per-profile wallet password from `TWAK_WALLET_PASSWORD_<PROFILE>` (e.g. TWAK_WALLET_PASSWORD_MAIN). Profiles: main→AEGIS, sk→Polymath, aarav→AgentHires.

## `shared/onchain.py` — live NAV reconciliation (NEW, advanced)
- `live_nav(address, rpc_url, cmc) -> NAV` — reads in-scope BEP-20 balances of the agent wallet via RPC (multicall or batched eth_call balanceOf over the 149-token universe), prices them via CMC, returns USD NAV + per-token positions + the hourly-equity point. Powers real drawdown/governor. Bounded, no genesis scan.
