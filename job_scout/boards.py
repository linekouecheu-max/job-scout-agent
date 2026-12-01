"""Company job boards to sweep each run: your curated list plus ones the agent finds.

Whenever the agent verifies an open posting on a Greenhouse, Ashby, Lever, Workday or SmartRecruiters board, that
board is remembered, so next run's sweep covers the company without any searching.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .ats import Board, PostingCheck, parse_ats_url  # noqa: F401

SWEEPABLE = ("greenhouse", "ashby", "lever", "workday", "smartrecruiters")


class BoardStore:
    def __init__(self, path: Path | None):
        self.path = path
        self.entries: list[dict] = []
        if path and path.exists():
            self.entries = json.loads(path.read_text() or "[]")

    def boards(self, curated: list[Board]) -> list[Board]:
        """Curated boards first, then discovered ones, without duplicates."""
        seen: set[tuple[str, str]] = set()
        out: list[Board] = []
        for b in [*curated, *(Board(e["name"], e["ats"], e["board"]) for e in self.entries)]:
            key = (b.ats, b.board.lower())
            if key not in seen:
                seen.add(key)
                out.append(b)
        return out

    def learn(self, checks: list[PostingCheck], curated: list[Board], today: date) -> list[Board]:
        """Remember boards behind postings the ATS API confirmed open this run."""
        known = {(b.ats, b.board.lower()) for b in self.boards(curated)}
        added: list[Board] = []
        for c in checks:
            if c.status != "open" or c.ats not in SWEEPABLE:
                continue
            board = c.board or parse_ats_url(c.url).board
            if not board or (c.ats, board.lower()) in known:
                continue
            b = Board(c.company or board, c.ats, board)
            known.add((b.ats, b.board.lower()))
            self.entries.append({"name": b.name, "ats": b.ats, "board": b.board, "added": today.isoformat()})
            added.append(b)
        return added

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.entries, indent=2) + "\n")
