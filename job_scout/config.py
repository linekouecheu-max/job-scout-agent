"""Profile file: who the search is for and what counts as a match.

Everything personal lives in this YAML file, which you keep somewhere private (see
README). The numeric fields are enforced in code; the markdown fields are given to the
model as its search and scoring policy.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Candidate(BaseModel):
    name: str
    home_base: str = Field(description="Where the candidate lives, for commute judgments.")
    school_keyword: str | None = Field(
        None, description="Alumni keyword for the LinkedIn people link, e.g. 'Wharton'."
    )
    background: str
    resume_evidence: list[str] = []
    known_gaps: list[str] = []


class Source(BaseModel):
    name: str
    how: str = Field(description="Queries / URLs the agent must use for this source.")
    match: str | None = Field(
        None,
        description="Regex that a search query or fetched URL must contain for this source to "
        "count as searched. Defaults to the site: domains named in `how`; empty string disables.",
    )

    def coverage_pattern(self) -> str | None:
        if self.match is not None:
            return self.match or None
        domains = re.findall(r"(?:site:|https?://(?:www\.)?)([a-z0-9.-]+\.[a-z]{2,})", self.how, re.I)
        return "|".join(sorted({re.escape(d.lower()) for d in domains})) or None


class TargetBoard(BaseModel):
    name: str
    ats: str = Field(description="greenhouse | ashby | lever")
    board: str = Field(description="Board token / org slug, e.g. 'stripe' in job-boards.greenhouse.io/stripe.")


class Sweep(BaseModel):
    """Board sweep: pull every posting from target companies' ATS boards each run.

    Catches brand-new postings that search engines haven't surfaced yet, at no
    search cost. Boards the agent discovers during runs are added automatically
    (see --boards)."""

    title_include: str = r"product manager|product lead"
    title_exclude: str = (
        r"associate|\bAPM\b|intern\b|director|group product|head of|\bVP\b|marketing|"
        r"program manager|project manager"
    )
    location_include: str = Field("", description="Regex on location/workplace; empty keeps all.")
    max_candidates: int = 40


class NearMiss(BaseModel):
    """Roles that pass every hard filter but one, and miss that one by a small margin.
    Shown in their own section, never as picks."""

    enabled: bool = True
    pay_margin_pct: float = Field(5.0, description="Base range topping out within this % below the floor.")
    freshness_extra_days: int = Field(7, description="Posted up to this many days past the freshness window.")
    max_items: int = 5


class Search(BaseModel):
    pay_floor_usd: int = 200_000
    freshness_days: int = 21
    preferred_freshness_days: int = 7
    repeat_window_days: int = 21
    max_picks: int = 3
    min_pick_score: int = Field(
        0, description="A pick must score at least this; lower-scoring roles go to also_seen. "
        "If none qualify, the report has no picks rather than padding with stretches.")
    max_also_seen: int = 5
    required_sources: list[Source]
    extra_sources: list[str] = []
    query_guidance: str = ""
    title_families: list[str] = Field(
        default_factory=list,
        description="Title families every run must search, e.g. 'Staff Product Manager'.",
    )
    min_web_searches: int | None = Field(
        None,
        description="Searches a run must make before its report is accepted. Default: 3 per "
        "title family plus 1 per required source.",
    )
    target_boards: list[TargetBoard] = []

    def required_searches(self) -> int:
        if self.min_web_searches is not None:
            return self.min_web_searches
        return 3 * len(self.title_families) + len(self.required_sources)
    sweep: Sweep = Sweep()
    near_miss: NearMiss = NearMiss()


class Policy(BaseModel):
    hard_filters: str
    fit_ranking: str
    scoring: str
    watch_outs: str = ""


class Applications(BaseModel):
    """Roles you've applied to are never suggested again. Read from Gmail if enabled."""

    gmail: bool = Field(False, description="Read application emails via IMAP (IMAP_USER / IMAP_PASSWORD, "
                        "falling back to SMTP_USER / SMTP_PASSWORD).")
    lookback_days: int = 120
    extractor_model: str = "claude-haiku-5-5"


class AgentSettings(BaseModel):
    model: str = "claude-sonnet-5-5"
    effort: str = "medium"
    max_iterations: int = 60
    web_search_max_uses: int = 45
    web_fetch_max_uses: int = 35
    web_fetch_max_content_tokens: int = 12_000
    search_city: str = "San Francisco"
    search_region: str = "California"
    search_country: str = "US"
    search_timezone: str = "America/Los_Angeles"


class Profile(BaseModel):
    candidate: Candidate
    search: Search
    policy: Policy
    agent: AgentSettings = AgentSettings()
    applications: Applications = Applications()
    report_title: str = "Job Scout"


def load_profile(path: str | Path) -> Profile:
    data = yaml.safe_load(Path(path).read_text())
    return Profile.model_validate(data)
