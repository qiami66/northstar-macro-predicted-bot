"""Offline self-tests for bot.py and bind.py. No network, no keys.

Run: python3 test_bot.py

A mock predicted.gg API fills every market order instantly at fixed
prices, so the tests can drive the bot through its entry ramp, steady
state, restart, and drawdown guard, and check the race gates that
matter: order tags, fill count, target exposure, and no churn.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import tempfile

import bind
import bot as bot_module

FIXED_PRICES = {"SPY": 600.0, "AAPL": 250.0, "NVDA": 180.0}
TAG_PATTERN = re.compile(r"^mf1\.abcd1234\.\d+$")


class MockExchange:
    """Minimal predicted.gg stand-in: instant fills at fixed prices."""

    def __init__(self, equity: float = 100_000.0) -> None:
        self.equity = equity
        self.positions: dict[str, float] = {}
        self.received: list[dict] = []

    def __call__(self, base_url, api_key, path, payload=None):
        if path == "/v1/account":
            return {"equity": str(self.equity)}
        if path == "/v1/positions":
            return {"items": [
                {"symbol": symbol, "qty": str(qty),
                 "mark_price": str(FIXED_PRICES[symbol])}
                for symbol, qty in self.positions.items() if qty
            ]}
        if path == "/v1/orders":
            self.received.append(payload)
            price = FIXED_PRICES[payload["symbol"]]
            if payload["side"] == "buy":
                delta_qty = float(payload["notional"]) / price
            else:
                delta_qty = -float(payload["qty"])
            symbol = payload["symbol"]
            self.positions[symbol] = self.positions.get(symbol, 0.0) + delta_qty
            return {"order": {"status": "filled"},
                    "receipt": {"order_id": "ord_mock"}}
        raise AssertionError(f"unexpected path {path}")

    def gross_exposure(self) -> float:
        return sum(qty * FIXED_PRICES[symbol]
                   for symbol, qty in self.positions.items())


def make_bot(exchange: MockExchange, state_path: Path,
             live: bool = True) -> bot_module.Bot:
    instance = bot_module.Bot(
        base_url="https://mock.invalid",
        api_key="test-key",
        commit8="abcd1234",
        live=live,
        ramp_ticks=8,
        state_path=state_path,
        fetch=exchange,
        price_fn=lambda symbol: FIXED_PRICES[symbol],
    )
    instance.load_state()
    return instance


def check_bind_nonce() -> None:
    first = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agt_x")
    second = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agt_x")
    assert first == second, "nonce must be deterministic"
    assert re.match(r"^mf1:[a-z2-7]{40}$", first), first
    other = bind.bind_nonce("predicted-stocks-week-01", "acct-2", "agt_x")
    assert other != first, "nonce must depend on the account id"
    order = bind.bind_order(first)
    assert order["client_order_id"] == first
    assert order["limit_price"] == "1" and order["time_in_force"] == "gtc"


def check_entry_ramp_and_gates(state_dir: Path) -> tuple[MockExchange, bot_module.Bot]:
    exchange = MockExchange()
    instance = make_bot(exchange, state_dir / "state.json")
    placed: list[dict] = []
    for _ in range(8):
        placed += instance.run_step()

    # Race gate: at least ten fills inside the window.
    assert len(placed) >= 10, f"expected >=10 fills, got {len(placed)}"
    # Race gate: every order tagged mf1.<commit8>.<n>, counter monotonic.
    tags = [order["client_order_id"] for order in placed]
    assert all(TAG_PATTERN.match(tag) for tag in tags), tags
    counters = [int(tag.rsplit(".", 1)[1]) for tag in tags]
    assert counters == list(range(1, len(tags) + 1)), counters
    # Only stock buys while ramping in.
    assert all(o["asset_class"] == "stock" and o["side"] == "buy"
               for o in placed)
    # Book converges near the 40% gross target, never above it.
    gross = exchange.gross_exposure()
    assert 0.30 * exchange.equity < gross <= 0.41 * exchange.equity, gross
    # Steady state: at target, the rebalance band stops churn.
    assert instance.run_step() == [], "steady state must not churn"
    return exchange, instance


def check_restart_and_drawdown(state_dir: Path,
                               exchange: MockExchange,
                               instance: bot_module.Bot) -> None:
    resumed = make_bot(exchange, state_dir / "state.json")
    assert resumed.seq == instance.seq, "order counter must survive restart"
    assert resumed.start_equity == 100_000.0

    exchange.equity = 94_000.0  # -6%: past the 5% flatten guard
    sells = resumed.run_step()
    assert sells and all(o["side"] == "sell" for o in sells), sells


def check_dry_run(state_dir: Path) -> None:
    exchange = MockExchange()
    instance = make_bot(exchange, state_dir / "dry.json", live=False)
    would_place = instance.run_step()
    assert would_place, "dry run should still compute orders"
    assert exchange.received == [], "dry run must place nothing"


def check_trend_filter_and_buy_cap(state_dir: Path) -> None:
    # Falling prices: once warmed up, price below its average means the
    # target weight collapses to zero instead of averaging down.
    exchange = MockExchange()
    instance = make_bot(exchange, state_dir / "trend.json")
    falling = iter([100.0, 99.0, 98.0, 97.0, 96.0, 95.0, 94.0])
    weights = [instance.target_weight("SPY", price) for price in falling]
    assert weights[-1] == 0.0, weights

    # A single buy never exceeds the per-tick cap, however large the gap.
    capped = instance.build_order("SPY", 50_000.0, 0.0, 600.0, 100_000.0)
    assert capped is not None
    assert float(capped["notional"]) <= 100_000.0 * bot_module.MAX_TICK_BUY_FRACTION


def check_session_window() -> None:
    # 2026-12-28 is a Monday, 2026-12-26 a Saturday.
    monday_open = datetime(2026, 12, 28, 10, 0, tzinfo=bot_module.NEW_YORK)
    saturday = datetime(2026, 12, 26, 10, 0, tzinfo=bot_module.NEW_YORK)
    monday_evening = datetime(2026, 12, 28, 20, 0, tzinfo=bot_module.NEW_YORK)
    assert bot_module.session_open(monday_open)
    assert not bot_module.session_open(saturday)
    assert not bot_module.session_open(monday_evening)


def main() -> None:
    check_bind_nonce()
    with tempfile.TemporaryDirectory() as tmp:
        state_dir = Path(tmp)
        exchange, instance = check_entry_ramp_and_gates(state_dir)
        check_restart_and_drawdown(state_dir, exchange, instance)
        check_dry_run(state_dir)
        check_trend_filter_and_buy_cap(state_dir)
    check_session_window()
    print("all self-tests passed")


if __name__ == "__main__":
    main()
