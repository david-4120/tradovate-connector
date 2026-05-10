import os
from dotenv import load_dotenv

load_dotenv()

# ── Tradovate environment ─────────────────────────────────────────────────────
TRVT_ENV = os.environ.get("TRVT_ENV", "demo").lower()   # demo | live
TRVT_BASE_URL = (
    "https://demo.tradovateapi.com/v1" if TRVT_ENV == "demo"
    else "https://live.tradovateapi.com/v1"
)

# ── Tradovate auth ─────────────────────────────────────────────────────────────
TRVT_USER    = os.environ["TRVT_USER"]
TRVT_PASS    = os.environ["TRVT_PASS"]
TRVT_APP_ID  = os.environ["TRVT_APP_ID"]
TRVT_APP_VER = os.environ.get("TRVT_APP_VER", "1.0")
TRVT_CID     = int(os.environ["TRVT_CID"])
TRVT_SECRET  = os.environ["TRVT_SECRET"]
TRVT_DEVICE_ID = os.environ.get("TRVT_DEVICE_ID", "")
# Account: leave blank to auto-select first account on startup
TRVT_ACCOUNT_NAME = os.environ.get("TRVT_ACCOUNT_NAME", "")

# ── Symbol translation (AlKa ticker → Tradovate contract) ─────────────────────
# Update on quarterly roll. Example: MES1! → MESM6 (Jun 2026)

# AlKa may send the ticker as 'MES' or 'MES1!' depending on its broker config.
# Map both to the current Tradovate contract code.
_MES = os.environ.get("SYMBOL_MES", "MESM6")
_ES  = os.environ.get("SYMBOL_ES",  "ESM6")
SYMBOL_MAP = {
    "MES1!": _MES,
    "MES":   _MES,
    "ES1!":  _ES,
    "ES":    _ES,
}

# ── AlKa parser config ─────────────────────────────────────────────────────────
VALID_ACTIONS = {
    "place_stop", "place_limit", "market_entry",
    "place_batch", "cancel", "cancel_batch", "move_stop_be_batch",
    "amend",  # logged + skipped in v1
}
VALID_SIDES = {"long", "short"}

# ── Operational ────────────────────────────────────────────────────────────────
FILL_POLL_INTERVAL_SEC = int(os.environ.get("FILL_POLL_INTERVAL_SEC", 3))
WORKER_TIMEOUT_SEC     = int(os.environ.get("WORKER_TIMEOUT_SEC", 30))
