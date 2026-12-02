"""Send syllabus-request emails to instructors on the outreach list.

Usage (run from syllabus-pipeline/):
    # 1. Preview only (default): writes .eml files, sends nothing
    python src/send_outreach.py --subject MATH --limit 50

    # 2. Send the whole batch to YOURSELF first to check formatting
    python src/send_outreach.py --subject MATH --limit 50 --send --test-to you@ucsd.edu

    # 3. Real send
    python src/send_outreach.py --subject MATH --limit 50 --send

Inputs:
    ../outreach_courses_2022_2025.csv     made by ../build_outreach_list.py
    outreach/template.txt                 first line "Subject: ...", blank line, body
    outreach/cc.txt                       one CC address per line (# comments ok)

Template placeholders (Python {name} syntax):
    {first_name} {last_name} {full_name} {email}
    {courses}       e.g. "MATH 20C (Calculus/Science & Engineering) and MATH 109 (...)"
    {course_codes}  e.g. "MATH 20C, MATH 109, and MATH 3C"
    {course_list}   one course per line with the terms taught, for a bulleted list
    {subject}       the department code you filtered on

SMTP settings come from environment variables (never put them in code):
    SMTP_HOST (default smtp.gmail.com), SMTP_PORT (default 587),
    SMTP_USER (your address), SMTP_PASSWORD (app password; prompted if unset),
    FROM_NAME (display name, optional), REPLY_TO (optional reply address)

Sending is refused while the template still contains a [BRACKETED PLACEHOLDER].

Every real send is appended to data/outreach/sent_log.csv, and anyone already
in that log is skipped, so re-running after a crash never double-emails.
"""
import argparse
import csv
import getpass
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIST = ROOT.parent / "outreach_courses_2022_2025.csv"
TEMPLATE = ROOT / "outreach" / "template.txt"
CC_FILE = ROOT / "outreach" / "cc.txt"
OUT = ROOT / "data" / "outreach"
PREVIEW = OUT / "preview"
SENT_LOG = OUT / "sent_log.csv"
LOG_FIELDS = ["sent_at", "instructor", "email", "cc", "subject_line", "courses", "message_id", "test_to"]


def split_name(full: str) -> tuple[str, str]:
    """'Bennett, Mary Elizabeth' -> ('Mary', 'Bennett')."""
    if "," not in full:
        parts = full.split()
        return parts[0], parts[-1]
    last, first = full.split(",", 1)
    first = first.strip().split()
    return (first[0] if first else ""), last.strip()


def join_list(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def load_template(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    first, _, body = text.partition("\n")
    if not first.lower().startswith("subject:"):
        sys.exit(f"{path}: first line must be 'Subject: ...'")
    return first.split(":", 1)[1].strip(), body.lstrip("\n")


def load_cc(path: Path) -> list[str]:
    if not path.exists():
        return []
    lines = [l.split("#", 1)[0].strip() for l in path.read_text().splitlines()]
    return [l for l in lines if l]


def load_sent() -> set[str]:
    if not SENT_LOG.exists():
        return set()
    with open(SENT_LOG, newline="", encoding="utf-8") as f:
        return {r["email"].lower() for r in csv.DictReader(f) if not r.get("test_to")}


def build_recipients(list_path: Path, subject: str, limit: int, skip: set[str]) -> list[dict]:
    df = pd.read_csv(list_path, dtype={"Course": str})
    df = df[(df["Subject"] == subject) & df["Email"].notna()]
    people = []
    for (name, email), g in df.groupby(["Instructor", "Email"]):
        if email.lower() in skip:
            continue
        g = g.sort_values(["Years_Taught", "Course"], ascending=[False, True])
        labels = [f"{r.Subject} {r.Course} ({r.Title})" for r in g.itertuples()]
        first, last = split_name(name)
        people.append({
            "full_name": name, "first_name": first, "last_name": last, "email": email,
            "subject": subject, "max_years": g["Years_Taught"].max(),
            "courses": join_list(labels),
            "course_codes": join_list([f"{r.Subject} {r.Course}" for r in g.itertuples()]),
            "course_list": "\n".join(f"- {l}: {r.Terms}" for l, r in zip(labels, g.itertuples())),
        })
    # most years teaching the same course first: best panel candidates
    people.sort(key=lambda p: (-p["max_years"], p["last_name"], p["first_name"]))
    return people[:limit]


def make_message(p: dict, subj_tmpl: str, body_tmpl: str, sender: str, cc: list[str],
                 test_to: str | None) -> EmailMessage:
    try:
        subject_line = subj_tmpl.format_map(p)
        body = body_tmpl.format_map(p)
    except KeyError as e:
        sys.exit(f"Template uses unknown placeholder {e}. Valid: first_name, last_name, "
                 "full_name, email, courses, course_codes, course_list, subject")
    msg = EmailMessage()
    msg["From"] = sender
    if test_to:
        msg["To"] = test_to
        msg["Subject"] = f"[TEST -> {p['email']}] {subject_line}"
        body = f"[TEST] Would go to: {p['email']}  CC: {', '.join(cc) or '(none)'}\n\n{body}"
    else:
        msg["To"] = formataddr((f"{p['first_name']} {p['last_name']}", p["email"]))
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg["Subject"] = subject_line
    if os.environ.get("REPLY_TO"):
        msg["Reply-To"] = os.environ["REPLY_TO"]
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1].rstrip(">"))
    msg.set_content(body)
    return msg


def log_send(p: dict, msg: EmailMessage, cc: list[str], test_to: str | None) -> None:
    new = not SENT_LOG.exists()
    with open(SENT_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            w.writeheader()
        w.writerow({
            "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "instructor": p["full_name"], "email": p["email"], "cc": ";".join(cc),
            "subject_line": msg["Subject"], "courses": p["courses"],
            "message_id": msg["Message-ID"], "test_to": test_to or "",
        })


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--subject", default="MATH", help="department code to target (default MATH)")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--list", type=Path, default=DEFAULT_LIST)
    ap.add_argument("--template", type=Path, default=TEMPLATE)
    ap.add_argument("--cc", type=Path, default=CC_FILE, help="file with one CC address per line")
    ap.add_argument("--send", action="store_true", help="actually send (default is preview only)")
    ap.add_argument("--test-to", metavar="ADDR", help="send every message to ADDR instead of the instructor")
    ap.add_argument("--delay", type=float, default=15, help="seconds between sends (default 15)")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = ap.parse_args()

    subj_tmpl, body_tmpl = load_template(args.template)
    cc = load_cc(args.cc)
    user = os.environ.get("SMTP_USER", "")
    sender = formataddr((os.environ.get("FROM_NAME", ""), user)) if user else "you@ucsd.edu"
    real = args.send and not args.test_to
    people = build_recipients(args.list, args.subject, args.limit, load_sent() if real else set())
    if not people:
        sys.exit("No recipients left (all filtered out or already in sent_log.csv).")

    msgs = [(p, make_message(p, subj_tmpl, body_tmpl, sender, cc, args.test_to)) for p in people]
    PREVIEW.mkdir(parents=True, exist_ok=True)
    for p, m in msgs:
        (PREVIEW / f"{p['email'].split('@')[0]}.eml").write_bytes(bytes(m))

    print(f"{len(msgs)} {args.subject} recipients, CC: {', '.join(cc) or '(none)'}")
    print(f"Previews written to {PREVIEW}\n")
    print("=" * 70 + "\n" + msgs[0][1].as_string() + "=" * 70)
    if not args.send:
        print("\nPreview only. Add --send --test-to YOUR_ADDRESS to test, then --send for real.")
        return

    leftover = re.findall(r"\[[A-Z][A-Z ]+\]", subj_tmpl + body_tmpl)
    if leftover:
        sys.exit(f"Template still has placeholders {leftover}; fill them in before sending.")
    if not user:
        sys.exit("Set SMTP_USER (and SMTP_PASSWORD) before sending.")
    password = os.environ.get("SMTP_PASSWORD") or getpass.getpass(f"SMTP password for {user}: ")
    target = f"YOUR TEST ADDRESS {args.test_to}" if args.test_to else "REAL INSTRUCTORS"
    if not args.yes:
        if input(f"\nSend {len(msgs)} emails to {target}? Type SEND to confirm: ").strip() != "SEND":
            sys.exit("Aborted.")

    host, port = os.environ.get("SMTP_HOST", "smtp.gmail.com"), int(os.environ.get("SMTP_PORT", 587))
    with smtplib.SMTP(host, port, timeout=60) as s:
        s.starttls()
        s.login(user, password)
        for i, (p, m) in enumerate(msgs, 1):
            try:
                s.send_message(m)
            except smtplib.SMTPException as e:
                print(f"[{i}/{len(msgs)}] FAILED {p['email']}: {e}. Stopping; re-run to resume.")
                sys.exit(1)
            log_send(p, m, cc, args.test_to)
            print(f"[{i}/{len(msgs)}] sent -> {m['To']}")
            if i < len(msgs):
                time.sleep(args.delay)
    print(f"Done. Log: {SENT_LOG}")


if __name__ == "__main__":
    main()
