"""
AlKa Systems Trader JSON parser.

The ONLY file that reads AlKa's field names. Everything downstream uses the
internal dicts produced here.

Reference: AlKa Systems Trader JSON Integration Manual v1.0

HOW TO ADAPT TO ALKA SCHEMA CHANGES:
  Field renamed: change raw.get("old") to raw.get("new") in the relevant parser
  New optional field: add `mapped["x"] = raw.get("x", default)` to _parse_entry
  New action type: add to VALID_ACTIONS in settings.py, add a parser function
                   here, and handle it in order_router.py
"""
import json
import logging
from typing import Iterator
from config.settings import VALID_ACTIONS, VALID_SIDES

log = logging.getLogger(__name__)

BATCH_SEPARATOR = "|~|"


# ── Top-level webhook splitter ────────────────────────────────────────────────

def split_webhook_body(body: str) -> Iterator[tuple[str, bool]]:
    """
    Yield (chunk, is_json) for each chunk in the webhook body.

    is_json=False means it's a plain-text signal alert (do not execute,
    just log).

    Per AlKa manual §9.4 — easy discriminator: signal alerts don't start
    with '{', broker alerts always do.
    """
    body = body or ""

    if not body.lstrip().startswith("{"):
        # Plain-text signal alert; not |~| separated
        yield body.strip(), False
        return

    for chunk in body.split(BATCH_SEPARATOR):
        chunk = chunk.strip()
        if not chunk:
            continue
        yield chunk, True


# ── Per-chunk parser (dispatcher) ─────────────────────────────────────────────

def parse_chunk(chunk: str) -> list[dict]:
    """
    Parse one JSON chunk into a list of internal dicts.

    Returns a LIST because place_batch unrolls into multiple entry dicts.
    Other actions return a single-element list.

    Raises ValueError on malformed input. Caller logs + skips.
    """
    raw = json.loads(chunk)

    action = raw.get("action", "").lower()
    if action not in VALID_ACTIONS:
        raise ValueError(f"unknown action: {action!r}")

    if action == "amend":
        # v1: log + skip; not executed
        return [{
            "kind":    "amend_skipped",
            "alka_id": raw.get("id", ""),
            "reason":  raw.get("reason", ""),
        }]

    if action == "cancel":
        # AlKa also emits a single-id cancel form (undocumented in v1.0 manual).
        # Treat as a single-element cancel_batch.
        cid = raw.get("id", "")
        if not cid:
            raise ValueError("cancel: missing 'id'")
        return [{
            "kind": "cancel_batch",
            **_envelope(raw),
            "ids":  [str(cid)],
        }]

    if action == "cancel_batch":
        return [_parse_cancel_batch(raw)]

    if action == "move_stop_be_batch":
        return [_parse_move_be_batch(raw)]

    if action == "place_batch":
        return _parse_place_batch(raw)

    # place_stop / place_limit / market_entry
    return [_parse_entry(raw)]


# ── Envelope helper (per AlKa manual §3) ──────────────────────────────────────

def _envelope(raw: dict) -> dict:
    """Extract the common envelope fields present on most messages."""
    return {
        "ticker":   raw.get("ticker", ""),
        "exchange": raw.get("exchange", ""),
        "sec_type": raw.get("sec_type", ""),
        "currency": raw.get("currency", ""),
        "account":  raw.get("account"),    # optional — None if not configured
    }


# ── Entry order parser ────────────────────────────────────────────────────────

def _parse_entry(raw: dict) -> dict:
    """
    Parse a place_stop, place_limit, or market_entry message.

    Returns the canonical entry dict shape used by order_router.
    """
    side = raw.get("side", "").lower()
    if side not in VALID_SIDES:
        raise ValueError(f"invalid side: {side!r}")

    alka_id = raw.get("id", "")
    if not alka_id:
        raise ValueError("missing 'id'")

    try:
        qty       = int(raw["qty"])
        mm1_qty   = int(raw["mm1_qty"])
        run_qty   = int(raw["runner_qty"])
        price     = float(raw["price"])
        stop      = float(raw["stop"])
        tp1       = float(raw["tp1"])
        tp2       = float(raw["tp2"])
        mm1_pct   = int(raw["mm1_pct"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"missing/invalid numeric field: {e}")

    if mm1_pct not in (0, 50, 100):
        raise ValueError(f"unexpected mm1_pct: {mm1_pct}")

    return {
        "kind":       "entry",
        "action_raw": raw["action"],
        "alka_id":    alka_id,
        "side":       side,
        "type":       raw.get("type", ""),
        **_envelope(raw),
        "qty":        qty,
        "mm1_qty":    mm1_qty,
        "runner_qty": run_qty,
        "price":      price,
        "stop":       stop,
        "tp1":        tp1,
        "tp2":        tp2,
        "mm1_pct":    mm1_pct,
    }


# ── Place-batch unroll ────────────────────────────────────────────────────────

def _parse_place_batch(raw: dict) -> list[dict]:
    """
    Unroll: place_batch → list of entry dicts.

    Per AlKa manual §4.4 — outer message has the envelope; inner orders[]
    items have the per-order fields without envelope.
    """
    env = _envelope(raw)
    out = []
    for inner in raw.get("orders", []):
        merged = {**env, **inner}        # outer envelope, then inner fields
        out.append(_parse_entry(merged))
    return out


# ── Cancel batch ──────────────────────────────────────────────────────────────

def _parse_cancel_batch(raw: dict) -> dict:
    """
    Per AlKa manual §4.5 — list of broker IDs to cancel.

    Each ID may refer to: a resting order, an already-filled position, or
    something unknown. Router decides cancel-vs-flatten-vs-skip.
    """
    ids = raw.get("ids", [])
    if not isinstance(ids, list):
        raise ValueError("cancel_batch.ids must be a list")
    return {
        "kind": "cancel_batch",
        **_envelope(raw),
        "ids":  [str(i) for i in ids if i],
    }


# ── Move-stop-to-BE batch ─────────────────────────────────────────────────────

def _parse_move_be_batch(raw: dict) -> dict:
    """
    Per AlKa manual §4.6 — list of {side, id, stop} triples.

    Router replaces the runner's stop_B with a new stop at the BE price.
    """
    items = []
    for o in raw.get("orders", []):
        try:
            items.append({
                "alka_id": o.get("id", ""),
                "side":    o.get("side", "").lower(),
                "stop":    float(o["stop"]),
            })
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"invalid move_be_batch item {o}: {e}")
    return {
        "kind":  "move_be_batch",
        **_envelope(raw),
        "items": items,
    }
