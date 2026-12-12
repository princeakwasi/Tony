"""Email over IMAP/SMTP with an app password (no OAuth setup).

Gmail: enable 2-Step Verification, create an App Password at https://myaccount.google.com/apppasswords,
then `export JARVIS_EMAIL_PASSWORD=...` and set email.address in config.yaml.
Reading uses BODY.PEEK so messages are NOT marked as read."""
from __future__ import annotations

import email
import imaplib
import os
import re
import smtplib
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from .base import Skill, SkillError
from .web import html_to_text

EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


def _hdr(v: str | None) -> str:
    return str(make_header(decode_header(v))) if v else ""


def body_text(msg: email.message.Message) -> str:
    plain, html = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get("Content-Disposition", "").startswith("attachment"):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() == "text/plain" and plain is None and text.strip():
            plain = text
        elif part.get_content_type() == "text/html" and html is None:
            html = text
    return (plain or (html_to_text(html) if html else "")).strip()


def attachments(msg: email.message.Message) -> list[str]:
    return [_hdr(p.get_filename()) for p in msg.walk() if p.get_filename()]


class _EmailSkill(Skill):
    def settings(self) -> tuple[dict, str]:
        cfg = self.ctx.config.get("email", {})
        if not cfg.get("address"):
            raise SkillError("email not set up. Tell the user the one step: make a Gmail app password at "
                             "myaccount.google.com/apppasswords (needs 2-Step Verification on), then send it to me in "
                             "chat with their address, like: 'my Gmail is you@gmail.com, app password abcd efgh ijkl "
                             "mnop'. I save it privately (never in memory) and check it works")
        pw = os.environ.get(cfg.get("password_env", "JARVIS_EMAIL_PASSWORD"))
        if not pw:
            raise SkillError("email password not set. Tell the user the one step: make a Gmail app password at "
                             "myaccount.google.com/apppasswords (needs 2-Step Verification on), then send it to me "
                             "in chat, like: 'app password abcd efgh ijkl mnop'. I save it privately (never in memory) "
                             "and check it works")
        return cfg, pw

    def imap(self) -> imaplib.IMAP4_SSL:
        cfg, pw = self.settings()
        try:
            conn = imaplib.IMAP4_SSL(cfg.get("imap_host", "imap.gmail.com"), timeout=20)
            conn.login(cfg["address"], pw)
            conn.select(cfg.get("mailbox", "INBOX"), readonly=True)
            return conn
        except (imaplib.IMAP4.error, OSError) as e:
            raise SkillError(f"couldn't connect to mailbox: {e}") from e

    @staticmethod
    def fetch(conn, uid: bytes | str, peek_body: bool = True) -> email.message.Message:
        part = "BODY.PEEK[]" if peek_body else "BODY.PEEK[HEADER]"
        typ, data = conn.uid("FETCH", uid if isinstance(uid, str) else uid.decode(), f"({part})")
        if typ != "OK" or not data or not isinstance(data[0], tuple):
            raise SkillError(f"email {uid!r} not found")
        return email.message_from_bytes(data[0][1])


class CheckEmail(_EmailSkill):
    name = "check_email"
    description = "List recent or unread emails in the user's inbox (sender, subject, date, preview), optionally filtered by search text or sender."
    keywords = "inbox mail gmail messages unread new emails from"
    parameters = {
        "type": "object",
        "properties": {
            "unread_only": {"type": "boolean", "default": True},
            "search": {"type": "string", "description": "text to search for"},
            "sender": {"type": "string", "description": "filter by sender address or name"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
        },
    }

    def run(self, unread_only: bool = True, search: str = "", sender: str = "", max_results: int = 10) -> str:
        criteria = ["UNSEEN"] if unread_only else []
        for key, val in (("TEXT", search), ("FROM", sender)):
            if val:
                criteria += [key, '"' + val.replace('"', "") + '"']
        conn = self.imap()
        try:
            typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", *(criteria or ["ALL"]))
            if typ != "OK":
                raise SkillError("mailbox search failed")
            uids = data[0].split()[-max_results:][::-1]
            if not uids:
                return "No matching emails." if (search or sender or not unread_only) else "No unread emails."
            lines = []
            for uid in uids:
                m = self.fetch(conn, uid)
                try:
                    when = parsedate_to_datetime(m["Date"]).astimezone().strftime("%a %d %b %H:%M")
                except (TypeError, ValueError):
                    when = m.get("Date", "")
                preview = " ".join(body_text(m).split())[:160]
                att = attachments(m)
                lines.append(f"[{uid.decode()}] {when} | {_hdr(m['From'])}\n  {_hdr(m['Subject'])}\n  {preview}"
                             + (f"\n  attachments: {', '.join(att)}" if att else ""))
            return "\n".join(lines)
        finally:
            conn.logout()


class ReadEmail(_EmailSkill):
    name = "read_email"
    description = "Read the full text of one email by its id (the number in brackets from check_email)."
    keywords = "open email message full read mail"
    parameters = {"type": "object", "properties": {"email_id": {"type": "string"}}, "required": ["email_id"]}

    def run(self, email_id: str) -> str:
        if not str(email_id).strip().isdigit():
            raise SkillError("email_id must be the number shown by check_email")
        conn = self.imap()
        try:
            m = self.fetch(conn, str(email_id).strip())
        finally:
            conn.logout()
        att = attachments(m)
        head = f"From: {_hdr(m['From'])}\nTo: {_hdr(m['To'])}\nDate: {m['Date']}\nSubject: {_hdr(m['Subject'])}\n"
        if att:
            head += f"Attachments: {', '.join(att)}\n"
        return head + "\n" + body_text(m)[:8000]


class SendEmail(_EmailSkill):
    name = "send_email"
    description = "Send an email from the user's account. Draft the full text; the user sees it and must approve before it's sent."
    keywords = "send mail write email reply compose message to"
    parameters = {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "recipient address(es), comma separated"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
            "cc": {"type": "string", "default": ""},
        },
        "required": ["to", "subject", "body"],
    }
    risky = True

    def describe_call(self, args: dict) -> str:
        cc = f"\n  Cc: {args['cc']}" if args.get("cc") else ""
        body = "\n".join("  | " + ln for ln in args.get("body", "").splitlines())
        return f"send this email:\n  To: {args.get('to')}{cc}\n  Subject: {args.get('subject')}\n{body}\n"

    def precheck(self, args: dict) -> str | None:
        try:
            self.settings()
        except SkillError as e:
            return f"{e}. Tell the user this one setup step plainly; don't ask them to approve an email that can't go"
        return self._claims_problem(args.get("subject", "") + "\n" + args.get("body", ""))

    def _claims_problem(self, text: str) -> str | None:
        from .honesty import blog_facts, check_claims, facts_line
        facts = blog_facts(self.ctx)
        problems = check_claims(self.ctx, text, facts=facts)
        if not problems:
            return None
        real = facts_line(facts)
        return ("not sent, and not shown to the user for approval: this email would go out under the user's name with "
                "things that aren't true or aren't finished:\n- " + "\n- ".join(problems)
                + (f"\nWhat's true: {real}" if real else "")
                + "\nRewrite it using only true facts (leave out what you don't know, or ask the user), then try again.")

    def run(self, to: str, subject: str, body: str, cc: str = "") -> str:
        problem = self._claims_problem(f"{subject}\n{body}")
        if problem:
            raise SkillError(problem)
        rcpts = [a.strip() for a in f"{to},{cc}".split(",") if a.strip()]
        bad = [a for a in rcpts if not EMAIL_RE.match(a)]
        if bad:
            raise SkillError(f"invalid address(es): {', '.join(bad)}")
        cfg, pw = self.settings()
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = cfg["address"], to, subject
        if cc:
            msg["Cc"] = cc
        msg.set_content(body)
        try:
            with smtplib.SMTP_SSL(cfg.get("smtp_host", "smtp.gmail.com"), cfg.get("smtp_port", 465), timeout=30) as s:
                s.login(cfg["address"], pw)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError) as e:
            raise SkillError(f"sending failed: {e}") from e
        return f"Sent to {', '.join(rcpts)}."
