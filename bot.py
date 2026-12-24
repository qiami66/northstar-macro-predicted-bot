"""Live paper-trading bot for predicted-stocks-week-01 (stdlib only).

Runs on our own machine against https://api.predicted.gg during NYSE hours.
Scoring is MPPM(gamma=10) over daily splits: variance is penalised hard
(~5*sigma^2), liquidation scores -100, and a paid place needs MPPM > 0.
So this bot aims for a small, steady positive drift, not direction bets:

- Fixed diversified target weights (gross ~40% of equity, rest cash):
  SPY 20%, AAPL 12%, NVDA 8%. No leverage, no shorts.
- Trend filter: a symbol is only held while its price is at/above the SMA of
  prices observed this run (warm-up: half target). Below trend -> target 0.
- Rebalance band: only trade when a position is >0.4% of equity away from
  target, minimum ticket $20, to keep turnover (and fees/slippage) low.
- Drawdown guard: equity down >3% from the run's starting equity halves all
  targets; down >5% goes flat for the rest of the run.
- Entry tranching: targets ramp in over the first RAMP_TICKS ticks so the
  book is built from several fills (the race needs >=10 window fills) and a
  single bad print cannot fill the whole book.
- Every order is tagged client_order_id "mf1.<commit8>.<n>" with a counter
  persisted across restarts (state file), satisfying the >=80% tagged gate.
- Only trades Mon-Fri 09:35-15:55 America/New_York.

predicted.gg serves no quotes, so prices come from Stooq's free CSV endpoint
(no key), falling back to REFERENCE_PRICES if set.

Safety: orders are only placed when LIVE=1. Without it the bot prints the
orders it would place (dry run).

Required env (never commit keys):
  CT_API_KEY     predicted.gg agent API key
  RACE_COMMIT8   first 8 hex chars of the submitted commit SHA
Optional env:
  PREDICTED_API_URL / CT_API_URL   API base (default https://api.predicted.gg)
  POLL_INTERVAL_SEC                tick interval (default 300)
  RAMP_TICKS                       entry ramp length in ticks (default 8)
  REFERENCE_PRICES                 "SPY=600,AAPL=250" price fallback/override
  STATE_FILE                       counter/equity state path
  ONCE=1                           one tick then exit
  LIVE=1                           actually place orders (default dry run)
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")
TARGET_WEIGHTS = {"SPY": 0.20, "AAPL": 0.12, "NVDA": 0.08}
REBALANCE_BAND = 0.004          # fraction of equity
MIN_TICKET_USD = 20.0
DD_HALVE = 0.03
DD_FLAT = 0.05
ET = ZoneInfo("America/New_York")


def api_json(base_url: str, api_key: str, path: str,
             payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=data, method="GET" if payload is None else "POST",
                  headers={"Accept": "application/json",
                           "Content-Type": "application/json",
                           "Authorization": f"Bearer {api_key}"})
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def stooq_price(symbol: str) -> float | None:
    """Last price from Stooq free CSV (delayed; fine for a slow rebalance)."""
    url = f"https://stooq.com/q/l/?s={symbol.lower()}.us&f=sd2t2ohlcv&h&e=csv"
    try:
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as resp:
            lines = resp.read().decode(errors="replace").strip().splitlines()
        if len(lines) < 2:
            return None
        close = float(lines[1].split(",")[6])
        return close if math.isfinite(close) and close > 0 else None
    except (URLError, ValueError, IndexError):
        return None


def parse_reference_prices() -> dict[str, float]:
    out: dict[str, float] = {}
    for pair in os.environ.get("REFERENCE_PRICES", "").split(","):
        if "=" in pair:
            sym, val = pair.split("=", 1)
            try:
                num = float(val)
            except ValueError:
                continue
            if sym.strip() and math.isfinite(num) and num > 0:
                out[sym.strip().upper()] = num
    return out


def market_open(now_et: datetime) -> bool:
    if now_et.weekday() >= 5:
        return False
    return dtime(9, 35) <= now_et.time() <= dtime(15, 55)


@dataclass
class Bot:
    base_url: str
    api_key: str
    commit8: str
    live: bool = False
    ramp_ticks: int = 8
    reference_prices: dict[str, float] = field(default_factory=dict)
    state_path: Path = Path("bot-state.json")
    # injectable for tests
    fetch: Callable[..., dict[str, Any]] = api_json
    price_fn: Callable[[str], float | None] = stooq_price
    seq: int = 0
    tick: int = 0
    start_equity: float | None = None
    history: dict[str, deque[float]] = field(default_factory=dict)

    def load_state(self) -> None:
        try:
            s = json.loads(self.state_path.read_text())
            self.seq = int(s.get("seq", 0))
            self.tick = int(s.get("tick", 0))
            se = s.get("start_equity")
            self.start_equity = float(se) if se else None
        except (OSError, ValueError):
            pass

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seq": self.seq, "tick": self.tick,
                                    "start_equity": self.start_equity}))
        tmp.replace(self.state_path)

    def price(self, symbol: str, mark: float | None) -> float | None:
        if symbol in self.reference_prices:
            return self.reference_prices[symbol]
        p = self.price_fn(symbol)
        if p:
            return p
        return mark if mark and mark > 0 else None

    def target_weight(self, symbol: str, price: float) -> float:
        base = TARGET_WEIGHTS[symbol]
        buf = self.history.setdefault(symbol, deque(maxlen=48))
        buf.append(price)
        if len(buf) < 6:
            trend_factor = 0.5                      # warm-up: half size
        else:
            sma = sum(buf) / len(buf)
            trend_factor = 1.0 if price >= sma else 0.0
        ramp = min(1.0, (self.tick + 1) / max(1, self.ramp_ticks))
        return base * trend_factor * ramp

    def run_step(self) -> list[dict[str, Any]]:
        """One tick. Returns the orders placed (or would-be orders, dry run)."""
        account = self.fetch(self.base_url, self.api_key, "/v1/account")
        equity = float(account.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError("account equity unavailable or non-positive")
        if self.start_equity is None:
            self.start_equity = equity
        dd = 1.0 - equity / self.start_equity
        risk_factor = 0.0 if dd > DD_FLAT else 0.5 if dd > DD_HALVE else 1.0

        pos_doc = self.fetch(self.base_url, self.api_key, "/v1/positions")
        positions: dict[str, tuple[float, float | None]] = {}
        for item in pos_doc.get("items", []):
            mark = item.get("mark_price")
            positions[str(item["symbol"]).upper()] = (
                float(item.get("qty") or 0.0),
                float(mark) if mark is not None else None)

        orders: list[dict[str, Any]] = []
        for symbol in TARGET_WEIGHTS:
            qty, mark = positions.get(symbol, (0.0, None))
            price = self.price(symbol, mark)
            if price is None:
                print(f"no price for {symbol}; skipping", file=sys.stderr)
                continue
            target_usd = equity * self.target_weight(symbol, price) * risk_factor
            delta = target_usd - qty * price
            if abs(delta) < max(MIN_TICKET_USD, equity * REBALANCE_BAND):
                continue
            self.seq += 1
            tag = f"mf1.{self.commit8}.{self.seq}"
            if delta > 0:
                order: dict[str, Any] = {
                    "client_order_id": tag, "symbol": symbol,
                    "asset_class": "stock", "side": "buy", "type": "market",
                    "notional": f"{delta:.2f}", "time_in_force": "day"}
            else:
                sell_qty = min(qty, abs(delta) / price)
                if sell_qty <= 0:
                    continue
                order = {
                    "client_order_id": tag, "symbol": symbol,
                    "asset_class": "stock", "side": "sell", "type": "market",
                    "qty": f"{sell_qty:.6f}", "time_in_force": "day"}
            if self.live:
                resp = self.fetch(self.base_url, self.api_key, "/v1/orders", order)
                status = (resp.get("order") or {}).get("status", "accepted")
                print(f"{tag} {order['side']} {symbol} -> {status}")
            else:
                print(f"[dry-run] {tag} {order['side']} {symbol} "
                      f"{order.get('notional') or order.get('qty')}")
            orders.append(order)

        self.tick += 1
        self.save_state()
        return orders


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if not COMMIT8_RE.match(commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    bot = Bot(
        base_url=(os.environ.get("PREDICTED_API_URL", "").strip()
                  or os.environ.get("CT_API_URL", "").strip()
                  or "https://api.predicted.gg"),
        api_key=api_key,
        commit8=commit8,
        live=os.environ.get("LIVE", "") == "1",
        ramp_ticks=max(1, int(os.environ.get("RAMP_TICKS", "8"))),
        reference_prices=parse_reference_prices(),
        state_path=Path(os.environ.get("STATE_FILE", "bot-state.json")),
    )
    bot.load_state()
    poll = max(30, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    print(f"bot starting live={bot.live} commit8={commit8} seq={bot.seq}")
    while True:
        now_et = datetime.now(ET)
        if market_open(now_et):
            try:
                bot.run_step()
            except Exception as exc:  # keep the loop alive across API hiccups
                print(f"tick error: {exc}", file=sys.stderr)
        else:
            print(f"market closed ({now_et:%Y-%m-%d %H:%M %Z}); waiting")
        if os.environ.get("ONCE", "") == "1":
            break
        time.sleep(poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
