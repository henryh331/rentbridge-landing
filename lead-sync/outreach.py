"""Automated email outreach for car-accident leads.

Each enrolled lead gets three emails from one of two sequences (car accident / workers comp): immediate, day 4, and day 7 (1 week).
Standard library only; mail is sent over Gmail SMTP with the same app password
the inbox poller uses.

OUTREACH_MODE controls what actually happens (default: dry-run, nothing is sent):
  dry-run  log what would be sent, send nothing          <- default
  test     send every email to OUTREACH_TEST_TO instead of the lead
  live     send to the real lead
"""
import datetime as dt
import json
import logging
import os
import imaplib
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("outreach")


def _env(name, default=None):
    return os.environ.get(name, default)


def mode():
    return _env("OUTREACH_MODE", "dry-run").lower()


def state_path():
    return Path(_env("OUTREACH_STATE_FILE", Path(__file__).with_name("outreach_state.json")))


# ------------------------------------------------------------- templates
GREETING = "Hi {first_name},"

# Two sequences, keyed by name. Each stage: (subject, body, has_own_signoff)
SEQUENCES = {
    "car": {
        "immediate": (
            "Your online inquiry about your car accident",
            "We’re reaching out to you in regards to the inquiry you did online through one of our "
            "websites about a car accident injury you sustained recently. If you were injured you can "
            "be eligible for immediate compensation. We believe we can help you out. When would be a "
            "good time and day for a quick call to discuss what you are eligible for?", False),
        "day4": (
            "Your online inquiry about your car accident",
            "Just wanted to check in with you. You recently inquired through one of our websites about "
            "your rights and/or benefits from a recent car accident. I believe we can help you out. "
            "What would be a good time and day for a quick call to discuss how we can help you. This "
            "no obligation Consultation is completely free.", False),
        "week1": (
            "Your online inquiry about your car accident",
            "Are you still looking for someone to help you with your car Accident injury? You recently "
            "inquired about benefits due to you from a recent car accident that you had. I was "
            "following up to see if you would be open for a quick no obligation and free consultation "
            "to explain what benefits you are entitled to. What time and day would work for a quick "
            "phone call?", False),
    },
    "workcomp": {
        "immediate": (
            "Your online inquiry about your work injury",
            "We are reaching out to you in regards to the inquiry you did online through one of our "
            "websites about an on the job injury you had. We believe we can help you out. What would be "
            "a good time and day we can call you to discuss how we can help you? We are available 7 days "
            "a week from 8am to 10 pm.\n\nThank you,\nAccident Defenders", True),
        "day4": (
            "Your online inquiry about your work injury",
            "Just wanted to check back with you. You inquired about in injury you sustained on the job "
            "through one of our websites. I believe we can help you out. If you are injured and are not "
            "able to work, you can be eligible for immediate compensation. When would be a good time for "
            "a quick call to explain what you are entitled to?", False),
        "week1": (
            "Your online inquiry about your work injury",
            "Are you still looking for someone to help you in regards to your work injury ? About a week "
            "ago you reached out through our website Inquiring about your Work injury, benefits. Just "
            "wanted to see if you would have a few minutes to talk about that anytime soon. What would be "
            "a good time for a no obligation Free consultation to find out what You are entitled to.?", False),
    },
}

# (stage, days after enrollment) in sending order; same timing for both sequences
SCHEDULE = [("immediate", 0), ("day4", 4), ("week1", 7)]


def first_name(full_name):
    token = (full_name or "").strip().split(" ")[0]
    if not token:
        return "there"
    return token.capitalize() if token.isupper() or token.islower() else token


def render(stage, name, sequence="car"):
    """Return (subject, plain-text body) for a stage of a sequence."""
    subject, text, own_signoff = SEQUENCES[sequence][stage]
    body = f"{GREETING.format(first_name=first_name(name))}\n\n{text}"
    sig = _env("OUTREACH_SIGNATURE", "").replace("\\n", "\n").strip()
    if sig and not own_signoff:
        body += f"\n\n{sig}"
    return subject, body


# ------------------------------------------------------------- state
def _load():
    try:
        return json.loads(state_path().read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save(state):
    state_path().write_text(json.dumps(state, indent=2, sort_keys=True))


def enroll(key, name, email, sequence="car", column_id=None, now=None):
    """Add a lead to the sequence (idempotent)."""
    if not email:
        log.info("outreach: %s has no email, not enrolled", key)
        return False
    state = _load()
    if key in state:
        return False
    state[key] = {"name": name, "email": email, "sequence": sequence, "column_id": column_id,
                  "enrolled_at": (now or dt.datetime.now(dt.timezone.utc)).isoformat(), "sent": {}}
    _save(state)
    log.info("outreach: enrolled %s in %s sequence", key, sequence)
    return True


def due_stage(entry, now):
    """Stage to send now for this lead, or None. Overdue earlier stages are skipped."""
    enrolled = dt.datetime.fromisoformat(entry["enrolled_at"])
    due = [s for s, days in SCHEDULE
           if s not in entry["sent"] and enrolled + dt.timedelta(days=days) <= now]
    if not due:
        return None, []
    return due[-1], due[:-1]  # send the latest due stage, skip stale ones


# ------------------------------------------------------------- sending
def send_email(to, subject, body):
    user, pwd = _env("GMAIL_USER"), _env("GMAIL_APP_PASSWORD")
    msg = EmailMessage()
    msg["From"] = _env("OUTREACH_FROM", user)
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL(_env("SMTP_HOST", "smtp.gmail.com"), 465, timeout=30) as s:
        s.login(user, pwd)
        s.send_message(msg)


# Column each sequence's leads are created in (fallback for entries saved before
# the column was stored). A lead that moves elsewhere has been picked up by a person.
_DEFAULT_COLUMN = {
    "car": "6500b97d-46e7-42f4-95af-73cf58186fb5",
    "workcomp": "b66a03ee-5e89-4446-874c-235896496bb8",
}


def crm_stop_reason(entry, stage):
    """Why outreach should stop for this lead according to the CRM, or None to continue.

    Stops when someone has worked the lead: its status is no longer "lead" (e.g.
    "contacted"), it was moved out of the pipeline column it was created in, it was
    marked do-not-email, it carries a stop tag (default: "contacted"), or (for follow-ups) it no longer exists. Raises on API errors,
    so the caller holds the email rather than sending blind.
    """
    base = _env("CLIENTWORK_API_URL", "https://app.clientwork.ai/api/leads")
    req = urllib.request.Request(
        f"{base}?email={urllib.parse.quote(entry['email'])}&limit=20",
        headers={"X-API-Key": _env("CLIENTWORK_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=30) as resp:
        records = json.load(resp).get("data", [])
    records = [r for r in records if (r.get("email") or "").lower() == entry["email"].lower()]
    if not records:
        return "lead no longer in CRM" if stage != "immediate" else None
    expected = entry.get("column_id") or _DEFAULT_COLUMN.get(entry.get("sequence", "car"))
    for r in records:
        status = (r.get("status") or "lead").lower()
        if status != "lead":
            return f"CRM status is '{status}'"
        if r.get("do_not_email"):
            return "marked do-not-email"
        stop_tags = {t.strip().lower() for t in _env("OUTREACH_STOP_TAGS", "contacted").split(",") if t.strip()}
        hit = stop_tags & {str(t.get("name") if isinstance(t, dict) else t).lower() for t in (r.get("tags") or [])}
        if hit:
            return f"lead tagged '{sorted(hit)[0]}'"
        if expected and r.get("column_id") and r["column_id"] != expected:
            return "lead moved to another pipeline column"
    return None


def has_replied(email_addr, since):
    """True if the inbox has any email FROM `email_addr` received after `since`.

    Searches All Mail (so archived replies count). Raises on connection problems:
    the caller then holds the follow-up rather than risk emailing someone who replied.
    """
    imap = imaplib.IMAP4_SSL(_env("IMAP_HOST", "imap.gmail.com"))
    try:
        imap.login(_env("GMAIL_USER"), _env("GMAIL_APP_PASSWORD"))
        status, _ = imap.select(_env("OUTREACH_REPLY_MAILBOX", '"[Gmail]/All Mail"'), readonly=True)
        if status != "OK":
            raise RuntimeError("could not open reply mailbox")
        day = since.strftime("%d-%b-%Y")
        status, data = imap.search(None, "SINCE", day, "FROM", f'"{email_addr}"')
        for uid in (data[0].split() if status == "OK" else []):
            _, meta = imap.fetch(uid, "(INTERNALDATE)")
            received = imaplib.Internaldate2tuple(meta[0])
            if received and dt.datetime(*received[:6], tzinfo=dt.timezone.utc) >= since - dt.timedelta(minutes=1):
                return True
        return False
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def run_due(now=None, sender=send_email, replied=has_replied, crm=crm_stop_reason):
    """Send every email that is due. Safe to call on each poll.

    Before every email, checks the CRM (status changed to e.g. "contacted", lead
    moved, do-not-email): if so the whole sequence stops for that lead. Before any
    follow-up, also checks whether the lead has written back.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    m = mode()
    state = _load()
    for key, entry in state.items():
        if entry.get("stopped"):
            continue
        stage, stale = due_stage(entry, now)
        for s in stale:
            entry["sent"][s] = "skipped"
        if not stage:
            continue
        try:
            reason = crm(entry, stage)
        except Exception:
            log.exception("outreach: CRM check failed for %s, holding %s", key, stage)
            continue
        if reason:
            entry["stopped"] = f"{reason} (detected {now.isoformat()})"
            log.info("outreach: %s, stopping outreach for %s", reason, key)
            continue
        if stage != "immediate":
            try:
                if replied(entry["email"], dt.datetime.fromisoformat(entry["enrolled_at"])):
                    entry["stopped"] = f"replied (detected {now.isoformat()})"
                    log.info("outreach: lead replied, stopping follow-ups for %s", key)
                    continue
            except Exception:
                log.exception("outreach: reply check failed for %s, holding %s", key, stage)
                continue
        subject, body = render(stage, entry["name"], entry.get("sequence", "car"))
        if m == "dry-run":
            log.info("outreach [dry-run] would send %s for %s", stage, key)
            continue  # nothing recorded, so it is retried once mode changes
        to = entry["email"] if m == "live" else _env("OUTREACH_TEST_TO", "demoashishbgs@gmail.com")
        try:
            sender(to, subject, body)
        except Exception:
            log.exception("outreach: failed to send %s for %s, will retry", stage, key)
            continue
        entry["sent"][stage] = now.isoformat()
        log.info("outreach [%s] sent %s for %s", m, stage, key)
    _save(state)
