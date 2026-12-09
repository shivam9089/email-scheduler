#!/usr/bin/env python3
"""
Schedule personalised emails from local files. Google sends them, so your Mac can be off.

Files in this folder:
  emails.txt      one person per line:  alice@gmail.com, Alice
  message.txt     "Subject: ..." line, optional "From-Name: ..." line, blank line, then the body.
                  Use {name} where the first name goes.
  attachments/    every file in here is attached
  config.json     {"web_app_url": "...", "token": "..."}   (one-time setup)

Commands:
  python3 schedule.py "2026-12-09 09:30"      first email at that time, then one every 5 min
  python3 schedule.py "tomorrow 09:30"
  python3 schedule.py "09:30" --gap 10        10 minutes between emails
  python3 schedule.py now --test me@gmail.com send one test email to yourself
  python3 schedule.py --status                progress of the last batch
  python3 schedule.py --cancel                cancel unsent emails of the last batch
  python3 schedule.py --check                 test the connection
"""
import argparse
import base64
import hashlib
import json
import mimetypes
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
EMAILS = HERE / "emails.txt"
MESSAGE = HERE / "message.txt"
ATTACH_DIR = HERE / "attachments"
LAST_BATCH = HERE / ".last_batch"
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
GMAIL_ATTACH_LIMIT = 24 * 1024 * 1024


# ---------------------------------------------------------------- server
def load_config():
    if not CONFIG.exists():
        sys.exit(f"Missing {CONFIG.name}. Create it with your web app URL and token (see README).")
    cfg = json.loads(CONFIG.read_text())
    if not cfg.get("web_app_url") or not cfg.get("token") or "PASTE" in cfg["web_app_url"] + cfg["token"]:
        sys.exit(f"Fill in web_app_url and token in {CONFIG.name}.")
    return cfg


def call(cfg, action, **payload):
    payload.update(action=action, token=cfg["token"])
    req = urllib.request.Request(cfg["web_app_url"], data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error talking to Google: {e}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("Google returned a web page instead of JSON. Check the web app URL and that "
                           "access is set to 'Anyone'. First 200 chars:\n" + raw[:200])
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "unknown error"))
    return data


# ---------------------------------------------------------------- local files
def read_recipients():
    if not EMAILS.exists():
        sys.exit(f"Missing {EMAILS.name}")
    people, seen = [], set()
    for n, line in enumerate(EMAILS.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[,\t;]", line) if p.strip()]
        if len(parts) == 1:
            parts = line.split()
        email = next((p for p in parts if "@" in p), "").strip("<>")
        name = " ".join(p for p in parts if p != email and "@" not in p).strip()
        if not EMAIL_RE.match(email):
            print(f"  ! line {n}: no valid email in {line!r}, skipped")
            continue
        if email.lower() in seen:
            print(f"  ! line {n}: duplicate {email}, skipped")
            continue
        seen.add(email.lower())
        people.append((email, name))
    return people


def read_message():
    if not MESSAGE.exists():
        sys.exit(f"Missing {MESSAGE.name}")
    text = MESSAGE.read_text(encoding="utf-8").replace("\r\n", "\n")
    head, sep, body = text.partition("\n\n")
    headers = {}
    for line in head.splitlines():
        key, colon, value = line.partition(":")
        if colon and key.strip().lower() in ("subject", "from-name"):
            headers[key.strip().lower()] = value.strip()
        else:
            headers = {}  # first block is not a header block
            break
    if not headers.get("subject"):
        sys.exit(f"{MESSAGE.name} must start with a 'Subject: ...' line, then a blank line, then the message.")
    body = body.strip("\n") + "\n"
    if "{name}" not in body:
        print("  ! Note: message has no {name} placeholder.")
    return headers["subject"], headers.get("from-name", ""), body


def read_attachments():
    if not ATTACH_DIR.is_dir():
        return []
    files = sorted(p for p in ATTACH_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    total = sum(p.stat().st_size for p in files)
    if total > GMAIL_ATTACH_LIMIT:
        sys.exit(f"Attachments total {total / 1e6:.1f} MB; Gmail allows about 24 MB.")
    return files


def parse_when(s):
    s = s.strip().lower()
    now = datetime.now()
    if s == "now":
        return now + timedelta(minutes=1)
    m = re.fullmatch(r"(today|tomorrow|day after)?\s*(\d{1,2}):(\d{2})", s)
    if m:
        day = {"today": 0, "tomorrow": 1, "day after": 2}.get(m.group(1) or "", None)
        t = now.replace(hour=int(m.group(2)), minute=int(m.group(3)), second=0, microsecond=0)
        if day is None:
            return t if t > now else t + timedelta(days=1)
        return t + timedelta(days=day)
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M")
    except ValueError:
        sys.exit(f'Could not read time {s!r}. Use "2026-12-09 09:30", "tomorrow 09:30", "09:30" or "now".')


def fmt(ms_or_dt):
    dt = datetime.fromtimestamp(ms_or_dt / 1000) if isinstance(ms_or_dt, (int, float)) else ms_or_dt
    return dt.strftime("%a %d %b %Y, %H:%M")


# ---------------------------------------------------------------- commands
def cmd_schedule(args):
    start = parse_when(args.when)
    if start <= datetime.now():
        sys.exit(f"{fmt(start)} is in the past.")
    subject, from_name, body = read_message()
    files = read_attachments()
    people = read_recipients()
    if args.test:  # one email to yourself, using the first person's name for the preview
        people = [(args.test, people[0][1] if people else "")]
    if not people:
        sys.exit("No recipients.")

    plan = [(email, name, start + timedelta(minutes=args.gap * i)) for i, (email, name) in enumerate(people)]

    print(f"\nSubject     : {subject}")
    print(f"From name   : {from_name or '(your Gmail name)'}")
    print(f"Attachments : {', '.join(f.name for f in files) or 'none'}")
    print(f"Recipients  : {len(plan)}  ({args.gap} min apart)")
    print(f"First email : {fmt(plan[0][2])}")
    print(f"Last email  : {fmt(plan[-1][2])}")
    print("\n--- Preview for", plan[0][0], "---")
    print(body.replace("{name}", plan[0][1] or "there"))
    print("-" * 40)

    per_day = {}
    for _, _, t in plan:
        per_day[t.date()] = per_day.get(t.date(), 0) + 1
    if max(per_day.values()) > 100:
        print("  ! More than 100 emails fall on one day. Free Gmail allows ~100/day from scripts;")
        print("    the rest will wait and go out the next day automatically.")

    if args.dry_run:
        for email, name, t in plan:
            print(f"  [dry-run] {t:%d %b %H:%M}  {email:35} Hi {name or 'there'}")
        return
    if not args.yes and input("\nSchedule these? [y/N] ").strip().lower() != "y":
        print("Cancelled; nothing scheduled.")
        return

    cfg = load_config()
    try:
        info = call(cfg, "ping")
        print(f"\nConnected. Emails will be sent from {info['account']}.")

        file_ids = []
        for f in files:
            data = f.read_bytes()
            r = call(cfg, "upload", name=f.name, sha=hashlib.sha256(data).hexdigest(),
                     mimeType=mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                     data=base64.b64encode(data).decode())
            file_ids.append(r["fileId"])
            print(f"  attachment {f.name}: {'already on Drive' if r['reused'] else 'uploaded'}")
    except RuntimeError as e:
        sys.exit(f"Error: {e}")

    batch = ("test-" if args.test else "") + datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"\nScheduling batch {batch} (one at a time, {args.pause}s apart)...")
    done = 0
    for i, (email, name, t) in enumerate(plan, 1):
        try:
            call(cfg, "schedule", batch=batch, email=email, name=name, subject=subject,
                 fromName=from_name, body=body.replace("{name}", name or "there"),
                 sendAt=int(t.timestamp() * 1000), fileIds=file_ids)
        except RuntimeError as e:
            print(f"  [{i}/{len(plan)}] FAILED {email}: {e}")
            print(f"\nStopped. {done} of {len(plan)} were scheduled in batch {batch}.")
            print(f"To start over: python3 schedule.py --cancel {batch}   then run again.")
            LAST_BATCH.write_text(batch)
            sys.exit(1)
        done += 1
        print(f"  [{i}/{len(plan)}] {t:%d %b %H:%M}  {email}")
        if i < len(plan):
            time.sleep(args.pause)

    LAST_BATCH.write_text(batch)
    print(f"\nAll {done} scheduled in batch {batch}. You can turn off your Mac.")
    print("Check progress any time:  python3 schedule.py --status")


def last_batch(arg):
    if arg and arg != "LAST":
        return arg
    if not LAST_BATCH.exists():
        sys.exit("No previous batch found; pass the batch id.")
    return LAST_BATCH.read_text().strip()


def cmd_status(batch):
    cfg = load_config()
    batch = last_batch(batch)
    try:
        r = call(cfg, "status", batch=batch)
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
    c = r["counts"]
    print(f"Batch {batch}: {c.get('sent', 0)} sent, {c.get('pending', 0)} pending, "
          f"{c.get('failed', 0)} failed, {c.get('cancelled', 0)} cancelled")
    if r.get("next"):
        print(f"Next email : {fmt(r['next'])}")
        print(f"Last email : {fmt(r['last'])}")
    for f in r.get("failures", []):
        print("  failed:", f)


def cmd_cancel(batch):
    cfg = load_config()
    batch = last_batch(batch)
    try:
        r = call(cfg, "cancel", batch=batch)
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
    print(f"Cancelled {r['cancelled']} unsent email(s) in batch {batch}.")


def main():
    p = argparse.ArgumentParser(description="Schedule personalised emails; Google sends them.")
    p.add_argument("when", nargs="?", help='"2026-12-09 09:30", "tomorrow 09:30", "09:30" or "now"')
    p.add_argument("--gap", type=float, default=5, help="minutes between emails (default 5)")
    p.add_argument("--pause", type=float, default=2, help="seconds between scheduling calls (default 2)")
    p.add_argument("--test", metavar="EMAIL", help="schedule a single email to this address only")
    p.add_argument("--dry-run", action="store_true", help="show the plan; schedule nothing")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p.add_argument("--status", nargs="?", const="LAST", metavar="BATCH", help="show progress")
    p.add_argument("--cancel", nargs="?", const="LAST", metavar="BATCH", help="cancel unsent emails")
    p.add_argument("--check", action="store_true", help="test the connection to Google")
    args = p.parse_args()

    if args.check:
        try:
            info = call(load_config(), "ping")
        except RuntimeError as e:
            sys.exit(f"Error: {e}")
        print(f"OK. Connected to {info['account']}. Emails left today: {info['quota']}")
    elif args.status:
        cmd_status(args.status)
    elif args.cancel:
        cmd_cancel(args.cancel)
    elif args.when:
        cmd_schedule(args)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
