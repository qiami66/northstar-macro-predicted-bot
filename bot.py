"""Northstar Macro: a low-volatility paper-trading bot for predicted.gg.

Entry for the make.fun bounty predicted-stocks-week-01. Scoring is the
annualized MPPM with gamma=10, which punishes variance roughly five times
as hard as it rewards drift, and only a score above zero (beating idle
cash) can take a paid place. So this bot does not bet on direction. It
holds a small, diversified, trend-filtered book and otherwise sits in
cash:

* Target weights SPY 20% / AAPL 12% / NVDA 8% of equity (~40% gross,
  no leverage, no shorts), the rest stays in cash.
* A symbol is only held while its price is at or above the simple moving
  average of prices observed since startup; below trend its target is 0.
  During warm-up (fewer than six observations) it runs at half size.
* Positions are built in eight slices, one per tick, so the book comes
  from many fills and no single print can fill the whole position.
* A 0.4%-of-equity rebalance band and a $20 minimum ticket keep turnover
  (and therefore fees and slippage) low once the book is built.
* Drawdown guard: equity 3% below the starting equity halves every
  target; 5% below flattens the book for the rest of the run.
* Orders only go out Mon-Fri 09:35-15:55 America/New_York.
* Every race order carries client_order_id "mf1.<commit8>.<n>" with a
  counter persisted in a state file, so tags stay unique and monotonic
  across restarts (the race requires >=80% tagged orders, >=10 fills).

predicted.gg serves no quotes, so reference prices come from Stooq's
free CSV endpoint; REFERENCE_PRICES can pin or override them.

Safety: nothing is placed unless LIVE=1. Without it the bot prints the
orders it would place. The API key is read from CT_API_KEY only and is
never written to disk or committed.

Environment:
  CT_API_KEY        predicted.gg agent API key (required)
  RACE_COMMIT8      first 8 hex chars of the submitted commit (required)
  LIVE=1            place orders instead of dry-running
  PREDICTED_API_URL API base (default https://api.predicted.gg)
  POLL_INTERVAL_SEC seconds between ticks (default 300, minimum 30)
  RAMP_TICKS        entry slices (default 8)
  REFERENCE_PRICES  e.g. "SPY=600,AAPL=250" price override
  STATE_FILE        counter/equity state path (default bot-state.json)
  ONCE=1            run a single tick, then exit
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time as clock_time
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

TARGET_WEIGHTS: dict[str, float] = {"SPY": 0.20, "AAPL": 0.12, "NVDA": 0.08}
REBALANCE_BAND = 0.004        # fraction of equity; smaller gaps are ignored
MIN_TICKET_USD = 20.0
DRAWDOWN_HALVE = 0.03
DRAWDOWN_FLAT = 0.05
WARMUP_OBSERVATIONS = 6
HISTORY_LENGTH = 48
MAX_TICK_BUY_FRACTION = 0.10  # never buy more than 10% of equity in one tick
COMMIT8_PATTERN = re.compile(r"^[0-9a-f]{8}$")
NEW_YORK = ZoneInfo("America/New_York")
SESSION_OPEN = clock_time(9, 35)
SESSION_CLOSE = clock_time(15, 55)


def call_api(base_url: str, api_key: str, path: str,
             payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """One JSON request to predicted.gg; GET when payload is None."""
    request = Request(
        f"{base_url.rstrip('/')}{path}",
        data=None if payload is None else json.dumps(payload).encode(),
        method="GET" if payload is None else "POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode())
    except HTTPError as err:
        detail = err.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {err.code} {path}: {detail[:400]}") from err


def stooq_last_price(symbol: str) -> float | None:
    """Delayed last price from Stooq's free CSV quotes (no key needed)."""
    url = f"https://stooq.com/q/l/?s={symbol.lower()}.us&f=sd2t2ohlcv&h&e=csv"
    try:
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}),
                     timeout=15) as response:
            rows = response.read().decode(errors="replace").strip().splitlines()
        if len(rows) < 2:
            return None
        close = float(rows[1].split(",")[6])
    except (URLError, ValueError, IndexError):
        return None
    return close if math.isfinite(close) and close > 0 else None


def pinned_prices() -> dict[str, float]:
    """Parse REFERENCE_PRICES="SPY=600,AAPL=250" into {symbol: price}."""
    prices: dict[str, float] = {}
    for pair in os.environ.get("REFERENCE_PRICES", "").split(","):
        symbol, sep, value = pair.partition("=")
        if not sep:
            continue
        try:
            number = float(value)
        except ValueError:
            continue
        if symbol.strip() and math.isfinite(number) and number > 0:
            prices[symbol.strip().upper()] = number
    return prices


def session_open(moment_et: datetime) -> bool:
    """True inside the bot's weekday trading window (New York time)."""
    if moment_et.weekday() >= 5:
        return False
    return SESSION_OPEN <= moment_et.time() <= SESSION_CLOSE


@dataclass
class Bot:
    base_url: str
    api_key: str
    commit8: str
    live: bool = False
    ramp_ticks: int = 8
    reference_prices: dict[str, float] = field(default_factory=dict)
    state_path: Path = Path("bot-state.json")
    # Injectable seams so the offline tests can drive the bot with a mock.
    fetch: Callable[..., dict[str, Any]] = call_api
    price_fn: Callable[[str], float | None] = stooq_last_price

    seq: int = 0                       # last race-order counter used
    tick: int = 0                      # ticks completed (drives the ramp)
    start_equity: float | None = None  # equity at first sight (drawdown base)
    history: dict[str, deque[float]] = field(default_factory=dict)

    # -- persistent state -------------------------------------------------
    def load_state(self) -> None:
        try:
            saved = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return
        self.seq = int(saved.get("seq", 0))
        self.tick = int(saved.get("tick", 0))
        equity = saved.get("start_equity")
        self.start_equity = float(equity) if equity else None

    def save_state(self) -> None:
        staging = self.state_path.with_suffix(".tmp")
        staging.write_text(json.dumps({
            "seq": self.seq,
            "tick": self.tick,
            "start_equity": self.start_equity,
        }))
        staging.replace(self.state_path)

    # -- pricing and targets ----------------------------------------------
    def price_for(self, symbol: str, mark: float | None) -> float | None:
        if symbol in self.reference_prices:
            return self.reference_prices[symbol]
        quoted = self.price_fn(symbol)
        if quoted:
            return quoted
        return mark if mark and mark > 0 else None

    def target_weight(self, symbol: str, price: float) -> float:
        """Trend-filtered, ramped target weight for one symbol."""
        seen = self.history.setdefault(symbol, deque(maxlen=HISTORY_LENGTH))
        seen.append(price)
        if len(seen) < WARMUP_OBSERVATIONS:
            trend_factor = 0.5
        else:
            average = sum(seen) / len(seen)
            trend_factor = 1.0 if price >= average else 0.0
        ramp = min(1.0, (self.tick + 1) / max(1, self.ramp_ticks))
        return TARGET_WEIGHTS[symbol] * trend_factor * ramp

    def risk_factor(self, equity: float) -> float:
        """Drawdown guard multiplier: 1, 0.5, or 0 (flat)."""
        if self.start_equity is None:
            self.start_equity = equity
        drawdown = 1.0 - equity / self.start_equity
        if drawdown > DRAWDOWN_FLAT:
            return 0.0
        if drawdown > DRAWDOWN_HALVE:
            return 0.5
        return 1.0

    # -- one tick -----------------------------------------------------------
    def run_step(self) -> list[dict[str, Any]]:
        """Rebalance once; returns the orders placed (or dry-run orders)."""
        account = self.fetch(self.base_url, self.api_key, "/v1/account")
        equity = float(account.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError("account equity unavailable or non-positive")
        guard = self.risk_factor(equity)

        book = self.fetch(self.base_url, self.api_key, "/v1/positions")
        held: dict[str, tuple[float, float | None]] = {}
        for item in book.get("items", []):
            mark = item.get("mark_price")
            held[str(item["symbol"]).upper()] = (
                float(item.get("qty") or 0.0),
                float(mark) if mark is not None else None,
            )

        placed: list[dict[str, Any]] = []
        for symbol in TARGET_WEIGHTS:
            qty, mark = held.get(symbol, (0.0, None))
            price = self.price_for(symbol, mark)
            if price is None:
                print(f"no price for {symbol}; skipping", file=sys.stderr)
                continue
            target_usd = equity * self.target_weight(symbol, price) * guard
            delta_usd = target_usd - qty * price
            if abs(delta_usd) < max(MIN_TICKET_USD, equity * REBALANCE_BAND):
                continue
            order = self.build_order(symbol, delta_usd, qty, price, equity)
            if order is None:
                continue
            self.dispatch(order)
            placed.append(order)

        self.tick += 1
        self.save_state()
        return placed

    def build_order(self, symbol: str, delta_usd: float, qty: float,
                    price: float, equity: float) -> dict[str, Any] | None:
        self.seq += 1
        tag = f"mf1.{self.commit8}.{self.seq}"
        if delta_usd > 0:
            # Cap each buy so one stale equity or price read cannot put
            # an outsized slice on in a single tick; the next tick tops up.
            delta_usd = min(delta_usd, equity * MAX_TICK_BUY_FRACTION)
            return {
                "client_order_id": tag,
                "symbol": symbol,
                "asset_class": "stock",
                "side": "buy",
                "type": "market",
                "notional": f"{delta_usd:.2f}",
                "time_in_force": "day",
            }
        sell_qty = min(qty, abs(delta_usd) / price)
        if sell_qty <= 0:
            self.seq -= 1
            return None
        return {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "stock",
            "side": "sell",
            "type": "market",
            "qty": f"{sell_qty:.6f}",
            "time_in_force": "day",
        }

    def dispatch(self, order: dict[str, Any]) -> None:
        tag = order["client_order_id"]
        if not self.live:
            size = order.get("notional") or order.get("qty")
            print(f"[dry-run] {tag} {order['side']} {order['symbol']} {size}")
            return
        reply = self.fetch(self.base_url, self.api_key, "/v1/orders", order)
        status = (reply.get("order") or {}).get("status", "accepted")
        print(f"{tag} {order['side']} {order['symbol']} -> {status}")


def build_from_env() -> Bot | None:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return None
    if not COMMIT8_PATTERN.match(commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit",
              file=sys.stderr)
        return None
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or "https://api.predicted.gg")
    return Bot(
        base_url=base_url,
        api_key=api_key,
        commit8=commit8,
        live=os.environ.get("LIVE", "") == "1",
        ramp_ticks=max(1, int(os.environ.get("RAMP_TICKS", "8"))),
        reference_prices=pinned_prices(),
        state_path=Path(os.environ.get("STATE_FILE", "bot-state.json")),
    )


def main() -> int:
    bot = build_from_env()
    if bot is None:
        return 2
    bot.load_state()
    poll_seconds = max(30, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    print(f"bot starting live={bot.live} commit8={bot.commit8} seq={bot.seq}")
    while True:
        now_et = datetime.now(NEW_YORK)
        if session_open(now_et):
            try:
                bot.run_step()
            except Exception as err:  # keep the loop alive across API hiccups
                print(f"tick error: {err}", file=sys.stderr)
        else:
            print(f"market closed ({now_et:%Y-%m-%d %H:%M %Z}); waiting")
        if os.environ.get("ONCE", "") == "1":
            break
        time.sleep(poll_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
