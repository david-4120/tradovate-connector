"""
Bracket coverage watchdog (v2 — SQLite-aware).

Background thread that runs every COVERAGE_CHECK_INTERVAL_SEC and verifies
that every open position has sufficient working stop-loss coverage.

If position_qty > working_stop_qty, logs an ERROR. v1 takes no automatic
action — observation only.

DESIGN NOTE — why SQLite is the source of truth for "what's a stop":
  Tradovate's /order/list endpoint returns OCO child orders with
  orderType=None, qty=None, price=None — only id, action, contractId,
  ordStatus are populated. We can't filter by orderType=Stop on that endpoint.

  So this watchdog uses SQLite (where we DO know each order's leg) to
  identify the stop_A/stop_B child rows, then cross-references their
  trvt_order_ids against Tradovate's working-orders set to count active
  protective stops.
"""
import time
import logging
import threading
from collections import defaultdict

from app import tradovate_client as trvt
from app.models import Session, Order

log = logging.getLogger(__name__)

COVERAGE_CHECK_INTERVAL_SEC = 30


def start():
    """Spawn the watchdog thread. Call once at Flask startup."""
    t = threading.Thread(target=_loop, name="coverage-watchdog", daemon=True)
    t.start()
    log.info(f"coverage watchdog started (interval={COVERAGE_CHECK_INTERVAL_SEC}s)")


def _loop():
    while True:
        try:
            check_once()
        except Exception as e:
            log.warning(f"coverage check failed (will retry): {e}")
        time.sleep(COVERAGE_CHECK_INTERVAL_SEC)


def check_once() -> dict:
    """One coverage check. Returns dict {contract_id: {pos, stop_cover, ok}}."""
    positions = trvt.get_positions()

    net_pos = {}
    for p in positions:
        nps = p.get("netPos") or 0
        if nps == 0:
            continue
        cid = p.get("contractId")
        if cid is not None:
            net_pos[cid] = nps

    if not net_pos:
        return {}

    working_trvt_ids = {
        o.get("id") for o in trvt.get_orders()
        if o.get("ordStatus") == "Working" and o.get("id")
    }

    stop_qty_by_action = defaultdict(int)
    with Session() as s:
        rows = s.query(Order).filter(
            Order.leg.in_(("stop_A", "stop_B"))
        ).all()
    for r in rows:
        if not r.trvt_order_id:
            continue
        if r.trvt_order_id not in working_trvt_ids:
            continue
        stop_qty_by_action[r.action] += r.qty

    summary = {}
    any_gap = False
    for cid, pos in net_pos.items():
        is_long = pos > 0
        pos_abs = abs(pos)
        cover = stop_qty_by_action["Sell" if is_long else "Buy"]
        ok = cover >= pos_abs
        summary[cid] = {"pos": pos, "stop_cover": cover, "ok": ok}

        if not ok:
            any_gap = True
            log.error(
                f"BRACKET COVERAGE GAP: contract={cid} "
                f"side={'long' if is_long else 'short'} "
                f"position_qty={pos_abs} stop_coverage_qty={cover} "
                f"uncovered={pos_abs - cover}"
            )

    if not any_gap:
        details = ", ".join(
            f"contract={cid} pos={s['pos']} stop={s['stop_cover']}"
            for cid, s in summary.items()
        )
        log.info(f"coverage OK: {details}")

    return summary
