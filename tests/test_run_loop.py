"""End-to-end agent loop against a mocked Messages API (no network, no cost)."""

import json
from datetime import date
from pathlib import Path

import anthropic
import httpx2  # the HTTP client the Anthropic SDK uses

from job_scout.agent import Scout, _key
from job_scout.ats import PostingCheck
from job_scout.config import load_profile
from job_scout.ledger import Ledger

PROFILE = Path(__file__).parent.parent / "profiles" / "example.yaml"

PICK = {"title": "Staff Software Engineer", "company": "Acme", "score": 90, "verdict": "Apply",
        "title_type": "staff", "mission": "m", "problem_space": "p", "location_model": "Remote-US",
        "base_range": "$230K–$280K", "posted": "2026-11-20", "why_fits": "w", "gaps": "none significant",
        "ats_url": "https://jobs.lever.co/acme/1", "verification": "ats_api",
        "company_stage": "public", "stage_evidence": "NYSE: ACME"}
SUMMARY = {"roles_screened": 5, "roles_passed_hard_filters": 1, "senior_titled_passed": 0,
           "sources_searched": ["Greenhouse"], "sources_unreadable": [], "aggregator_only_dropped": 0,
           "repeats_dropped": 0}


def _reply(content, stop):
    return {"id": "msg", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 2}}


def _submit(i):
    return _reply([{"type": "tool_use", "id": f"t{i}", "name": "submit_report",
                    "input": {"picks": [PICK], "also_seen": [], "summary": SUMMARY}}], "tool_use")


def _scout(script, calls):
    def handler(req):
        calls.append(json.loads(req.content))
        return httpx2.Response(200, json=script[len(calls) - 1])
    client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    profile = load_profile(PROFILE)
    profile.search.target_boards = []  # no network in tests
    return Scout(profile, Ledger(None), today=date(2026, 11, 25), client=client)


def test_request_shape_and_unverified_rejection():
    calls = []
    scout = _scout([_submit(1), _reply([{"type": "text", "text": "ok"}], "end_turn")], calls)
    res = scout.run()
    first = calls[0]
    assert first["model"] == "claude-sonnet-5-5"
    assert first["fallbacks"] == "default" and first["cache_control"] == {"type": "ephemeral"}
    assert {t.get("type", t.get("name")) for t in first["tools"]} >= {
        "web_search_20260209", "web_fetch_20260209", "verify_posting", "submit_report"}
    result = calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and "not verified open" in str(result["content"])
    assert res.report is None


def test_verified_report_is_accepted():
    calls = []
    scout = _scout([_submit(1), _reply([{"type": "text", "text": "done"}], "end_turn")], calls)
    from tests.test_agent import cover
    cover(scout)
    scout.verified[_key(PICK["ats_url"])] = PostingCheck(
        PICK["ats_url"], "lever", "open", base_max=280_000, within_freshness_window=True, passes_pay_floor=True)
    res = scout.run()
    assert res.report is not None and res.report.picks[0].company == "Acme"
    assert res.usage["input_tokens"] == 20
