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
