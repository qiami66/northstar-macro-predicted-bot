"""Bind a predicted.gg agent to a make.fun entry, by signed receipt.

The race needs proof that the paper-trading agent in the entry really
belongs to the entrant. The proof is a resting order whose client order
id is a deterministic nonce derived from the competition slug, the
make.fun account id, and the predicted.gg agent id. Anyone can recompute
the nonce; only the agent's owner could have placed an order carrying
it, and predicted.gg signs the receipt.

The bind order is a BTC-USD limit buy at $1 for 0.0001 BTC, good-till-
cancelled: far below any real touch, so it rests forever and never
fills. That keeps out-of-class fills at zero (only stock fills count in
this race). It does count as one accepted order without the race tag
format, so the bot must place at least four tagged race orders to clear
the >=80% tagged gate; in practice it places far more.

On success this writes PREDICTED.json at the repository root holding
{handle, order, receipt}. The sandbox entrypoint (main.py) copies that
file to the grader. Run this once, before submitting; re-running would
place a second bind order.

Environment (the API key is never committed):
  CT_API_KEY          predicted.gg agent API key (required, unless DRY_RUN)
  MAKEFUN_ACCOUNT_ID  make.fun account id the entry goes under (required)
  PREDICTED_AGENT_ID  predicted.gg agent_id, agt_... (required)
  PREDICTED_HANDLE    predicted.gg agent handle (required)
  COMPETITION_SLUG    default predicted-stocks-week-01
  PREDICTED_API_URL   API base (default https://api.predicted.gg)
  PREDICTED_OUT       output path (default ./PREDICTED.json)
  DRY_RUN=1           print the nonce and order, place nothing
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

NONCE_PATTERN = re.compile(r"^mf1:[a-z2-7]{40}$")
DEFAULT_SLUG = "predicted-stocks-week-01"
DEFAULT_API_BASE = "https://api.predicted.gg"


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """Deterministic bind nonce: mf1: plus 40 base32 chars of a SHA-256."""
    preimage = "\n".join([
        "makefun predicted bind v1",
        slug,
        makefun_account_id,
        agent_id,
    ])
    digest = hashlib.sha256(preimage.encode()).digest()
    encoded = base64.b32encode(digest).decode().lower().rstrip("=")
    nonce = "mf1:" + encoded[:40]
    if not NONCE_PATTERN.match(nonce):
        raise ValueError(f"computed nonce has unexpected shape: {nonce}")
    return nonce


# Backwards-compatible alias: earlier tooling imported this name.
compute_bind_nonce = bind_nonce


def bind_order(nonce: str) -> dict[str, Any]:
    """The never-filling resting order that carries the nonce."""
    return {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }


def post_order(base_url: str, api_key: str,
               order: dict[str, Any]) -> dict[str, Any]:
    request = Request(
        f"{base_url.rstrip('/')}/v1/orders",
        data=json.dumps(order).encode(),
        method="POST",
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
        raise RuntimeError(f"HTTP {err.code} /v1/orders: {detail[:400]}") from err


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is required")
    return value


def main() -> int:
    slug = os.environ.get("COMPETITION_SLUG", DEFAULT_SLUG).strip()
    account_id = required_env("MAKEFUN_ACCOUNT_ID")
    agent_id = required_env("PREDICTED_AGENT_ID")
    handle = required_env("PREDICTED_HANDLE")
    nonce = bind_nonce(slug, account_id, agent_id)
    order = bind_order(nonce)

    if os.environ.get("DRY_RUN", "") == "1":
        print(json.dumps({"nonce": nonce, "order": order}, indent=2))
        return 0

    api_key = required_env("CT_API_KEY")
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or DEFAULT_API_BASE)
    out_path = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json"))
    if out_path.exists() and os.environ.get("FORCE", "") != "1":
        # A receipt already on disk means this agent is already bound;
        # placing another bind order would only add an untagged order.
        raise SystemExit(
            f"{out_path} already exists; agent looks bound already. "
            "Set FORCE=1 only if you really mean to bind again.")

    reply = post_order(base_url, api_key, order)
    placed, receipt = reply.get("order"), reply.get("receipt")
    if not isinstance(placed, dict) or not isinstance(receipt, dict):
        raise SystemExit(f"unexpected /v1/orders response: {str(reply)[:300]}")
    if receipt.get("client_order_id") != nonce:
        raise SystemExit("receipt client_order_id does not match the nonce; "
                         "not writing PREDICTED.json")
    document = {"handle": handle, "order": placed, "receipt": receipt}
    out_path.write_text(json.dumps(document, indent=2) + "\n")
    print(f"wrote {out_path} handle=@{handle} nonce={nonce} "
          f"order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
