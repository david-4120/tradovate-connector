# Getting Started — Step By Step

Designed for novices. Follow these steps in order. About 90 minutes start to finish.

---

## Before You Start

You need:

- A Tradovate account with API Access subscription ($25/mo)
- TradingView with the AlKa Systems Trader indicator
- A credit card (for AWS — server costs ~$5/mo)
- 90 minutes uninterrupted

---

## Step 1 — Get Your Tradovate API Credentials

Go to **[tradovate.com](https://tradovate.com)** → log in → Settings → API Access.

Subscribe to API Access ($25/mo) if you haven't already.

Click **"Create API Key"**.

Write down on paper or save in a password manager:

- **Username**
- **API Password** (this is different from your login password)
- **CID** (a number)
- **Secret** (a long code — shown **ONCE**, copy it now)
- **Account name** (looks like `DEMO12345`)

⚠️ **Don't skip this.** The Secret cannot be recovered later. If you lose it, you have to revoke and regenerate the key.

---

## Step 2 — Open Claude

In your browser, go to **[claude.ai](https://claude.ai)**.

Click **Sign up** or **Log in**. Use Google or your email to create a free account.

Once logged in, you'll see a chat box.

**Leave this tab open.**

---

## Step 3 — Get The Starter Prompt

In a **new browser tab**, go to:

[https://github.com/david-4120/tradovate-connector/blob/main/docs/starter-prompt.md](https://github.com/david-4120/tradovate-connector/blob/main/docs/starter-prompt.md)

You'll see a page with a section that starts with:

> "Hi Claude. I'm setting up the Tradovate Connector..."

Hover over that text — a copy icon (two squares) appears in the top right corner of the box. **Click it.**

---

## Step 4 — Paste Into Claude

Go back to your Claude tab.

Click in the chat box at the bottom.

Paste (`Ctrl+V` on Windows/Linux, `Cmd+V` on Mac).

Press **Enter**.

Claude will read the setup briefing.

---

## Step 5 — Tell Claude You're Ready

Claude will ask if you have the four prerequisites ready. Say yes (assuming you do — credentials from Step 1, plus TradingView, plus a credit card for AWS, plus time).

Claude will start walking you through Phase 1 of 12.

---

## Step 6 — Follow Claude's Instructions

For the next 90 minutes:

- Claude tells you what to type or click
- You do it
- You paste the result back to Claude
- Claude verifies it worked, then gives the next step

If you don't understand something, **ask Claude to explain**.

If you hit an error, **paste the full error message to Claude**.

If Claude makes a mistake, **tell it**.

---

## When You're Done

You'll have a working autotrader running in the cloud.

**Verify these things are in place before walking away:**

- ✅ **Static IP attached to your AWS server** — without this, the IP can change on reboot and your TradingView webhook breaks. Critical, don't skip it.
- ✅ **Credentials saved somewhere safe** (password manager)
- ✅ **Lightsail snapshot taken** — your "back to working" anchor if anything ever breaks
- ✅ **TradingView alert configured** with your webhook URL

⚠️ **Run on DEMO for weeks before going live. No exceptions.**

---

## If You Get Stuck

If Claude can't solve something after a few tries:

1. Open a [GitHub issue](https://github.com/david-4120/tradovate-connector/issues) describing what you were doing and what error you saw, OR
2. Reach out and we'll figure it out together

---

That's it. 90 minutes from now, you'll be running.

Repo: [https://github.com/david-4120/tradovate-connector](https://github.com/david-4120/tradovate-connector)
