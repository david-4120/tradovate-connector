# Tradovate Connector

A small Python service that bridges TradingView webhook alerts (from the AlKa Systems Trader indicator) to the Tradovate broker API. Designed to run on a $5/month AWS Lightsail Ubuntu server.

```
TradingView (AlKa indicator)
   │ webhook
   ▼
Lightsail server (this software)
   │ REST API
   ▼
Tradovate (broker)
```

Receives trade instructions from TradingView, translates them into Tradovate API calls, executes them, and tracks every fill in a local SQLite database for audit and reconciliation.

---

## Status

This software runs against my live setup and has been used for real (paper-account) trading sessions. It is provided as-is, with no warranty, no support guarantees, and no commitment to backwards compatibility. Use at your own risk.

This is **not** a turnkey product. You will need to:
- Set up your own AWS Lightsail server
- Have your own active Tradovate account with API Access subscription ($25/month)
- Configure your own TradingView alerts using the AlKa Systems Trader indicator
- Spend ~90 minutes on initial setup

---

## Setup

This system was designed to be set up with help from Claude (Anthropic's AI assistant). The full setup briefing — written for Claude to read and walk you through — lives at:

**[`docs/setup-briefing-for-claude.md`](docs/setup-briefing-for-claude.md)**

To start setup:

1. Clone this repo locally (or read it on GitHub)
2. Open a new conversation with Claude at [claude.ai](https://claude.ai)
3. Paste the starter prompt from [`docs/starter-prompt.md`](docs/starter-prompt.md)
4. Follow Claude's guidance through the 12 setup phases

Claude has been briefed to walk you through every command, verify each step worked, and troubleshoot when things break. You should not need to ask the author for help.

---

## Documentation

- [`docs/getting-started.md`](docs/getting-started.md) — **Start here.** Step-by-step instructions for novices.
- [`docs/setup-briefing-for-claude.md`](docs/setup-briefing-for-claude.md) — Full setup briefing (for Claude to read)
- [`docs/starter-prompt.md`](docs/starter-prompt.md) — Copy-paste prompt to start setup
- [`docs/system-overview.md`](docs/system-overview.md) — Architectural reference: what each file does, how trades flow, how the API works
- [`docs/cheatsheet.md`](docs/cheatsheet.md) — Operational reference: commands for daily monitoring and maintenance

---

## What's In This Repo

```
.
├── app/                                # Production Python code
│   ├── alka_parser.py                 # AlKa JSON → internal dicts
│   ├── tradovate_client.py            # Tradovate REST API wrapper
│   ├── symbols.py                     # Ticker translation
│   ├── order_router.py                # Internal dicts → broker calls
│   ├── fill_monitor.py                # Background fill detection
│   ├── coverage_watchdog.py           # Background safety check
│   ├── flask_app.py                   # HTTP entrypoint
│   └── models.py                      # SQLite schema + helpers
├── config/
│   └── settings.py                    # Config (reads .env)
├── deploy/
│   ├── tradovate.service              # systemd unit
│   └── nginx-tradovate.conf           # nginx config (placeholder for IP)
├── docs/
│   ├── setup-briefing-for-claude.md
│   ├── starter-prompt.md
│   ├── system-overview.md
│   └── cheatsheet.md
├── .env.example                        # Config template
├── .gitignore
├── requirements.txt
└── README.md
```

After setup, your server will also have:
- `.env` — your credentials (chmod 600, never commit)
- `tradovate.db` — SQLite database with your fill history
- `logs/` — runtime logs
- `venv/` — Python virtual environment

---

## Requirements

- AWS Lightsail account ($5/month for the server, $2/month for snapshots)
- Tradovate account with API Access subscription ($25/month)
- TradingView account with AlKa Systems Trader indicator
- About 90 minutes for first-time setup
- A laptop with a terminal (Mac, Windows, or Linux)

---

## What This Is Not

- **Not a trading strategy.** AlKa is the strategy. This system executes whatever AlKa instructs.
- **Not a position manager.** It doesn't decide when to enter or exit; AlKa does.
- **Not a risk manager.** It has a coverage watchdog that warns if positions are unprotected, but it does not enforce daily loss limits or sizing rules.
- **Not real-time.** It polls every 3 seconds. v2 will add WebSocket subscription.
- **Not bulletproof.** It's been tested in paper trading, and it has bugs that get fixed as they're found.
- **Not a sub-account router.** v1 supports a single account, single direction (longs only is recommended). For two-sided live trading, wait for v2.

---

## Updating

```bash
cd ~/tradovate
sudo systemctl stop tradovate
cp tradovate.db tradovate.db.backup-$(date +%Y%m%d-%H%M%S)
git fetch origin
git reset --hard origin/main
source venv/bin/activate
pip install -q -r requirements.txt
sudo systemctl start tradovate
```

Your `.env` and database are untouched (gitignored). Code files refresh from upstream.

If something breaks: roll back with `git checkout v<previous-version>`.

---

## Issues

I'm not actively supporting external users, but if you find a real bug (not a setup issue — Claude can handle those), feel free to open an issue. No guarantees on response time.

---

## Credits

Built with assistance from Claude (Anthropic) over many sessions of iterative development against real AlKa Systems Trader webhook traffic.
