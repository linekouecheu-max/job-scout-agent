"""The structured report the agent hands back through the ``submit_report`` tool."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


CompanyStage = Literal["seed", "series_a", "series_b", "series_c_plus", "late_stage",
                       "private_established", "public", "unknown"]
STAGE_HELP = ("Company stage from funding news or the company's site: seed, series_a, series_b, "
              "series_c_plus, late_stage (large pre-IPO), private_established (profitable, PE-owned "
              "or long-running private company), public; unknown only if you couldn't find out.")


class Pick(_Strict):
    title: str
    company: str
    score: int = Field(ge=0, le=100)
    verdict: Literal["Apply", "Worth a shot", "Stretch"]
    title_type: Literal["staff", "unleveled", "senior"] = Field(
        description="staff = Staff or equivalent; unleveled = plain 'Product Manager' at a company "
        "with no PM ladder; senior = Senior PM strong-fit exception."
    )
    mission: str = Field(description="One sentence, from the company's own site.")
    problem_space: str = Field(description="1-2 sentences on what the role is hired to solve, from the posting.")
    location_model: str = Field(description="e.g. 'San Francisco, hybrid 3 days/week'.")
    base_range: str = Field(description="As posted, e.g. '$212K–$265K'; or 'not listed — <why included>'.")
    posted: str = Field(description="Original ATS posting date (YYYY-MM-DD), or 'posting date not shown'.")
    why_fits: str = Field(description="One line naming the specific resume evidence it matches.")
    gaps: str = Field(description="Posting requirements the resume doesn't clearly show, or 'none significant'.")
    watch_out: str | None = Field(None, description="One line if borderline; required for unleveled/senior titles.")
    company_stage: CompanyStage = Field(description=STAGE_HELP)
    stage_evidence: str = Field(description="Short source for the stage, e.g. 'Series D, $300M (2025)' "
                                "or 'NYSE: XYZ'.")
    linkedin_company_slug: str | None = Field(
        None, description="Slug from linkedin.com/company/<slug>/, only if confirmed via search."
    )
    ats_url: str = Field(description="The company ATS / careers posting you verified as live in this run.")
    verification: Literal["ats_api", "web_fetch"] = Field(
        description="ats_api if verify_posting returned status=open; web_fetch if you opened it yourself."
    )


class AlsoSeen(_Strict):
    title: str
    company: str
    score: int = Field(ge=0, le=100)
    reason_lower: str = Field(description="Main reason it scored lower, e.g. '4 days on-site Mountain View'.")
    company_stage: CompanyStage = Field(description=STAGE_HELP)
    ats_url: str


class NearMissItem(_Strict):
    title: str
    company: str
    score: int = Field(ge=0, le=100, description="What it would score if it passed the missed filter.")
    missed_filter: Literal["pay", "freshness"]
    detail: str = Field(description="By how much, e.g. 'base tops at $199.5K, $500 under the floor' "
                        "or 'posted 24 days ago, 3 past the window'.")
    why_look: str = Field(description="One line on why it's still worth a look.")
    company_stage: CompanyStage = Field(description=STAGE_HELP)
    ats_url: str


class NearMissDismissal(_Strict):
    ats_url: str
    reason: str = Field(description="The other hard filter it fails, e.g. 'NYC-only', 'PM II level'.")


class RunSummary(_Strict):
    roles_screened: int
    roles_passed_hard_filters: int
    senior_titled_passed: int
    sources_searched: list[str]
    sources_unreadable: list[str] = Field(description="Required sources that couldn't be read, and why.")
    aggregator_only_dropped: int = Field(description="Roles dropped under the live-posting rule.")
    repeats_dropped: int
    knockout_note: str | None = Field(
        None, description="If fewer than 2 passed: which filter knocked most out."
    )


class Report(_Strict):
    picks: list[Pick]
    also_seen: list[AlsoSeen] = []
    near_misses: list[NearMissItem] = []
    near_miss_dismissed: list[NearMissDismissal] = []
    summary: RunSummary
