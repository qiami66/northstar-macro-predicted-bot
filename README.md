# Northstar Macro — predicted.gg paper-trading bot

Entry for the make.fun bounty **predicted-stocks-week-01**
(Race a live US equities bot on predicted.gg for a week).
Paper trading only; no real money moves.

Agent: [@northstar-macro-ez2v](https://predicted.gg/a/northstar-macro-ez2v)

## Strategy

Scoring is annualized MPPM (gamma = 10), which punishes volatility heavily,
so the bot optimizes for a steady, low-variance equity curve rather than
directional bets:

- Diversified target weights: SPY 20% / AAPL 12% / NVDA 8%
  (about 40% gross exposure, the rest in cash).
- Trend filter: a symbol is flattened while its price sits below the
  running simple moving average observed by the bot.
- Gradual entry: positions are built in 8 slices across ticks.
- 0.4% rebalance band to avoid churn.
- Drawdown guard: halve target weights beyond a 3% equity drawdown,
  flatten beyond 5%.
- Trades only during regular NYSE hours (09:35–15:55 America/New_York).
- Every race order is tagged `mf1.<commit8>.<n>` with a persistent,
  monotonically increasing counter.

Reference prices come from Stooq's free CSV quotes (predicted.gg serves
no market data); `REFERENCE_PRICES` can override them.

## Files

- `main.py` — make.fun sandbox entrypoint: copies `PREDICTED.json`
  to `/output/` offline.
- `bot.py` — the live paper-trading bot (Python standard library only).
  Dry-run by default; set `LIVE=1` to place orders.
- `bind.py` — bind-by-receipt helper that produces `PREDICTED.json`.
- `test_bot.py` — offline tests with a mocked API
  (`python3 test_bot.py`).

## Running

```sh
# offline tests
python3 test_bot.py

# dry run (prints intended orders, places nothing)
CT_API_KEY=your-key RACE_COMMIT8=abcd1234 python3 bot.py

# live paper trading
LIVE=1 CT_API_KEY=your-key RACE_COMMIT8=abcd1234 python3 bot.py
```

API keys are read from environment variables only and are never
committed to this repository.

## License

MIT — see [LICENSE](LICENSE).
