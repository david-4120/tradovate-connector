"""
Order router — translates parsed AlKa internal dicts into Tradovate API calls.

This module is the bridge between AlKa intent and broker reality. It:
  - Knows the AlKa internal dict shape (from alka_parser)
  - Knows when to place, cancel, flatten, or move stops
  - Calls tradovate_client for actual API actions
  - Persists order state in SQLite (parent rows + bracket params)

It does NOT know:
  - AlKa's JSON field names (parser's job)
  - Tradovate's HTTP details (client's job)
  - When fills happen (fill_monitor's job)

Bracket strategy (per plan v1):
  - On entry placement, only the parent order is sent to Tradovate.
  - The fill monitor will assemble OCO bracket children when it sees the
    parent move to Filled. That logic lives in fill_monitor.py, not here.
"""
import logging
from app import tradovate_client as trvt
from app import models
from app.symbols import to_trvt_symbol

log = logging.getLogger(__name__)


# ── Top-level dispatcher ──────────────────────────────────────────────────────

def dispatch(msg: dict):
    """
    Route a parsed internal dict to the appropriate handler.

    msg["kind"] determines the handler:
      entry         → place parent order
      cancel_batch  → cancel resting orders or flatten filled positions
      move_be_batch → replace runner's stop_B with BE-stop OCO
      amend_skipped → log and ignore (v1 defers R3)
    """
    kind = msg.get("kind")
    if   kind == "entry":         _handle_entry(msg)
    elif kind == "cancel_batch":  _handle_cancel_batch(msg)
    elif kind == "move_be_batch": _handle_move_be_batch(msg)
    elif kind == "amend_skipped":
        log.info(f"amend skipped (v1): id={msg.get('alka_id')} "
                 f"reason={msg.get('reason')}")
    else:
        log.warning(f"unknown kind: {kind}")


# ── Entry placement ──────────────────────────────────────────────────────────

def _handle_entry(msg: dict):
    """
    Place the parent order. Children (OCO brackets) get placed by the fill
    monitor when the parent fills.

    Order of operations:
      1. Persist parent row + bracket params to SQLite FIRST.
         If the API call lags or the network blips, the bracket context is safe.
      2. Place the order on Tradovate.
      3. Bind the returned trvt_order_id back to the SQLite row.
    """
    symbol  = to_trvt_symbol(msg["ticker"])
    action  = "Buy" if msg["side"] == "long" else "Sell"
    raw_act = msg["action_raw"]
    qty     = msg["qty"]
    alka_id = msg["alka_id"]

    if raw_act == "place_stop":
        order_type = "Stop"
        price_kw   = {"stop_price": msg["price"]}
        log_price  = msg["price"]
    elif raw_act == "place_limit":
        order_type = "Limit"
        price_kw   = {"price": msg["price"]}
        log_price  = msg["price"]
    elif raw_act == "market_entry":
        order_type = "Market"
        price_kw   = {}
        log_price  = None
    else:
        raise ValueError(f"unhandled entry type: {raw_act}")

    # 1. Persist parent first
    parent_row_id = models.log_parent_order(
        alka_id=alka_id, side=msg["side"], action=action,
        order_type=order_type, qty=qty, price=log_price,
        stop=msg["stop"], tp1=msg["tp1"], tp2=msg["tp2"],
        mm1_qty=msg["mm1_qty"], run_qty=msg["runner_qty"],
        mm1_pct=msg["mm1_pct"],
    )

    # 2. Place on Tradovate
    try:
        result = trvt.place_order(symbol, action, qty, order_type, **price_kw)
    except Exception as e:
        log.error(f"place_order failed for alka_id={alka_id}: {e}")
        models.update_status_by_trvt_id(parent_row_id, "Rejected")
        # We can't bind a trvt_order_id since we don't have one
        return

    trvt_order_id = result.get("orderId")
    if not trvt_order_id:
        log.error(f"place_order returned no orderId: {result}")
        models.update_status_by_trvt_id(parent_row_id, "Rejected")
        return

    # 3. Bind the Tradovate ID back to the parent row
    models.set_trvt_id(parent_row_id, trvt_order_id)
    log.info(
        f"PARENT placed alka_id={alka_id} trvt_id={trvt_order_id} "
        f"{action} {qty} {symbol} {order_type}"
        + (f" @ {log_price}" if log_price else "")
    )


# ── Cancel batch (cancel resting / flatten filled, per AlKa §7.5) ─────────────

def _handle_cancel_batch(msg: dict):
    """
    For each alka_id in the batch:
      Case A: parent still resting → cancel parent (children weren't placed yet)
      Case B: parent filled        → cancel any working children, flatten position
      Case C: alka_id unknown      → log and skip (idempotent)
    """
    for alka_id in msg["ids"]:
        rows = models.get_orders_by_alka_id(alka_id)
        if not rows:
            log.info(f"cancel: alka_id {alka_id} unknown — skipping")
            continue

        parent = next((r for r in rows if r.leg == "parent"), None)
        if not parent:
            log.warning(f"cancel: no parent row for {alka_id}")
            continue

        # Case A: parent never filled — just cancel the parent on Tradovate
        if not parent.children_placed and parent.status not in ("Filled",):
            if parent.trvt_order_id:
                try:
                    trvt.cancel_order(parent.trvt_order_id)
                    models.update_status_by_trvt_id(
                        parent.trvt_order_id, "Cancelled")
                    log.info(f"CANCELLED parent alka_id={alka_id} "
                             f"trvt_id={parent.trvt_order_id}")
                except Exception as e:
                    log.error(f"cancel failed for {alka_id}: {e}")
            continue

        # Case B: parent filled — cancel children, flatten remaining qty
        symbol = to_trvt_symbol(msg.get("ticker", "MES1!"))

        # Cancel any working children first (so they don't fight the flatten)
        for child in [r for r in rows if r.leg != "parent"]:
            if child.status in ("Submitted", "Working") and child.trvt_order_id:
                try:
                    trvt.cancel_order(child.trvt_order_id)
                    models.update_status_by_trvt_id(
                        child.trvt_order_id, "Cancelled")
                except Exception as e:
                    log.warning(f"cancel child {child.trvt_order_id} "
                                f"failed: {e}")

        # Compute remaining position size = parent.qty − filled-children-qty
        filled_child_qty = sum(
            (c.qty for c in rows
             if c.leg != "parent" and c.status == "Filled"),
            start=0,
        )
        remaining = parent.qty - filled_child_qty
        if remaining > 0:
            try:
                trvt.close_position(symbol, parent.side, remaining)
                log.info(f"FLATTENED alka_id={alka_id} qty={remaining}")
            except Exception as e:
                log.error(f"flatten failed for {alka_id}: {e}")
        else:
            log.info(f"alka_id={alka_id} already fully closed — nothing to flatten")


# ── Move stop to BE (per AlKa §4.6) ───────────────────────────────────────────

def _handle_move_be_batch(msg: dict):
    """
    For each item: cancel the runner's stop_B and place a new OCO_B with
    the BE stop and the same tp2 limit.

    Per the v1 bracket strategy, the runner is in OCO_B (stop_B + tp2).
    Cancelling stop_B auto-cancels its OCO sibling tp2; we replace the
    whole pair with a fresh OCO at the new BE stop.

    No-op cases:
      - alka_id unknown
      - parent is not configured for a runner (mm1_pct == 100, run_qty == 0)
      - children were never placed (parent unfilled)
    """
    symbol = to_trvt_symbol(msg.get("ticker", "MES1!"))

    for item in msg["items"]:
        alka_id  = item["alka_id"]
        new_stop = item["stop"]
        rows = models.get_orders_by_alka_id(alka_id)
        if not rows:
            log.info(f"move_be: alka_id {alka_id} unknown — skipping")
            continue

        parent = next((r for r in rows if r.leg == "parent"), None)
        if not parent:
            log.warning(f"move_be: no parent row for {alka_id}")
            continue

        if parent.bracket_run_qty in (None, 0):
            log.info(f"move_be: alka_id={alka_id} has no runner — skipping")
            continue

        if not parent.children_placed:
            log.info(f"move_be: alka_id={alka_id} children not placed yet "
                     f"— skipping")
            continue

        stop_B  = next(
            (r for r in rows if r.leg == "stop_B"
             and r.status in ("Submitted", "Working")),
            None,
        )
        exit_action = "Sell" if parent.side == "long" else "Buy"

        # Cancel old stop_B (Tradovate auto-cancels its OCO sibling tp2)
        if stop_B and stop_B.trvt_order_id:
            try:
                trvt.cancel_order(stop_B.trvt_order_id)
                models.update_status_by_trvt_id(
                    stop_B.trvt_order_id, "Cancelled")
            except Exception as e:
                log.warning(f"move_be: cancel old stop_B failed: {e}")

        # Place fresh OCO_B with BE stop and original tp2
        try:
            trvt.place_oco(
                symbol=symbol, action=exit_action,
                qty=parent.bracket_run_qty,
                limit_price=parent.bracket_tp2,
                stop_price=new_stop,
            )
            # Persist the new child rows (trvt_order_ids will be populated by
            # fill_monitor when it polls /order/list)
            models.log_child_order(
                alka_id, "stop_B", parent.side, exit_action, "Stop",
                parent.bracket_run_qty, new_stop)
            models.log_child_order(
                alka_id, "tp2", parent.side, exit_action, "Limit",
                parent.bracket_run_qty, parent.bracket_tp2)
            log.info(f"BE-MOVED alka_id={alka_id} new_stop={new_stop} "
                     f"runner_qty={parent.bracket_run_qty}")
        except Exception as e:
            log.error(f"move_be: place_oco failed for {alka_id}: {e}")
