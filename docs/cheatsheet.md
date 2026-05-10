# Tradovate Connector — Operational Cheat Sheet

**Server:** `34.237.223.206` (AWS Lightsail, Ubuntu 24.04 LTS)
**SSH key:** `auto.pem`
**Project root:** `~/tradovate/`
**Service name:** `tradovate.service`
**Account:** `DEMO76091` (id `44015881`) — paper, longs only
**Front contract:** `MESM6` (June 2026, expires Friday June 19, 2026)

---

## SSH In

```bash
ssh -i ~/.ssh/auto.pem ubuntu@34.237.223.206
```

---

## Service Control

```bash
sudo systemctl status tradovate          # is it running?
sudo systemctl restart tradovate         # apply .env or code changes
sudo systemctl stop tradovate            # take it down
sudo systemctl start tradovate           # bring it up
sudo systemctl reload nginx              # apply nginx config changes
```

A clean status response shows `Active: active (running)` and lists the gunicorn master/worker PIDs.

---

## Logs

**Use journalctl for everything live.** The `~/tradovate/logs/` files exist but buffer slowly.

```bash
# Live tail — primary diagnostic tool
sudo journalctl -u tradovate -f

# Last 50 lines, no follow
sudo journalctl -u tradovate -n 50

# Specific time window
sudo journalctl -u tradovate --since "5 minutes ago"
sudo journalctl -u tradovate --since "10:51" --until "11:00"
sudo journalctl -u tradovate --since today

# Errors only
sudo journalctl -u tradovate -p err

# Application lines only (skip gunicorn worker noise)
sudo journalctl -u tradovate -f | grep "app\."

# Watch for fills specifically
sudo journalctl -u tradovate -f | grep -E "PARENT placed|FILLED|BRACKET assembled|FLATTENED"
```

The file logs (`~/tradovate/logs/error.log`, `access.log`) are useful for backup and forensic review after journal rotation, but skip them for live diagnostics.

---

## Health Checks

```bash
# Is the webhook reachable?
curl -s http://localhost/health | python3 -m json.tool

# Tradovate auth still valid?
# (the /health route hits Tradovate auth as a side effect)
```

Expected response: `{"status": "ok", "tradovate_auth": true}`

---

## Database Queries

```bash
# Recent inbound webhook chunks (JSON + signal alerts)
sqlite3 ~/tradovate/tradovate.db \
  "SELECT received, action, alka_id FROM alerts ORDER BY received DESC LIMIT 20;"

# Recent orders with current status
sqlite3 ~/tradovate/tradovate.db \
  "SELECT submitted, alka_id, leg, status, qty, price FROM orders ORDER BY submitted DESC LIMIT 20;"

# Recent fills (the permanent fill record)
sqlite3 ~/tradovate/tradovate.db \
  "SELECT fill_time, alka_id, leg, fill_price, fill_qty FROM fills ORDER BY fill_time DESC LIMIT 20;"

# All orders for a specific alka_id (audit trail)
sqlite3 ~/tradovate/tradovate.db \
  "SELECT leg, status, trvt_order_id, qty, price FROM orders WHERE alka_id='THE_ID' ORDER BY id;"

# Counts (sanity check)
sqlite3 ~/tradovate/tradovate.db \
  "SELECT COUNT(*) FROM alerts; SELECT COUNT(*) FROM orders; SELECT COUNT(*) FROM fills;"
```

---

## Tradovate State (live, via API)

```bash
cd ~/tradovate && source venv/bin/activate

# Open positions and working orders
python3 -c "
import sys; sys.path.insert(0,'.')
from app import tradovate_client as trvt
positions = trvt.get_positions()
working = [o for o in trvt.get_orders() if o.get('ordStatus') == 'Working']
print(f'Open positions: {len([p for p in positions if (p.get(\"netPos\") or 0) != 0])}')
print(f'Working orders: {len(working)}')
for p in positions:
    if (p.get('netPos') or 0) != 0:
        print(f'  {p}')
for o in working:
    print(f'  order id={o[\"id\"]} status={o.get(\"ordStatus\")}')
"
```

---

## Backups

Run from your laptop, not the server:

```bash
# Backup the SQLite DB (your permanent fill history)
scp -i ~/.ssh/auto.pem \
    ubuntu@34.237.223.206:~/tradovate/tradovate.db \
    ~/backups/tradovate-$(date +%Y%m%d).db

# Backup the .env (secrets — keep offline)
scp -i ~/.ssh/auto.pem \
    ubuntu@34.237.223.206:~/tradovate/.env \
    ~/backups/tradovate.env.$(date +%Y%m%d)
```

A weekly cron on your laptop wouldn't be a bad idea once this is in steady state.

---

## Common Operational Tasks

### Quarterly contract roll

MES rolls every 3 months. Front-month codes:
- `MESM6` — Jun 2026 (expires Fri Jun 19, 2026)
- `MESU6` — Sep 2026 (expires Fri Sep 18, 2026)
- `MESZ6` — Dec 2026 (expires Fri Dec 19, 2026)
- `MESH7` — Mar 2027 (expires Fri Mar 20, 2027)

Roll about 1 week before expiry to align with where AlKa is charting.

```bash
nano ~/tradovate/.env
# Change: SYMBOL_MES=MESU6   (or whatever the next contract is)
sudo systemctl restart tradovate
sudo journalctl -u tradovate -f   # confirm clean restart
```

### Demo → live switch

**Don't do this until v2** (sub-account routing) is in place if you're running long+short. For longs-only, technically safe but still recommend full review of recent fill history first.

```bash
nano ~/tradovate/.env
# Change: TRVT_ENV=demo  →  TRVT_ENV=live
sudo systemctl restart tradovate
```

### Apply code changes

```bash
nano ~/tradovate/app/<file>.py     # edit
sudo systemctl restart tradovate    # apply
sudo journalctl -u tradovate -f     # verify clean startup
```

Restart drops any in-flight queued action (single-worker design). Restart during quiet times.

### Force-flatten everything (panic button)

```bash
cd ~/tradovate && source venv/bin/activate
python3 << 'EOF'
import sys; sys.path.insert(0,'.')
from app import tradovate_client as trvt
from app.symbols import to_trvt_symbol
SYMBOL = to_trvt_symbol("MES1!")
for o in trvt.get_orders():
    if o.get("ordStatus") == "Working":
        try: trvt.cancel_order(o["id"]); print(f"cancelled {o['id']}")
        except Exception as e: print(f"  failed: {e}")
for p in trvt.get_positions():
    nps = p.get("netPos") or 0
    if nps != 0:
        side = "Sell" if nps > 0 else "Buy"
        trvt.place_order(SYMBOL, side, abs(nps), "Market")
        print(f"flattened {nps}")
print("done")
EOF
```

This does NOT touch SQLite — it's broker-side cleanup only. SQLite still has the parent rows, which is fine.

---

## Troubleshooting Quick Reference

| Symptom | First check |
|---|---|
| `/health` says `tradovate_auth: false` | `sudo journalctl -u tradovate -n 50` for auth errors |
| Service shows `failed` | `sudo systemctl status tradovate` — read the last 10 lines |
| Order placed in SQLite but never on Tradovate | grep journal for `place_order returned no orderId` |
| `WARNING: unmapped ticker 'XXX'` | AlKa is sending an unexpected ticker — add to `SYMBOL_MAP` in `config/settings.py` |
| Webhook returns 403 from outside | Caller's IP not in nginx allowlist — TradingView IPs are: 52.89.214.238, 34.212.75.30, 54.218.53.128, 52.32.178.7 |
| Working orders don't bind `trvt_order_id` in SQLite | OCO API doesn't return child IDs — fill monitor populates them on next poll. Wait 3-5s. |
| Fill monitor not detecting fills | grep journal for `fill monitor`, confirm thread is running |
| Service restarts in a loop | `sudo journalctl -u tradovate -n 100` — likely Python import error or `.env` problem |

---

## File Layout

```
~/tradovate/
├── .env                              # Secrets, chmod 600
├── tradovate.db                      # SQLite, WAL mode
├── config/
│   ├── __init__.py
│   └── settings.py                   # All settings (reads .env)
├── app/
│   ├── __init__.py
│   ├── alka_parser.py                # AlKa JSON → internal dicts (the only schema isolation file)
│   ├── tradovate_client.py           # Tradovate REST API wrapper
│   ├── symbols.py                    # Ticker translation
│   ├── order_router.py               # Internal dicts → broker calls
│   ├── fill_monitor.py               # Background fill detection + bracket assembly
│   ├── flask_app.py                  # HTTP entrypoint, queue, worker thread
│   └── models.py                     # SQLite schema + helpers
├── logs/
│   ├── access.log                    # Gunicorn HTTP access log
│   └── error.log                     # Gunicorn error log (use journalctl instead for live)
└── venv/                             # Python virtualenv

/etc/nginx/sites-available/tradovate  # IP allowlist + rate limit + reverse proxy
/etc/systemd/system/tradovate.service # Auto-start, restart on crash, boot persistence
```

---

## Critical Numbers to Remember

| Detail | Value |
|---|---|
| Public IP | `34.237.223.206` |
| Webhook URL (HTTP) | `http://34.237.223.206/webhook` |
| Health URL | `http://34.237.223.206/health` |
| Tradovate user | `david132` |
| Tradovate user ID | `76091` |
| Demo account name | `DEMO76091` |
| Demo account ID | `44015881` |
| Tradovate API CID | (in `.env` — keep secret) |
| Webhook port | 80 (HTTP, no SSL in v1) |
| Internal Flask port | 5000 (loopback only) |
| Fill poll interval | 3 seconds |
| Token refresh threshold | 70 minutes (Tradovate tokens last 80) |

---

## v2 Roadmap (priority order)

1. Long/short sub-account routing — required for live two-sided
2. WebSocket fill subscription (replace 3s polling)
3. SSL via Let's Encrypt
4. Reconciliation on restart (recover state from Tradovate)
5. Telegram notifications
6. R3 amend action
7. Plain-text signal alert forwarding

---

*v1 — built against AlKa Systems Trader JSON Integration Manual v1.0,
matching RC11 v6 / COSM/68 / JT/90.*
