"""Deliver the brief by email to the owner, or to data/outbox/ when email isn't set up.

Config (never in the repo): $PRACTICE_SCAN_EMAIL_CONFIG, default
~/.config/makerops/email.json, chmod 600:
  {"smtp_host": "smtp.gmail.com", "smtp_port": 465, "user": "...", "app_password": "...", "to": "..."}
"""

from __future__ import annotations

import json
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from . import DATA

CONFIG = Path(os.environ.get("PRACTICE_SCAN_EMAIL_CONFIG",
                             Path.home() / ".config" / "makerops" / "email.json"))
PREFIX = "[practice-scan]"


def send(subject: str, body: str) -> str:
    try:
        cfg = json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        cfg = None
    if cfg and cfg.get("app_password"):
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = f"{PREFIX} {subject}", cfg["user"], cfg["to"]
        msg.set_content(body)
        with smtplib.SMTP_SSL(cfg["smtp_host"], int(cfg.get("smtp_port", 465)),
                              context=ssl.create_default_context(), timeout=30) as s:
            s.login(cfg["user"], cfg["app_password"])
            s.send_message(msg)
        return "sent"
    outbox = DATA / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{datetime.now():%Y%m%d-%H%M%S}.txt"
    path.write_text(f"Subject: {PREFIX} {subject}\n\n{body}\n")
    return str(path)
