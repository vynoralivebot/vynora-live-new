# Install
1. Back up MongoDB. Test on a staging service and test bot first.
2. Replace `main.py` and `index.html`; add `calls.py` and `calls.js` (all in the repository root).
3. Add env `TELEGRAM_WEBHOOK_SECRET` (long random; letters, digits, _ -). Keep BOT_TOKEN, MONGO_URI, AGORA_APP_ID, AGORA_APP_CERTIFICATE, WEB_APP_URL, ADMIN_IDS. Optional: HOST_DASHBOARD_URL.
4. Re-register the webhook, or the bot stops responding: call Telegram `setWebhook` with `url=<app>/api/telegram/webhook` and `secret_token=<same secret>`.
5. Run ONE server process. Check logs for `INDEX FAILED` (duplicate old UTRs cause it) and fix before going live.

# Migration
Open old bookings are no longer actionable: refund their coins before deploying (`bookings` with status pending/accepted/scheduled).

# Test checklist
Call/accept/reject/miss; 70 s call bills 2 minutes; second caller gets Busy; app closed mid-call settles; repeat Approve credits once; reused UTR refused.
