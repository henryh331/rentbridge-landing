#!/usr/bin/env python3
"""Telegram -> ClientWork: message the bot "move Jane Smith (jane@x.com) to contacted"
and it moves that lead to the Contacted column.

Standalone long-polling bot (stdlib only). Runs anywhere Python 3 runs, no Claude session needed.

Env:
  TELEGRAM_BOT_TOKEN      from BotFather
  CLIENTWORK_API_KEY      ClientWork API key (sk_...)
  TELEGRAM_ALLOWED_IDS    comma-separated numeric Telegram user IDs allowed to command the bot

Modes: `python telegram_bot.py` polls forever; `--once` handles what is waiting and exits.
Only messages from allowed IDs are acted on; everyone else is ignored silently.
"""
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("telegram_bot")

API_BASE = "https://app.clientwork.ai/api/leads"
# pipeline -> (pipeline_id, "Contacted" column_id)
PIPELINES = {
    "car": ("b6a103e1-736a-4d5b-87b3-52abcd5160bc", "11741447-15b7-4b39-a658-338e02be6198"),
    "avvo": ("f90b4e07-ce9e-4db6-93ea-146e7858aa93", "fc07b1e5-5ba8-4fe6-b9cc-6a665f497ea6"),
}
PIPELINE_LABELS = {"car": "Car Accident Leads", "avvo": "Avvo Leads"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
INTENT_RE = re.compile(r"\bcontact(?:ed)?\b|\breached\b|\bcalled\b|\bspoke\b", re.I)
NAME_RE = re.compile(
    r"\b(?:move|change|mark|set|update|put)\s+(?:the\s+)?(?:status\s+of\s+)?(?:this\s+)?(?:lead\s+)?"
    r"(?P<name>.+?)\s*(?:'s\s+)?(?:lead\s+)?(?:\bto\b|\bas\b|->|=>|\bstatus\b)", re.I)


def parse_command(text):
    """Return {'email','name','pipeline'} or None if the text isn't a 'mark contacted' request."""
    if not text or not INTENT_RE.search(text):
        return None
    pipeline = "avvo" if re.search(r"\bavvo\b", text, re.I) else "car"
    m = EMAIL_RE.search(text)
    if m:
        return {"email": m.group(0), "name": None, "pipeline": pipeline}
    m = NAME_RE.search(text)
    if not m:
        return None
    name = re.sub(r"\(.*?\)|\bavvo\b|\bcar accident\b", "", m.group("name"), flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" .,:;-")
    return {"email": None, "name": name, "pipeline": pipeline} if name else None


def _request(url, method="GET", body=None):
    headers = {"X-API-Key": os.environ["CLIENTWORK_API_KEY"], "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode() or "{}")


def find_leads(cmd):
    q = ({"email": cmd["email"]} if cmd["email"] else {"search": cmd["name"]})
    q["limit"] = 10
    return _request(f"{API_BASE}?{urllib.parse.urlencode(q)}").get("data") or []


def lead_label(lead):
    name = lead.get("name") or " ".join(filter(None, [lead.get("first_name"), lead.get("last_name")])) or "(no name)"
    extra = lead.get("email") or lead.get("phone") or ""
    return f"{name} {extra}".strip()


def mark_contacted(lead_id, pipeline):
    pid, cid = PIPELINES[pipeline]
    return _request(f"{API_BASE}/{lead_id}", "PUT", {"pipeline_id": pid, "column_id": cid})


def handle_text(text):
    """Return the reply string for one incoming message, or None to stay silent."""
    cmd = parse_command(text)
    if cmd is None:
        return ('I move leads to Contacted. Try: "move Jane Smith to contacted" or '
                '"move jane@example.com to contacted" (add "avvo" for the Avvo pipeline).')
    try:
        leads = find_leads(cmd)
    except (urllib.error.URLError, ValueError) as e:
        log.warning("lookup failed: %s", e)
        return "Couldn't reach ClientWork, nothing changed. Try again in a moment."
    who = cmd["email"] or cmd["name"]
    if not leads:
        return f'No lead found for "{who}". Nothing changed.'
    if len(leads) > 1:
        lines = "\n".join(f"- {lead_label(l)}" for l in leads[:8])
        return f'{len(leads)} leads match "{who}". Resend with the email of the right one:\n{lines}'
    lead = leads[0]
    try:
        mark_contacted(lead["id"], cmd["pipeline"])
    except urllib.error.HTTPError as e:
        log.warning("update failed: HTTP %s", e.code)
        return f"Found {lead_label(lead)} but the update failed (HTTP {e.code}). Nothing changed."
    except (urllib.error.URLError, ValueError) as e:
        log.warning("update failed: %s", e)
        return f"Found {lead_label(lead)} but couldn't reach ClientWork. Nothing changed."
    return f"Done: {lead_label(lead)} moved to Contacted in {PIPELINE_LABELS[cmd['pipeline']]}."


def tg(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    req = urllib.request.Request(url, data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def _check_env():
    allowed = {x.strip() for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "").split(",") if x.strip()}
    if not allowed:
        sys.exit("TELEGRAM_ALLOWED_IDS is required (refusing to run open to everyone)")
    for var in ("TELEGRAM_BOT_TOKEN", "CLIENTWORK_API_KEY"):
        if not os.environ.get(var):
            sys.exit(f"{var} is required")
    return allowed


def process(upd, allowed):
    msg = upd.get("message") or {}
    sender = str((msg.get("from") or {}).get("id", ""))
    if sender not in allowed or not msg.get("text"):
        return  # silently ignore strangers
    reply = handle_text(msg["text"])
    if reply:
        try:
            tg("sendMessage", chat_id=msg["chat"]["id"], text=reply)
        except (urllib.error.URLError, ValueError) as e:
            log.warning("sendMessage failed: %s", e)


def run_once():
    """Handle everything waiting at Telegram, then exit (for scheduled runs, e.g. GitHub Actions).
    Telegram keeps unread messages for 24h, so a late run loses nothing. Updates are confirmed
    only after handling; a crash mid-way re-handles them, and moving a lead to Contacted twice is harmless."""
    allowed = _check_env()
    res = tg("getUpdates", timeout=0, limit=100, allowed_updates=["message"])
    updates = res.get("result", [])
    log.info("%d pending update(s)", len(updates))
    for upd in updates:
        process(upd, allowed)
    if updates:
        tg("getUpdates", timeout=0, limit=1, offset=updates[-1]["update_id"] + 1)


def run():
    allowed = _check_env()
    offset = None
    log.info("bot started; allowed ids: %d", len(allowed))
    while True:
        try:
            res = tg("getUpdates", timeout=50, offset=offset, allowed_updates=["message"])
        except (urllib.error.URLError, ValueError, TimeoutError) as e:
            log.warning("getUpdates failed: %s", e)
            time.sleep(5)
            continue
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            process(upd, allowed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_once() if "--once" in sys.argv else run()
