# Starter Prompt For Claude

Copy the text below into a new conversation with Claude (at [claude.ai](https://claude.ai)) to start the setup process.

---

## Copy this:

```
Hi Claude. I'm setting up the Tradovate Connector — a Python service that
routes TradingView webhook alerts (from the AlKa Systems Trader indicator)
to my Tradovate broker account through an AWS Lightsail server.

The full setup briefing for you is at:
https://github.com/david-4120/tradovate-connector/blob/main/docs/setup-briefing-for-claude.md

Please read that briefing first — it has the operating instructions for how
you should help me, the 12-phase setup sequence, and the troubleshooting
patterns you'll need.

I'm a novice with Linux/AWS/SSH, so:
- Walk me through one step at a time
- Have me paste actual terminal output rather than asking "did it work?"
- Explain things briefly as we go (but don't over-lecture)
- When I hit errors, debug methodically rather than guessing

I'll start by confirming I have the four prerequisites checked off.
```

---

## What to do after pasting

Claude will read the briefing and then ask you to confirm prerequisites:

1. AWS account with credit card on file
2. Tradovate account with active API Access subscription
3. Tradovate API credentials (username, password, CID, secret, account name)
4. TradingView account with the AlKa Systems Trader indicator

If you don't have all four, address those first before proceeding. Notably:
- The Tradovate API Secret is shown only once at key generation. If you lost it, regenerate the key on Tradovate.
- API password and login password are different. The dedicated API password lives in Tradovate Settings → API Access.

Once Claude confirms your prerequisites, it will walk you through the 12 setup phases. Plan for ~90 minutes of focused time.

---

## If Claude can't fetch the briefing

Some Claude versions can't fetch external URLs. If that happens, copy the entire content of [`setup-briefing-for-claude.md`](setup-briefing-for-claude.md) and paste it into the conversation directly, then start the prompt above.

---

## During setup

You'll be juggling several windows:
- Your laptop's terminal (for SSH connections)
- The AWS Lightsail web console (for server creation)
- Tradovate's web app (for credential verification)
- Your Claude conversation (for guidance)

Have all four open and ready before starting Phase 1.

---

## After setup

Save your Claude conversation. If you hit issues later, you can either:
- Reopen that same conversation (Claude has the context)
- Start a new conversation and paste this same starter prompt with a description of your specific issue

The setup briefing also includes operating commands for daily monitoring. Once setup is complete, refer to [`cheatsheet.md`](cheatsheet.md) for ongoing operations.
