"""Roles you've applied to. Never suggested again, unlike the 21-day "already sent" ledger.

Entries come from Gmail application confirmations (see gmail.py) or are added by hand.
An entry without a title (a confirmation that didn't name the role) only flags the
company; it doesn't exclude roles.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from .ledger import norm_company, norm_title

_STOP = {"product", "manager", "the", "and", "of", "for", "a", "an", "at", "to", "pm"}
_LEVELS = {"senior", "staff", "principal", "lead", "group", "associate", "director", "head", "ii", "iii"}


@dataclass
class Application:
    company: str
    title: str | None
    applied_on: str  # ISO date
    source: str  # "gmail" | "manual"
    url: str | None = None


def _tokens(title: str) -> set[str]:
    return set(norm_title(title).split())


def same_role(title_a: str, title_b: str) -> bool:
    """Same job title, tolerant of punctuation, 'Sr.', and extra words like the team name
    appearing in one but not the other. Level words must agree."""
    a, b = norm_title(title_a), norm_title(title_b)
    if a == b:
        return True
    ta, tb = _tokens(title_a), _tokens(title_b)
    if (ta & _LEVELS) != (tb & _LEVELS):
        return False  # "Staff PM, Growth" is not "Senior PM, Growth"
    ka, kb = ta - _STOP - _LEVELS, tb - _STOP - _LEVELS
    if not ka or not kb:
        return ka == kb
    small, large = sorted((ka, kb), key=len)
    # Same role if one title's keywords are inside the other's with at most one extra
    # word ("Billing" ~ "Billing & Payments", but "Growth" != "Growth (Corporate Site)"),
    # or if long titles share nearly all their keywords.
    if small <= large and len(large - small) <= 1:
        return True
    return len(ka & kb) / len(ka | kb) >= 0.8


class AppliedStore:
    def __init__(self, path: Path | None):
        self.path = path
        self.apps: list[Application] = []
        self.gmail_checked_through: str | None = None
        if path and path.exists():
            data = json.loads(path.read_text() or "{}")
            self.apps = [Application(**a) for a in data.get("applications", [])]
            self.gmail_checked_through = data.get("gmail_checked_through")

    def add(self, app: Application) -> bool:
        """Add unless the same company + role (or same untitled company entry) exists."""
        for a in self.apps:
            if norm_company(a.company) != norm_company(app.company):
                continue
            if a.title is None and app.title is None:
                return False
            if a.title and app.title and same_role(a.title, app.title):
                return False
        self.apps.append(app)
        return True

    def applied_to(self, company: str, title: str) -> Application | None:
        c = norm_company(company)
        return next((a for a in self.apps if a.title and norm_company(a.company) == c
                     and same_role(a.title, title)), None)

    def at_company(self, company: str) -> list[Application]:
        c = norm_company(company)
        return [a for a in self.apps if norm_company(a.company) == c]

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "gmail_checked_through": self.gmail_checked_through,
            "applications": [asdict(a) for a in sorted(self.apps, key=lambda a: a.applied_on, reverse=True)],
        }
        self.path.write_text(json.dumps(data, indent=2) + "\n")


def company_note(apps: list[Application]) -> str:
    parts = [f"{a.title or 'a role'} on {_pretty(a.applied_on)}" for a in apps]
    return "You applied to " + "; ".join(parts) + " here"


def _pretty(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.strftime('%b')} {d.day}"

