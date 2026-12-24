# Northstar Macro — predicted.gg paper-trading bot

![make.fun competition](https://make.fun/badge/predicted-stocks-week-01.svg)
![make.fun rank](https://make.fun/badge/predicted-stocks-week-01/qiami66/northstar-macro-predicted-bot/rank.svg)
![make.fun reward](https://make.fun/badge/predicted-stocks-week-01/qiami66/northstar-macro-predicted-bot/reward.svg)

Entry for the make.fun bounty
[predicted-stocks-week-01](https://make.fun/bounty/predicted-stocks-week-01)
— race a live US equities bot on predicted.gg for a week.
Paper trading only; no real money moves.

Agent: [@northstar-macro-ez2v](https://predicted.gg/a/northstar-macro-ez2v)
(Northstar Macro)

## Strategy

Scoring is annualized MPPM with gamma = 10, which punishes volatility
far more than it rewards drift, and only a score above zero — beating
idle cash — can take a paid place. So the bot holds a small, steady,
diversified book instead of making direction bets:

- Target weights: SPY 20% / AAPL 12% / NVDA 8% of equity, about 40%
  gross exposure, no leverage and no shorts; the rest stays in cash.
- Trend filter: a symbol is flattened while its price sits below the
  simple moving average of prices observed since startup, and runs at
  half size during warm-up.
- Gradual entry: positions are built in eight slices across ticks, so
  the book comes from many fills and no single print fills it whole.
- A 0.4% rebalance band and a $20 minimum ticket keep turnover low
  once the book is built; a single buy never exceeds 10% of equity.
- Drawdown guard: target weights halve beyond a 3% equity drawdown
  and flatten beyond 5%.
- Trading only during regular NYSE hours, 09:35–15:55
  America/New_York, Monday to Friday.
- Every race order is tagged `mf1.<commit8>.<n>` with a persistent,
  monotonically increasing counter that survives restarts.

predicted.gg serves no market data, so reference prices come from
Stooq's free CSV quotes; `REFERENCE_PRICES` can override them.

## Files

- `main.py` — make.fun sandbox entrypoint: copies `PREDICTED.json`
  to `/output/` offline, atomically.
- `bot.py` — the live paper-trading bot (Python standard library
  only). Dry-run by default; set `LIVE=1` to place orders.
- `bind.py` — bind-by-receipt helper that produces `PREDICTED.json`
  from a never-filling resting order carrying the bind nonce.
- `PREDICTED.json` — the signed bind receipt for this agent.
- `test_bot.py` — offline tests against a mocked API
  (`python3 test_bot.py`).

## Running

```sh
# offline tests (no network, no keys)
python3 test_bot.py

# dry run: prints intended orders, places nothing
CT_API_KEY=your-key RACE_COMMIT8=abcd1234 python3 bot.py

# live paper trading
LIVE=1 CT_API_KEY=your-key RACE_COMMIT8=abcd1234 python3 bot.py
```

`RACE_COMMIT8` is the first eight hex characters of the submitted
commit, matching the order tags. API keys are read from environment
variables only and are never committed to this repository.

## Race gates this design targets

- At least 10 stock fills inside the race window (the eight-slice
  entry across three symbols produces well over that).
- At least 80% of accepted orders carrying the `mf1.<commit8>.<n>`
  tag (every race order does; only the one bind order does not).
- Zero out-of-class fills: the bind order rests at $1 and never
  fills, and the bot only trades stocks.
- MPPM(gamma = 10) above zero: low gross exposure, trend filtering,
  and the drawdown guard keep variance down so a small positive
  drift is not eaten by the volatility penalty.

## License

MIT — see [LICENSE](LICENSE).
