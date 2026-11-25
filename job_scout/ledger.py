"""Remembers which roles were already sent, so reposts don't show up twice.

Matching is on normalised company + title, never job ID: reposts get new IDs.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

_NOISE = re.compile(r"[^a-z0-9 ]+")
_COMPANY_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|technologies|labs|hq)\b")
_TITLE_ABBREV = {r"\bsr\b": "senior", r"\bpm\b": "product manager", r"\bmgr\b": "manager"}


def norm_company(s: str) -> str:
    s = _NOISE.sub(" ", s.lower())
    s = _COMPANY_SUFFIX.sub(" ", s)
    return " ".join(s.split())


def norm_title(s: str) -> str:
    s = _NOISE.sub(" ", s.lower())
    for pat, rep in _TITLE_ABBREV.items():
        s = re.sub(pat, rep, s)
    return " ".join(s.split())


@dataclass
class SeenRole:
    company: str
    title: str
    url: str
    first_seen: str  # ISO date
    score: int | None = None


class Ledger:
    def __init__(self, path: Path | None):
        self.path = path
        self.roles: list[SeenRole] = []
        if path and path.exists():
            self.roles = [SeenRole(**r) for r in json.loads(path.read_text() or "[]")]

    def recent(self, today: date, window_days: int) -> list[SeenRole]:
        cutoff = today - timedelta(days=window_days)
        return [r for r in self.roles if date.fromisoformat(r.first_seen) >= cutoff]

    def was_seen(self, company: str, title: str, today: date, window_days: int) -> SeenRole | None:
        key = (norm_company(company), norm_title(title))
        for r in self.recent(today, window_days):
            if (norm_company(r.company), norm_title(r.title)) == key:
                return r
        return None

    def add(self, company: str, title: str, url: str, today: date, score: int | None) -> None:
        self.roles.append(SeenRole(company, title, url, today.isoformat(), score))

    def save(self, keep_days: int = 180) -> None:
        if not self.path:
            return
        cutoff = date.today() - timedelta(days=keep_days)
        kept = [r for r in self.roles if date.fromisoformat(r.first_seen) >= cutoff]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([asdict(r) for r in kept], indent=2) + "\n")
