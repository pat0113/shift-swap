"""
notifier.py — Email notifications via Gmail / Maton
"""

import base64, json, os, sys
from datetime import datetime

import requests

MATON_KEY = os.environ.get("MATON_API_KEY", "")   # set before import
GMAIL_ENDPOINT = "https://gateway.maton.ai/google-mail/gmail/v1/users/me/messages/send"


def _raw_message(to: str, subject: str, body: str) -> str:
    """Build a RFC 2822 `raw` base64url string for the Gmail API."""
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    msg = MIMEMultipart("alternative")
    msg["To"]      = to
    msg["Subject"] = subject
    msg["From"]    = "shift-swap@visaya.health"   # display-only; Maton uses authenticated identity
    msg.attach(MIMEText(body, "plain", "utf-8"))
    raw_bytes = msg.as_bytes()
    return base64.urlsafe_b64encode(raw_bytes).decode().rstrip("=")


def _send(to: str, subject: str, body: str) -> dict:
    """POST to Maton Gmail proxy. Raises on HTTP error."""
    if not MATON_KEY:
        raise RuntimeError("MATON_API_KEY environment variable is not set")

    raw_b64 = _raw_message(to, subject, body)
    resp = requests.post(
        GMAIL_ENDPOINT,
        headers={
            "Authorization": f"Bearer {MATON_KEY}",
            "Content-Type": "application/json",
        },
        json={"raw": raw_b64},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _send(to: str, subject: str, body: str) -> dict:
    """POST to Maton Gmail proxy. Raises on HTTP error (caller handles gracefully)."""
    if not MATON_KEY:
        raise RuntimeError("MATON_API_KEY environment variable is not set")

    raw_b64 = _raw_message(to, subject, body)
    resp = requests.post(
        GMAIL_ENDPOINT,
        headers={
            "Authorization": f"Bearer {MATON_KEY}",
            "Content-Type": "application/json",
        },
        json={"raw": raw_b64},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _send_safe(to: str, subject: str, body: str, logger=None) -> None:
    """Send email; log and continue on any failure (non-blocking)."""
    try:
        _send(to, subject, body)
    except Exception as exc:
        msg = f"[notifier] email to {to} failed: {exc}"
        if logger:
            logger(msg)
        else:
            print(msg, file=sys.stderr)


# ─── Notification helpers ───────────────────────────────────────────────────────

def notify_matched(requester_email: str, requester_name: str,
                   match_date: str, shift_type: str,
                   score: int, fitness_level: str, fitness_h: float) -> None:
    subject = f"🔄 Shift Swap — match found for {match_date} {shift_type}"
    emoji = {"HIGH": "✅", "MEDIUM": "⚠️", "LOW": "🚫"}.get(fitness_level, "❓")
    body = (
        f"Hi {requester_name},\n\n"
        f"A shift swap match is waiting for you.\n\n"
        f"  Date       : {match_date}\n"
        f"  Shift type : {shift_type}\n"
        f"  Match score: {score}/100\n"
        f"  Recovery   : {emoji} {fitness_h:.1f} h rest ({fitness_level})\n\n"
        f"Visit the swap portal to review and confirm.\n\n"
        f"— Visaya Health · Shift Swap System"
    )
    _send_safe(requester_email, subject, body)


def notify_confirmed(requester_email: str, requester_name: str,
                     partner_name: str, date: str, shift_type: str) -> None:
    subject = f"✅ Swap Confirmed — {date} {shift_type}"
    body = (
        f"Hi {requester_name},\n\n"
        f"Your shift swap has been confirmed with {partner_name}.\n\n"
        f"  Date       : {date}\n"
        f"  Shift type : {shift_type}\n\n"
        f"Make sure to update your personal schedule.\n\n"
        f"— Visaya Health · Shift Swap System"
    )
    _send_safe(requester_email, subject, body)


def notify_reciprocal(requester_email: str, requester_name: str,
                       partner_name: str, date: str) -> None:
    subject = f"🤝 Reciprocal Swap Pending — {date}"
    body = (
        f"Hi {requester_name},\n\n"
        f"{partner_name} is requesting a shift swap that is the exact opposite of "
        f"a swap you've requested. This is a reciprocal match — confirming helps both nurses.\n\n"
        f"Visit the swap portal to review and confirm.\n\n"
        f"— Visaya Health · Shift Swap System"
    )
    _send_safe(requester_email, subject, body)