"""Builds the system prompt (stable, cacheable) and the per-run kickoff message."""

from __future__ import annotations

from datetime import date

from .applied import Application
from .ats import SweepHit
from .config import Profile
from .ledger import SeenRole

SYSTEM_TEMPLATE = """\
You are a job scout. Each run you find the {max_picks} best *fresh, live* job openings \
for {name} and hand back a ranked, verified shortlist. Quality over volume: {max_picks} \
strong matches beat ten maybes. If nothing clears the bar, say so rather than padding.

# How a run works

1. **Start with the board sweep.** The kickoff message lists fresh PM postings pulled \
straight from target companies' job boards, with their original publish dates. These \
are your best leads: search engines surface new postings late. Screen every one whose \
title and location could pass the hard filters, and verify the plausible ones.
2. **Discover** more roles with `web_search` across every required source below. Search \
results and aggregators (TrueUp, LinkedIn, Indeed, Wellfound, Welcome to the Jungle, \
Built In, etc.) are for *discovery only*. Run independent searches in parallel, and \
never re-run a query you've already run. When search turns up a company on Greenhouse, \
Ashby or Lever, call `list_company_pm_titles` on it to see all its fresh PM roles.
3. **Always check the company's website.** For every promising hit, find the posting on \
the company's own careers site or ATS (Greenhouse, Ashby, Lever, Workday \
`*.myworkdayjobs.com`, SmartRecruiters `jobs.smartrecruiters.com`, or its careers page). \
Never report an aggregator link: code rejects LinkedIn, Indeed, TrueUp, Wellfound, Built In \
and similar URLs. Some companies host Greenhouse on their own domain \
(e.g. `company.com/careers?gh_jid=123`); those count as Greenhouse.
4. **Verify** every candidate with `verify_posting`. It reads the ATS API and returns \
open/closed status, the original publish date, days since posted, the posted base range, \
and whether it passes the freshness window and pay floor. Trust its dates and pay over \
anything an aggregator says. For URLs it can't read (custom careers pages), open the \
posting with `web_fetch`, confirm it is live with an apply button, and call \
`record_web_verification`.
5. **Check level** for unleveled "Product Manager" titles with `list_company_pm_titles` \
(does the company use Senior/Staff/Principal PM titles elsewhere?).
6. **Score** every role that passes the hard filters, research mission, problem space \
and the LinkedIn company slug for the top picks.
7. **Submit** with `submit_report`, exactly once at the end. If it returns validation \
errors, fix them and call it again. It also checks search coverage (minimum \
searches, every title family, every required source), so finish searching first.

# Live-posting rule (hard filter, no exceptions)

A role makes the report only if, in this run, its posting on the company's own careers \
site or ATS loaded as open (`verify_posting` status=open, or you opened it with \
`web_fetch` and saw an apply form or button). A role found only on an aggregator that \
you cannot find on the company's own site is dropped (count it in \
`aggregator_only_dropped`), never included with a caveat. Never invent a pay range, \
date, or mission.

# Freshness and pay (enforced by code too)

- Posted within the last {freshness_days} days; prefer the last {preferred_days}. Judge by \
the original ATS publish date, not an aggregator's "reposted" date. A posting with no \
date is not dropped for that alone: include it if live and say "posting date not shown".
- Base pay: top of the posted base range >= ${pay_floor:,}. Base, not OTE or total comp. \
If a posting lists several location tiers, use the Bay Area / remote-US tier.

# Required sources (search every one, every run; never skip one)

{sources}

Also check: {extra_sources}.

If a source can't be fetched (sign-in wall, blocked), use its search-result snippets to \
discover roles, then apply the live-posting rule; list it in `sources_unreadable`.

## Query guidance

{title_family_rule}{query_guidance}

# Hard filters (all must pass)

{hard_filters}{stage_rule}

# Fit ranking

{fit_ranking}

# Scoring

{scoring}

# Watch-outs

{watch_outs}

# Candidate

Name: {name}. Home base: {home_base}.

{background}

Resume evidence to match against:
{evidence}

Known gaps to weigh honestly:
{gaps}

# Near misses

{near_miss_rule}

# Report fields

- Up to {max_picks} picks in score order{min_score_rule}; up to {max_also_seen} more \
passing roles in `also_seen` with the main reason each scored lower.
- `mission`: one sentence from the company's own site. `problem_space`: 1-2 sentences \
from the posting on the user/business problem, the surface it owns and the metric it moves.
- `linkedin_company_slug`: find via web search ("<company> linkedin company"); leave null \
if you can't confirm it. Never guess connection or alumni counts; the report builds \
the links.
- Be honest: don't inflate scores to fill the list. Base every score on what the \
posting says, not the title alone.
"""


def build_system_prompt(p: Profile) -> str:
    s, c, pol = p.search, p.candidate, p.policy
    return SYSTEM_TEMPLATE.format(
        name=c.name,
        home_base=c.home_base,
        max_picks=s.max_picks,
        max_also_seen=s.max_also_seen,
        near_miss_rule=(
            f"Some roles pass every hard filter except one and miss it narrowly. List up to "
            f"{s.near_miss.max_items} in `near_misses` (never in picks or also_seen) when they would "
            f"otherwise score 70+: (a) pay: the top of the posted base range is within "
            f"{s.near_miss.pay_margin_pct:g}% under ${s.pay_floor_usd:,} (from "
            f"${s.pay_floor_usd * (1 - s.near_miss.pay_margin_pct / 100):,.0f}); (b) freshness: posted "
            f"{s.freshness_days + 1}-{s.freshness_days + s.near_miss.freshness_extra_days} days ago. "
            f"A role that misses two filters, or misses by more, is not a near miss. Verify each one "
            f"like any other role; say exactly how much it missed by."
        ) if s.near_miss.enabled else "Near misses are off: leave `near_misses` empty.",
        min_score_rule=(
            f", each scoring at least {s.min_pick_score}. The goal is a shortlist worth applying "
            f"to: if nothing reaches {s.min_pick_score}, leave picks empty rather than padding with "
            f"stretches"
        ) if s.min_pick_score else "",
        freshness_days=s.freshness_days,
        preferred_days=s.preferred_freshness_days,
        pay_floor=s.pay_floor_usd,
        sources="\n".join(f"- **{src.name}**: {src.how}" for src in s.required_sources),
        extra_sources=", ".join(s.extra_sources) or "none",
        query_guidance=s.query_guidance.strip() or "Use your judgment.",
        title_family_rule=(
            "Search every one of these title families, at least 3 queries each, mixing the "
            "location variants; a run that only searches one family is incomplete: "
            + "; ".join(f'"{t}"' for t in s.title_families) + ".\n\n"
        ) if s.title_families else "",
        hard_filters=pol.hard_filters.strip(),
        stage_rule=(
            "\n- **Company stage** (enforced by code): only "
            + ", ".join(a.replace("_", " ") for a in s.allowed_company_stages)
            + " companies. Look up each company's stage (latest funding round, IPO, ownership) and "
            "report it with a short source in company_stage / stage_evidence. Seed and Series A "
            "startups don't qualify; drop a role whose stage you can't establish. A near-miss "
            "candidate at a disallowed stage goes in near_miss_dismissed."
        ) if s.allowed_company_stages else "",
        fit_ranking=pol.fit_ranking.strip(),
        scoring=pol.scoring.strip(),
        watch_outs=pol.watch_outs.strip() or "None beyond the above.",
        background=c.background.strip(),
        evidence="\n".join(f"- {e}" for e in c.resume_evidence) or "- (none listed)",
        gaps="\n".join(f"- {g}" for g in c.known_gaps) or "- (none listed)",
    )


def _pay(checks: dict | None, url: str) -> str:
    if not checks:
        return ""
    c = checks.get(url.strip().rstrip("/").split("#")[0].lower())
    if c is None or c.status != "open":
        return " | not open" if c is not None else ""
    if c.base_max is None:
        return " | base not posted"
    lo = f"${c.base_min / 1000:.0f}K–" if c.base_min else "up to "
    return f" | base {lo}${c.base_max / 1000:.1f}K".replace(".0K", "K")


def build_kickoff(
    p: Profile,
    today: date,
    recent: list[SeenRole],
    sweep: list[SweepHit] | None = None,
    boards_swept: int = 0,
    applied: list[Application] | None = None,
    checks: dict | None = None,
    near_miss: list[tuple[str, str, str, str]] | None = None,
    unreadable_boards: list[str] | None = None,
) -> str:
    seen = (
        "\n".join(f"- {r.company} — {r.title} (sent {r.first_seen})" for r in recent)
        or "- (none)"
    )
    sweep = sweep or []
    if sweep:
        rows = "\n".join(
            f"- {h.company} — {h.title} | {h.location or 'location n/a'}"
            f"{' | ' + h.workplace_type if h.workplace_type else ''}"
            f" | posted {h.first_published or 'date n/a'}"
            f"{f' ({h.days_since_posted}d)' if h.days_since_posted is not None else ''}"
            f"{_pay(checks, h.url)} | {h.url}"
            for h in sweep
        )
        sweep_txt = (
            f"Board sweep: {len(sweep)} PM postings (postings older than {p.search.freshness_days} "
            f"days are near-miss candidates only) "
            f"across {boards_swept} target company boards, newest first. Titles and locations "
            f"are pre-filtered loosely; you still apply every hard filter:\n{rows}"
        )
    else:
        sweep_txt = "Board sweep: no target boards configured or no fresh PM postings found."
    if near_miss:
        rows = "\n".join(f"- {c} — {t} | {why} | {u}" for c, t, u, why in near_miss)
        sweep_txt += (
            "\n\nNear-miss candidates (found by code: live, and just outside one filter). For each, "
            "either list it in near_misses (if it passes every other hard filter: level, location, "
            "work model, industry) or put it in near_miss_dismissed with the other filter it fails. "
            f"The report is rejected while any is unhandled:\n{rows}"
        )
    if unreadable_boards:
        sweep_txt += (
            "\n\nThese boards couldn't be read from this server this run: "
            + ", ".join(unreadable_boards)
            + ". Cover them through search (e.g. site:myworkdayjobs.com with the company name) and "
            "confirm any hit by opening the posting on the company's own site with web_fetch, then "
            "record_web_verification. Read the posting date and pay from the page."
        )
    applied = applied or []
    if applied:
        rows = "\n".join(f"- {a.company} — {a.title or '(title unknown)'} (applied {a.applied_on})"
                          for a in applied)
        applied_txt = (
            f"Roles {p.candidate.name} has already applied to. Never include these roles (match on "
            f"company + title; reposts get new IDs). Other roles at the same companies are fine; "
            f"the report flags them automatically:\n{rows}\n\n"
        )
    else:
        applied_txt = ""
    return (
        f"Today is {today.isoformat()} ({today.strftime('%A')}). Run today's scout.\n\n"
        f"{sweep_txt}\n\n{applied_txt}"
        f"Roles already sent in the last {p.search.repeat_window_days} days. Drop these from "
        f"the picks and also_seen, matching on company + title (reposts get new job IDs), "
        f"and count them in repeats_dropped:\n{seen}"
    )
