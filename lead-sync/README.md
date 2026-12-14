# Lead sync: Gmail -> ClientWork

`lead_sync.py` polls Gmail over IMAP for unread lead notifications (sender contains
`noreply-experthub.com`), extracts name / email / phone, and POSTs each to
`https://app.clientwork.ai/api/leads`. Processed emails are marked read; Case Lead IDs
are also stored in `processed_leads.json` to prevent duplicates. Failed posts stay unread
and are retried on the next run.

## Setup
1. Enable 2-Step Verification on the Gmail account, then create an **App password**.
2. `cp .env.example .env`, fill in values, then `set -a; . ./.env; set +a`.
3. Test parsing without posting: `python lead_sync.py --dry-run`
4. Run: `python lead_sync.py` (once) or `python lead_sync.py --loop 120` (every 2 min),
   or schedule it with cron: `*/2 * * * * cd /path/lead-sync && set -a && . ./.env && python lead_sync.py`

Tests: `python tests/test_parse.py`

## Email outreach (car-accident leads)
After a lead is posted (Avvo -> workers comp sequence; Legal Brand Marketing / Injury Lead Gen -> car accident sequence), it is enrolled in a 3-email
sequence (`outreach.py`): immediately, day 4, and day 7. `OUTREACH_MODE` controls sending:
`dry-run` (default, logs only), `test` (everything goes to `OUTREACH_TEST_TO`), `live` (to the lead).
Mail goes out over Gmail SMTP with the same app password. Tests: `python tests/test_outreach.py`.
Follow-ups stop automatically if the lead writes back: before day 4 and week 1, the inbox
(All Mail) is searched for mail from the lead's address received after enrollment. If the check
can't run (IMAP error), the follow-up is held and retried rather than sent.

## Running it free 24/7 (GitHub Actions)
`.github/workflows/lead-sync.yml` runs the sync every ~5 minutes. Setup:
1. Repo Settings > Secrets and variables > Actions > **Secrets**: `GMAIL_USER`, `GMAIL_APP_PASSWORD`,
   `CLIENTWORK_API_KEY`, and `STATE_KEY` (any long random string, e.g. `openssl rand -base64 32`).
2. Merge the workflow to `main` (GitHub only runs schedules from the default branch).
3. Actions tab > "Lead sync" > Run workflow to test once by hand.
Optional **Variables**: `OUTREACH_MODE` (`live` default, `test`, or `dry-run`) and `OUTREACH_SIGNATURE`.
State is stored AES-encrypted on the `lead-state` branch; logs contain no names, emails or phones.

Outreach also stops for a lead when the CRM shows someone has worked it: before every email the
lead is looked up by email in ClientWork, and sending stops if its `status` is no longer `lead`
(e.g. `contacted`), it was moved out of the pipeline column it was created in, it is marked
do-not-email, or (for follow-ups) it was deleted. If the CRM can't be reached the email is held.
A lead that carries the tag `contacted` (configurable via `OUTREACH_STOP_TAGS`, comma-separated) also stops
outreach. This is the workaround for ClientWork's "contacted" field not being readable through the API.

## Telegram bot: "move this lead to contacted"
`telegram_bot.py` is a standalone long-polling bot (stdlib only). Message it
"move Jane Smith to contacted" or "move jane@example.com to contacted" (add "avvo" for the
Avvo pipeline; Car Accident Leads is the default). It finds the lead in ClientWork, moves it
to the Contacted column, and replies with the result. If a name matches several leads or
none, it changes nothing and says so.
- Set `TELEGRAM_BOT_TOKEN`, `CLIENTWORK_API_KEY` and `TELEGRAM_ALLOWED_IDS` (it refuses to start
  without an allowlist; messages from other users are ignored).
- Run: `set -a; . ./.env; set +a; python telegram_bot.py` on any always-on host (VPS, Fly, Render, Railway).
- Only one process can poll a bot token at a time; stop any other Telegram plugin using it.
- **Free 24/7 via GitHub Actions:** `.github/workflows/telegram-bot.yml` runs `python telegram_bot.py --once`
  every ~5 min (replies take up to ~5 min; Telegram keeps unread messages 24h). Add repo **Secrets**
  `TELEGRAM_BOT_TOKEN`, `CLIENTWORK_API_KEY`, `TELEGRAM_ALLOWED_IDS`, merge to `main`, then Actions >
  "Telegram bot" > Run workflow to test. Don't also run the polling mode or another Telegram plugin on the same token.
- Tests: `python tests/test_telegram_bot.py`
