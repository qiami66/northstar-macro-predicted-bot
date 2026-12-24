"""Offline self-tests for bot.py / bind.py with a mock predicted.gg API.

Run: python3 test_bot.py   (no network, no keys)
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile

import bind
import bot as botmod

PRICES = {"SPY": 600.0, "AAPL": 250.0, "NVDA": 180.0}


class MockAPI:
    def __init__(self, equity: float = 100_000.0):
        self.equity = equity
        self.positions: dict[str, float] = {}
        self.orders: list[dict] = []

    def __call__(self, base_url, api_key, path, payload=None):
        if path == "/v1/account":
            return {"equity": str(self.equity)}
        if path == "/v1/positions":
            return {"items": [{"symbol": s, "qty": str(q),
                               "mark_price": str(PRICES[s])}
                              for s, q in self.positions.items() if q]}
        if path == "/v1/orders":
            self.orders.append(payload)
            qty = (float(payload["notional"]) / PRICES[payload["symbol"]]
                   if payload["side"] == "buy" else -float(payload["qty"]))
            self.positions[payload["symbol"]] = \
                self.positions.get(payload["symbol"], 0.0) + qty
            return {"order": {"status": "filled"}, "receipt": {"order_id": "ord_x"}}
        raise AssertionError(path)


def make_bot(api: MockAPI, state: Path, live: bool = True) -> botmod.Bot:
    b = botmod.Bot(base_url="https://mock", api_key="test-key", commit8="abcd1234",
                   live=live, ramp_ticks=8, state_path=state,
                   fetch=api, price_fn=lambda s: PRICES[s])
    b.load_state()
    return b


def main() -> None:
    # bind nonce format + determinism
    n1 = bind.compute_bind_nonce("predicted-stocks-week-01", "acct-1", "agt_x")
    n2 = bind.compute_bind_nonce("predicted-stocks-week-01", "acct-1", "agt_x")
    assert n1 == n2 and re.match(r"^mf1:[a-z2-7]{40}$", n1), n1

    with tempfile.TemporaryDirectory() as td:
        state = Path(td) / "state.json"
        api = MockAPI()
        b = make_bot(api, state)

        # ramp: first ticks buy in tranches, all tagged mf1.<commit8>.<n>
        placed = []
        for _ in range(8):
            placed += b.run_step()
        assert len(placed) >= 10, f"expected >=10 fills for the gate, got {len(placed)}"
        tags = [o["client_order_id"] for o in placed]
        assert all(re.match(r"^mf1\.abcd1234\.\d+$", t) for t in tags), tags
        assert all(o["asset_class"] == "stock" and o["side"] == "buy" for o in placed)

        # book converges near targets, gross <= 40% of equity
        gross = sum(q * PRICES[s] for s, q in api.positions.items())
        assert 0.30 * api.equity < gross <= 0.41 * api.equity, gross

        # counter persists across restart
        b2 = make_bot(api, state)
        assert b2.seq == b.seq and b2.start_equity == 100_000.0

        # drawdown guard: -6% equity -> targets 0 -> sells everything
        api.equity = 94_000.0
        sells = b2.run_step()
        assert sells and all(o["side"] == "sell" for o in sells), sells

        # dry run places nothing
        api2 = MockAPI()
        dry = make_bot(api2, Path(td) / "dry.json", live=False)
        would = dry.run_step()
        assert would and api2.orders == []

    # market hours guard (2026-12-28 is a Monday; 2026-12-26 a Saturday)
    from datetime import datetime
    assert botmod.market_open(datetime(2026, 12, 28, 10, 0, tzinfo=botmod.ET))
    assert not botmod.market_open(datetime(2026, 12, 26, 10, 0, tzinfo=botmod.ET))
    assert not botmod.market_open(datetime(2026, 12, 28, 20, 0, tzinfo=botmod.ET))

    print("all self-tests passed")


if __name__ == "__main__":
    main()
