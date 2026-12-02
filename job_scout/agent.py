"""The agent loop: Claude + web search/fetch (server tools) + our ATS tools."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

import anthropic
from anthropic import beta_tool
from anthropic.lib.tools import ToolError

from .applied import AppliedStore, company_note
from .ats import _NON_US, AtsClient, Board, PostingCheck, SweepHit, is_aggregator, parse_ats_url
from .boards import BoardStore
from .config import Profile
from .ledger import Ledger, norm_company, norm_title
from .prompts import build_kickoff, build_system_prompt
from .schema import AlsoSeen, NearMissDismissal, NearMissItem, Pick, Report, RunSummary

log = logging.getLogger("job_scout")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_REPORT_REJECTIONS = 2


@dataclass
class RunResult:
    report: Report | None
    verified: dict[str, PostingCheck]
    usage: dict[str, int]
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str | None = None
    validation_notes: list[str] = field(default_factory=list)
    sweep_hits: list[SweepHit] = field(default_factory=list)
    sweep_errors: list[str] = field(default_factory=list)
    boards_swept: int = 0


class Scout:
    def __init__(self, profile: Profile, ledger: Ledger, today: date | None = None,
                 client: anthropic.Anthropic | None = None, boards: BoardStore | None = None,
                 applied: AppliedStore | None = None):
        self.p = profile
        self.ledger = ledger
        self.board_store = boards or BoardStore(None)
        self.applied = applied or AppliedStore(None)
        self.curated = [Board(b.name, b.ats, b.board) for b in profile.search.target_boards]
        self.today = today or date.today()
        self.client = client or anthropic.Anthropic()
        self.ats = AtsClient(
            freshness_days=profile.search.freshness_days,
            pay_floor=profile.search.pay_floor_usd,
            today=datetime.combine(self.today, datetime.min.time(), tzinfo=timezone.utc),
        )
        self.verified: dict[str, PostingCheck] = {}
        self.report: Report | None = None
        self.rejections = 0
        self.validation_notes: list[str] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.usage: dict[str, int] = {}

    # ------------------------------------------------------------------ tools

    def _tools(self) -> list[Any]:
        scout = self

        @beta_tool
        def verify_posting(url: str, board_token: str | None = None) -> str:
            """Check a job posting on the company's own ATS (Greenhouse, Ashby, Lever, Workday, SmartRecruiters) via its public API.

            Returns JSON with status (open/closed/unknown), title, location, workplace type,
            original publish date, days since posted, posted base range, and whether it passes
            the freshness window and pay floor. Use it on every role before including it.
            For other careers sites it returns status=unknown: open those with web_fetch.

            Args:
                url: The company's posting URL (ATS or careers page, e.g. https://job-boards.greenhouse.io/acme/jobs/123 or https://acme.com/careers?gh_jid=123).
                board_token: Greenhouse board token, only needed for company-hosted ?gh_jid= URLs when the domain name isn't the token.
            """
            check = scout.ats.verify(url, board_token)
            scout._record(check)
            scout.tool_calls.append({"tool": "verify_posting", "url": url, "status": check.status})
            log.info("verify_posting %s -> %s %s", url, check.status, check.title or "")
            return json.dumps(check.to_dict())

        @beta_tool
        def list_company_pm_titles(posting_url: str) -> str:
            """List a company's PM titles (to tell whether it levels its PMs) and its fresh PM postings.

            Use it on any company you discover through search: it returns every PM posting on that
            company's board published inside the freshness window, so you see all its open roles,
            not just the one search surfaced.

            Args:
                posting_url: Any Greenhouse, Ashby, Lever, Workday or SmartRecruiters posting URL from that company.
            """
            res = scout.ats.list_pm_titles(posting_url)
            ref = parse_ats_url(posting_url)
            if ref.board and ref.ats != "other" and "error" not in res:
                sw = scout.p.search.sweep
                hits, _ = scout.ats.sweep([Board(ref.board, ref.ats, ref.board)],
                                          title_include=sw.title_include, title_exclude=sw.title_exclude)
                res["fresh_pm_postings"] = [h.__dict__ for h in hits]
            scout.tool_calls.append({"tool": "list_company_pm_titles", "url": posting_url})
            return json.dumps(res)

        @beta_tool
        def record_web_verification(url: str, is_live_with_apply_button: bool, evidence: str) -> str:
            """Record that you opened a posting on the company's own careers site with web_fetch in this run.

            Call this after web_fetch on a custom careers page that verify_posting can't read, before
            reporting it. Aggregator pages (LinkedIn, Indeed, TrueUp, ...) are refused.

            Args:
                url: The company careers-site posting URL you fetched.
                is_live_with_apply_button: True only if the page loaded as an open posting with an apply form or button.
                evidence: Short quote or description of what showed it is open (e.g. 'Apply for this job button').
            """
            if is_aggregator(url):
                raise ToolError(f"{url} is a job aggregator, not the company's site. A role counts as live "
                                "only on the company's own careers page or ATS: find it there and fetch that.")
            check = PostingCheck(url, parse_ats_url(url).ats, "open" if is_live_with_apply_button else "closed",
                                 notes=[f"web_fetch: {evidence}"])
            scout.verified.setdefault(_key(url), check)
            scout.tool_calls.append({"tool": "record_web_verification", "url": url, "open": is_live_with_apply_button})
            return "recorded"

        @beta_tool
        def submit_report(picks: list[Pick], also_seen: list[AlsoSeen], summary: RunSummary,
                          near_misses: list[NearMissItem] | None = None,
                          near_miss_dismissed: list[NearMissDismissal] | None = None) -> str:
            """Submit the final ranked report. Call exactly once, at the end of the run.

            Args:
                picks: Top picks in score order (highest first).
                also_seen: Other roles that passed the hard filters but scored lower.
                summary: Screening counts and source coverage.
                near_misses: Roles that pass every hard filter except pay or freshness, missed by a small margin.
                near_miss_dismissed: Near-miss candidates from the kickoff that you're not listing, each with the other hard filter it fails.
            """
            report = Report(picks=picks, also_seen=also_seen, near_misses=near_misses or [],
                            near_miss_dismissed=near_miss_dismissed or [], summary=summary)
            problems = scout.validate(report)
            if problems and scout.rejections < MAX_REPORT_REJECTIONS:
                scout.rejections += 1
                raise ToolError("Report rejected. Fix these and call submit_report again:\n- "
                                + "\n- ".join(problems))
            if problems:
                scout.validation_notes = problems
                report = scout.drop_invalid(report)
            scout.annotate_applied_companies(report)
            scout.report = report
            scout.tool_calls.append({"tool": "submit_report", "picks": len(report.picks)})
            return "Report accepted. You're done; reply with one short line."

        return [verify_posting, list_company_pm_titles, record_web_verification, submit_report]

    # ------------------------------------------------------------- validation

    def _pick_problems(self, item: Pick | AlsoSeen) -> list[str]:
        s = self.p.search
        out: list[str] = []
        label = f"{item.company} — {item.title}"
        check = self.verified.get(_key(item.ats_url))
        if is_aggregator(item.ats_url):
            out.append(f"{label}: {item.ats_url} is a job aggregator. Find and verify the posting on "
                       "the company's own careers site or ATS, or drop the role (aggregator_only_dropped).")
        elif check is None or check.status != "open":
            out.append(f"{label}: {item.ats_url} was not verified open in this run "
                       "(call verify_posting, or web_fetch + record_web_verification).")
        elif check.ats != "other":
            if check.within_freshness_window is False:
                out.append(f"{label}: first published {check.first_published}, "
                           f"older than {s.freshness_days} days.")
            if check.passes_pay_floor is False:
                out.append(f"{label}: posted base tops out at ${check.base_max:,}, "
                           f"below ${s.pay_floor_usd:,}.")
            if (check.base_max is None and isinstance(item, Pick)
                    and item.title_type != "staff"):
                out.append(f"{label}: {item.title_type} titles need a posted base range.")
        if (app := self.applied.applied_to(item.company, item.title)) is not None:
            out.append(f"{label}: you already applied to this role on {app.applied_on}; drop it.")
        if self.ledger.was_seen(item.company, item.title, self.today, s.repeat_window_days):
            out.append(f"{label}: already sent in the last {s.repeat_window_days} days.")
        out += self._stage_problems(item, label)
        if isinstance(item, Pick) and item.title_type in ("unleveled", "senior") and not item.watch_out:
            out.append(f"{label}: watch_out is required for {item.title_type} titles.")
        return out

    def _stage_problems(self, item: Pick | AlsoSeen | NearMissItem, label: str) -> list[str]:
        allowed = self.p.search.allowed_company_stages
        if not allowed or item.company_stage in allowed:
            return []
        if item.company_stage == "unknown":
            return [f"{label}: company stage unknown. Look up its funding stage (funding news, "
                    "Crunchbase, the company's site) or drop the role."]
        return [f"{label}: {item.company} is {item.company_stage.replace('_', ' ')}; only "
                f"{', '.join(a.replace('_', ' ') for a in allowed)} companies are allowed. Drop it."]

    def _record(self, check: PostingCheck) -> None:
        self.verified[_key(check.url)] = check
        if check.apply_url:
            self.verified[_key(check.apply_url)] = check

    def near_miss_candidates(self) -> list[tuple[PostingCheck, str]]:
        """Live postings checked this run that pass pay and freshness except for one narrow miss.
        Found by code, so the agent can't overlook them; it still judges level, location and fit."""
        s, nm = self.p.search, self.p.search.near_miss
        if not nm.enabled:
            return []
        floor, low = s.pay_floor_usd, s.pay_floor_usd * (1 - nm.pay_margin_pct / 100)
        out, seen, roles = [], set(), set()
        # US postings first, so a role posted per country is judged on its US pay range.
        checks = sorted({id(c): c for c in self.verified.values()}.values(),
                        key=lambda c: bool(_NON_US.search(c.location or "")))
        for c in checks:
            if id(c) in seen or c.status != "open" or c.ats == "other" or not c.title:
                continue
            seen.add(id(c))
            company = c.company or (c.board or "")
            role = (norm_company(company), norm_title(c.title))
            if role in roles:
                continue
            if self.applied.applied_to(company, c.title) or self.ledger.was_seen(
                    company, c.title, self.today, s.repeat_window_days):
                continue
            d = c.days_since_posted
            if c.base_max is not None and low <= c.base_max < floor and c.within_freshness_window is not False:
                out.append((c, f"pay: base tops at ${c.base_max:,}, ${floor - c.base_max:,} under the floor"))
                roles.add(role)
            elif (c.passes_pay_floor and d is not None
                  and s.freshness_days < d <= s.freshness_days + nm.freshness_extra_days):
                out.append((c, f"freshness: posted {d} days ago, {d - s.freshness_days} past the window"))
                roles.add(role)
        return out

    def _near_miss_problems(self, item: NearMissItem) -> list[str]:
        """A near miss must be live and fail exactly the filter it names, within the margin."""
        s, nm = self.p.search, self.p.search.near_miss
        label = f"{item.company} — {item.title} (near miss)"
        check = self.verified.get(_key(item.ats_url))
        if is_aggregator(item.ats_url):
            return [f"{label}: {item.ats_url} is a job aggregator; use the company's own posting."]
        if check is None or check.status != "open":
            return [f"{label}: {item.ats_url} was not verified open in this run."]
        out: list[str] = self._stage_problems(item, label)
        if (app := self.applied.applied_to(item.company, item.title)) is not None:
            out.append(f"{label}: you already applied to this role on {app.applied_on}; drop it.")
        if self.ledger.was_seen(item.company, item.title, self.today, s.repeat_window_days):
            out.append(f"{label}: already sent in the last {s.repeat_window_days} days.")
        if check.ats == "other":
            return out  # facts come from web_fetch; trust the agent's reading
        floor = s.pay_floor_usd
        pay_low = floor * (1 - nm.pay_margin_pct / 100)
        days = check.days_since_posted
        if item.missed_filter == "pay":
            if check.base_max is None or not pay_low <= check.base_max < floor:
                out.append(f"{label}: not a pay near miss; posted top is "
                           f"{'not listed' if check.base_max is None else f'${check.base_max:,}'} "
                           f"(near misses top out between ${pay_low:,.0f} and ${floor:,}).")
            if check.within_freshness_window is False:
                out.append(f"{label}: also past the freshness window, so it misses two filters.")
        else:
            if days is None or not s.freshness_days < days <= s.freshness_days + nm.freshness_extra_days:
                out.append(f"{label}: not a freshness near miss ({days} days old; near misses are "
                           f"{s.freshness_days + 1}-{s.freshness_days + nm.freshness_extra_days} days).")
            if check.passes_pay_floor is False:
                out.append(f"{label}: also under the pay floor, so it misses two filters.")
        return out

    def _search_problems(self) -> list[str]:
        """The search-coverage rules from the profile, checked against what actually ran."""
        s = self.p.search
        # Count distinct queries only: re-running a query adds cost, not coverage.
        seen_q: set[str] = set()
        searches = []
        for c in self.tool_calls:
            q = " ".join(str(c.get("input") or "").lower().split())
            if c["tool"] == "web_search" and q and q not in seen_q:
                seen_q.add(q)
                searches.append(c)
        count = len(searches)
        out: list[str] = []
        need = s.required_searches()
        if count < need:
            out.append(f"Only {count} distinct web searches so far (repeats don't count); this profile "
                       f"requires at least {need} (3 per title family, 1+ per required source). "
                       f"Keep searching before submitting.")
        haystack = "\n".join(str(c.get("input") or "") for c in self.tool_calls
                             if c["tool"] in ("web_search", "web_fetch", "code_execution")).lower()
        # Each query counts toward the most specific family it names, so "Staff Product
        # Manager" queries don't also satisfy a plain "Product Manager" family.
        per_family = {f: 0 for f in s.title_families}
        by_length = sorted(s.title_families, key=len, reverse=True)
        for c in searches:
            q = str(c.get("input") or "").lower()
            fam = next((f for f in by_length if _names_family(q, f, s.title_families)), None)
            if fam:
                per_family[fam] += 1
        for fam, n in per_family.items():
            if n < 3:
                out.append(f'Title family "{fam}": {n} searches so far, need at least 3.')
        for src in s.required_sources:
            pat = src.coverage_pattern()
            if pat and not re.search(pat, haystack, re.I):
                out.append(f"Required source {src.name} hasn't been searched this run ({src.how}).")
        return out

    def validate(self, r: Report) -> list[str]:
        problems = [p for item in [*r.picks, *r.also_seen] for p in self._pick_problems(item)]
        problems += self._search_problems()
        nm = self.p.search.near_miss
        if r.near_misses and not nm.enabled:
            problems.append("Near misses are turned off in this profile; leave near_misses empty.")
        elif len(r.near_misses) > nm.max_items:
            problems.append(f"At most {nm.max_items} near misses.")
        problems += [p for item in r.near_misses for p in self._near_miss_problems(item)]
        handled = {_key(x.ats_url) for x in [*r.picks, *r.also_seen, *r.near_misses, *r.near_miss_dismissed]}
        for c, why in self.near_miss_candidates():
            keys = {_key(c.url)} | ({_key(c.apply_url)} if c.apply_url else set())
            if not keys & handled:
                problems.append(f"Near-miss candidate not handled: {c.company or c.board} — {c.title} ({why}; "
                                f"{c.url}). List it in near_misses, or add it to near_miss_dismissed with the "
                                "other hard filter it fails.")
        low = [x for x in r.picks if x.score < self.p.search.min_pick_score]
        for x in low:
            problems.append(f"{x.company} — {x.title}: scores {x.score}, below the {self.p.search.min_pick_score} "
                            "needed for a pick; move it to also_seen (an empty picks list is fine).")
        if len(r.picks) > self.p.search.max_picks:
            problems.append(f"At most {self.p.search.max_picks} picks.")
        scores = [x.score for x in r.picks]
        if scores != sorted(scores, reverse=True):
            problems.append("Picks must be in score order, highest first.")
        return problems

    def annotate_applied_companies(self, r: Report) -> None:
        """Flag picks at companies you've applied to (other roles there are still shown)."""
        for x in r.picks:
            apps = self.applied.at_company(x.company)
            if apps:
                note = company_note(apps)
                x.watch_out = f"{note}; {x.watch_out}" if x.watch_out else note
        for a in r.also_seen:
            apps = self.applied.at_company(a.company)
            if apps:
                a.reason_lower = f"{a.reason_lower} ({company_note(apps)})"

    def drop_invalid(self, r: Report) -> Report:
        """Last resort after repeated rejections: remove items that still break the rules."""
        def ok(item: Pick | AlsoSeen) -> bool:
            # Missing watch-out is cosmetic; the renderer adds a default.
            return not [p for p in self._pick_problems(item) if "watch_out" not in p]
        picks = sorted([x for x in r.picks if ok(x) and x.score >= self.p.search.min_pick_score],
                       key=lambda x: -x.score)[: self.p.search.max_picks]
        also = [x for x in r.also_seen if ok(x)][: self.p.search.max_also_seen]
        near = [x for x in r.near_misses if not self._near_miss_problems(x)][: self.p.search.near_miss.max_items]
        return Report(picks=picks, also_seen=also, near_misses=near, summary=r.summary)

    # -------------------------------------------------------------------- run

    def run(self) -> RunResult:
        a = self.p.agent
        recent = self.ledger.recent(self.today, self.p.search.repeat_window_days)
        sw = self.p.search.sweep
        boards = self.board_store.boards(self.curated)
        nm = self.p.search.near_miss
        max_age = self.p.search.freshness_days + (nm.freshness_extra_days if nm.enabled else 0)
        hits, sweep_errors = self.ats.sweep(
            boards, title_include=sw.title_include, title_exclude=sw.title_exclude,
            location_include=sw.location_include, max_age_days=max_age,
        ) if boards else ([], [])
        # Don't spend the agent's attention on roles it already sent.
        hits = [h for h in hits if not self.ledger.was_seen(
            h.company, h.title, self.today, self.p.search.repeat_window_days)
            and self.applied.applied_to(h.company, h.title) is None]
        hits = hits[: sw.max_candidates]
        # Check every sweep posting's pay and dates up front (free HTTP calls), so the agent
        # starts with facts and code can spot near misses on its own.
        for check in self.ats.verify_many([u for h in hits for u in [h.url, *h.other_urls]]):
            self._record(check)
        log.info("Board sweep: %d boards, %d fresh PM postings, %d errors, %d near-miss candidates",
                 len(boards), len(hits), len(sweep_errors), len(self.near_miss_candidates()))
        server_tools = [
            {
                "type": "web_search_20260209",
                "name": "web_search",
                "max_uses": a.web_search_max_uses,
                "user_location": {
                    "type": "approximate",
                    "city": a.search_city,
                    "region": a.search_region,
                    "country": a.search_country,
                    "timezone": a.search_timezone,
                },
            },
            {
                "type": "web_fetch_20260209",
                "name": "web_fetch",
                "max_uses": a.web_fetch_max_uses,
                "max_content_tokens": a.web_fetch_max_content_tokens,
            },
        ]
        runner = self.client.beta.messages.tool_runner(
            model=a.model,
            max_tokens=16000,  # per turn; keeps non-streaming requests under SDK timeouts
            max_iterations=a.max_iterations,
            system=build_system_prompt(self.p),
            messages=[{"role": "user", "content": build_kickoff(
                self.p, self.today, recent, hits, len(boards), self.applied.apps,
                checks={k: v for k, v in self.verified.items()},
                near_miss=[(c.company or c.board or "", c.title or "", c.url, why)
                           for c, why in self.near_miss_candidates()],
                unreadable_boards=[b.name for b in boards if b.ats == "workday"]
                if self.ats.workday_blocked else None)}],
            tools=[*server_tools, *self._tools()],
            output_config={"effort": a.effort},
            cache_control={"type": "ephemeral"},
            # If a safety classifier declines a turn, the API reruns it on a fallback model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )

        usage = self.usage
        logged: set[str] = set()
        last = None
        for message in runner:
            last = message
            _add_usage(usage, message.usage)
            for block in message.content:
                if block.type == "server_tool_use" and block.id not in logged:
                    logged.add(block.id)
                    q = block.input.get("query") or block.input.get("url") or block.input.get("code")
                    log.info("%s: %s", block.name, q)
                    self.tool_calls.append({"tool": block.name, "input": q})
            if self.report is not None and message.stop_reason == "end_turn":
                break

        stop = last.stop_reason if last else None
        if stop == "refusal":
            log.warning("Run ended in a refusal: %s", getattr(last, "stop_details", None))
        if self.report is None:
            log.warning("Agent stopped (%s) without submitting a report.", stop)
        learned = self.board_store.learn(list(self.verified.values()), self.curated, self.today)
        if learned:
            log.info("Learned %d new boards: %s", len(learned), ", ".join(b.name for b in learned))
        return RunResult(self.report, self.verified, usage, self.tool_calls, stop, self.validation_notes,
                         hits, sweep_errors, len(boards))


def _names_family(query: str, family: str, families: list[str]) -> bool:
    """True if `family` appears in `query` on its own, not only inside a longer family
    (so "staff product manager" doesn't count as the plain "product manager" family)."""
    fam = family.lower()
    longer = [g.lower() for g in families if len(g) > len(family) and fam in g.lower()]
    start = query.find(fam)
    while start != -1:
        embedded = False
        for g in longer:
            off = g.find(fam)
            if query[max(0, start - off): start - off + len(g)] == g:
                embedded = True
                break
        if not embedded:
            return True
        start = query.find(fam, start + 1)
    return False


def _key(url: str) -> str:
    return url.strip().rstrip("/").split("#")[0].lower()


def _add_usage(acc: dict[str, int], u: Any) -> None:
    for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        acc[k] = acc.get(k, 0) + (getattr(u, k, 0) or 0)
    stu = getattr(u, "server_tool_use", None)
    if stu:
        for k in ("web_search_requests", "web_fetch_requests"):
            acc[k] = acc.get(k, 0) + (getattr(stu, k, 0) or 0)
