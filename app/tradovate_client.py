"""
Tradovate REST API client.

Handles auth (token cache, refresh ~10 min before the 80-min expiry),
account lookup, order placement (single + OCO), cancellation, and queries.

All other modules call this — they don't talk to Tradovate directly.
"""
import time
import logging
import requests
from threading import Lock
from config.settings import (
    TRVT_BASE_URL, TRVT_USER, TRVT_PASS, TRVT_APP_ID, TRVT_APP_VER,
    TRVT_CID, TRVT_SECRET, TRVT_DEVICE_ID, TRVT_ACCOUNT_NAME,
)

log = logging.getLogger(__name__)

# Module-level cache. Single-process; gunicorn runs 1 worker by design.
_token: str | None = None
_token_expiry: float = 0
_account_id: int | None = None
_account_spec: str | None = None
_lock = Lock()


# ── Auth ──────────────────────────────────────────────────────────────────────

def _request_token() -> tuple[str, float]:
    """Hit /auth/accesstokenrequest and return (token, expiry_unixtime)."""
    resp = requests.post(
        f"{TRVT_BASE_URL}/auth/accesstokenrequest",
        json={
            "name":       TRVT_USER,
            "password":   TRVT_PASS,
            "appId":      TRVT_APP_ID,
            "appVersion": TRVT_APP_VER,
            "cid":        TRVT_CID,
            "sec":        TRVT_SECRET,
            "deviceId":   TRVT_DEVICE_ID,
        },
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    if "accessToken" not in data:
        raise RuntimeError(f"auth failed: {data}")
    # Tradovate tokens are valid ~80 min. Refresh at ~70 min mark.
    return data["accessToken"], time.time() + 70 * 60


def get_token() -> str:
    """Return a cached or freshly-fetched token. Thread-safe."""
    global _token, _token_expiry
    with _lock:
        if _token and time.time() < _token_expiry:
            return _token
        _token, _token_expiry = _request_token()
        log.info("Tradovate token refreshed")
        return _token


def _headers() -> dict:
    return {"Authorization": f"Bearer {get_token()}"}


# ── Account lookup ────────────────────────────────────────────────────────────

def get_account() -> tuple[int, str]:
    """
    Return (accountId, accountSpec). Cached after first call.

    accountSpec is the human-readable name (e.g. "DEMO76091");
    accountId is the integer Tradovate uses internally.
    """
    global _account_id, _account_spec
    if _account_id is not None:
        return _account_id, _account_spec

    resp = requests.get(f"{TRVT_BASE_URL}/account/list",
                        headers=_headers(), timeout=10)
    resp.raise_for_status()
    accts = resp.json()
    if not accts:
        raise RuntimeError("Tradovate returned no accounts")

    if TRVT_ACCOUNT_NAME:
        match = [a for a in accts if a.get("name") == TRVT_ACCOUNT_NAME]
        if not match:
            names = [a.get("name") for a in accts]
            raise RuntimeError(
                f"account '{TRVT_ACCOUNT_NAME}' not found in {names}")
        acct = match[0]
    else:
        acct = accts[0]

    _account_id   = acct["id"]
    _account_spec = acct["name"]
    log.info(f"Tradovate account: id={_account_id} name={_account_spec}")
    return _account_id, _account_spec


# ── Order placement ───────────────────────────────────────────────────────────

def place_order(symbol: str, action: str, qty: int,
                order_type: str, price: float | None = None,
                stop_price: float | None = None) -> dict:
    """
    Place a single order. Returns Tradovate's response dict containing orderId.

    action      : 'Buy' | 'Sell'
    order_type  : 'Market' | 'Limit' | 'Stop'
    price       : limit price (Limit only)
    stop_price  : trigger price (Stop only)
    """
    acct_id, acct_spec = get_account()
    payload = {
        "accountSpec":  acct_spec,
        "accountId":    acct_id,
        "action":       action,
        "symbol":       symbol,
        "orderQty":     qty,
        "orderType":    order_type,
        "isAutomated":  True,
        "timeInForce":  "GTC",
    }
    if order_type == "Limit":
        payload["price"] = price
    elif order_type == "Stop":
        payload["stopPrice"] = stop_price

    resp = requests.post(f"{TRVT_BASE_URL}/order/placeorder",
                         json=payload, headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()


def place_oco(symbol: str, action: str, qty: int,
              limit_price: float, stop_price: float) -> dict:
    """
    Place an OCO pair: a Limit and a Stop, same qty/symbol/action.
    When one fills, the other auto-cancels.

    Used for bracket children: stop-loss + take-profit on the exit side.
    """
    acct_id, acct_spec = get_account()
    payload = {
        "accountSpec": acct_spec,
        "accountId":   acct_id,
        "action":      action,
        "symbol":      symbol,
        "orderQty":    qty,
        "orderType":   "Limit",
        "price":       limit_price,
        "isAutomated": True,
        "timeInForce": "GTC",
        "other": {
            "action":      action,
            "orderType":   "Stop",
            "stopPrice":   stop_price,
            "orderQty":    qty,
            "timeInForce": "GTC",
        },
    }
    resp = requests.post(f"{TRVT_BASE_URL}/order/placeoco",
                         json=payload, headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()


# ── Cancel / close ────────────────────────────────────────────────────────────

def cancel_order(trvt_order_id: int) -> dict:
    """Cancel an open order by Tradovate order ID."""
    resp = requests.post(f"{TRVT_BASE_URL}/order/cancelorder",
                         json={"orderId": trvt_order_id},
                         headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()


def close_position(symbol: str, current_side: str, qty: int) -> dict:
    """
    Flatten an open position by sending a market order in the opposite direction.

    current_side : 'long' | 'short' — the position's side (not the close action)
    """
    flip = "Sell" if current_side == "long" else "Buy"
    return place_order(symbol, flip, qty, "Market")


# ── Queries ───────────────────────────────────────────────────────────────────

def get_orders() -> list[dict]:
    """All today's orders for the configured account. Used by fill monitor."""
    resp = requests.get(f"{TRVT_BASE_URL}/order/list",
                        headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()


def get_positions() -> list[dict]:
    """Current open positions."""
    resp = requests.get(f"{TRVT_BASE_URL}/position/list",
                        headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()
