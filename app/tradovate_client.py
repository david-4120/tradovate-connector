"""
Tradovate REST API client.

Handles auth (token cache, refresh ~10 min before the 80-min expiry),
account lookup, order placement (single + OCO), cancellation, and queries.
All other modules call this — they don't talk to Tradovate directly.

AUTH HARDENING (v1.0.1):
  - Disk-persisted token cache (.token_cache) so service restarts and
    diagnostic scripts share one token instead of each burning an auth call.
  - Cooldown circuit breaker: ANY auth failure (429, captcha, app-not-
    registered, bad credentials, anything) sets a 10-minute cooldown during
    which get_token() fails fast WITHOUT contacting Tradovate. This prevents
    the fill monitor's 3s poll loop from turning one auth failure into a
    self-sustaining rate-limit spiral (~1,200 auth requests/hour).
"""
import os
import time
import json as _json
import logging
import requests
from threading import Lock

from config.settings import (
    TRVT_BASE_URL, TRVT_USER, TRVT_PASS, TRVT_APP_ID, TRVT_APP_VER,
    TRVT_CID, TRVT_SECRET, TRVT_DEVICE_ID, TRVT_ACCOUNT_NAME,
)

log = logging.getLogger(__name__)

# ── Module-level cache. Single-process; gunicorn runs 1 worker by design. ─────
_token: str | None = None
_token_expiry: float = 0
_account_id: int | None = None
_account_spec: str | None = None
_lock = Lock()

# 429 / auth-failure circuit breaker.
_auth_cooldown_until: float = 0
AUTH_COOLDOWN_SEC = 600   # 10 minutes

# Token persisted to disk so restarts and scripts share one token.
_TOKEN_CACHE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".token_cache"
)


class AuthCooldown(Exception):
    """Raised when auth is in cooldown — callers should fail fast."""


# ── Token disk cache ──────────────────────────────────────────────────────────

def _load_cached_token() -> tuple[str | None, float]:
    """Read token+expiry from disk. Returns (None, 0) if missing/expired."""
    try:
        with open(_TOKEN_CACHE_PATH) as f:
            d = _json.load(f)
        if d.get("token") and d.get("expiry", 0) > time.time():
            return d["token"], d["expiry"]
    except Exception:
        pass
    return None, 0


def _save_cached_token(token: str, expiry: float):
    """Write token+expiry to disk (chmod 600). Best-effort — never raises."""
    try:
        with open(_TOKEN_CACHE_PATH, "w") as f:
            _json.dump({"token": token, "expiry": expiry}, f)
        os.chmod(_TOKEN_CACHE_PATH, 0o600)
    except Exception as e:
        log.warning(f"could not persist token cache: {e}")


# ── Auth ──────────────────────────────────────────────────────────────────────

def _request_token() -> tuple[str, float]:
    """
    Hit /auth/accesstokenrequest and return (token, expiry_unixtime).
    ANY failure sets the cooldown so callers stop hammering the endpoint.
    """
    global _auth_cooldown_until
    try:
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
    except requests.RequestException as e:
        # Network-level failure (timeout, DNS, connection refused).
        _auth_cooldown_until = time.time() + AUTH_COOLDOWN_SEC
        log.error(f"Tradovate auth network error — cooling down "
                  f"{AUTH_COOLDOWN_SEC}s: {e}")
        raise AuthCooldown(f"auth network error, cooling down: {e}")

    if resp.status_code == 429:
        _auth_cooldown_until = time.time() + AUTH_COOLDOWN_SEC
        log.error(f"Tradovate auth rate-limited (429) — cooling down "
                  f"{AUTH_COOLDOWN_SEC}s, no auth retries until then")
        raise AuthCooldown("auth rate-limited (429), in cooldown")

    if resp.status_code != 200:
        _auth_cooldown_until = time.time() + AUTH_COOLDOWN_SEC
        log.error(f"Tradovate auth HTTP {resp.status_code} — cooling down "
                  f"{AUTH_COOLDOWN_SEC}s: {resp.text[:200]}")
        raise AuthCooldown(f"auth HTTP {resp.status_code}, cooling down")

    data = resp.json()
    if "accessToken" not in data:
        # Covers p-captcha, "The app is not registered", bad credentials,
        # and any other structured failure Tradovate returns with HTTP 200.
        _auth_cooldown_until = time.time() + AUTH_COOLDOWN_SEC
        log.error(f"Tradovate auth failed — cooling down "
                  f"{AUTH_COOLDOWN_SEC}s: {data}")
        raise AuthCooldown(f"auth failed, cooling down: {data}")

    # Tradovate tokens are valid ~80 min. Refresh at ~70 min mark.
    return data["accessToken"], time.time() + 70 * 60


def get_token() -> str:
    """
    Return a cached or freshly-fetched token. Thread-safe.
    Order of preference: in-memory cache → disk cache → fresh auth request.
    Raises AuthCooldown (without calling Tradovate) while in cooldown.
    """
    global _token, _token_expiry
    with _lock:
        if _token and time.time() < _token_expiry:
            return _token

        # Try disk cache before burning an auth request.
        disk_token, disk_expiry = _load_cached_token()
        if disk_token:
            _token, _token_expiry = disk_token, disk_expiry
            log.info("Tradovate token loaded from disk cache")
            return _token

        # In cooldown? Fail fast — do NOT hit the auth endpoint.
        if time.time() < _auth_cooldown_until:
            remaining = int(_auth_cooldown_until - time.time())
            raise AuthCooldown(f"auth in cooldown for {remaining}s more")

        _token, _token_expiry = _request_token()
        _save_cached_token(_token, _token_expiry)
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

    resp = requests.get(
        f"{TRVT_BASE_URL}/account/list",
        headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    accounts = resp.json()
    for a in accounts:
        if a.get("name") == TRVT_ACCOUNT_NAME:
            _account_id = a["id"]
            _account_spec = a["name"]
            log.info(f"Tradovate account: id={_account_id} name={_account_spec}")
            return _account_id, _account_spec

    raise RuntimeError(
        f"Account '{TRVT_ACCOUNT_NAME}' not found. "
        f"Available: {[a.get('name') for a in accounts]}"
    )


# ── Order placement ───────────────────────────────────────────────────────────

def place_order(symbol: str, action: str, qty: int,
                order_type: str, price: float = None,
                stop_price: float = None) -> dict:
    """
    Place a single order. Returns Tradovate's response dict
    (contains 'orderId' on success; may contain 'failureReason'/'failureText').

    order_type: "Market" | "Limit" | "Stop"
    price:      limit price (for Limit orders)
    stop_price: trigger price (for Stop orders)
    """
    acct_id, acct_spec = get_account()
    payload = {
        "accountSpec":  acct_spec,
        "accountId":    acct_id,
        "action":       action,            # "Buy" | "Sell"
        "symbol":       symbol,
        "orderQty":     qty,
        "orderType":    order_type,
        "isAutomated":  True,
        "timeInForce":  "GTC",
    }
    if price is not None:
        payload["price"] = price
    if stop_price is not None:
        payload["stopPrice"] = stop_price

    resp = requests.post(
        f"{TRVT_BASE_URL}/order/placeorder",
        json=payload, headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    result = resp.json()
    if "orderId" not in result:
        log.error(f"place_order returned no orderId: {result}")
    return result


def place_oco(symbol: str, action: str, qty: int,
              limit_price: float, stop_price: float) -> dict:
    """
    Place an OCO pair: a Limit order (primary) + a Stop order (sibling).
    Response shape: {"orderId": <Limit leg>, "ocoId": <Stop sibling>}.
    """
    acct_id, acct_spec = get_account()
    payload = {
        "accountSpec":  acct_spec,
        "accountId":    acct_id,
        "action":       action,            # exit side: "Sell" for longs
        "symbol":       symbol,
        "orderQty":     qty,
        "orderType":    "Limit",
        "price":        limit_price,
        "isAutomated":  True,
        "timeInForce":  "GTC",
        "other": {
            "action":      action,
            "orderType":   "Stop",
            "stopPrice":   stop_price,
            "orderQty":    qty,
            "timeInForce": "GTC",
        },
    }
    resp = requests.post(
        f"{TRVT_BASE_URL}/order/placeoco",
        json=payload, headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    result = resp.json()
    if "orderId" not in result or "ocoId" not in result:
        log.error(f"place_oco missing expected ids: {result}")
    return result


# ── Cancellation ──────────────────────────────────────────────────────────────

def cancel_order(order_id: int) -> dict:
    """Cancel a single order by Tradovate order ID."""
    resp = requests.post(
        f"{TRVT_BASE_URL}/order/cancelorder",
        json={"orderId": order_id, "isAutomated": True},
        headers=_headers(), timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


# ── Queries ───────────────────────────────────────────────────────────────────

def get_orders() -> list[dict]:
    """All orders visible to this account from /order/list.
    NOTE: OCO child orders come back with orderType=None, qty=None,
    price=None — only id, action, contractId, ordStatus are reliable."""
    resp = requests.get(
        f"{TRVT_BASE_URL}/order/list",
        headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()


def get_positions() -> list[dict]:
    """All positions from /position/list. netPos != 0 means open."""
    resp = requests.get(
        f"{TRVT_BASE_URL}/position/list",
        headers=_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()
