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

import outreach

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

# Car-accident sources (Legal Brand Marketing + Injury Lead Gen) go to their own pipeline.
CAR_PIPELINE_ID = cfg("CAR_PIPELINE_ID", "b6a103e1-736a-4d5b-87b3-52abcd5160bc")
CAR_COLUMN_ID = cfg("CAR_COLUMN_ID", "6500b97d-46e7-42f4-95af-73cf58186fb5")
CAR_PRIORITY = cfg("CAR_PRIORITY", "medium")
# Only these subjects are treated as car-accident leads (both senders also send
# workers' comp leads and refund notices, which are ignored).
CAR_SUBJECT_RE = cfg("CAR_SUBJECT_RE", r"auto accident|car accident")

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


def _readers(html):
    """Return (after, inline) lookup helpers over the email's text lines."""
    p = _TextLines()
    p.feed(html)
    p.close()
    lines = p.lines

    def after(label):
        """Value on the line following an exact `label` line (label/value tables)."""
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

    return after, inline


def parse_lead(html):
    """Avvo / Martindale (ExpertHub) notification -> lead dict, or None."""
    after, inline = _readers(html)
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


def parse_lbm(html):
    """Legal Brand Marketing auto-accident notification -> lead dict, or None."""
    after, _ = _readers(html)
    first, last = after("First Name"), after("Last Name")
    email_addr, phone = after("Email"), after("Phone")
    if not (first or last) or not (email_addr or phone):
        return None
    loc = ", ".join(x for x in (after("City"), after("State")) if x)
    return {
        "lead_id": f"LBM-{after('Lead ID')}" if after("Lead ID") else "",
        "name": f"{first} {last}".strip(),
        "email": email_addr.lower(),
        "phone": normalize_phone(phone),
        "practice_area": "Car Accident",
        "location": f"{loc} {after('Zip Code')}".strip(),
        "time_entered": "",
        "case_summary": {},
        "description": after("Notes"),
    }


def parse_ilg(html):
    """Injury Lead Gen auto-accident notification -> lead dict, or None."""
    after, _ = _readers(html)
    name, email_addr, phone = after("Name"), after("Email"), after("Phone")
    if not name or not (email_addr or phone):
        return None
    return {
        "lead_id": "",  # no ID in these emails; deduped on the Message-ID header
        "name": name,
        "email": email_addr.lower(),
        "phone": normalize_phone(phone),
        "practice_area": "Car Accident",
        "location": after("Location"),
        "time_entered": "",
        "case_summary": {},
        "description": after("Lead Notes"),
    }


def _avvo_fields():
    return {"lead_source": LEAD_SOURCE, "tags": TAGS, "pipeline_id": PIPELINE_ID, "column_id": COLUMN_ID}


def _car_fields(source, detail):
    return lambda: {
        "lead_source": source,
        "lead_source_detail": {"value": detail},
        "tags": ["lead", "car-accident"],
        "pipeline_id": CAR_PIPELINE_ID,
        "column_id": CAR_COLUMN_ID,
        "priority": CAR_PRIORITY,
    }


# One entry per email sender. `fields` supplies the source-specific API fields.
SOURCES = [
    {"name": "avvo", "sender": SENDER_FILTER, "subject_re": None, "parse": parse_lead, "outreach": "workcomp", "fields": _avvo_fields},
    {"name": "lbm", "sender": "noreply@leads.legalbrandmarketing.com", "subject_re": CAR_SUBJECT_RE,
     "parse": parse_lbm, "outreach": "car", "fields": _car_fields("Legal Brand Marketing", "LBM - Car Accident")},
    {"name": "ilg", "sender": "newlead@injuryleadgen.com", "subject_re": CAR_SUBJECT_RE,
     "parse": parse_ilg, "outreach": "car", "fields": _car_fields("Injury Lead Gen", "ILG - Car Accident")},
]


def build_payload(lead, source=None):
    source = source or SOURCES[0]
    payload = {"name": lead["name"], "email": lead["email"], "phone": lead["phone"], **source["fields"]()}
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
        since = (datetime.date.today() - datetime.timedelta(days=MAX_AGE_DAYS)).strftime("%d-%b-%Y")
        for source in SOURCES:
            status, data = imap.search(None, "UNSEEN", "SINCE", since, "FROM", f'"{source["sender"]}"')
            uids = data[0].split() if status == "OK" else []
            log.info("[%s] %d unread candidate email(s)", source["name"], len(uids))
            for uid in uids:
                _process_one(imap, uid, source, seen_ids, dry_run)
    finally:
        imap.logout()
    if not dry_run:
        outreach.run_due()  # immediate / day-4 / week-1 emails that have come due


def _process_one(imap, uid, source, seen_ids, dry_run):
    # BODY.PEEK keeps the mail unread until we've handled it successfully.
    _, msg_data = imap.fetch(uid, "(BODY.PEEK[])")
    msg = email.message_from_bytes(msg_data[0][1])
    subject = str(make_header(decode_header(msg.get("Subject", ""))))
    if source["subject_re"] and not re.search(source["subject_re"], subject, re.I):
        log.debug("[%s] skipping %r (subject not a car-accident lead)", source["name"], subject)
        return
    lead = source["parse"](html_from_message(msg))
    if not lead:
        log.warning("[%s] uid %s (%r): no lead found, leaving unread", source["name"], uid.decode(), subject)
        return
    key = lead["lead_id"] or msg.get("Message-ID", "").strip() or f"{source['name']}:{uid.decode()}"
    if key in seen_ids:
        log.info("lead %s already sent, marking read", key)
        imap.store(uid, "+FLAGS", "\\Seen")
        return
    payload = build_payload(lead, source)
    if dry_run:
        print(json.dumps(payload, indent=2))
        return
    try:
        status_code, _ = post_lead(payload)
    except urllib.error.HTTPError as e:
        log.error("lead %s: API returned %s: %s", key, e.code, e.read().decode(errors="replace")[:300])
        return  # stays unread -> retried next run
    except urllib.error.URLError as e:
        log.error("lead %s: network error: %s", key, e.reason)
        return
    log.info("[%s] lead %s (%s) posted: HTTP %s", source["name"], key, lead["name"], status_code)
    seen_ids.add(key)
    save_state(seen_ids)
    if source.get("outreach"):
        outreach.enroll(key, lead["name"], lead["email"], source["outreach"])
    imap.store(uid, "+FLAGS", "\\Seen")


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
