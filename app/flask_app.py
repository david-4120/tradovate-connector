"""
Flask webhook receiver.

Routes:
  POST /webhook  — receive AlKa-batched JSON, queue actions, return 200 fast
  GET  /health   — uptime + Tradovate auth status

Background workers (daemon threads, started at module import):
  - Action worker     : drains the queue, calls order_router.dispatch()
  - Fill monitor      : polls Tradovate /order/list every FILL_POLL_INTERVAL_SEC
  - Coverage watchdog : verifies position has stop coverage every COVERAGE_CHECK_INTERVAL_SEC

The webhook handler returns 200 quickly because TradingView is at-most-once.
A slow response risks losing alerts. All real broker work happens off the
request thread.
"""
import logging
import queue
import threading

from flask import Flask, request, jsonify

from app.alka_parser import split_webhook_body, parse_chunk
from app.order_router import dispatch
from app.fill_monitor import start as start_fill_monitor
from app.coverage_watchdog import start as start_coverage_watchdog
from app.tradovate_client import get_token, get_account
from app.models import log_alert
from config.settings import WORKER_TIMEOUT_SEC

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

app = Flask(__name__)
_action_queue: queue.Queue = queue.Queue()


# ── Background worker ─────────────────────────────────────────────────────────

def _worker_loop():
    """Drain the queue, dispatching each parsed dict to the order router."""
    while True:
        msg = _action_queue.get()
        try:
            dispatch(msg)
        except Exception as e:
            log.exception(f"dispatch failed for {msg}: {e}")
        finally:
            _action_queue.task_done()


def _start_workers():
    """Verify Tradovate is reachable, then spawn worker threads."""
    try:
        get_token()
        get_account()
        log.info("Tradovate auth OK at startup")
    except Exception as e:
        log.error(f"Tradovate auth FAILED at startup: {e}")
        # Don't abort. The worker thread is forgiving; once Tradovate comes
        # back, dispatches will succeed. /health will report degraded.

    threading.Thread(target=_worker_loop, name="action-worker",
                     daemon=True).start()
    start_fill_monitor()
    start_coverage_watchdog()


_start_workers()


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/webhook", methods=["POST"])
def webhook():
    """
    Receive an AlKa webhook body. Split on |~|, parse each chunk, queue
    the resulting internal dicts. Return 200 quickly.
    """
    body = request.get_data(as_text=True) or ""
    log.info(f"webhook: {len(body)} bytes from {request.remote_addr}")

    n_actions = 0
    n_signals = 0
    n_errors  = 0

    for chunk, is_json in split_webhook_body(body):
        if not is_json:
            log_alert(chunk, is_json=False)
            log.info(f"signal alert (logged, not executed): {chunk[:120]!r}")
            n_signals += 1
            continue

        try:
            for parsed in parse_chunk(chunk):
                log_alert(chunk, is_json=True, parsed=parsed)
                _action_queue.put(parsed)
                n_actions += 1
        except Exception as e:
            log_alert(chunk, is_json=True)
            log.error(f"parse failed: {e}  chunk={chunk[:200]}")
            n_errors += 1

    return jsonify({
        "status":   "queued",
        "actions":  n_actions,
        "signals":  n_signals,
        "errors":   n_errors,
    }), 200


@app.route("/health")
def health():
    """Return service status. Used by external monitors and humans."""
    try:
        get_token()
        return jsonify({"status": "ok", "tradovate_auth": True}), 200
    except Exception as e:
        return jsonify({
            "status":          "degraded",
            "tradovate_auth":  False,
            "error":           str(e),
        }), 200
