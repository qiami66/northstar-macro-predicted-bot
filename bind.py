"""Bind-by-receipt for predicted-stocks-week-01 (stdlib only).

Computes the deterministic bind nonce and places one far-below-touch resting
BTC-USD limit buy carrying it, then writes PREDICTED.json {handle, order,
receipt} at the repository root. The order never fills (limit $1), so
out_of_class_fills stays 0; it does count as one accepted (untagged-format)
order, so the bot must place >=4 tagged race orders to clear the 80% gate.

Required env (never commit keys):
  CT_API_KEY           predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID   make.fun account id (uuid) the entry goes under
  PREDICTED_AGENT_ID   predicted.gg agent_id (agt_...)
  PREDICTED_HANDLE     predicted.gg agent handle
Optional env:
  PREDICTED_API_URL / CT_API_URL   API base (default https://api.predicted.gg)
  COMPETITION_SLUG                 default predicted-stocks-week-01
  PREDICTED_OUT                    output path (default ./PREDICTED.json)
  DRY_RUN=1                        print the nonce/order, place nothing
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")


def compute_bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    b32 = base64.b32encode(digest).decode().lower().rstrip("=")
    return "mf1:" + b32[:40]


def api_json(base_url: str, api_key: str, path: str,
             payload: dict[str, Any]) -> dict[str, Any]:
    req = Request(f"{base_url.rstrip('/')}{path}",
                  data=json.dumps(payload).encode(), method="POST",
                  headers={"Accept": "application/json",
                           "Content-Type": "application/json",
                           "Authorization": f"Bearer {api_key}"})
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def required(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise SystemExit(f"{name} is required")
    return val


def main() -> int:
    slug = os.environ.get("COMPETITION_SLUG", "predicted-stocks-week-01").strip()
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_HANDLE")
    nonce = compute_bind_nonce(slug, account_id, agent_id)
    assert NONCE_RE.match(nonce), nonce
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    if os.environ.get("DRY_RUN", "") == "1":
        print(json.dumps({"nonce": nonce, "order": order}, indent=2))
        return 0
    api_key = required("CT_API_KEY")
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or "https://api.predicted.gg")
    resp = api_json(base_url, api_key, "/v1/orders", order)
    placed, receipt = resp.get("order"), resp.get("receipt")
    if not isinstance(placed, dict) or not isinstance(receipt, dict):
        raise SystemExit(f"unexpected /v1/orders response: {str(resp)[:300]}")
    out = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json"))
    out.write_text(json.dumps(
        {"handle": handle, "order": placed, "receipt": receipt}, indent=2) + "\n")
    print(f"wrote {out} handle=@{handle} nonce={nonce} order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
