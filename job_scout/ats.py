"""Deterministic checks against public applicant-tracking-system (ATS) APIs.

The agent discovers roles with web search, but whether a posting is *live*, when it
was *first published*, and what *base pay* it lists are facts we can read straight
from Greenhouse, Ashby, Lever, Workday and SmartRecruiters' public job-board APIs. Doing that in code means the
live-posting rule, the freshness window and the pay floor are enforced, not guessed.
"""

from __future__ import annotations

import html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

USER_AGENT = "job-scout-agent/0.1 (+https://github.com/linekouecheu-max/job-scout-agent)"
TIMEOUT = httpx.Timeout(20.0)

PM_TITLE_RE = re.compile(r"\bproduct\s+(manager|management|lead|owner)\b|\bPM\b", re.I)


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------


@dataclass
class AtsRef:
    ats: str  # "greenhouse" | "ashby" | "lever" | "workday" | "smartrecruiters" | "other"
    # Greenhouse board token / Ashby org / Lever site / SmartRecruiters company id /
    # Workday "<tenant>.wdN.myworkdayjobs.com/<site>"
    board: str | None = None
    job_id: str | None = None


def parse_ats_url(url: str, board_hint: str | None = None) -> AtsRef:
    """Work out which ATS a posting URL belongs to and pull out its identifiers.

    Handles company-hosted Greenhouse pages (e.g. ``stripe.com/jobs/search?gh_jid=123``),
    where the board token isn't in the URL: ``board_hint`` supplies it, otherwise we
    guess from the domain (``stripe.com`` -> ``stripe``).
    """
    u = urlparse(url.strip())
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    qs = parse_qs(u.query)

    if host.endswith("greenhouse.io"):
        if "for" in qs and "token" in qs:  # embed/job_app?for=<board>&token=<id>
            return AtsRef("greenhouse", qs["for"][0], qs["token"][0])
        if len(parts) >= 3 and parts[1] == "jobs":
            return AtsRef("greenhouse", parts[0], re.sub(r"\D", "", parts[2]) or None)
        if "gh_jid" in qs and parts:
            return AtsRef("greenhouse", board_hint or parts[0], qs["gh_jid"][0])
    if "gh_jid" in qs:
        guess = board_hint or _domain_stem(host)
        return AtsRef("greenhouse", guess, qs["gh_jid"][0])

    if host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return AtsRef("ashby", parts[0], parts[1])

    if host in ("jobs.lever.co", "jobs.eu.lever.co") and len(parts) >= 2:
        return AtsRef("lever", parts[0], parts[1])

    if host.endswith(".myworkdayjobs.com") or host.endswith(".myworkdaysite.com"):
        if host.endswith(".myworkdaysite.com") and parts[:1] == ["recruiting"]:
            # wd1.myworkdaysite.com/recruiting/<tenant>/<site>/job/...
            parts = parts[1:]
            if len(parts) >= 2:
                host = f"{parts[0]}.{host.split('.')[0]}.myworkdayjobs.com"
                parts = parts[1:]
        if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]):
            parts = parts[1:]  # locale, e.g. en-US
        if len(parts) >= 1:
            site = parts[0]
            job = "/".join(parts[2:]) if len(parts) >= 3 and parts[1] == "job" else None
            return AtsRef("workday", f"{host}/{site}", job)

    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and parts:
        job = re.match(r"\d+", parts[1]).group(0) if len(parts) >= 2 and re.match(r"\d+", parts[1]) else None
        return AtsRef("smartrecruiters", parts[0], job)

    return AtsRef("other")


# Job aggregators: fine for discovery, never proof that a role is live.
AGGREGATOR_HOSTS = re.compile(
    r"(^|\.)(linkedin\.com|indeed\.com|trueup\.io|wellfound\.com|angel\.co|welcometothejungle\.com|"
    r"otta\.com|builtin(sf)?\.com|glassdoor\.com|ziprecruiter\.com|simplyhired\.com|weloveproduct\.co|"
    r"monster\.com|dice\.com|levels\.fyi|google\.com)$", re.I)


def is_aggregator(url: str) -> bool:
    return bool(AGGREGATOR_HOSTS.search((urlparse(url.strip()).hostname or "").lower()))


def _domain_stem(host: str) -> str | None:
    bits = [b for b in host.split(".") if b not in ("www", "careers", "jobs")]
    return bits[0] if bits else None


@dataclass
class Board:
    """A company's public job board (see AtsRef.board for the format per ATS)."""

    name: str
    ats: str  # "greenhouse" | "ashby" | "lever" | "workday" | "smartrecruiters"
    board: str


@dataclass
class SweepHit:
    company: str
    title: str
    location: str | None
    workplace_type: str | None
    url: str
    first_published: str | None
    days_since_posted: int | None
    other_urls: list[str] = field(default_factory=list)  # same role posted for other locations


# Postings for these places lose to US ones when a role is posted once per location.
_NON_US = re.compile(r"canada|toronto|vancouver|\buk\b|united kingdom|london|ireland|emea|europe|"
                     r"india|bangalore|singapore|australia|mexico|brazil|germany|france|netherlands", re.I)


# ---------------------------------------------------------------------------
# Pay parsing
# ---------------------------------------------------------------------------

_MONEY = r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d+)?\s?[kK])"
PAY_RANGE_RE = re.compile(_MONEY + r"\s*(?:USD\s*)?(?:-|–|—|to)\s*(?:USD\s*)?" + _MONEY)
# "195,000 USD – 377,000 USD" (common on Workday postings)
_USD = r"(\d{2,3}(?:,\d{3})+(?:\.\d{2})?)\s*USD"
USD_RANGE_RE = re.compile(_USD + r"\s*(?:-|–|—|to)\s*" + _USD)


def _money_to_int(s: str) -> int:
    s = s.replace(",", "").replace(" ", "").lower()
    if s.endswith("k"):
        return int(float(s[:-1]) * 1000)
    return int(float(s))


def find_pay_ranges(text: str) -> list[tuple[int, int]]:
    """Return every ``$min - $max`` annual-looking range found in free text."""
    out = []
    for lo, hi in PAY_RANGE_RE.findall(text or "") + USD_RANGE_RE.findall(text or ""):
        a, b = _money_to_int(lo), _money_to_int(hi)
        if 30_000 <= a <= b <= 2_000_000:  # ignore hourly rates and junk
            out.append((a, b))
    return out


# ---------------------------------------------------------------------------
# Normalised result
# ---------------------------------------------------------------------------


@dataclass
class PostingCheck:
    url: str
    ats: str
    status: str  # "open" | "closed" | "unknown"
    board: str | None = None  # board token / org slug the API answered for
    title: str | None = None
    company: str | None = None
    location: str | None = None
    workplace_type: str | None = None
    first_published: str | None = None  # ISO date
    days_since_posted: int | None = None
    base_min: int | None = None
    base_max: int | None = None
    pay_source: str | None = None  # "ats_structured" | "description_text" | None
    apply_url: str | None = None
    description_excerpt: str | None = None
    # Verdicts computed against the profile thresholds
    within_freshness_window: bool | None = None
    passes_pay_floor: bool | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_html(s: str) -> str:
    s = html.unescape(html.unescape(s or ""))
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def _workday_posted_on(text: str | None, today: datetime) -> datetime | None:
    """Workday lists "Posted Today", "Posted Yesterday", "Posted 3 Days Ago", "Posted 30+ Days Ago"."""
    t = (text or "").lower()
    if "today" in t:
        return today
    if "yesterday" in t:
        return today - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*days?", t)
    return today - timedelta(days=int(m.group(1))) if m else None


def _iso_to_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):  # Lever: epoch millis
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _finish(
    check: PostingCheck,
    published: datetime | None,
    description: str,
    *,
    today: datetime,
    freshness_days: int,
    pay_floor: int,
    excerpt_chars: int,
) -> PostingCheck:
    if published:
        check.first_published = published.date().isoformat()
        check.days_since_posted = (today.date() - published.date()).days
        check.within_freshness_window = check.days_since_posted <= freshness_days
    else:
        check.notes.append("posting date not shown")

    if check.base_max is None:
        ranges = find_pay_ranges(description)
        if ranges:
            # The highest-topped range is usually the SF / tier-1 band.
            lo, hi = max(ranges, key=lambda r: r[1])
            check.base_min, check.base_max, check.pay_source = lo, hi, "description_text"
            if len(ranges) > 1:
                check.notes.append(
                    f"{len(ranges)} pay ranges in posting (location tiers?); "
                    "used the highest — confirm it applies to the Bay Area/remote-US"
                )
    if check.base_max is not None:
        check.passes_pay_floor = check.base_max >= pay_floor
    else:
        check.notes.append("no base pay range found on the posting")

    check.description_excerpt = description[:excerpt_chars] if description else None
    return check


# ---------------------------------------------------------------------------
# ATS fetchers
# ---------------------------------------------------------------------------


class WorkdayBlocked(httpx.HTTPError):
    """Workday won't answer from this network; the agent falls back to web_fetch."""


class AtsClient:
    def __init__(
        self,
        *,
        freshness_days: int,
        pay_floor: int,
        excerpt_chars: int = 6000,
        today: datetime | None = None,
        http: httpx.Client | None = None,
    ):
        self.freshness_days = freshness_days
        self.pay_floor = pay_floor
        self.excerpt_chars = excerpt_chars
        self.today = today or datetime.now(timezone.utc)
        self.http = http or httpx.Client(
            timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True
        )
        self._board_cache: dict[tuple[str, str], Any] = {}
        # Workday throttles bursts (429), especially from cloud IPs: one request at a
        # time across all Workday boards, spaced out, with retries.
        self._workday_lock = threading.Lock()
        self._workday_last = 0.0
        self.workday_spacing = 1.0
        self.retry_wait = 5.0
        # Workday refuses some networks outright (e.g. cloud CI runners). After one
        # refusal, skip Workday for the rest of the run instead of retrying every board.
        self.workday_blocked = False

    def _req(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """HTTP with retries on throttling (429), 5xx gateway errors and timeouts."""
        workday = ".myworkdayjobs.com" in url
        if workday and self.workday_blocked:
            raise WorkdayBlocked("Workday refused this network earlier in the run; skipped")
        for attempt in range(4):
            try:
                if workday:
                    with self._workday_lock:
                        wait = self._workday_last + self.workday_spacing - time.monotonic()
                        if wait > 0:
                            time.sleep(wait)
                        try:
                            r = self.http.request(method, url, **kw)
                        finally:
                            self._workday_last = time.monotonic()
                else:
                    r = self.http.request(method, url, **kw)
            except httpx.TimeoutException:
                if attempt == 3:
                    raise
                time.sleep(self.retry_wait * (attempt + 1))
                continue
            if r.status_code not in (429, 502, 503, 504) or attempt == 3:
                if workday and r.status_code == 429:
                    self.workday_blocked = True
                    raise WorkdayBlocked("Workday refused this network (429 Too Many Requests)")
                return r
            try:
                delay = min(float(r.headers.get("Retry-After", "")), 30.0)
            except ValueError:
                delay = self.retry_wait * 2 ** attempt
            time.sleep(delay)
        return r

    # -- public API ---------------------------------------------------------

    def verify(self, url: str, board_hint: str | None = None) -> PostingCheck:
        ref = parse_ats_url(url, board_hint)
        fetch = {"greenhouse": self._greenhouse, "ashby": self._ashby, "lever": self._lever,
                 "workday": self._workday, "smartrecruiters": self._smartrecruiters}.get(ref.ats)
        try:
            if fetch and ref.board and ref.job_id:
                check = fetch(url, ref)
                check.board = ref.board
                return check
        except WorkdayBlocked:
            return PostingCheck(url, ref.ats, "unknown", notes=[
                "Workday doesn't answer automated checks from this server. Open the posting "
                "with web_fetch, confirm it is live with an apply button, then call "
                "record_web_verification; read the posting date and pay from the page."])
        except httpx.HTTPError as e:
            return PostingCheck(url, ref.ats, "unknown", notes=[f"ATS API error: {e}"])
        return PostingCheck(
            url,
            ref.ats,
            "unknown",
            notes=[
                "Not a Greenhouse/Ashby/Lever/Workday/SmartRecruiters posting URL this tool "
                "can read (or board token unknown). Find the posting on the company's own "
                "careers site, open it with web_fetch and confirm it is live with an apply "
                "button; report it with verification='web_fetch'."
            ],
        )

    def verify_many(self, urls: list[str], workers: int = 12) -> list[PostingCheck]:
        """Verify several postings concurrently (plain HTTP, no Claude calls)."""
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(self.verify, urls))

    def list_pm_titles(self, url_or_board: str, ats: str | None = None) -> dict[str, Any]:
        """All product-management titles currently posted on a company's board."""
        if ats is None:
            ref = parse_ats_url(url_or_board)
        else:
            ref = AtsRef(ats, url_or_board)
        if not ref.board or ref.ats == "other":
            return {"error": "Give a Greenhouse/Ashby/Lever/Workday/SmartRecruiters posting URL, or ats + board token."}
        try:
            titles = [t for t in self._all_titles(ref) if PM_TITLE_RE.search(t)]
        except httpx.HTTPError as e:
            return {"error": f"ATS API error: {e}"}
        leveled = [t for t in titles if re.search(r"\b(senior|sr\.?|staff|principal|lead|group)\b", t, re.I)]
        return {
            "ats": ref.ats,
            "board": ref.board,
            "pm_titles": sorted(set(titles)),
            "uses_leveled_pm_titles": bool(leveled),
        }

    # -- Greenhouse ---------------------------------------------------------

    def _greenhouse(self, url: str, ref: AtsRef) -> PostingCheck:
        api = f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs/{ref.job_id}"
        r = self._req("GET", api, params={"pay_transparency": "true"})
        if r.status_code == 404:
            return PostingCheck(url, "greenhouse", "closed", notes=[
                f"Greenhouse returned 404 for board '{ref.board}' job {ref.job_id}: closed, "
                "or the board token is wrong (pass board_token if the company hosts it on its own domain)."
            ])
        r.raise_for_status()
        j = r.json()
        check = PostingCheck(
            url=url,
            ats="greenhouse",
            status="open",
            title=(j.get("title") or "").strip(),
            company=j.get("company_name"),
            location=(j.get("location") or {}).get("name"),
            apply_url=j.get("absolute_url"),
        )
        for pr in j.get("pay_input_ranges") or []:
            lo, hi = pr.get("min_cents"), pr.get("max_cents")
            if lo and hi and (check.base_max is None or hi / 100 > check.base_max):
                check.base_min, check.base_max = int(lo / 100), int(hi / 100)
                check.pay_source = "ats_structured"
        published = _iso_to_dt(j.get("first_published")) or _iso_to_dt(j.get("updated_at"))
        if not j.get("first_published"):
            check.notes.append("first_published missing; used updated_at")
        return _finish(check, published, _strip_html(j.get("content", "")), **self._kw())

    # -- Ashby --------------------------------------------------------------

    def _ashby(self, url: str, ref: AtsRef) -> PostingCheck:
        board = self._ashby_board(ref.board)
        job = next((x for x in board.get("jobs", []) if x.get("id") == ref.job_id), None)
        if job is None or job.get("isListed") is False:
            return PostingCheck(url, "ashby", "closed", notes=["Not listed on the Ashby job board."])
        check = PostingCheck(
            url=url,
            ats="ashby",
            status="open",
            title=job.get("title"),
            company=ref.board,
            location=job.get("location"),
            workplace_type=job.get("workplaceType") or ("Remote" if job.get("isRemote") else None),
            apply_url=job.get("applyUrl") or job.get("jobUrl"),
        )
        comp = job.get("compensation") or {}
        for c in comp.get("summaryComponents") or []:
            if c.get("compensationType") == "Salary" and c.get("maxValue") and "YEAR" in (c.get("interval") or ""):
                check.base_min, check.base_max = int(c.get("minValue") or 0) or None, int(c["maxValue"])
                check.pay_source = "ats_structured"
        if comp.get("compensationTierSummary"):
            check.notes.append(f"Ashby comp summary: {comp['compensationTierSummary']}")
        return _finish(check, _iso_to_dt(job.get("publishedAt")), job.get("descriptionPlain", ""), **self._kw())

    def _ashby_board(self, org: str) -> dict[str, Any]:
        key = ("ashby", org)
        if key not in self._board_cache:
            r = self._req("GET", 
                f"https://api.ashbyhq.com/posting-api/job-board/{org}",
                params={"includeCompensation": "true"},
            )
            r.raise_for_status()
            self._board_cache[key] = r.json()
        return self._board_cache[key]

    # -- Lever --------------------------------------------------------------

    def _lever(self, url: str, ref: AtsRef) -> PostingCheck:
        r = self._req("GET", f"https://api.lever.co/v0/postings/{ref.board}/{ref.job_id}", params={"mode": "json"})
        if r.status_code == 404:
            return PostingCheck(url, "lever", "closed", notes=["Lever returned 404: posting closed."])
        r.raise_for_status()
        j = r.json()
        cats = j.get("categories") or {}
        check = PostingCheck(
            url=url,
            ats="lever",
            status="open",
            title=j.get("text"),
            company=ref.board,
            location=cats.get("location"),
            workplace_type=j.get("workplaceType"),
            apply_url=j.get("applyUrl") or j.get("hostedUrl"),
        )
        sr = j.get("salaryRange") or {}
        if sr.get("max") and "year" in (sr.get("interval") or ""):
            check.base_min, check.base_max = int(sr.get("min") or 0) or None, int(sr["max"])
            check.pay_source = "ats_structured"
        desc = "\n".join(
            filter(None, [j.get("descriptionPlain"), j.get("additionalPlain")]
                   + [_strip_html(l.get("content", "")) for l in j.get("lists") or []])
        )
        return _finish(check, _iso_to_dt(j.get("createdAt")), desc, **self._kw())

    # -- Workday ------------------------------------------------------------

    @staticmethod
    def _workday_api(board: str) -> str:
        host, site = board.split("/", 1)
        return f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}"

    def _workday(self, url: str, ref: AtsRef) -> PostingCheck:
        r = self._req("GET", f"{self._workday_api(ref.board)}/job/{ref.job_id}", headers={"Accept": "application/json"})
        if r.status_code in (404, 410):
            return PostingCheck(url, "workday", "closed", notes=["Workday returned 404: posting closed."])
        r.raise_for_status()
        j = r.json().get("jobPostingInfo") or {}
        if not j or j.get("canApply") is False or j.get("posted") is False:
            return PostingCheck(url, "workday", "closed", notes=["Workday shows the posting as not accepting applications."])
        host = ref.board.split("/", 1)[0]
        check = PostingCheck(
            url=url, ats="workday", status="open", title=j.get("title"), company=host.split(".")[0],
            location=j.get("location"), workplace_type=j.get("remoteType"),
            apply_url=j.get("externalUrl") or url,
        )
        published = _iso_to_dt(j.get("startDate")) or _workday_posted_on(j.get("postedOn"), self.today)
        if published and published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        return _finish(check, published, _strip_html(j.get("jobDescription", "")), **self._kw())

    def _workday_jobs(self, board: str, search: str = "product manager", max_pages: int = 10,
                      max_age_days: int | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        host = board.split("/", 1)[0]
        site = board.split("/", 1)[1]
        for page in range(max_pages):  # Workday caps a page at 20 postings
            r = self._req("POST", f"{self._workday_api(board)}/jobs",
                               json={"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": search},
                               headers={"Accept": "application/json"})
            r.raise_for_status()
            posts = r.json().get("jobPostings") or []
            for j in posts:
                loc = j.get("locationsText")
                if re.fullmatch(r"\d+ Locations", loc or ""):
                    # The posting path starts with its primary location: /job/San-Jose-California-US/...
                    m = re.match(r"/job/([^/]+)/", j.get("externalPath") or "")
                    loc = f"{m.group(1).replace('-', ' ')} (+ more locations)" if m else None
                out.append({
                    "title": j.get("title") or "",
                    "location": loc,
                    "workplace_type": j.get("remoteType"),
                    "url": f"https://{host}/{site}{j.get('externalPath', '')}",
                    "published": _workday_posted_on(j.get("postedOn"), self.today),
                })
            if len(posts) < 20:
                break
            # Most boards list newest first: once a whole page is past the window, stop.
            ages = [(self.today - x["published"]).days for x in out[-len(posts):] if x["published"]]
            if max_age_days is not None and ages and len(ages) == len(posts) and min(ages) > max_age_days:
                break
        return out

    # -- SmartRecruiters ------------------------------------------------------

    def _smartrecruiters(self, url: str, ref: AtsRef) -> PostingCheck:
        r = self._req("GET", f"https://api.smartrecruiters.com/v1/companies/{ref.board}/postings/{ref.job_id}")
        if r.status_code in (404, 410):
            return PostingCheck(url, "smartrecruiters", "closed", notes=["SmartRecruiters returned 404: posting closed."])
        r.raise_for_status()
        j = r.json()
        if j.get("active") is False:
            return PostingCheck(url, "smartrecruiters", "closed", notes=["SmartRecruiters marks the posting inactive."])
        loc = j.get("location") or {}
        check = PostingCheck(
            url=url, ats="smartrecruiters", status="open", title=j.get("name"),
            company=(j.get("company") or {}).get("name") or ref.board,
            location=loc.get("fullLocation") or ", ".join(filter(None, [loc.get("city"), loc.get("region"), loc.get("country")])),
            workplace_type="Remote" if loc.get("remote") else ("Hybrid" if loc.get("hybrid") else None),
            apply_url=j.get("applyUrl") or j.get("postingUrl"),
        )
        comp = j.get("compensation") or {}
        if comp.get("max") and "year" in str(comp.get("period", "year")).lower():
            check.base_min, check.base_max = int(comp.get("min") or 0) or None, int(comp["max"])
            check.pay_source = "ats_structured"
        sections = ((j.get("jobAd") or {}).get("sections") or {})
        desc = "\n".join(_strip_html((sections.get(k) or {}).get("text", ""))
                         for k in ("jobDescription", "qualifications", "additionalInformation"))
        return _finish(check, _iso_to_dt(j.get("releasedDate")), desc, **self._kw())

    def _smartrecruiters_jobs(self, company: str, max_pages: int = 10) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(max_pages):
            r = self._req("GET", f"https://api.smartrecruiters.com/v1/companies/{company}/postings",
                              params={"limit": 100, "offset": page * 100})
            r.raise_for_status()
            data = r.json()
            for j in data.get("content") or []:
                loc = j.get("location") or {}
                out.append({
                    "title": j.get("name") or "",
                    "location": loc.get("fullLocation") or ", ".join(filter(None, [loc.get("city"), loc.get("region"), loc.get("country")])),
                    "workplace_type": "Remote" if loc.get("remote") else ("Hybrid" if loc.get("hybrid") else None),
                    "url": f"https://jobs.smartrecruiters.com/{company}/{j.get('id')}",
                    "published": _iso_to_dt(j.get("releasedDate")),
                })
            if (page + 1) * 100 >= (data.get("totalFound") or 0):
                break
        return out

    # -- board sweep ---------------------------------------------------------

    def sweep(
        self,
        boards: list[Board],
        *,
        title_include: str,
        title_exclude: str = "",
        location_include: str = "",
        max_age_days: int | None = None,
        workers: int = 12,
    ) -> tuple[list[SweepHit], list[str]]:
        """Pull every posting from each board and keep fresh ones whose title (and
        optionally location) match. One request per board; no Claude calls."""
        inc = re.compile(title_include, re.I)
        exc = re.compile(title_exclude, re.I) if title_exclude else None
        loc = re.compile(location_include, re.I) if location_include else None
        hits: list[SweepHit] = []
        errors: list[str] = []

        def one(b: Board) -> list[SweepHit]:
            out = []
            for j in self._board_jobs(AtsRef(b.ats, b.board), max_age_days or self.freshness_days):
                if not inc.search(j["title"]) or (exc and exc.search(j["title"])):
                    continue
                # Location and workplace type are matched separately, so an anchored pattern
                # like ^United States$ still works. No location at all: keep it, the agent checks.
                fields = [f for f in (j["location"], j["workplace_type"]) if f]
                if loc and fields and not any(loc.search(f) for f in fields):
                    continue
                pub = j["published"]
                days = (self.today.date() - pub.date()).days if pub else None
                if days is not None and days > (max_age_days or self.freshness_days):
                    continue
                out.append(SweepHit(
                    company=b.name, title=j["title"].strip(), location=j["location"],
                    workplace_type=j["workplace_type"], url=j["url"],
                    first_published=pub.date().isoformat() if pub else None,
                    days_since_posted=days,
                ))
            return out

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(one, b): b for b in boards}
            for f in as_completed(futures):
                b = futures[f]
                try:
                    hits.extend(f.result())
                except Exception as e:  # one bad board shouldn't sink the sweep
                    errors.append(f"{b.name} ({b.ats}/{b.board}): {e}")
        # Many companies post one role per city; merge them into one candidate.
        merged: dict[tuple[str, str], SweepHit] = {}
        for h in hits:
            key = (h.company.lower(), h.title.lower())
            if key not in merged:
                merged[key] = h
                continue
            m = merged[key]
            # Keep the US posting as the main link: pay ranges differ by country.
            if _NON_US.search(m.location or "") and not _NON_US.search(h.location or ""):
                m.other_urls.append(m.url)
                m.url = h.url
            else:
                m.other_urls.append(h.url)
            if h.location and h.location not in (m.location or ""):
                m.location = f"{m.location}; {h.location}"
        out = sorted(merged.values(), key=lambda h: (h.days_since_posted is None, h.days_since_posted or 0))
        return out, errors

    # -- helpers ------------------------------------------------------------

    def _board_jobs(self, ref: AtsRef, max_age_days: int | None = None) -> list[dict[str, Any]]:
        """Every posting on a board, normalised to title/location/url/published."""
        if ref.ats == "greenhouse":
            r = self._req("GET", f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs")
            r.raise_for_status()
            return [{
                "title": j.get("title") or "",
                "location": (j.get("location") or {}).get("name"),
                "workplace_type": None,
                # Canonical hosted URL: parseable by verify_posting for every board.
                "url": (f"https://job-boards.greenhouse.io/{ref.board}/jobs/{j['id']}"
                        if j.get("id") else j.get("absolute_url") or ""),
                "published": _iso_to_dt(j.get("first_published")) or _iso_to_dt(j.get("updated_at")),
            } for j in r.json().get("jobs", [])]
        if ref.ats == "ashby":
            return [{
                "title": j.get("title") or "",
                "location": j.get("location"),
                "workplace_type": j.get("workplaceType") or ("Remote" if j.get("isRemote") else None),
                "url": j.get("jobUrl") or f"https://jobs.ashbyhq.com/{ref.board}/{j.get('id')}",
                "published": _iso_to_dt(j.get("publishedAt")),
            } for j in self._ashby_board(ref.board).get("jobs", []) if j.get("isListed", True)]
        if ref.ats == "lever":
            r = self._req("GET", f"https://api.lever.co/v0/postings/{ref.board}", params={"mode": "json"})
            r.raise_for_status()
            return [{
                "title": j.get("text") or "",
                "location": (j.get("categories") or {}).get("location"),
                "workplace_type": j.get("workplaceType"),
                "url": j.get("hostedUrl"),
                "published": _iso_to_dt(j.get("createdAt")),
            } for j in r.json()]
        if ref.ats == "workday":
            return self._workday_jobs(ref.board, max_age_days=max_age_days)
        if ref.ats == "smartrecruiters":
            return self._smartrecruiters_jobs(ref.board)
        return []

    def _all_titles(self, ref: AtsRef) -> list[str]:
        return [j["title"] for j in self._board_jobs(ref)]

    def _kw(self) -> dict[str, Any]:
        return dict(
            today=self.today,
            freshness_days=self.freshness_days,
            pay_floor=self.pay_floor,
            excerpt_chars=self.excerpt_chars,
        )
