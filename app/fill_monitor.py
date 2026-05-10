"""
Background fill monitor.

Polls Tradovate /order/list at FILL_POLL_INTERVAL_SEC. When it sees an order
status transition into Filled, it:

  1. Logs the fill to the permanent fills table
  2. Updates the order row's status in SQLite
  3. If it was a PARENT order → assembles OCO bracket children based on the
     mm1_pct strategy stored on the parent row

This is the only module that knows the bracket emulation strategy:

  mm1_pct = 100  →  one OCO: stop + tp1 (full qty)
  mm1_pct = 0    →  one OCO: stop + tp2 (full qty, skip MM1)
  mm1_pct = 50   →  two OCOs:
                       OCO_A: stop_A + tp1   (mm1_qty)
                       OCO_B: stop_B + tp2   (runner_qty)

For mm1_pct=50, the move_be_batch later replaces OCO_B with a BE-stop variant.
That logic lives in order_router._handle_move_be_batch, not here.

Tradovate is the source of truth for order state. Polling-based v1 catches
status transitions on a ~3s lag, which is fine for bracket assembly. v2 may
upgrade to WebSocket subscription for sub-second updates.

OCO ID BINDING:
  Tradovate's /order/placeoco response returns:
    { "orderId": <primary>, "ocoId": <sibling> }
  We bind both IDs to the SQLite child rows immediately so they're trackable
  by the audit/reconciler tools and by status updates.
"""
import time
import logging
import threading
from datetime import datetime, timezone

from app import tradovate_client as trvt
from app import models
from app.symbols import to_trvt_symbol
from config.settings import FILL_POLL_INTERVAL_SEC

log = logging.getLogger(__name__)

# In-memory cache of last-seen status per trvt_order_id, used to detect
# transitions (we don't fire on steady-state, only on changes).
_status_cache: dict[int, str] = {}


# ── Public start/stop ────────────────────────────────────────────────────────

def start():
    """Spawn the monitor thread. Call once at Flask startup."""
    t = threading.Thread(target=_loop, name="fill-monitor", daemon=True)
    t.start()
    log.info("fill monitor started")


# ── Main loop ─────────────────────────────────────────────────────────────────

def _loop():
    while True:
        try:
            poll_once()
        except Exception as e:
            log.exception(f"fill monitor poll failed: {e}")
        time.sleep(FILL_POLL_INTERVAL_SEC)


def poll_once():
    """
    One pass over /order/list. Exposed (not _-prefixed) so tests can drive it
    deterministically without spawning a thread.
    """
    orders = trvt.get_orders()
    for o in orders:
        oid    = o.get("id")
        status = o.get("ordStatus") or o.get("status")
        if oid is None or status is None:
            continue

        prev = _status_cache.get(oid)
        if prev == status:
            continue
        _status_cache[oid] = status

        # Look up our row by trvt_order_id
        from app.models import Session, Order
        with Session() as s:
            row = s.query(Order).filter(Order.trvt_order_id == oid).first()
            if not row:
                # Not one of ours — could be a manual order in Tradovate UI
                continue

            old_status = row.status
            row.status = status
            if status == "Filled":
                row.fill_price = o.get("avgPx") or o.get("price")
            s.commit()

            log.info(f"status: alka_id={row.alka_id} leg={row.leg} "
                     f"trvt_id={oid}  {old_status} → {status}")

            if status == "Filled":
                _handle_filled(row, o)


# ── Fill handlers ─────────────────────────────────────────────────────────────

def _handle_filled(row, trvt_order: dict):
    """An order moved to Filled. Log it and, if parent, assemble brackets."""
    fill_id   = f"trvt-{row.trvt_order_id}"   # one-fill-per-order in v1
    fill_time = datetime.now(timezone.utc)
    fill_price = row.fill_price or trvt_order.get("avgPx") or trvt_order.get("price") or 0.0

    models.log_fill(
        fill_id=fill_id, trvt_order_id=row.trvt_order_id,
        alka_id=row.alka_id, leg=row.leg,
        fill_time=fill_time, symbol="",   # symbol is on contract, not order
        fill_price=fill_price, fill_qty=row.qty,
        action=row.action,
    )

    if row.leg == "parent":
        _assemble_brackets(row.alka_id)


def _place_oco_and_bind(symbol, exit_action, qty,
                        limit_price, stop_price,
                        alka_id, side, limit_leg, stop_leg):
    """
    Place an OCO pair on Tradovate and bind both returned IDs to fresh
    SQLite child rows.

    Tradovate's /order/placeoco response shape:
        { "orderId": <primary Limit leg>, "ocoId": <Stop sibling> }

    Returns (limit_trvt_id, stop_trvt_id).
    """
    result = trvt.place_oco(
        symbol=symbol, action=exit_action, qty=qty,
        limit_price=limit_price, stop_price=stop_price,
    )
    limit_id = result.get("orderId")
    stop_id  = result.get("ocoId")

    # Persist both children with their Tradovate IDs bound from the start
    limit_row_id = models.log_child_order(
        alka_id=alka_id, leg=limit_leg, side=side,
        action=exit_action, order_type="Limit",
        qty=qty, price=limit_price,
    )
    stop_row_id = models.log_child_order(
        alka_id=alka_id, leg=stop_leg, side=side,
        action=exit_action, order_type="Stop",
        qty=qty, price=stop_price,
    )

    if limit_id:
        models.set_trvt_id(limit_row_id, limit_id)
    else:
        log.warning(f"place_oco returned no orderId for {alka_id} {limit_leg}: {result}")

    if stop_id:
        models.set_trvt_id(stop_row_id, stop_id)
    else:
        log.warning(f"place_oco returned no ocoId for {alka_id} {stop_leg}: {result}")

    log.info(f"  OCO placed alka_id={alka_id} {limit_leg}={limit_id} {stop_leg}={stop_id}")
    return limit_id, stop_id


def _assemble_brackets(alka_id: str):
    """
    Place OCO bracket children for a freshly-filled parent.

    Idempotent: if children_placed is already 1, we skip. This protects
    against duplicate fill notifications from Tradovate.
    """
    parent = models.get_parent_by_alka_id(alka_id)
    if parent is None:
        log.error(f"_assemble_brackets: no parent for {alka_id}")
        return
    if parent.children_placed:
        log.info(f"brackets already placed for {alka_id} — skipping")
        return

    symbol      = to_trvt_symbol("MES1!")   # v1: hardcoded ticker
    exit_action = "Sell" if parent.side == "long" else "Buy"

    mm1_pct = parent.bracket_mm1_pct
    stop    = parent.bracket_stop
    tp1     = parent.bracket_tp1
    tp2     = parent.bracket_tp2
    mm1_qty = parent.bracket_mm1_qty
    run_qty = parent.bracket_run_qty

    try:
        if mm1_pct == 100:
            # Full exit at tp1: one OCO with stop_A + tp1, full qty
            _place_oco_and_bind(
                symbol, exit_action, parent.qty,
                limit_price=tp1, stop_price=stop,
                alka_id=alka_id, side=parent.side,
                limit_leg="tp1", stop_leg="stop_A",
            )

        elif mm1_pct == 0:
            # Skip MM1, full to MM2: one OCO with stop_B + tp2, full qty
            _place_oco_and_bind(
                symbol, exit_action, parent.qty,
                limit_price=tp2, stop_price=stop,
                alka_id=alka_id, side=parent.side,
                limit_leg="tp2", stop_leg="stop_B",
            )

        elif mm1_pct == 50:
            # Half + runner: two OCO groups
            # OCO_A: stop_A + tp1 for mm1_qty
            _place_oco_and_bind(
                symbol, exit_action, mm1_qty,
                limit_price=tp1, stop_price=stop,
                alka_id=alka_id, side=parent.side,
                limit_leg="tp1", stop_leg="stop_A",
            )
            # OCO_B: stop_B + tp2 for run_qty
            _place_oco_and_bind(
                symbol, exit_action, run_qty,
                limit_price=tp2, stop_price=stop,
                alka_id=alka_id, side=parent.side,
                limit_leg="tp2", stop_leg="stop_B",
            )

        else:
            log.error(f"unhandled mm1_pct={mm1_pct} for {alka_id}")
            return

        models.mark_children_placed(alka_id)
        log.info(f"BRACKET assembled alka_id={alka_id} mm1_pct={mm1_pct} "
                 f"qty={parent.qty} stop={stop} tp1={tp1} tp2={tp2}")

    except Exception as e:
        log.exception(f"bracket assembly failed for {alka_id}: {e}")
