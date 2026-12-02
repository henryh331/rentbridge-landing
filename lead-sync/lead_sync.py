#!/usr/bin/env python3
"""Gmail -> ClientWork lead sync.

Reads unread lead-notification emails from Gmail (IMAP), extracts the contact
details, and POSTs each lead to the ClientWork API. Standard library only.

Run once (cron / scheduler friendly):   python lead_sync.py
Run as a loop every N seconds:          python lead_sync.py --loop 120
Parse only, no network calls:           python lead_sync.py --dry-run
"""
import argparse
import datetime
import email
import imaplib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from email.header import decode_header, make_header
from html.parser import HTMLParser
from pathlib import Path

log = logging.getLogger("lead_sync")

# ----------------------------------------------------------------- config
def cfg(name, default=None):
    return os.environ.get(name, default)

API_URL = cfg("CLIENTWORK_API_URL", "https://app.clientwork.ai/api/leads")
API_KEY = cfg("CLIENTWORK_API_KEY")
PIPELINE_ID = cfg("PIPELINE_ID", "f90b4e07-ce9e-4db6-93ea-146e7858aa93")
COLUMN_ID = cfg("COLUMN_ID", "b66a03ee-5e89-4446-874c-235896496bb8")
LEAD_SOURCE = cfg("LEAD_SOURCE", "Avvo")
TAGS = [t.strip() for t in cfg("LEAD_TAGS", "lead,avvo").split(",") if t.strip()]
# Optional: name of an API field to receive the case description (e.g. "notes").
# Left empty by default so the payload matches the documented schema exactly.
NOTES_FIELD = cfg("NOTES_FIELD", "")

IMAP_HOST = cfg("IMAP_HOST", "imap.gmail.com")
GMAIL_USER = cfg("GMAIL_USER")
GMAIL_APP_PASSWORD = cfg("GMAIL_APP_PASSWORD")
MAILBOX = cfg("GMAIL_MAILBOX", "INBOX")
# Which emails count as leads. Matches the sender address of the notifications.
SENDER_FILTER = cfg("SENDER_FILTER", "noreply-experthub.com")
# Safety: only look at emails newer than this many days, so a first run never
# bulk-posts an old backlog of unread leads.
MAX_AGE_DAYS = int(cfg("MAX_AGE_DAYS", "2"))
STATE_FILE = Path(cfg("STATE_FILE", Path(__file__).with_name("processed_leads.json")))


# ----------------------------------------------------------------- parsing
BLOCK_TAGS = {"p", "div", "br", "tr", "td", "th", "table", "h1", "h2", "h3", "li"}


class _TextLines(HTMLParser):
    """Flattens HTML to text lines, breaking at every block/table boundary.

    The notification nests tables and puts details in <p> inside <td>, so we
    ignore table structure and rely on line order instead.
    """

    def __init__(self):
        super().__init__()
        self.lines, self._buf, self._skip = [], [], 0

    def _flush(self):
        text = _clean("".join(self._buf))
        if text:
            self.lines.append(text)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title"):
            self._skip += 1
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title"):
            self._skip = max(0, self._skip - 1)
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if not self._skip:
            self._buf.append(data)

    def close(self):
        super().close()
        self._flush()


def _clean(s):
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def normalize_phone(raw):
    """Return E.164. 10-digit numbers are assumed to be US (+1)."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ("+" + digits) if digits else ""


def parse_lead(html):
    """Extract a lead dict from the notification HTML, or None if not a lead."""
    p = _TextLines()
    p.feed(html)
    p.close()
    lines = p.lines

    def after(label):
        """Value on the line following an exact `label` line (Question/Answer tables)."""
        for i, line in enumerate(lines[:-1]):
            if line.lower() == label.lower():
                return lines[i + 1]
        return ""

    def inline(label):
        """Value from a 'Label: value' line."""
        for line in lines:
            m = re.match(rf"^{re.escape(label)}:\s*(.+)$", line, re.I)
            if m:
                return m.group(1).strip()
        return ""

    first, last = after("First Name"), after("Last Name")
    email_addr, phone = after("Email"), after("Phone")
    if not (first or last) or not (email_addr or phone):
        return None

    summary_labels = ("Status of the Claim", "When Did the Incident Occur?", "Primary Injury", "Cause of Injury")
    return {
        "lead_id": inline("Case Lead ID"),
        "name": f"{first} {last}".strip(),
        "email": email_addr.lower(),
        "phone": normalize_phone(phone),
        "practice_area": inline("Practice Area"),
        "location": inline("Location"),
        "website": inline("Website Entered On"),
        "time_entered": inline("Time Entered"),
        "case_summary": {l.lower(): after(l) for l in summary_labels if after(l)},
        "description": after("Case Description"),
    }


def build_payload(lead):
    payload = {
        "name": lead["name"],
        "email": lead["email"],
        "phone": lead["phone"],
        "lead_source": LEAD_SOURCE,
        "tags": TAGS,
        "pipeline_id": PIPELINE_ID,
        "column_id": COLUMN_ID,
    }
    if NOTES_FIELD:
        parts = [f"Case Lead ID: {lead['lead_id']}", f"Practice Area: {lead['practice_area']}",
                 f"Location: {lead['location']}", f"Time Entered: {lead['time_entered']}"]
        parts += [f"{k.title()}: {v}" for k, v in lead["case_summary"].items()]
        parts.append(f"Description: {lead['description']}")
        payload[NOTES_FIELD] = "\n".join(p for p in parts if not p.endswith(": "))
    return payload


# ----------------------------------------------------------------- API
def post_lead(payload):
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode(),
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, resp.read().decode(errors="replace")


# ----------------------------------------------------------------- state
def load_state():
    try:
        return set(json.loads(STATE_FILE.read_text()))
    except (FileNotFoundError, ValueError):
        return set()


def save_state(ids):
    STATE_FILE.write_text(json.dumps(sorted(ids), indent=2))


# ----------------------------------------------------------------- gmail
def html_from_message(msg):
    html, text = None, None
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype in ("text/html", "text/plain"):
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            body = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            if ctype == "text/html" and html is None:
                html = body
            elif ctype == "text/plain" and text is None:
                text = body
    return html or text or ""


def process_inbox(dry_run=False):
    seen_ids = load_state()
    imap = imaplib.IMAP4_SSL(IMAP_HOST)
    imap.login(GMAIL_USER, GMAIL_APP_PASSWORD)
    try:
        imap.select(MAILBOX)
        # Only unread mail from the lead-notification sender.
        since = (datetime.date.today() - datetime.timedelta(days=MAX_AGE_DAYS)).strftime("%d-%b-%Y")
        status, data = imap.search(None, "UNSEEN", "SINCE", since, "FROM", f'"{SENDER_FILTER}"')
        uids = data[0].split() if status == "OK" else []
        log.info("%d unread candidate email(s)", len(uids))
        for uid in uids:
            # BODY.PEEK keeps the mail unread until we've handled it successfully.
            _, msg_data = imap.fetch(uid, "(BODY.PEEK[])")
            msg = email.message_from_bytes(msg_data[0][1])
            subject = str(make_header(decode_header(msg.get("Subject", ""))))
            lead = parse_lead(html_from_message(msg))
            if not lead:
                log.warning("uid %s (%r): no lead found, leaving unread", uid.decode(), subject)
                continue
            key = lead["lead_id"] or msg.get("Message-ID", uid.decode())
            if key in seen_ids:
                log.info("lead %s already sent, marking read", key)
                imap.store(uid, "+FLAGS", "\\Seen")
                continue
            payload = build_payload(lead)
            if dry_run:
                print(json.dumps(payload, indent=2))
                continue
            try:
                status_code, body = post_lead(payload)
            except urllib.error.HTTPError as e:
                log.error("lead %s: API returned %s: %s", key, e.code, e.read().decode(errors="replace")[:300])
                continue  # stays unread -> retried next run
            except urllib.error.URLError as e:
                log.error("lead %s: network error: %s", key, e.reason)
                continue
            log.info("lead %s (%s) posted: HTTP %s", key, lead["name"], status_code)
            seen_ids.add(key)
            save_state(seen_ids)
            imap.store(uid, "+FLAGS", "\\Seen")
    finally:
        imap.logout()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--loop", type=int, metavar="SECONDS", help="poll repeatedly")
    ap.add_argument("--dry-run", action="store_true", help="print payloads, do not POST or mark read")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    missing = [n for n, v in (("GMAIL_USER", GMAIL_USER), ("GMAIL_APP_PASSWORD", GMAIL_APP_PASSWORD),
                              ("CLIENTWORK_API_KEY", API_KEY if not args.dry_run else "x")) if not v]
    if missing:
        sys.exit("Missing env vars: " + ", ".join(missing))

    while True:
        try:
            process_inbox(args.dry_run)
        except Exception:
            log.exception("run failed")
            if not args.loop:
                raise
        if not args.loop:
            break
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
