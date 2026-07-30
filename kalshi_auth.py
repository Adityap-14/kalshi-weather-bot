"""
kalshi_auth.py

Kalshi API client with RSA request signing for authenticated endpoints.

Kalshi authentication scheme:
  - HTTP header KALSHI-ACCESS-KEY: API Key ID (UUID)
  - HTTP header KALSHI-ACCESS-TIMESTAMP: current Unix time in milliseconds
  - HTTP header KALSHI-ACCESS-SIGNATURE: base64(RSA-PSS-SHA256(timestamp + method + path))

Read-only convenience wrappers for balance, positions, fills. Order placement
lives in kalshi_orders.py with hard safeguards.

Env required:
  KALSHI_API_KEY_ID
  KALSHI_PRIVATE_KEY_PATH
"""

import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlencode

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

API_BASE = "https://api.elections.kalshi.com/trade-api/v2"


def _load_private_key() -> rsa.RSAPrivateKey:
    path = os.environ.get("KALSHI_PRIVATE_KEY_PATH")
    if not path:
        raise RuntimeError("KALSHI_PRIVATE_KEY_PATH env var not set")
    pem_bytes = Path(path).read_bytes()
    return serialization.load_pem_private_key(pem_bytes, password=None)


def _sign(method: str, path: str, key: rsa.RSAPrivateKey, ts_ms: str) -> str:
    msg = (ts_ms + method.upper() + path).encode("utf-8")
    sig = key.sign(
        msg,
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.DIGEST_LENGTH,
        ),
        hashes.SHA256(),
    )
    return base64.b64encode(sig).decode("ascii")


class KalshiClient:
    def __init__(self) -> None:
        self.api_key_id = os.environ.get("KALSHI_API_KEY_ID")
        if not self.api_key_id:
            raise RuntimeError("KALSHI_API_KEY_ID env var not set")
        self._key = _load_private_key()
        self._session = requests.Session()

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: dict | None = None,
        timeout: int = 15,
    ) -> dict | None:
        # The path Kalshi expects in the signing string is just the URL path
        # portion (with query string for some endpoints). Use the parsed path
        # for stability.
        url = f"{API_BASE}{path}"
        full_path = urlparse(url).path  # without query string
        if params:
            # Some Kalshi endpoints want the query string signed too
            qs = urlencode(params)
            full_path = f"{full_path}?{qs}"
            url = f"{url}?{qs}"

        ts_ms = str(int(time.time() * 1000))
        # Kalshi signs JUST the path (no query string).
        sign_path = "/trade-api/v2" + path
        signature = _sign(method, sign_path, self._key, ts_ms)
        headers = {
            "KALSHI-ACCESS-KEY": self.api_key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts_ms,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "Accept": "application/json",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        r = self._session.request(
            method=method.upper(),
            url=url,
            headers=headers,
            json=json_body,
            timeout=timeout,
        )
        if r.status_code >= 400:
            print(f"[kalshi] {method} {path} -> HTTP {r.status_code}")
            print(f"[kalshi] body: {r.text[:500]}")
            return None
        if not r.content:
            return {}
        try:
            return r.json()
        except Exception:
            print(f"[kalshi] non-JSON response: {r.text[:200]}")
            return None

    # ---- Read-only ----

    def get_balance(self) -> dict | None:
        return self._request("GET", "/portfolio/balance")

    def get_positions(self) -> dict | None:
        return self._request("GET", "/portfolio/positions", params={"limit": 200})

    def get_fills(self, limit: int = 100) -> dict | None:
        return self._request("GET", "/portfolio/fills", params={"limit": limit})

    def get_orders(self, status: str = "resting", limit: int = 100) -> dict | None:
        return self._request(
            "GET", "/portfolio/orders",
            params={"status": status, "limit": limit},
        )

    def get_orderbook(self, ticker: str) -> dict | None:
        return self._request("GET", f"/markets/{ticker}/orderbook")

    # ---- Trading (no safeguards here — callers must enforce caps) ----

    # Kalshi deprecated the V1 POST /portfolio/orders endpoint (error
    # "deprecated_v1_order_endpoint"). Orders now go to the V2 event-order
    # endpoint with a different request/response schema (single YES book:
    # side "bid"/"ask", fixed-point dollar price + count strings, required
    # time_in_force and self_trade_prevention_type).
    _V2_ORDER_PATH = "/portfolio/events/orders"

    @staticmethod
    def _to_v2_order(body: dict) -> dict | None:
        """Translate this codebase's legacy V1 order body to the V2 schema.

        Every caller in this repo builds the same shape: side="yes",
        type="limit", integer ``yes_price`` in cents, integer ``count``,
        action buy/sell. We translate ONLY that validated shape and refuse
        (log + return None) anything else, rather than silently mistranslate
        a real-money order.
        """
        side_v1 = (body.get("side") or "").lower()
        otype = (body.get("type") or "limit").lower()
        action = (body.get("action") or "").lower()
        if side_v1 != "yes" or otype != "limit":
            print(f"[kalshi] place_order: unsupported V1 shape "
                  f"(side={side_v1!r} type={otype!r}); refusing to mistranslate. "
                  f"body={json.dumps(body)[:200]}")
            return None
        if action == "buy":
            v2_side = "bid"            # buy YES
        elif action == "sell":
            v2_side = "ask"           # sell YES
        else:
            print(f"[kalshi] place_order: unknown action {action!r}; refusing.")
            return None
        if body.get("yes_price") is None:
            print(f"[kalshi] place_order: missing yes_price; refusing. "
                  f"body={json.dumps(body)[:200]}")
            return None
        try:
            price = f"{int(body['yes_price']) / 100:.4f}"   # cents -> dollars
            count = f"{float(body.get('count', 1)):.2f}"
        except (TypeError, ValueError) as e:
            print(f"[kalshi] place_order: bad price/count ({e}); refusing.")
            return None
        v2 = {
            "ticker": body["ticker"],
            "side": v2_side,
            "count": count,
            "price": price,
            "time_in_force": "good_till_canceled",          # resting limit
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": bool(body.get("post_only", False)),
        }
        if body.get("client_order_id"):
            v2["client_order_id"] = str(body["client_order_id"])
        return v2

    @staticmethod
    def _normalize_order_resp(resp: dict) -> dict:
        """Re-wrap the V2 response as {"order": {... "order_id": ...}} so the
        existing callers, the fill-watcher, and the drift scorer (which all
        read ``resp["order"]["order_id"]``) keep working unchanged — whether
        V2 nests the order under "order" or returns its fields at top level."""
        inner = resp.get("order")
        if not isinstance(inner, dict):
            inner = resp
        return {"order": inner}

    def place_order(self, body: dict) -> dict | None:
        v2 = self._to_v2_order(body)
        if v2 is None:
            return None
        resp = self._request("POST", self._V2_ORDER_PATH, json_body=v2)
        if resp is None:
            return None
        return self._normalize_order_resp(resp)

    def cancel_order(self, order_id: str) -> dict | None:
        # V2 cancel (the V1 DELETE /portfolio/orders/{id} is deprecated -> HTTP 410).
        return self._request("DELETE", f"/portfolio/events/orders/{order_id}")


def main() -> int:
    """Smoke test — read-only. Just prints account balance + open positions."""
    c = KalshiClient()
    print("[probe] balance")
    bal = c.get_balance()
    print("  ", bal)
    print("[probe] positions")
    pos = c.get_positions()
    if pos:
        positions = pos.get("market_positions") or pos.get("positions") or []
        print(f"  {len(positions)} positions")
        for p in positions[:5]:
            print(f"    {p}")
    print("[probe] resting orders")
    orders = c.get_orders()
    if orders:
        ords = orders.get("orders") or []
        print(f"  {len(ords)} resting orders")
    return 0


if __name__ == "__main__":
    sys.exit(main())
