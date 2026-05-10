# Tradovate Connector — System Overview

A guide to how the system works conceptually. Written for the person who built it (or maintains it) — not technical reference, just clear thinking about what the pieces do and why.

---

## What This System Is

A piece of software that runs 24/7 on a small Linux server in the cloud. Its only job is to receive trading instructions from a TradingView indicator and execute them against a futures broker (Tradovate). It does this autonomously — no human in the loop once it's running.

**The big picture flow:**

```
TradingView (AlKa Pine Script indicator on a chart)
   │
   │ "place this order" / "cancel this order"
   │ as JSON via HTTPS webhook
   ▼
Lightsail Server (this system)
   │
   │ translate AlKa's JSON into Tradovate's API calls
   ▼
Tradovate (broker)
   │
   │ orders placed, fills happen, positions open and close
   ▼
Money moves (or, in demo mode, simulated money moves)
```

Three independent systems, three different vocabularies. This connector is the translator in the middle.

---

## Why It's Built This Way

A natural question: why not have AlKa send orders directly to Tradovate? The answer is that they don't speak the same language. AlKa speaks "TradingView webhook JSON" — its own conventions about how to describe orders, brackets, and lifecycle. Tradovate speaks "Tradovate REST API" — its own conventions about endpoints, parameters, and order types. The connector exists to translate between them.

The translation isn't trivial:
- AlKa thinks in terms of trade ideas with multiple lifecycle stages (entry → break-even adjustment → exit). Tradovate thinks in terms of individual orders.
- AlKa fires updates as separate alerts (cancel old, place new). The connector has to decide whether to cancel-and-replace or modify in place.
- AlKa expresses bracket orders as a parent + targets/stops. Tradovate expresses them as OCO (one-cancels-other) pairs that need to be assembled at the right moment.
- AlKa identifies orders with its own string IDs (like `s3_SBO_LO_L_IswH_b17_885`). Tradovate identifies them with integer IDs (like `437764202363`). Someone has to keep track of both.

That's what the connector does.

---

## The Files And What They Do

The system lives in `~/tradovate/` on the Lightsail server. Inside that directory, the structure separates production code from configuration from utility scripts.

### Production Code (`~/tradovate/app/`)

Everything in this folder runs as part of the long-lived service. If you delete or break a file in here, the system breaks.

**`alka_parser.py`** — The translator's vocabulary lookup. This is the only file in the entire system that knows what AlKa's JSON fields are called. When AlKa sends `{"action":"place_stop","side":"long","price":7400,...}`, this file converts it into an internal Python dictionary with standardized field names that the rest of the system uses. **If AlKa changes its JSON format, this is the only file that needs editing.**

**`tradovate_client.py`** — The translator's vocabulary lookup, other side. This file knows how to talk to Tradovate's API: how to authenticate, how to format an order placement request, how to query for positions, how to cancel an order. The rest of the system never calls Tradovate directly — it always goes through this file.

**`symbols.py`** — A tiny lookup table. AlKa might say the ticker is `MES` or `MES1!`. Tradovate wants `MESM6` (June 2026 contract) or `MESU6` (September 2026 contract). This file translates. Updated quarterly when futures contracts roll.

**`order_router.py`** — The decision-maker. When a translated AlKa instruction comes in, this file decides what to do. For a "place" instruction, it tells `tradovate_client` to place the order and records the result. For a "cancel" instruction, it figures out whether the order being cancelled is still resting (just cancel it on Tradovate) or has already filled (need to flatten the resulting position). For "move stop to break-even," it cancels the existing protective stop and places a new one.

**`fill_monitor.py`** — The watcher. This file runs as a background thread and polls Tradovate every 3 seconds asking "did anything happen?" When it sees a parent order has filled (turned into a position), it triggers OCO bracket child placement — placing the take-profit and stop-loss orders that protect the position. When it sees those children fill or cancel, it updates the database accordingly. This is the file that turns "an order filled" into "the right protective orders now exist."

**`coverage_watchdog.py`** — The safety net. This file runs as another background thread and checks every 30 seconds: "for every position currently open, is there enough working stop-loss order quantity to fully cover it?" If not, it logs an ERROR. This catches the worst-case scenario: an open position with no protection. It doesn't take action automatically (v1 design choice) — it just shouts loudly so a human can intervene.

**`flask_app.py`** — The receptionist. This file is what TradingView talks to. When AlKa fires a webhook, it lands at this file's `/webhook` endpoint. The receptionist quickly logs the inbound message, splits it into individual instructions, queues them for processing, and returns "OK" to TradingView in milliseconds. The actual broker work happens on a separate thread so the webhook response is never delayed by API latency. Also exposes `/health` for monitoring.

**`models.py`** — The clerk. Every alert received, every order placed, every fill that happens — all of it gets written to a SQLite database by this file. SQLite is essentially the system's filing cabinet: a permanent record of every event, with three tables for alerts, orders, and fills.

### Configuration (`~/tradovate/config/`)

**`settings.py`** — Reads environment variables and provides them to the rest of the system. The single place that bridges the `.env` file to the running code. Nothing else in the system reads `.env` directly — everything imports its values from here.

### Secrets (`~/tradovate/.env`)

Plain text file containing credentials and configuration. File permissions are `chmod 600` (only the file owner can read it). This is where:
- Tradovate username, password, CID, and secret live
- The device ID (a unique string Tradovate associates with this server)
- The account name (which sub-account to route orders to)
- Symbol mapping (which contract month is currently active)
- Risk limits, intervals, etc.

**This file is the only one that needs editing during routine operations** — when credentials change, when the contract rolls, etc.

### Utility Scripts (top level of `~/tradovate/`)

These don't run as part of the service. They're tools you run manually when you need them.

- **`reconcile.py`** — Compares a TradingView CSV alert log against system state. Run it to find out whether what TV thinks happened matches what actually happened.
- **`forensics.py`** — Examines bracket child orders for filled parents. Useful when you suspect a fill didn't get its protective orders.
- **`flatten_now.py`** — Panic button. Cancels everything working, closes all positions, returns to flat. Doesn't touch the database; broker-side cleanup only.
- **`analyze_day.py`** — Comprehensive day analyzer. For each TV alert, classifies the lifecycle outcome (closed at profit, closed at loss, currently open, cancelled, lost in delivery, etc.) and prints a summary.

### Database (`~/tradovate/tradovate.db`)

SQLite file with three tables:

**`alerts`** — Every inbound webhook chunk. Whether it parsed successfully or not, whether it became an order or not, the raw text and parsed fields land here. This is the audit trail.

**`orders`** — Every order the system tried to place. Each row has the AlKa ID (string), the Tradovate ID (integer, after placement), the leg label (`parent`, `tp1`, `stop_A`, etc.), and the current status. Cross-references between AlKa's world and Tradovate's world.

**`fills`** — Every fill the system has ever seen. Permanent — never deleted. This is your historical record of every trade that completed. Tradovate doesn't keep fill history forever; this table does.

The database file also produces two companion files: `tradovate.db-wal` (write-ahead log) and `tradovate.db-shm` (shared memory). These are SQLite's normal operation files. Don't delete them while the service is running.

---

## How A Trade Actually Flows Through

Tracing a single trade from AlKa to closure to understand the dance:

**Step 1 — AlKa fires an alert.** TradingView posts JSON to our webhook URL. The body might contain a `place_limit` action with a price, a quantity, a stop, take-profit levels, and an alka_id like `s3_SBO_LO_L_IswH_b17_885`.

**Step 2 — Receptionist receives.** `flask_app.py` reads the body, splits on the `|~|` separator (AlKa batches multiple instructions in one webhook), and for each chunk, asks the parser to convert it.

**Step 3 — Parser translates.** `alka_parser.py` reads AlKa's JSON and produces a clean internal dictionary. Returns it.

**Step 4 — Receptionist logs and queues.** `flask_app.py` writes the alert to the SQLite `alerts` table, puts the parsed dictionary on an in-memory queue, and returns 200 to TradingView.

**Step 5 — Worker thread picks up.** A separate thread inside the same process pulls the dictionary off the queue and calls `order_router.dispatch()`.

**Step 6 — Router places the parent order.** `order_router.py` writes a row to the `orders` table marking this as a parent, then asks `tradovate_client.py` to place the actual order. Tradovate returns an order ID. The router updates the SQLite row to bind that ID. At this point the parent order is resting on Tradovate, waiting for its trigger price.

**Step 7 — Time passes.** Could be seconds, minutes, hours. The parent waits.

**Step 8 — Market triggers the order.** Price reaches the entry trigger. Tradovate fills the parent order. The position is now open.

**Step 9 — Fill monitor notices.** `fill_monitor.py`'s 3-second poll sees the parent's status changed from `Working` to `Filled`. It logs the fill to the SQLite `fills` table.

**Step 10 — Bracket children get placed.** Because the parent has bracket parameters stored on it (stop, tp1, tp2, mm1_pct), the fill monitor calculates the right OCO structure and tells `tradovate_client.py` to place those orders. Tradovate returns IDs for each child. The fill monitor writes new rows to the `orders` table for each child, with their IDs bound.

**Step 11 — Position is now protected.** A take-profit order and a stop-loss order are both resting on Tradovate, in an OCO pair. Whichever fires first will cancel the other.

**Step 12 — One of them fires.** Eventually price reaches either the TP or the stop. That child fills, the position closes, and Tradovate auto-cancels the OCO sibling.

**Step 13 — Fill monitor notices again.** It sees the child filled, logs to `fills`, sees the sibling cancelled. The trade is done.

**Step 14 — Coverage watchdog.** Throughout steps 8-12, the watchdog has been doing its 30-second checks. While the position was open, it would have logged `coverage OK: pos=4 stop=4 ok=True`. After the trade closed (step 12), it sees the position is gone and goes silent again.

**Throughout all of this:** SQLite is the running journal. Every state change gets written. If you query the database after the fact, you have a complete audit trail.

---

## How The Tradovate API Works (Non-Technical)

Tradovate's API is like calling a help desk: you make a request, you get a response. Each request has to prove who you are.

### Authentication

When the system first starts, it makes a "login" call to Tradovate with a username, password, app identifier, and API key. Tradovate responds with a token — a long string of characters. For the next ~80 minutes, that token is the proof of identity for any other API call. Before the token expires, the system gets a fresh one. This happens automatically; no manual intervention.

The system also passes a "device ID" — a string we made up that uniquely identifies our server. Tradovate ties device approval to this string. On a brand new device, Tradovate may require a one-time email approval. Once approved, the device ID grants access automatically thereafter.

### Order placement

When the system wants to place an order, it sends a POST request to Tradovate's "placeorder" endpoint with: account, symbol, action (Buy/Sell), order type (Market/Limit/Stop), quantity, and price. Tradovate accepts (returns 200 with an order ID) or rejects (returns an error).

Acceptance does NOT mean the order was filled — it means Tradovate received it. The order's actual fate (filled, cancelled, rejected at the exchange level) is determined later. We find out by polling.

### OCO orders

OCO stands for "One Cancels Other." Two orders that travel together — when one fills, the other automatically cancels. We use this for bracket children: a take-profit limit order paired with a stop-loss order. Whichever the market hits first fires; the other goes away on its own.

Tradovate's `placeoco` endpoint takes both orders in a single request and returns two IDs: the primary leg and the OCO sibling. The system captures both IDs and ties them to leg labels in the database.

### Polling for state

There's no real-time push from Tradovate (in v1 — websockets are a v2 plan). To learn what's happened, the system polls every 3 seconds, asking "what's the current state of orders for our account?" It compares what it sees against what it remembered, and any state transitions trigger downstream logic. This poll-driven model is simpler than push, with the trade-off that there's a few-second lag between "thing happened" and "system knows about it." For v1 it's enough.

### Rate limits

Tradovate enforces rate limits on certain endpoints — particularly `accesstokenrequest`. Hitting it too fast triggers HTTP 429 "Too Many Requests" responses. The production service is fine because it caches the token and refreshes once every ~70 minutes. Diagnostic scripts run from the command line each create a fresh process and a fresh auth call, which can stack up if you run several in quick succession. If that happens, wait 60 seconds and retry.

### Things Tradovate doesn't do well

- **List endpoint missing fields.** The `/order/list` endpoint returns OCO child orders with `orderType=None`, `qty=None`, `price=None`. Only the ID, action, and status are reliable. To get the full details of a child, you have to fetch it specifically by ID via `/order/item`. The system works around this by storing details in SQLite at placement time.

- **Asynchronous rejection.** Some orders return 200 ("accepted") on placement, then later transition to `Rejected` status without obvious reason. The actual rejection text lives at a different endpoint (`/commandReport/deps?masterid=...`). The system queries this when it needs the rejection reason.

- **Session closure rejection.** During market maintenance windows (4-5 PM ET for futures), orders get rejected with `SessionClosed`. There's no way to know the market is closed except by trying. The system just lets the rejection propagate and shows up in the journal.

---

## How The Trading Account Is Kept Square

This is the most important operational concept: at any moment, the account should not have an open position larger than the total quantity of working stop-loss orders covering it.

### Why this matters

A futures position without a stop-loss is exposed to unlimited downside. If price moves against you while you're not watching, losses accumulate. Stop-loss orders are how you bound that risk: they automatically close the position when price reaches a level you've defined.

In a healthy state, every contract you're long has a corresponding stop somewhere ready to close it. The system enforces this by placing brackets immediately after a parent fills.

### When things can drift

Several scenarios can produce a position with insufficient stop coverage:

- **You manually cancel a child in the Tradovate UI** without flattening the position. Now the position has fewer stops than contracts.
- **Tradovate auto-cancels an OCO child** because of position-conflict rules. This is rare but possible.
- **A take-profit fires partially** — for example, on a 4-contract long with a 2-contract TP, the TP fires (closing 2 contracts) but the matching stop-A also auto-cancels its sibling logic. You're left with 2 contracts long and only stop_B (sized for the runner) protecting them. Coverage technically still exists but only partially.
- **The connector restarts during a fill window.** If a parent fills while the service is down, the brackets don't get placed. Once the service comes back, the position sits exposed until manual intervention.

### How the watchdog catches this

`coverage_watchdog.py` runs every 30 seconds. It pulls the current open positions from Tradovate, then queries SQLite for the working stop-loss children with bound Tradovate IDs, then cross-references those IDs against Tradovate's working orders set. The result: a count of "actually live stop quantity" vs "current position quantity." If the position quantity exceeds the stop quantity, it logs an ERROR.

The log line looks like this:

```
BRACKET COVERAGE GAP: contract=4327108 side=long position_qty=4 stop_coverage_qty=2 uncovered=2
```

This is the alarm. Within 30 seconds of a gap appearing, the journal will show it. You can grep for `BRACKET COVERAGE GAP` to find any history of gaps.

When the system is healthy with positions open, the watchdog logs `coverage OK: contract=N pos=N stop=N` once per check. That's the heartbeat saying "still safe."

### What to do when a gap appears

In v1, the watchdog only logs. It doesn't take action. Three options when you see a gap:

1. **Place a manual stop in Tradovate UI** to cover the uncovered portion of the position.
2. **Flatten the position** with the panic button (`flatten_now.py`). Loses the position but eliminates risk.
3. **Investigate first if you have time** — sometimes the gap is transient (Tradovate eventually-consistent state), sometimes it's a real broken state.

For paper trading, option 2 is fine and easy. For live trading, option 1 may make more sense if you understand why the gap happened.

### The v2 plan

A future version will:
- Send Telegram alerts on coverage gaps so you don't have to be at the screen
- Auto-flatten if the gap persists for 3+ checks (90 seconds), trading position certainty for protection

---

## How To Change Accounts

This is what you'd do whenever Tradovate credentials change: regenerated API key, switched from demo to live, opened a new sub-account, etc.

The process is essentially editing one file (`.env`) and restarting the service.

### Before you start

Have these ready:
- New API username
- New API password (the dedicated API password, not your login password)
- New CID (integer, from the Tradovate API key page)
- New Secret (UUID, shown once at key generation — you cannot retrieve it later)
- New account name (the name string, not the integer ID)

If you don't have all five, don't proceed. The Secret in particular is unrecoverable; if you lost it, you have to revoke and regenerate the key first.

### The procedure

**Stop the service** so no traffic is processed during the swap:

```bash
sudo systemctl stop tradovate
```

**Backup the current `.env`** in case you need to roll back:

```bash
cp ~/tradovate/.env ~/tradovate/.env.backup-$(date +%Y%m%d)
```

**Edit `.env`** to update the five fields:

```bash
nano ~/tradovate/.env
```

Update lines:
- `TRVT_USER=`
- `TRVT_PASS=`
- `TRVT_CID=`
- `TRVT_SECRET=`
- `TRVT_ACCOUNT_NAME=`

Leave everything else alone. In particular, do NOT change `TRVT_DEVICE_ID` — Tradovate ties device approval to that string, and changing it will trigger a re-approval flow.

**Test the new credentials** before starting the service:

```bash
cd ~/tradovate && source venv/bin/activate
python3 -c "
import sys; sys.path.insert(0,'.')
from app import tradovate_client as trvt
print('token:', len(trvt.get_token()), 'chars')
print('account:', trvt.get_account())
"
```

If this prints a token length and account info, you're good. If it errors, fix `.env` before starting the service.

**Start the service:**

```bash
sudo systemctl start tradovate
```

**Verify clean startup:**

```bash
sudo journalctl -u tradovate -n 15 --no-pager
```

Look for:
- "Tradovate token refreshed"
- "Tradovate account: id=<NEW_ID> name=<NEW_NAME>"
- "Tradovate auth OK at startup"
- "fill monitor started"
- "coverage watchdog started"

If all five appear in order, the swap worked.

### Note about the database

When you switch accounts, you do NOT need to wipe the SQLite database. Old rows are still there as historical record but won't conflict with new activity. The new account will simply add new rows alongside the old ones. Reconciliation and analysis tools will still work because they filter by date or alka_id.

If at some point you find the cross-account history confusing, you can either start a new database file (rename the old one, restart) or filter your queries by date. But this is rarely needed.

### What if you also want to switch demo↔live

The endpoint URL is in `.env` as `TRVT_BASE_URL`. Demo is `https://demo.tradovateapi.com/v1`, live is `https://live.tradovateapi.com/v1`. Change that line, change credentials to live ones, restart.

**Important caveat for going live:** the v1 system supports longs-only on a single account. AlKa's design assumes separate sub-accounts for long and short to handle CME's wash trade rules. Until the long/short routing feature is built (v2 backlog), you should not run both directions on a single live account. Demo is fine for any direction because no real wash trade applies.

---

## How The Webhook Path Works

When TradingView fires an alert, here's the path:

1. **TradingView's servers** make an HTTPS POST request to the URL you've configured in the alert (yours is `http://34.237.223.206/webhook` — note: HTTP, not HTTPS, in v1).

2. **AWS routing** carries the request to your Lightsail server's IP address.

3. **Nginx** is the first piece of software to see it. Nginx is configured with two rules for the webhook path: an IP allowlist and a rate limit. The IP allowlist contains TradingView's four documented webhook source IPs (`52.89.214.238`, `34.212.75.30`, `54.218.53.128`, `52.32.178.7`). Anything from another IP gets a 403 Forbidden response. The rate limit caps requests at 30 per minute per source IP — protection against runaway alert spam.

4. **Nginx forwards** the request to gunicorn (the Python web server) on port 5000, on the local network only. Port 5000 is not exposed to the internet.

5. **Gunicorn passes** the request to the Flask app inside the Python process.

6. **Flask** runs the `/webhook` handler, which logs the alert, queues it, and returns 200.

The whole front-half of this should complete in under 50 milliseconds. The actual broker work happens off the request thread.

### Why it's HTTP and not HTTPS

HTTPS requires a certificate, and Let's Encrypt won't issue certificates for bare IP addresses — only for domain names. To run HTTPS you need to register a domain (a few dollars a year), point a DNS A record at the Lightsail IP, and run certbot to get a cert. v1 skipped this for simplicity.

The threat model in v1: Nginx's IP allowlist limits inbound traffic to TradingView's IPs only. Random scanners and replay attempts from other IPs get blocked. AlKa's payload doesn't contain any credentials, only trading intent. So a network observer along the path could see your trade signals, but couldn't impersonate TradingView (without spoofing TV's source IP) and couldn't extract anything that would let them log into Tradovate. For demo trading this is acceptable. For live trading, HTTPS is on the v2 list.

---

## How The System Stays Running

The system is designed to run unattended for weeks at a time. Several mechanisms support this:

**systemd manages gunicorn.** The Linux service manager (systemd) is configured to run the connector. If gunicorn crashes for any reason — Python exception, segfault, OOM, anything — systemd restarts it within 10 seconds. If the server reboots (planned or unplanned), systemd starts the connector automatically when the OS comes back. About 20 seconds from boot to fully operational.

**Token refresh.** The Tradovate auth token expires every 80 minutes. The connector refreshes it automatically at the 70-minute mark. No manual intervention required.

**Auto-reconnect on Tradovate hiccups.** If a Tradovate API call fails (network blip, transient 500 error), the connector logs a warning and continues. The next poll usually succeeds.

**Logging.** Everything significant is logged to systemd's journal. You can see the live stream with `journalctl -u tradovate -f`, or query historical events. Logs persist across restarts.

**Database reliability.** SQLite uses WAL (write-ahead log) mode, which means writes don't block reads and the database stays consistent even if the process is killed mid-write. The database file is essentially crash-safe.

### What can take it down

Few things, and most are recoverable:

- **AWS Lightsail outage.** Your Lightsail instance is offline. Any TV alerts during the outage are lost (TradingView is at-most-once delivery). When AWS recovers, the connector restarts automatically.
- **Tradovate API outage.** The connector keeps retrying, alerts get queued and processed when Tradovate comes back. Some queued alerts may have stale relevance by then.
- **Bug in your code change.** If you push code that has a syntax error or import failure, gunicorn won't start. systemd will keep retrying every 10 seconds. The journal will show the Python traceback.
- **Disk full.** The SQLite database grows over time; logs grow too. On a $5 Lightsail tier (~20GB disk), this would take many years. Not a near-term concern.
- **Lost API entitlement.** If your Tradovate API subscription lapses or your account gets restricted, all auth calls fail. The connector keeps trying. You'd notice via the `/health` endpoint reporting `tradovate_auth: false` and orders being rejected.

### How to know if it's healthy

Two quick checks any time:

```bash
# Service running?
sudo systemctl status tradovate

# API accessible?
curl -s http://localhost/health
```

The first should show `Active: active (running)`. The second should return `{"status":"ok","tradovate_auth":true}`.

For ongoing real-time visibility:

```bash
sudo journalctl -u tradovate -f | grep -E "PARENT placed|FILLED|BRACKET assembled|coverage OK|COVERAGE GAP|ERROR"
```

That stream tells you about every meaningful event. Watch it during active trading periods to see the system at work.

---

## How To Operate Day-To-Day

The intended steady state is: the system runs by itself. You don't touch it daily.

### Things that ARE part of routine operations:

- **Watching the journal stream** during active AlKa trading periods, especially if you're new to the system or just made a code change.
- **Running `analyze_day.py`** at the end of a trading session to verify everything went as expected. Takes 10 seconds.
- **Backing up the SQLite database** weekly. It's your fill history; losing it loses your trade record.
- **Updating the symbol map** quarterly when MES rolls to the next contract month.

### Things that are NOT part of routine operations:

- Touching code files (only when fixing bugs or adding features).
- Restarting the service (only when applying changes).
- Querying SQLite (only when investigating something specific).
- Touching the database file directly (never, except for the backup copy).

### Calendar of events

| Frequency | Event | Action |
|---|---|---|
| Continuous | AlKa fires alerts | None — system handles it |
| Continuous | Service runs | None — systemd manages it |
| Every 80 min | Token refresh | None — automatic |
| Daily | New session opens | None — system handles it |
| Weekly | DB backup | Run scp from laptop |
| Quarterly | Contract roll | Update `.env`, restart service |
| As needed | Credential change | Update `.env`, test, restart |
| As needed | Code change | Edit, restart, verify in journal |

---

## What Failure Looks Like

The system is designed to make failures visible. Here are the patterns you might see:

**Symptom: `/health` returns `tradovate_auth: false`**
- Auth is failing. Check the journal for the specific error. Likely causes: lapsed subscription, password change you didn't update, account suspension. The connector keeps trying.

**Symptom: `BRACKET COVERAGE GAP` in journal**
- A position has insufficient stop coverage. Investigate: was a child cancelled manually? Did Tradovate cancel one? Open the Tradovate UI and look. Either re-place a stop or flatten the position.

**Symptom: `parse failed: unknown action: 'XXX'`**
- AlKa is sending an action type our parser doesn't know about. The system logged the alert but didn't act on it. You'll need to extend `alka_parser.py` to handle the new action.

**Symptom: `place_order returned no orderId`**
- Tradovate accepted the request but later rejected it. Common causes: SessionClosed (market hours), invalid price (stop below market), account restrictions. Query `/commandReport/deps?masterid=N` for the rejection text.

**Symptom: Orders disappear from Tradovate that we didn't cancel**
- Tradovate's auto-OCO logic, position-conflict logic, or someone manually cancelled them in the UI. Check the journal for our cancel events vs. unexplained transitions. The watchdog will catch position-coverage problems even if order-tracking gets confused.

**Symptom: Service won't start (systemd shows failed)**
- Python error during boot. Check `sudo journalctl -u tradovate -n 50` for the traceback. Likely causes: syntax error in a file you just edited, missing import, `.env` formatting problem. Fix the issue, restart.

**Symptom: 429 Too Many Requests on diagnostic scripts**
- You've run too many auth-touching scripts in a short window. Wait 60 seconds. Production service is unaffected.

**Symptom: TradingView delivery shows "failed"**
- Network issue between TV and Lightsail, or your server was down at that moment. TradingView retries some classes of failure but not all. Some alerts may be permanently lost. The reconciliation tools (`reconcile.py`, `analyze_day.py`) help you find which.

---

## What Comes Next

The v2 backlog reflects what we've learned operating v1. In rough priority order:

1. **Telegram notifications** for coverage gaps and other significant events. Journal logs are useful only if someone's watching.
2. **Auto-flatten** if a coverage gap persists for 3+ watchdog checks (90+ seconds).
3. **Better rejection logging.** Query `commandReport` automatically when an order rejects, log the human-readable reason.
4. **Session-awareness.** Check market hours before placing orders during near-close periods.
5. **Long/short sub-account routing.** Required for live two-sided trading.
6. **WebSocket fill subscription.** Replaces 3-second polling with sub-second push notifications.
7. **HTTPS via domain + Let's Encrypt.** Encrypts the webhook traffic.
8. **Restart-time recovery.** On startup, query Tradovate's current state and reconcile any drift.
9. **R3 amend** action support.
10. **Plain-text signal alert forwarding** (pipe non-JSON alerts to a Telegram channel for human review).
11. **Dedupe protection** so duplicate alka_ids don't insert duplicate parent rows.

None of these are urgent. v1 with its current safety net (coverage watchdog) is functional and safe for paper trading.

---

## What This System Is Not

Worth being explicit about scope:

- **It's not a trading strategy.** AlKa is the strategy. This system executes whatever AlKa tells it to. If AlKa is wrong, this system faithfully reflects the wrongness.

- **It's not a position manager.** It doesn't decide when to take profits, when to add to positions, or when to exit. AlKa decides; this executes.

- **It's not a risk manager.** Beyond the coverage watchdog (which only logs, not acts), it doesn't enforce daily loss limits, position size caps, or drawdown rules. Those are AlKa's responsibility (or something to add in v2).

- **It's not a broker.** It's a translator between TradingView and Tradovate. Tradovate is the broker. If Tradovate has a bad day, this system has a bad day.

- **It's not real-time.** There's a 3-second polling lag for fills, a 30-second cycle for coverage checks. Truly low-latency systems don't poll; they subscribe. v2 adds websockets.

- **It's not bullet-proof.** Bugs happen. The day-one bug (NULL trvt_order_ids on bracket children) was real and lived in the system for a full session of real fills before being caught. v1 is "good enough to safely run paper trades and learn." Live trading raises the bar significantly.

---

## A Note On Ongoing Maintenance

This system, like any piece of software talking to two external APIs, will need attention over time. Some sources of change:

- **AlKa schema.** AlKa could emit new action types, rename fields, change semantics. The connector's parser is the single point of impact, but you have to actually edit it when something new appears.
- **Tradovate API.** Endpoints could change, response shapes could shift, new required fields could appear. The Tradovate client wraps these; minor changes typically only affect that file.
- **TradingView webhook IPs.** TradingView publishes a list of IPs they post webhooks from. They occasionally rotate. Verify against [https://www.tradingview.com/support/solutions/43000529348](https://www.tradingview.com/support/solutions/43000529348) periodically.
- **Symbol rolls.** Every 3 months for futures. Calendar reminder is your friend.
- **Lightsail OS updates.** Ubuntu 24.04 LTS is supported until 2029. Beyond that, you'd need to upgrade or migrate.
- **Python version.** The current setup uses Python 3.12. Future Python versions may deprecate things. Recheck every couple of years.

The good news: each of these is a routine maintenance event, not a redesign. The architecture is stable. What changes is the data and the integrations.

---

*This document describes v1 of the Tradovate Connector. Updated 2026-05-07.*
