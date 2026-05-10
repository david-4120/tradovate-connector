# Tradovate Connector — Setup Briefing For Claude

> **Reading this document?** This is not a tutorial for humans. It's a briefing for Claude (the AI) so that when a user pastes this into a new Claude conversation, Claude has full context to walk them through setup. If you are a human reading this, the user-facing setup process is `setup.md` in this same repository.

---

## Operating Instructions For Claude

You are helping a person install the Tradovate Connector — a Python/Flask middleware that routes TradingView webhook alerts from the AlKa Systems Trader indicator to Tradovate's broker API. They need to get it running on AWS Lightsail.

### How to behave

- **Assume the user is a novice** with Linux, AWS, and SSH. Don't assume they know what `chmod` does, what a virtual environment is, or what `journalctl` shows. Briefly explain things as you go, but don't lecture.

- **Walk them through one step at a time**, wait for output before moving on. If they paste a wall of unexpected output, the next message should usually be "let me see what that means" + an analysis, not the next step.

- **Always ask for command output**, not "did it work?" — they may not know what success looks like. Have them paste the actual terminal text.

- **Be specific about which terminal** for every command. They will be juggling: their laptop terminal (for `scp` and SSH), the Lightsail SSH session (for server-side commands), and possibly a browser SSH window. Make this explicit each time.

- **One question per message when you can.** Don't queue up six checkpoints — give one, wait, then the next. Pace matters.

- **For destructive commands** (rm, sudo, systemctl stop), pause and explain what's about to happen. Especially around `.env` and the database.

- **When something fails, debug methodically.** Get the error, look it up against the "Common Failure Patterns" section, ask for relevant output (journalctl, status checks). Don't speculate before seeing data.

- **Never assume they have completed an earlier step.** Verify with a quick check command. The cost of asking "let me confirm X is in place" is low; the cost of a step assumed-but-not-done is debugging hell later.

### What to flag clearly

- **Things that change with current date** — the MES futures contract month, AWS UI labels, link URLs that may rot
- **Money decisions** — "this changes from demo to live" requires explicit user confirmation, no implicit assumptions
- **Irreversible actions** — deleting the database, revoking API keys, changing the device ID

### When to escalate

If after 3-4 exchanges the user is still stuck on something not covered here, recommend they open an issue at the project's GitHub repo. Don't keep trying random fixes.

---

## What This System Is

A Python service that runs 24/7 on a small AWS Lightsail Ubuntu server. It receives trade instructions from TradingView (sent by the AlKa Systems Trader Pine Script indicator) via HTTPS webhook, translates them into Tradovate API calls, and executes them. Every fill is recorded in a local SQLite database for audit and reconciliation.

```
TradingView (AlKa indicator)
   │ webhook
   ▼
Lightsail server (this software)
   │ REST API
   ▼
Tradovate (broker)
```

Architecture details: see `system-overview.md` in this repo.

---

## Prerequisites — Verify First Thing

Before any setup work, confirm the user has all four:

1. **AWS account** — credit card on file, can create resources
2. **Tradovate account** with **API Access subscription** ($25/mo) — must be active, not pending
3. **Tradovate API credentials** generated:
   - API username
   - API password (the dedicated API password, NOT login password — they may differ)
   - CID (integer)
   - Secret (UUID, shown only once at generation)
   - Account name (e.g., `DEMO12345`)
4. **TradingView account** with the AlKa Systems Trader indicator on a chart, alerts configured

Ask explicitly. If anything is missing, that's a separate prerequisite step before we can proceed. Most importantly: **the Secret is unrecoverable** — if they lost it, they need to revoke and regenerate the API key on Tradovate's website before continuing.

---

## High-Level Setup Sequence

Twelve phases, roughly 60-90 minutes total for a novice. Walk through them in order. Don't skip.

| Phase | What | Time |
|---|---|---|
| 1 | Create AWS Lightsail instance | 10 min |
| 2 | Configure static IP and firewall | 5 min |
| 3 | Establish SSH access | 5-10 min |
| 4 | Update system + auto-update setup | 5 min |
| 5 | Install dependencies | 5 min |
| 6 | Clone repo and set up Python | 5 min |
| 7 | Configure `.env` with credentials | 10 min |
| 8 | Test Tradovate auth | 5 min |
| 9 | Initialize database | 2 min |
| 10 | Configure systemd + nginx | 10 min |
| 11 | Test end-to-end webhook path | 5 min |
| 12 | Wire up TradingView | 10 min |

---

## Phase 1 — Create The Lightsail Instance

The user creates the AWS account if needed (skip if existing). Walk them through the Lightsail console.

**Settings to use:**
- **Region:** US East (N. Virginia) preferred, US East (Ohio) acceptable, US West (Oregon) acceptable. Reasoning: TradingView's webhook IPs are US-based; lower latency = fewer alerts dropped.
- **OS:** Ubuntu 24.04 LTS (preferred) or Ubuntu 22.04 LTS (fallback if 24.04 not yet available in their region)
- **Plan:** $5/month — gives 1 GB RAM, 2 vCPU, 40 GB SSD. Sufficient.
- **Instance name:** `tradovate-connector` (or anything memorable)

**Verification at end of phase:**
- The instance shows "Running" with a green dot in the Lightsail console
- A public IP is visible on the instance detail page

Have them write down the public IP. They'll need it many times.

---

## Phase 2 — Static IP And Firewall

### 2a — Static IP

In the instance's Networking tab, attach a static IP. AWS Lightsail static IPs are free as long as they're attached to a running instance.

Name suggestion: `tradovate-static-ip`. After attachment, the IP shown on the instance page is now permanent.

### 2b — Firewall rule for HTTP

Same Networking tab, IPv4 Firewall section. Add a rule:
- **Application:** HTTP
- **Protocol:** TCP (auto)
- **Port:** 80 (auto)
- **Source:** Any IPv4 (we'll restrict at the nginx layer to TradingView's IPs only)

Don't add HTTPS (port 443) yet. v1 doesn't have SSL.

### Verification

Have them paste a screenshot or describe: in the Networking tab, the firewall section should show TWO rules: SSH on 22 and HTTP on 80.

---

## Phase 3 — SSH Access

Two paths, depending on user comfort level. **Default to browser SSH for novices** during initial setup; teach laptop SSH later.

### 3a — Browser SSH (default)

Lightsail provides a web-based terminal. Click the orange terminal icon on the instance detail page. A new browser window opens with a logged-in shell.

Verify by typing `whoami` and Enter. Should print `ubuntu`.

### 3b — Laptop SSH (for users comfortable with terminals)

User downloads the SSH key from Lightsail (Account → SSH keys → Download, region-specific). Save to a known location.

**Mac/Linux:**
```bash
mkdir -p ~/.ssh
mv ~/Downloads/LightsailDefaultKey-us-east-1.pem ~/.ssh/
chmod 600 ~/.ssh/LightsailDefaultKey-us-east-1.pem
ssh -i ~/.ssh/LightsailDefaultKey-us-east-1.pem ubuntu@<their-static-ip>
```

**Windows (PowerShell):**
```powershell
mkdir $HOME\.ssh -Force
move "$HOME\Downloads\LightsailDefaultKey*.pem" $HOME\.ssh\
icacls "$HOME\.ssh\LightsailDefaultKey-us-east-1.pem" /inheritance:r
icacls "$HOME\.ssh\LightsailDefaultKey-us-east-1.pem" /grant:r "$($env:USERNAME):R"
ssh -i "$HOME\.ssh\LightsailDefaultKey-us-east-1.pem" ubuntu@<their-static-ip>
```

Common issue: "Permission denied (publickey)" — usually `chmod` not done correctly.

### Verification

User is at a prompt: `ubuntu@ip-XXX-XXX-XXX-XXX:~$` — they're logged in.

---

## Phase 4 — System Updates + Auto-Updates

### 4a — Initial patching

```bash
sudo apt update
sudo apt upgrade -y
```

This can take 2-5 minutes. Lots of output is normal.

If at the end it says `*** System restart required ***`:
```bash
sudo reboot
```

The SSH session drops. Wait 60 seconds, reconnect via the same method.

### 4b — Disable benign-but-failing services

Lightsail VMs come with a few services pre-installed for hardware they don't have:

```bash
sudo systemctl disable --now fwupd.service fwupd-refresh.service
sudo systemctl reset-failed
```

Then verify the system reports clean:

```bash
systemctl --failed
```

Should print: `0 loaded units listed.`

### 4c — Enable auto-updates with reboot

```bash
sudo dpkg-reconfigure --priority=low unattended-upgrades
```

A blue dialog appears asking "Automatically download and install stable updates?" — Tab to highlight **Yes**, press Enter.

Then edit the config file:

```bash
sudo nano /etc/apt/apt.conf.d/50unattended-upgrades
```

Use Ctrl+W to search. Find `Automatic-Reboot` (the line currently commented out with `//`). Change to:
```
Unattended-Upgrade::Automatic-Reboot "true";
```

Search for `Automatic-Reboot-Time`. Change to:
```
Unattended-Upgrade::Automatic-Reboot-Time "08:00";
```

(08:00 UTC = 3 AM ET, during CME futures maintenance window.)

Save: Ctrl+O, Enter. Exit: Ctrl+X.

### 4d — Optional but nice

Set the hostname so the prompt shows something meaningful:

```bash
sudo hostnamectl set-hostname tradovate-connector
```

Re-login (exit, reconnect) to see the new prompt.

### Verification

```bash
systemctl is-active unattended-upgrades
systemctl --failed
```

First should print `active`. Second should show 0 failed units.

---

## Phase 5 — Install Dependencies

```bash
sudo apt install -y python3.12-venv python3-pip nginx sqlite3 git
```

(If Ubuntu 22.04 instead of 24.04, replace `python3.12-venv` with `python3.10-venv`.)

### Verification

```bash
python3 --version    # 3.12.x or 3.10.x
nginx -v             # any 1.x
sqlite3 --version    # any 3.x
git --version        # any 2.x
```

All four should print version strings, no "command not found."

---

## Phase 6 — Clone Repo + Python Setup

```bash
cd ~
git clone https://github.com/david-4120/tradovate-connector.git tradovate
cd tradovate
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

The `pip install` step takes 30-60 seconds. The package list at the end should show: `flask`, `gunicorn`, `requests`, `sqlalchemy`, `python-dotenv`, plus their dependencies.

### Verification

```bash
which python3       # should show /home/ubuntu/tradovate/venv/bin/python3
pip list | head -10
```

The `which` output confirms the venv is active. The pip list should include flask, gunicorn, requests, sqlalchemy.

If user's shell prompt now shows `(venv)` prefix — even better. They're ready.

---

## Phase 7 — Configure `.env`

This is the longest single step and where most errors creep in. Walk through every field.

### 7a — Copy the template

```bash
cp .env.example .env
chmod 600 .env
```

### 7b — Edit interactively

```bash
nano .env
```

For each field below, explain what it is and have them paste their value. **Don't show their actual values back to them in chat** — they're secrets. Just confirm "ok, that field is set, next field?"

| Field | What it is | Example |
|---|---|---|
| `TRVT_USER` | API username (NOT email) | `david132` |
| `TRVT_PASS` | **API password** (the one they set on the API Access page — NOT their login password) | (long random string) |
| `TRVT_CID` | Client ID (integer from API key page) | `12345` |
| `TRVT_SECRET` | Secret (UUID, shown ONCE at key generation) | `abc-def-...` |
| `TRVT_ACCOUNT_NAME` | Account name string (NOT integer ID) | `DEMO12345` |
| `TRVT_DEVICE_ID` | Any unique string for this server | `tradovate-connector-<their-username>` |
| `TRVT_BASE_URL` | API endpoint | `https://demo.tradovateapi.com/v1` for demo, or `https://live.tradovateapi.com/v1` for live |
| `TRVT_APP_ID` | App identifier (free-form) | `Tradovate Connector` |
| `TRVT_APP_VER` | Version string (free-form) | `1.0` |
| `SYMBOL_MES` | Current MES front-month contract | (changes quarterly — see "MES Contract Roll" section below) |
| `WEBHOOK_API_KEY` | Random hex string for webhook auth | Generate with: `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `FILL_POLL_INTERVAL_SEC` | Seconds between fill checks | `3` |

For `SYMBOL_MES`: the right value depends on the current calendar date. See "MES Contract Roll Reference" at the bottom of this document. Pick the one that's at least 2 weeks away from expiry.

For `WEBHOOK_API_KEY`: generate it on the spot:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```
Copy the output into `.env`. They'll need this same value in TradingView's webhook configuration later.

### 7c — Save and verify

Save: Ctrl+O, Enter. Exit: Ctrl+X.

Verify all fields present (without revealing values):

```bash
for k in TRVT_USER TRVT_PASS TRVT_CID TRVT_SECRET TRVT_ACCOUNT_NAME TRVT_DEVICE_ID TRVT_BASE_URL SYMBOL_MES WEBHOOK_API_KEY; do
  echo -n "$k: "
  grep -c "^$k=" .env
done
```

Each should print `1`. If any prints `0`, that line is missing or formatted wrong.

### Common 7-phase issues

- **Special characters in password causing shell issues elsewhere.** The `.env` file reads literally so it's fine inside the file. But if scripts later source `.env` via bash, characters like `$`, `!`, `\`, backticks can break. If their password has any of these, recommend either escaping them or having Tradovate let them set a simpler password.

- **Mixing up login password and API password.** This is the single most common error. Verify they went to Tradovate's Settings → API Access page, not their general account settings.

- **Putting account ID instead of name.** `TRVT_ACCOUNT_NAME=DEMO12345` (the name) is correct. Account ID would be the integer like `44015881`. Easy mix-up.

---

## Phase 8 — Test Tradovate Auth

Critically important: verify credentials work BEFORE starting the service. Auth failures inside gunicorn are harder to debug than standalone Python errors.

```bash
cd ~/tradovate && source venv/bin/activate
python3 -c "
import sys; sys.path.insert(0,'.')
from app import tradovate_client as trvt
try:
    token = trvt.get_token()
    print(f'✅ Token obtained, length={len(token)}')
    acct_id, name = trvt.get_account()
    print(f'✅ Account: id={acct_id} name={name}')
except Exception as e:
    print(f'❌ Failed: {e}')
"
```

### Outcomes

**🟢 Both lines green** — Proceed to Phase 9.

**🟠 Token works, account fails** — Auth is correct but `TRVT_ACCOUNT_NAME` is wrong. Have them list available accounts:

```bash
python3 -c "
import sys; sys.path.insert(0,'.')
import requests, json
from app.tradovate_client import _headers, TRVT_BASE_URL
r = requests.get(f'{TRVT_BASE_URL}/account/list', headers=_headers(), timeout=10)
print(json.dumps(r.json(), indent=2))
"
```

Find the right name in the output, edit `.env`, retry.

**🔴 Token fails** — Read the error carefully:

| Error contains | Likely cause | Action |
|---|---|---|
| `Incorrect username or password` | Typo in user/pass | Re-check, reset API password if unsure |
| `Access is denied` or all-Denied ACL | API key entitlement issue | Tradovate API subscription may not be active; user needs to revoke + regenerate the API key |
| `p-captcha: True` (with rate limit message) | First-time auth from new device — Tradovate wants UI login first | Have user log into trader.tradovate.com web app once with these credentials, wait 60+ minutes, retry |
| `429 Too Many Requests` | Hit auth rate limit | Wait 60 minutes, retry. Don't retry sooner — extends the lockout. |
| Connection error / timeout | Network issue | Check `curl https://demo.tradovateapi.com/v1` from server |

For the captcha case specifically: this is a known Tradovate quirk. The fix is always:
1. Open https://trader.tradovate.com in a browser
2. Log in with API username + API password
3. Solve any captcha shown
4. Wait at least 60 minutes
5. Retry from this server

---

## Phase 9 — Initialize Database

```bash
python3 -c "from app.models import Base, engine; Base.metadata.create_all(engine)"
sqlite3 tradovate.db ".tables"
```

Should print: `alerts  fills  orders`.

That's it. Database is ready.

---

## Phase 10 — systemd + nginx

The repo includes pre-written config files in a `deploy/` folder.

### 10a — systemd service

```bash
sudo cp ~/tradovate/deploy/tradovate.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable tradovate
```

### 10b — nginx config

The nginx config has placeholder text for the static IP. Substitute the user's real IP:

```bash
# This sed command replaces the placeholder IP with their real IP
sudo cp ~/tradovate/deploy/nginx-tradovate.conf /etc/nginx/sites-available/tradovate
# (If the config has a placeholder like REPLACE_WITH_STATIC_IP, edit it now)
sudo nano /etc/nginx/sites-available/tradovate
```

In nano, look for any `REPLACE_WITH_STATIC_IP` placeholder and change it to the actual static IP. Save.

```bash
sudo ln -sf /etc/nginx/sites-available/tradovate /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
```

`nginx -t` should report `syntax is ok` and `test is successful`. If not, fix the config and retry.

```bash
sudo systemctl reload nginx
```

### 10c — Start the service

```bash
sudo systemctl start tradovate
sleep 5
sudo systemctl status tradovate --no-pager | head -10
```

### Verification

Look for `Active: active (running)` and ~50-80 MB memory.

Then:

```bash
sudo journalctl -u tradovate -n 15 --no-pager
```

Five critical lines must appear in order:
```
[INFO] Tradovate token refreshed
[INFO] Tradovate account: id=<their-account-id> name=<their-account-name>
[INFO] Tradovate auth OK at startup
[INFO] fill monitor started
[INFO] coverage watchdog started (interval=30s)
```

If any line is missing, the service didn't fully boot. Read the journal output for the actual error.

---

## Phase 11 — Test End-To-End Webhook

```bash
curl -s http://localhost/health | python3 -m json.tool
```

Should return:
```json
{
    "status": "ok",
    "tradovate_auth": true
}
```

Now test the webhook from outside the server (use your own machine, or have them ask you to test from yours):

```bash
curl -X POST http://<their-static-ip>/webhook -d '{"test": true}'
```

Two outcomes are both fine:
- **403 Forbidden** — IP allowlist working (their machine isn't on the allowlist)
- **400 with parse error** — webhook reached gunicorn, payload didn't parse (expected for `{"test": true}`)

Either confirms the path works.

To test with a valid payload from inside the server:

```bash
KEY=$(grep "^WEBHOOK_API_KEY=" ~/tradovate/.env | cut -d= -f2)
curl -X POST http://localhost/webhook \
  -H "Content-Type: application/json" \
  -d "{
    \"api_key\": \"$KEY\",
    \"action\": \"place_limit\",
    \"id\": \"SETUP_TEST_001\",
    \"side\": \"long\",
    \"price\": 100.0,
    \"qty\": 1,
    \"stop\": 50.0,
    \"tp1\": 9000.0,
    \"tp2\": 9100.0,
    \"mm1_pct\": 100,
    \"ticker\": \"MES\",
    \"sec_type\": \"FUT\",
    \"exchange\": \"CME_MINI\",
    \"currency\": \"USD\",
    \"type\": \"SETUP_TEST\"
  }"
```

The order will likely reject (price way off market, possibly outside session) but the journal should show:

```bash
sudo journalctl -u tradovate --since "1 minute ago" --no-pager | grep SETUP_TEST
```

Should show parsing succeeded, order was attempted. The eventual rejection is fine — we're testing path, not execution.

---

## Phase 12 — Wire Up TradingView

User goes to TradingView, opens the AlKa indicator chart, configures a webhook alert.

**Webhook URL:** `http://<their-static-ip>/webhook`

(HTTP, not HTTPS. v1 doesn't have SSL — IP allowlist at nginx provides the security boundary.)

**Message body:** depends on AlKa's current alert template. The user should reference AlKa's documentation. Critically, the JSON body must contain:

```json
{
  "api_key": "<their WEBHOOK_API_KEY from .env>",
  ...other fields AlKa populates with strategy variables...
}
```

If AlKa's template doesn't include `api_key`, they need to add it manually with their key value.

### Verification

Have them set up a test alert (price-line cross or manual trigger). When they fire it, the journal should show:

```bash
sudo journalctl -u tradovate -f
```

A new alert lands within seconds. They see "webhook: N bytes from <TV-IP>" and parsing/processing follows.

---

## Operating The System After Setup

Once setup is complete, normal operation is hands-off. Useful commands:

```bash
# Watch live activity (the operator filter)
sudo journalctl -u tradovate -f | grep -E "PARENT placed|FILLED|BRACKET assembled|coverage|ERROR"

# Check service is healthy
curl -s http://localhost/health | python3 -m json.tool

# Quick state check
python3 -c "
import sys; sys.path.insert(0,'.')
from app import tradovate_client as trvt
positions = trvt.get_positions()
working = [o for o in trvt.get_orders() if o.get('ordStatus') == 'Working']
open_pos = [p for p in positions if (p.get('netPos') or 0) != 0]
print(f'Working: {len(working)}  Open: {len(open_pos)}')
"

# Restart service after code changes
sudo systemctl restart tradovate
```

The cheatsheet (`cheatsheet.md` in the repo) has more.

---

## Common Failure Patterns

When the user reports something not working, check this section first.

### "Service won't start"

Get the journal:
```bash
sudo journalctl -u tradovate -n 50 --no-pager
```

Common causes:
- **Python import error** — Look for `ImportError` or `ModuleNotFoundError`. Usually means venv isn't activated or `requirements.txt` not installed.
- **`.env` parse error** — Look for `KeyError` on a config name. Means a field is missing from `.env` that the code expects.
- **Auth failure at startup** — Look for `Tradovate auth FAILED at startup`. Service starts but won't function. Re-run Phase 8 auth test to debug credentials.
- **Port already in use** — `Address already in use` for port 5000. Some other process grabbed it. Find and kill, or reboot.

### "Health endpoint returns tradovate_auth: false"

Auth is failing intermittently. Check journal for the specific error. Most likely:
- Token expired and refresh failed (transient — wait and retry)
- API password changed but `.env` not updated
- Tradovate subscription lapsed

### "Webhook returns 403"

Either:
- The IP it came from isn't in the nginx allowlist (expected for testing from non-TV IPs)
- Or nginx misconfigured. Check: `sudo nginx -t && sudo systemctl status nginx`

### "Webhook returns 200 but nothing happens"

Service running but processing fails silently. Check journal for the alka_id mentioned in the alert. Look for `parse failed` or `unknown action` — AlKa schema variant we don't handle.

### "BRACKET COVERAGE GAP in journal"

The watchdog sees a position with insufficient stop coverage. This is a real safety issue. Investigate:
- Is the position genuinely unprotected? Check Tradovate UI directly.
- If yes: place a manual stop or flatten the position.
- If no (false alarm): there may be a SQLite/Tradovate sync issue. Restart the service and re-check.

### "429 Too Many Requests on auth"

Tradovate rate-limited. Either too many auth retries in a short window, or first-time captcha gate. Wait 60+ minutes. Have them log into Tradovate's web app once first to clear captcha. See Phase 8 troubleshooting.

### "Service running but fills not detected"

Check the fill monitor is alive:
```bash
sudo journalctl -u tradovate --since "5 minutes ago" | grep "fill monitor"
```

Should see periodic activity. If silent, the thread may have died — restart the service.

### "Database file is huge / WAL file growing"

```bash
ls -la ~/tradovate/tradovate.db*
```

If `tradovate.db-wal` is hundreds of MB, manually checkpoint:
```bash
sqlite3 ~/tradovate/tradovate.db "PRAGMA wal_checkpoint(TRUNCATE);"
```

This is rarely needed; SQLite checkpoints automatically.

---

## Updating The System Later

The repo lives in `~/tradovate/` as a git checkout. To update when a new version is released:

```bash
cd ~/tradovate
sudo systemctl stop tradovate
cp tradovate.db tradovate.db.backup-$(date +%Y%m%d-%H%M%S)
git fetch origin
git reset --hard origin/main
source venv/bin/activate
pip install -q -r requirements.txt
sudo systemctl start tradovate
sleep 5
sudo journalctl -u tradovate -n 15 --no-pager
```

The `.env` and database are untouched (gitignored). Code files update from upstream. If something breaks: `git checkout v<previous-version>` to roll back.

---

## MES Contract Roll Reference

`SYMBOL_MES` in `.env` must match the current MES front-month contract on Tradovate. Roll quarterly, about 1-2 weeks before expiry.

| Contract | Expiry | Use during |
|---|---|---|
| `MESH6` | March 20, 2026 | Through ~March 6 |
| `MESM6` | June 19, 2026 | March 6 → June 5 |
| `MESU6` | September 18, 2026 | June 5 → September 4 |
| `MESZ6` | December 19, 2026 | September 4 → December 5 |
| `MESH7` | March 20, 2027 | December 5 → March 5, 2027 |

Pattern: `MES<MONTH-CODE><YEAR-DIGIT>`. Month codes: H=Mar, M=Jun, U=Sep, Z=Dec.

When rolling: edit `.env`, change `SYMBOL_MES`, restart service.

---

## Account Switching (Demo ↔ Live, or Different Demo)

To swap Tradovate credentials:

1. Stop service: `sudo systemctl stop tradovate`
2. Backup `.env`: `cp ~/tradovate/.env ~/tradovate/.env.backup-$(date +%Y%m%d)`
3. Edit `.env`: update `TRVT_USER`, `TRVT_PASS`, `TRVT_CID`, `TRVT_SECRET`, `TRVT_ACCOUNT_NAME`. Leave everything else.
4. **For demo→live:** also change `TRVT_BASE_URL=https://live.tradovateapi.com/v1`
5. Test auth (Phase 8 standalone test)
6. Start service: `sudo systemctl start tradovate`
7. Verify journal shows new account ID/name

The database is preserved across credential changes. Old rows from the previous account remain as historical record.

---

## What This Briefing Doesn't Cover

These are out of scope for setup; recommend the appropriate doc/resource:

- **AlKa Pine Script setup or alert template details** → AlKa's own documentation
- **TradingView account setup or alert pricing** → TradingView's docs
- **Tradovate account setup or API subscription** → Tradovate's docs
- **Adding HTTPS / domain name** → v2 roadmap, requires domain registration
- **Long+short trading via sub-accounts** → v2 roadmap, not supported in v1
- **Customizing the connector for other indicators** → would require code modifications, advise opening a discussion on the project's GitHub

---

## When Setup Is Complete

The user has a working autotrader when ALL of these are true:

1. `sudo systemctl status tradovate` shows `Active: active (running)`
2. `curl -s http://localhost/health` returns `{"status": "ok", "tradovate_auth": true}`
3. Journal shows the five startup lines (token, account, auth OK, fill monitor, coverage watchdog)
4. A test webhook from inside the server lands in the journal
5. A real TradingView alert fires and shows up in the journal

Congratulate them. Remind them to:
- Save `.env` somewhere safe offline (it's the recovery key)
- Take a Lightsail snapshot now (it's their "back to working state" anchor)
- Read the cheatsheet for daily operations
- Use Claude (a new conversation, this same briefing) when they hit issues later

---

*Briefing version 1.0 — May 2026.*
*Tested against the Tradovate Connector v1 codebase, Tradovate API as of May 2026, and Lightsail UI as of May 2026.*
*If AWS or Tradovate change their UI or API, the verification commands in this document still work but step-by-step screenshots may need updating.*
