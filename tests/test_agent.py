"""Tests for report validation, the ledger and rendering (no API calls)."""

from datetime import date
from pathlib import Path

import pytest

from job_scout import render
from job_scout.agent import Scout, _key
from job_scout.ats import PostingCheck
from job_scout.config import load_profile
from job_scout.ledger import Ledger
from job_scout.prompts import build_kickoff, build_system_prompt
from job_scout.schema import AlsoSeen, Pick, Report, RunSummary

PROFILE = Path(__file__).parent.parent / "profiles" / "example.yaml"
TODAY = date(2026, 11, 25)


def pick(**kw):
    base = dict(
        title="Staff Software Engineer, Payments", company="Acme", score=88, verdict="Apply",
        title_type="staff", mission="Acme moves money.", problem_space="Own the ledger.",
        location_model="Remote-US", base_range="$230K–$280K", posted="2026-11-20",
        why_fits="Payments APIs.", gaps="none significant", ats_url="https://jobs.lever.co/acme/1",
        verification="ats_api", linkedin_company_slug="acme",
        company_stage="public", stage_evidence="NYSE: ACME",
    )
    base.update(kw)
    return Pick(**base)


SUMMARY = RunSummary(roles_screened=20, roles_passed_hard_filters=2, senior_titled_passed=0,
                     sources_searched=["Greenhouse"], sources_unreadable=[],
                     aggregator_only_dropped=1, repeats_dropped=0)


# Searches that satisfy the example profile's coverage rules (2 families x 3, 4 sources).
FULL_SEARCHES = [
    *[f'site:job-boards.greenhouse.io "Staff Software Engineer" payments {i}' for i in range(3)],
    *[f'site:jobs.ashbyhq.com "Senior Staff Software Engineer" platform {i}' for i in range(3)],
    'site:jobs.lever.co "Staff Software Engineer" Seattle',
    'site:myworkdayjobs.com "Staff Software Engineer" Seattle',
    'site:jobs.smartrecruiters.com "Staff Software Engineer" remote',
    'site:linkedin.com/jobs "Staff Software Engineer" remote',
    '"Staff Software Engineer" payments Seattle hybrid',
    '"Staff Software Engineer" platform remote US',
]


def cover(s):
    s.tool_calls += [{"tool": "web_search", "input": q} for q in FULL_SEARCHES]
    return s


@pytest.fixture
def scout(tmp_path):
    profile = load_profile(PROFILE)
    profile.search.target_boards = []  # no network in tests
    s = Scout(profile, Ledger(tmp_path / "seen.json"), today=TODAY, client=object())
    s.verified[_key("https://jobs.lever.co/acme/1")] = PostingCheck(
        "https://jobs.lever.co/acme/1", "lever", "open", base_max=280_000,
        within_freshness_window=True, passes_pay_floor=True)
    return s


def test_valid_report_passes(scout):
    assert scout.validate(Report(picks=[pick()], summary=cover(scout) and SUMMARY)) == []


def test_search_coverage_enforced(scout):
    scout.tool_calls += [{"tool": "web_search", "input": 'site:job-boards.greenhouse.io "Staff Software Engineer"'}]
    problems = scout.validate(Report(picks=[pick()], summary=SUMMARY))
    assert any("Only 1 distinct web searches" in p for p in problems)
    assert any('"Senior Staff Software Engineer": 0 searches' in p for p in problems)
    assert any("Required source Ashby" in p for p in problems)
    assert not any("Required source Greenhouse" in p for p in problems)


def test_family_counting_uses_most_specific_family():
    from job_scout.agent import _names_family

    fams = ["Staff Product Manager", "Product Manager", "Senior Product Manager"]
    q = '"staff product manager" payments san francisco'
    assert _names_family(q, "Staff Product Manager", fams)
    assert not _names_family(q, "Product Manager", fams)
    assert _names_family('"product manager" OR "staff product manager" growth', "Product Manager", fams)


def test_source_coverage_pattern_from_how():
    from job_scout.config import Source

    src = Source(name="Wellfound", how="web_search with site:wellfound.com and site:angel.co")
    assert src.coverage_pattern() == r"angel\.co|wellfound\.com"
    assert Source(name="X", how="anything", match="").coverage_pattern() is None


def test_unverified_url_is_rejected(scout):
    problems = scout.validate(Report(picks=[pick(ats_url="https://jobs.lever.co/acme/2")], summary=SUMMARY))
    assert "not verified open" in problems[0]


def test_aggregator_links_rejected_even_if_recorded(scout):
    url = "https://www.linkedin.com/jobs/view/42"
    scout.verified[_key(url)] = PostingCheck(url, "other", "open")
    problems = scout.validate(Report(picks=[pick(ats_url=url)], summary=SUMMARY))
    assert "aggregator" in problems[0]


def test_company_stage_filter(scout):
    scout.p.search.allowed_company_stages = ["series_b", "series_c_plus", "late_stage",
                                             "private_established", "public"]
    seed = scout._pick_problems(pick(company_stage="series_a", stage_evidence="Series A, $12M (2025)"))
    assert any("series a" in p and "Drop it" in p for p in seed)
    unknown = scout._pick_problems(pick(company_stage="unknown", stage_evidence="not found"))
    assert any("stage unknown" in p for p in unknown)
    assert not any("stage" in p for p in scout._pick_problems(pick()))
    assert "Company stage" in __import__("job_scout.prompts", fromlist=["x"]).build_system_prompt(scout.p)


def test_stale_and_underpaid_rejected(scout):
    scout.verified[_key("https://jobs.lever.co/acme/3")] = PostingCheck(
        "https://jobs.lever.co/acme/3", "lever", "open", base_max=190_000, first_published="2026-10-01",
        within_freshness_window=False, passes_pay_floor=False)
    problems = scout.validate(Report(picks=[], also_seen=[AlsoSeen(
        title="x", company="y", score=60, reason_lower="z", ats_url="https://jobs.lever.co/acme/3",
        company_stage="public")],
        summary=SUMMARY))
    assert len([p for p in problems if "acme/3" in p or "y — x" in p]) == 2


def test_repeat_rejected_and_dropped(scout):
    scout.ledger.add("Acme, Inc.", "Staff Software Engineer - Payments", "old", TODAY, 80)
    r = Report(picks=[pick()], summary=SUMMARY)
    assert any("already sent" in p for p in scout.validate(r))
    assert scout.drop_invalid(r).picks == []


def test_senior_requires_watch_out_and_pay(scout):
    scout.verified[_key("https://jobs.lever.co/acme/4")] = PostingCheck(
        "https://jobs.lever.co/acme/4", "lever", "open", within_freshness_window=True)
    problems = scout.validate(Report(picks=[pick(title_type="senior", ats_url="https://jobs.lever.co/acme/4")],
                                     summary=SUMMARY))
    assert any("posted base range" in p for p in problems)
    assert any("watch_out" in p for p in problems)


def test_order_enforced(scout):
    r = Report(picks=[pick(score=70, verdict="Worth a shot"), pick(score=90)], summary=SUMMARY)
    assert any("score order" in p for p in scout.validate(r))


def test_ledger_roundtrip(tmp_path):
    led = Ledger(tmp_path / "seen.json")
    led.add("Acme", "Sr. PM, Growth", "u", TODAY, 80)
    led.save()
    again = Ledger(tmp_path / "seen.json")
    assert again.was_seen("ACME Inc", "Senior PM Growth", TODAY, 21)
    assert not again.was_seen("Acme", "Senior PM Growth", date(2027, 1, 1), 21)


def test_prompts_render():
    p = load_profile(PROFILE)
    system = build_system_prompt(p)
    assert "$220,000" in system and "Greenhouse" in system and "Live-posting rule" in system
    assert "Today is 2026-11-25" in build_kickoff(p, TODAY, [])


def test_render_markdown_and_html():
    p = load_profile(PROFILE)
    r = Report(picks=[pick(), pick(title_type="senior", score=75, verdict="Worth a shot",
                                   watch_out=None, linkedin_company_slug=None)], summary=SUMMARY)
    md = render.to_markdown(r, p, TODAY)
    assert "## #1. Staff Software Engineer, Payments — Acme · 88/100 · Apply" in md
    assert "Senior title — one level below Staff target" in md
    assert "linkedin.com/company/acme/people/" in md
    assert "Screened 20 roles" in md
    assert "<a href=" in render.to_html(r, p, TODAY)
    assert render.subject(r, p, TODAY).endswith("(88) +1 more")


def test_board_store_learns_verified_boards(tmp_path):
    from job_scout.ats import Board
    from job_scout.boards import BoardStore

    store = BoardStore(tmp_path / "boards.json")
    curated = [Board("Acme", "greenhouse", "acme")]
    checks = [
        PostingCheck("https://job-boards.greenhouse.io/acme/jobs/1", "greenhouse", "open", board="acme"),
        PostingCheck("https://stripe.com/jobs?gh_jid=9", "greenhouse", "open", board="stripe", company="Stripe"),
        PostingCheck("https://jobs.ashbyhq.com/beta/x", "ashby", "closed", board="beta"),
        PostingCheck("https://careers.example.com/1", "other", "open"),
    ]
    added = store.learn(checks, curated, TODAY)
    assert [(b.name, b.ats, b.board) for b in added] == [("Stripe", "greenhouse", "stripe")]
    store.save()
    again = BoardStore(tmp_path / "boards.json")
    assert [b.board for b in again.boards(curated)] == ["acme", "stripe"]


def test_kickoff_lists_sweep_hits():
    from job_scout.ats import SweepHit

    p = load_profile(PROFILE)
    hit = SweepHit("Acme", "Staff PM, Billing", "San Francisco", "Hybrid",
                   "https://job-boards.greenhouse.io/acme/jobs/1", "2026-11-20", 5)
    text = build_kickoff(p, TODAY, [], [hit], boards_swept=12)
    assert "1 PM postings" in text and "12 target company boards" in text and "near-miss candidates only" in text
    assert "Acme — Staff PM, Billing | San Francisco | Hybrid | posted 2026-11-20 (5d)" in text


def test_repeated_queries_do_not_count(scout):
    cover(scout)
    scout.tool_calls = [c for c in scout.tool_calls if "Senior Staff" not in str(c["input"])]
    scout.tool_calls += [{"tool": "web_search", "input": 'site:jobs.ashbyhq.com "Senior Staff Software Engineer"'}] * 5
    problems = scout._search_problems()
    assert any("Only 10 distinct" in p for p in problems)
    assert any('"Senior Staff Software Engineer": 1 searches' in p for p in problems)


def test_passive_mode_overrides_and_schedule():
    p = load_profile(PROFILE)
    assert p.effective() is p and p.runs_on(date(2026, 12, 1)) and p.should_deliver(0)
    p.mode = "passive"
    p.passive.pay_floor_usd = 250_000
    e = p.effective()
    assert (e.search.min_pick_score, e.search.max_picks, e.search.pay_floor_usd) == (88, 2, 250_000)
    assert e.search.near_miss.enabled is False and e.report_title.endswith("(passive)")
    assert p.search.pay_floor_usd == 220_000  # original untouched
    assert e.runs_on(date(2026, 11, 30)) and not e.runs_on(date(2026, 12, 1))  # Mon yes, Tue no
    assert not e.should_deliver(0) and e.should_deliver(1)


def test_passive_off_day_exits_before_any_work(tmp_path, monkeypatch):
    from job_scout import cli

    prof = tmp_path / "p.yaml"
    prof.write_text(PROFILE.read_text().replace("mode: active", "mode: passive"))
    monkeypatch.setattr("job_scout.agent.Scout.run", lambda self: (_ for _ in ()).throw(AssertionError("ran")))
    assert cli.main(["run", "--profile", str(prof), "--date", "2026-12-01"]) == 0  # a Tuesday


def _fake_run(report):
    from job_scout.agent import RunResult

    return lambda self: RunResult(report=report, verified={}, usage={})


def test_quiet_when_empty_sends_and_records_nothing(tmp_path, monkeypatch):
    from job_scout import cli, deliver

    sent = []
    monkeypatch.setattr(deliver, "send_email", lambda *a: sent.append("email"))
    monkeypatch.setattr(deliver, "open_issue", lambda *a: sent.append("issue") or "url")
    also = AlsoSeen(title="x", company="y", score=60, reason_lower="z", ats_url="u", company_stage="public")
    monkeypatch.setattr("job_scout.agent.Scout.run", _fake_run(Report(picks=[], also_seen=[also], summary=SUMMARY)))
    args = ["run", "--profile", str(PROFILE), "--ledger", str(tmp_path / "seen.json"), "--out", str(tmp_path),
            "--email", "--issue", "--date", "2026-12-01"]
    assert cli.main([*args, "--quiet-when-empty"]) == 0
    assert sent == [] and not (tmp_path / "seen.json").exists()   # silent, nothing marked sent
    assert (tmp_path / "2026-12-01.md").exists()                    # report still saved

    monkeypatch.setattr("job_scout.agent.Scout.run", _fake_run(Report(picks=[pick()], summary=SUMMARY)))
    assert cli.main(args) == 0 and sent == ["email", "issue"]
    assert list(tmp_path.glob("2026-12-01-*utc.md"))                # second run same day: own file
