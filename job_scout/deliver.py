"""Delivery channels: email over SMTP and a GitHub issue. Both read config from env vars."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage

import httpx


def send_email(subject: str, markdown: str, html_body: str) -> None:
    """Send via SMTP. Env: SMTP_HOST, SMTP_PORT (465 SSL / 587 STARTTLS), SMTP_USER,
    SMTP_PASSWORD, EMAIL_TO, optional EMAIL_FROM (defaults to SMTP_USER)."""
    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    to = os.environ["EMAIL_TO"]

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("EMAIL_FROM", user)
    msg["To"] = to
    msg.set_content(markdown)
    msg.add_alternative(html_body, subtype="html")

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)


def open_issue(title: str, body: str, labels: list[str] | None = None) -> str:
    """Open an issue. Env: GITHUB_TOKEN, ISSUE_REPO ('owner/name'; defaults to
    GITHUB_REPOSITORY, the repo the workflow runs in). Returns the issue URL."""
    repo = os.environ.get("ISSUE_REPO") or os.environ["GITHUB_REPOSITORY"]
    r = httpx.post(
        f"https://api.github.com/repos/{repo}/issues",
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"title": title, "body": body, "labels": labels or ["job-scout"]},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["html_url"]
