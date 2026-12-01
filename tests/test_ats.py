from datetime import datetime, timezone

import httpx
import pytest

from job_scout.ats import AtsClient, Board, find_pay_ranges, is_aggregator, parse_ats_url

TODAY = datetime(2026, 11, 25, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "url,ats,board,job",
    [
        ("https://job-boards.greenhouse.io/acme/jobs/4012345", "greenhouse", "acme", "4012345"),
        ("https://boards.greenhouse.io/acme/jobs/4012345?gh_src=x", "greenhouse", "acme", "4012345"),
        ("https://boards.greenhouse.io/embed/job_app?for=acme&token=55", "greenhouse", "acme", "55"),
        ("https://www.stripe.com/jobs/search?gh_jid=8188088", "greenhouse", "stripe", "8188088"),
        ("https://jobs.ashbyhq.com/ramp/eca54d0e-232a", "ashby", "ramp", "eca54d0e-232a"),
        ("https://jobs.lever.co/spotify/2a55d6c9/apply", "lever", "spotify", "2a55d6c9"),
        ("https://acme.wd1.myworkdayjobs.com/en-US/careers/job/San-Jose/PM_R12", "workday",
         "acme.wd1.myworkdayjobs.com/careers", "San-Jose/PM_R12"),
        ("https://wd5.myworkdaysite.com/recruiting/acme/External/job/Remote/PM_R9", "workday",
         "acme.wd5.myworkdayjobs.com/External", "Remote/PM_R9"),
        ("https://jobs.smartrecruiters.com/Acme/744000123-staff-product-manager", "smartrecruiters",
         "Acme", "744000123"),
        ("https://www.linkedin.com/jobs/view/123", "other", None, None),
    ],
)
def test_parse_ats_url(url, ats, board, job):
    ref = parse_ats_url(url)
    assert (ref.ats, ref.board, ref.job_id) == (ats, board, job)


def test_board_hint_overrides_domain_guess():
    ref = parse_ats_url("https://www.oscarhealth.com/careers/123?gh_jid=77", board_hint="oscar")
    assert (ref.board, ref.job_id) == ("oscar", "77")


def test_find_pay_ranges():
    text = "Base salary: $212,000 - $265,000. Tier 2: $180K–$225K. Hourly $45 - $60."
    assert find_pay_ranges(text) == [(212_000, 265_000), (180_000, 225_000)]


def test_find_pay_ranges_workday_formats():
    assert find_pay_ranges("San Jose, California: ($143,500.00 - $212,850.00 Annually)") == [(143_500, 212_850)]
    assert find_pay_ranges("ranges are: 195,000 USD – 377,000 USD for Level 5") == [(195_000, 377_000)]


def test_aggregators_are_never_company_sites():
    assert is_aggregator("https://www.linkedin.com/jobs/view/1")
    assert is_aggregator("https://www.trueup.io/job/abc")
    assert is_aggregator("https://www.builtinsf.com/job/x")
    assert not is_aggregator("https://jobs.lever.co/acme/1")
    assert not is_aggregator("https://acme.wd1.myworkdayjobs.com/careers/job/x")
    assert not is_aggregator("https://www.acme.com/careers?gh_jid=1")


def _client(handler):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    c = AtsClient(freshness_days=21, pay_floor=200_000, today=TODAY, http=http)
    c.workday_spacing = c.retry_wait = 0
    return c


def test_greenhouse_open_with_structured_pay():
    def handler(req: httpx.Request):
        assert req.url.path == "/v1/boards/acme/jobs/1"
        return httpx.Response(200, json={
            "title": "Staff Product Manager, Payments",
            "company_name": "Acme",
            "location": {"name": "San Francisco, CA"},
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
            "first_published": "2026-11-20T10:00:00-05:00",
            "pay_input_ranges": [{"min_cents": 21000000, "max_cents": 26500000}],
            "content": "&lt;p&gt;Own checkout.&lt;/p&gt;",
        })

    c = _client(handler).verify("https://job-boards.greenhouse.io/acme/jobs/1")
    assert c.status == "open"
    assert (c.base_min, c.base_max, c.pay_source) == (210_000, 265_000, "ats_structured")
    assert c.days_since_posted == 5 and c.within_freshness_window is True
    assert c.passes_pay_floor is True
    assert "Own checkout." in c.description_excerpt


def test_greenhouse_closed_and_stale_and_text_pay():
    def handler(req: httpx.Request):
        if req.url.path.endswith("/404"):
            return httpx.Response(404, json={})
        return httpx.Response(200, json={
            "title": "Product Manager",
            "first_published": "2026-10-01T00:00:00Z",
            "pay_input_ranges": [],
            "content": "The base range is $150,000 - $190,000.",
        })

    client = _client(handler)
    assert client.verify("https://job-boards.greenhouse.io/acme/jobs/404").status == "closed"
    c = client.verify("https://job-boards.greenhouse.io/acme/jobs/9")
    assert c.within_freshness_window is False
    assert (c.base_max, c.pay_source, c.passes_pay_floor) == (190_000, "description_text", False)


def test_ashby_structured_comp_and_unlisted():
    board = {"jobs": [{
        "id": "abc", "title": "Senior Product Manager, Growth", "isListed": True,
        "location": "San Francisco", "workplaceType": "Hybrid",
        "publishedAt": "2026-11-24T20:00:00.000+00:00",
        "applyUrl": "https://jobs.ashbyhq.com/acme/abc/application",
        "descriptionPlain": "Own activation.",
        "compensation": {"summaryComponents": [
            {"compensationType": "Salary", "interval": "1 YEAR", "minValue": 206000, "maxValue": 258000},
        ]},
    }]}
    client = _client(lambda req: httpx.Response(200, json=board))
    c = client.verify("https://jobs.ashbyhq.com/acme/abc")
    assert (c.status, c.base_max, c.workplace_type, c.days_since_posted) == ("open", 258_000, "Hybrid", 1)
    assert client.verify("https://jobs.ashbyhq.com/acme/zzz").status == "closed"


def test_lever_epoch_millis_and_salary_range():
    posting = {
        "text": "Staff PM", "createdAt": int(datetime(2026, 11, 18, tzinfo=timezone.utc).timestamp() * 1000),
        "categories": {"location": "Remote - US"}, "workplaceType": "remote",
        "salaryRange": {"min": 200000, "max": 240000, "interval": "per-year-salary", "currency": "USD"},
        "hostedUrl": "https://jobs.lever.co/acme/x",
    }
    c = _client(lambda req: httpx.Response(200, json=posting)).verify("https://jobs.lever.co/acme/x")
    assert (c.first_published, c.days_since_posted, c.base_max) == ("2026-11-18", 7, 240_000)


def test_unsupported_url_is_unknown():
    c = _client(lambda req: httpx.Response(500)).verify("https://careers.example.com/job/1")
    assert c.status == "unknown" and "web_fetch" in c.notes[0]


def test_list_pm_titles_detects_ladder():
    jobs = {"jobs": [{"title": t} for t in ["Product Manager", "Senior Product Manager", "Engineer"]]}
    res = _client(lambda req: httpx.Response(200, json=jobs)).list_pm_titles(
        "https://job-boards.greenhouse.io/acme/jobs/1")
    assert res["pm_titles"] == ["Product Manager", "Senior Product Manager"]
    assert res["uses_leveled_pm_titles"] is True


def test_sweep_filters_freshness_title_location_and_merges_cities():
    from job_scout.ats import Board

    gh = {"jobs": [
        {"id": 1, "title": "Staff Product Manager, Billing", "location": {"name": "San Francisco, CA"},
         "first_published": "2026-11-20T00:00:00Z"},
        {"id": 2, "title": "Staff Product Manager, Billing", "location": {"name": "Remote - US"},
         "first_published": "2026-11-20T00:00:00Z"},
        {"id": 3, "title": "Staff Product Manager, Old", "location": {"name": "San Francisco"},
         "first_published": "2026-09-01T00:00:00Z"},
        {"id": 4, "title": "Associate Product Manager", "location": {"name": "San Francisco"},
         "first_published": "2026-11-24T00:00:00Z"},
        {"id": 5, "title": "Senior Product Manager", "location": {"name": "London"},
         "first_published": "2026-11-24T00:00:00Z"},
        {"id": 6, "title": "Software Engineer", "location": {"name": "San Francisco"},
         "first_published": "2026-11-24T00:00:00Z"},
    ]}
    ashby = {"jobs": [{"id": "a1", "title": "Product Manager, Growth", "isListed": True, "location": "Remote",
                       "workplaceType": "Remote", "publishedAt": "2026-11-24T00:00:00Z",
                       "jobUrl": "https://jobs.ashbyhq.com/beta/a1"}]}

    def handler(req: httpx.Request):
        if "greenhouse" in req.url.host:
            return httpx.Response(200, json=gh)
        if "ashbyhq" in req.url.host:
            return httpx.Response(200, json=ashby)
        return httpx.Response(500)

    hits, errors = _client(handler).sweep(
        [Board("Acme", "greenhouse", "acme"), Board("Beta", "ashby", "beta"), Board("Gamma", "lever", "gamma")],
        title_include="product manager", title_exclude="associate", location_include="san francisco|remote")
    assert [(h.company, h.title) for h in hits] == [
        ("Beta", "Product Manager, Growth"), ("Acme", "Staff Product Manager, Billing")]
    assert hits[1].location == "San Francisco, CA; Remote - US"
    assert hits[1].url == "https://job-boards.greenhouse.io/acme/jobs/1"
    assert len(errors) == 1 and "Gamma" in errors[0]


def test_sweep_prefers_us_posting_and_keeps_others():
    from job_scout.ats import Board

    gh = {"jobs": [
        {"id": 36, "title": "Senior PM, Growth", "location": {"name": "Canada - Remote"},
         "first_published": "2026-11-20T00:00:00Z"},
        {"id": 34, "title": "Senior PM, Growth", "location": {"name": "United States - Remote"},
         "first_published": "2026-11-20T00:00:00Z"},
    ]}
    hits, _ = _client(lambda req: httpx.Response(200, json=gh)).sweep(
        [Board("Acme", "greenhouse", "acme")], title_include="PM")
    assert hits[0].url.endswith("/jobs/34")
    assert hits[0].other_urls == ["https://job-boards.greenhouse.io/acme/jobs/36"]


def test_workday_verify_and_sweep():
    def handler(req: httpx.Request):
        assert req.url.path.startswith("/wday/cxs/acme/careers/")
        if req.method == "POST":
            return httpx.Response(200, json={"total": 3, "jobPostings": [
                {"title": "Staff Product Manager, Payments", "externalPath": "/job/San-Jose/Staff-PM_R1",
                 "locationsText": "San Jose, CA", "postedOn": "Posted 2 Days Ago"},
                {"title": "Product Manager", "externalPath": "/job/Remote-USA/PM_R2",
                 "locationsText": "2 Locations", "postedOn": "Posted Yesterday"},
                {"title": "Product Manager II", "externalPath": "/job/New-York-NY/PM_R4",
                 "locationsText": "3 Locations", "postedOn": "Posted Today"},
                {"title": "Senior Product Manager", "externalPath": "/job/San-Jose/SPM_R3",
                 "locationsText": "San Jose, CA", "postedOn": "Posted 30+ Days Ago"},
            ]})
        if req.url.path.endswith("/job/San-Jose/Staff-PM_R1"):
            return httpx.Response(200, json={"jobPostingInfo": {
                "title": "Staff Product Manager, Payments", "location": "San Jose, CA", "startDate": "2026-11-23",
                "canApply": True, "posted": True,
                "jobDescription": "<p>Pay Range: San Jose: ($190,000.00 - $250,000.00 Annually)</p>"}})
        return httpx.Response(404)

    c = _client(handler)
    check = c.verify("https://acme.wd1.myworkdayjobs.com/en-US/careers/job/San-Jose/Staff-PM_R1")
    assert (check.status, check.days_since_posted, check.base_max, check.passes_pay_floor) == ("open", 2, 250_000, True)
    assert c.verify("https://acme.wd1.myworkdayjobs.com/careers/job/X/Gone_R9").status == "closed"
    hits, errors = c.sweep([Board("Acme", "workday", "acme.wd1.myworkdayjobs.com/careers")],
                           title_include="product manager", location_include="san jose|remote")
    assert not errors
    # "N Locations" is judged by the primary location in the link; 30+ days is stale.
    assert [(h.title, h.days_since_posted) for h in hits] == [
        ("Product Manager", 1), ("Staff Product Manager, Payments", 2)]


def test_smartrecruiters_verify_and_sweep():
    def handler(req: httpx.Request):
        if req.url.path == "/v1/companies/Acme/postings":
            return httpx.Response(200, json={"totalFound": 1, "content": [
                {"id": "77", "name": "Staff Product Manager", "releasedDate": "2026-11-20T10:00:00Z",
                 "location": {"city": "San Francisco", "region": "CA", "country": "us", "remote": False}}]})
        if req.url.path == "/v1/companies/Acme/postings/77":
            return httpx.Response(200, json={
                "name": "Staff Product Manager", "releasedDate": "2026-11-20T10:00:00Z", "active": True,
                "company": {"name": "Acme"}, "location": {"fullLocation": "San Francisco, CA, United States", "hybrid": True},
                "applyUrl": "https://jobs.smartrecruiters.com/Acme/77-staff-product-manager?oga=true",
                "jobAd": {"sections": {"additionalInformation": {"text": "Base pay: $210,000 - $260,000"}}}})
        return httpx.Response(404)

    c = _client(handler)
    check = c.verify("https://jobs.smartrecruiters.com/Acme/77-staff-product-manager")
    assert (check.status, check.workplace_type, check.base_max, check.days_since_posted) == ("open", "Hybrid", 260_000, 5)
    assert c.verify("https://jobs.smartrecruiters.com/Acme/78-gone").status == "closed"
    hits, _ = c.sweep([Board("Acme", "smartrecruiters", "Acme")], title_include="product manager")
    assert [h.url for h in hits] == ["https://jobs.smartrecruiters.com/Acme/77"]


def test_throttled_requests_are_retried():
    calls = {"n": 0}

    def handler(req: httpx.Request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"total": 0, "jobPostings": []})

    hits, errors = _client(handler).sweep([Board("Acme", "workday", "acme.wd1.myworkdayjobs.com/careers")],
                                          title_include="product manager")
    assert (hits, errors, calls["n"]) == ([], [], 3)


def test_workday_block_skips_remaining_boards_and_falls_back():
    calls = {"n": 0}

    def handler(req: httpx.Request):
        calls["n"] += 1
        return httpx.Response(429)

    c = _client(handler)
    boards = [Board(n, "workday", f"{n}.wd1.myworkdayjobs.com/careers") for n in ("a", "b", "c")]
    hits, errors = c.sweep(boards, title_include="product manager")
    assert hits == [] and len(errors) == 3
    assert calls["n"] == 4  # one board's retries, then the rest are skipped
    check = c.verify("https://a.wd1.myworkdayjobs.com/careers/job/X/PM_R1")
    assert check.status == "unknown" and "web_fetch" in check.notes[0]
