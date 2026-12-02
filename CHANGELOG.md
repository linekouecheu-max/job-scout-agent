# Improvement log

How this agent got better, one change at a time. Each entry records the problem that
prompted it (usually something a real run showed), what changed, and what the next run
measured. Newest first. Version numbers follow `pyproject.toml`.

## At a glance

| Date | Version | Change | Why | Result |
|---|---|---|---|---|
| Dec 1 | 0.7.0 | Company stage filter: each role names its stage with a source; disallowed or unknown stages are rejected | Seed and Series A startups aren't the target; stage was never checked | Enforced in code for picks, also-seen and near misses; shown on each pick |
| Dec 1 | 0.6.1–0.6.2 | Retries for throttled boards; Workday falls back to search + company page when it refuses the server | The first dry run on GitHub got "429 Too Many Requests" from all 11 Workday boards | A blocked Workday costs one board's retries, not minutes; the agent is told which boards to cover by search |
| Dec 1 | 0.6.0 | Workday and SmartRecruiters boards; Lever, Workday and SmartRecruiters required in search; aggregator links rejected | Large companies hire through Workday and SmartRecruiters, which the agent couldn't read; aggregator links could stand in for the company site | 13 new company boards added 32 fresh Bay Area / remote postings to the sweep (87 in all), 0 board errors |
| Dec 1 | 0.5.1 | Quiet runs: send nothing when no role clears the bar | Twice-a-day trial would mean two "nothing today" emails | Silent runs also leave the "sent" record alone, so no role is hidden |
| Dec 1 | 0.5.0 | Passive mode for after you land a job | Keep watching without staying in search mode | 88+ bar, weekly, silent when empty; off days cost $0 |
| Dec 1 | 0.4.1 | Near misses found by code, not the prompt | 0.4.0's near-miss section came back empty | 12 candidates found; all handled (1 listed, 11 dismissed with reasons) |
| Nov 30 | 0.4.0 | "Near misses" section | A strong role $500 under the pay floor vanished silently | Prompt-only: the agent skipped it (fixed in 0.4.1) |
| Nov 30 | 0.3.0 | Never re-suggest applied roles (Gmail); 80+ score bar | Roles you'd already applied to could return after 21 days; weak picks padded the list | Past applications picked up from the mailbox on the first run; shortlist cut to roles worth applying to |
| Nov 28 | 0.2.1 | Enforce search coverage in code; count only distinct queries | With good sweep leads, the agent ran 9 of 16 required searches | 23 distinct searches, all title families and sources covered on the first try |
| Nov 28 | 0.2.0 | Board sweep of ~100 company job boards | Search alone found 0 roles inside the 21-day window | 0 → 8 roles passing the filters; cost per run $0.75 → $0.30 |
| Nov 27 | — | CI on GitHub Actions | Tests should run on every change | Tests pass on Python 3.10 and 3.12 |
| Nov 25 | 0.1.0 | First version | Rebuild a scheduled prompt as a standalone, verifiable agent | 26 tests, all passing; offline checks only, no live search yet |

## Run results over time

What each dry or live run measured. "Passed" is the number of roles that cleared every
hard filter; cost is estimated from token and search counts.

| Run | Version | Searches | Roles passed | Shortlist | Cost |
|---|---|---|---|---|---|
| Nov 28, dry run 1 | 0.1.0 | 47 | 0 | none | ~$0.75 |
| Nov 28, dry run 2 | 0.2.0 | 8 | 8 | 3 picks | ~$0.30 |
| Nov 28, dry run 3 | 0.2.1 | 36 (23 distinct) | 7 | 3 picks, top score 88 | ~$0.60 |
| Nov 30, first live email | 0.2.1 | — | — | 3 picks | — |
| Nov 30, dry run | 0.3.0 | 34 | 4 | 1 pick (80+ bar) | ~$0.65 |
| Nov 30, dry run | 0.4.0 | 30 | 5 | 1 pick, 0 near misses (bug) | ~$0.65 |
| Dec 1, dry run | 0.4.1 | 35 | 6 | 1 pick, 1 near miss, 11 dismissed | ~$0.65 |
| Dec 1, live 8am run | 0.4.1 | 34 | 6 | 1 pick, 1 near miss | ~$0.65 |
| Dec 1, dry run | 0.6.0 | 21 (all 10 sources) | 4 | 0 picks at 80+, 1 near miss; 11 Workday boards refused (429) | ~$0.65 |

---

## 0.7.0 — Dec 1: company stage filter

**Problem.** The target is growth-stage, late-stage, established private or public
companies, not seed or Series A startups. Nothing checked a company's stage, and
learned boards can bring in very early companies.

**Change.**
- Every pick, also-seen role and near miss carries `company_stage` (seed, series_a,
  series_b, series_c_plus, late_stage, private_established, public, unknown). Picks also
  carry `stage_evidence`, a short source such as "Series D, $300M (2025)" or "NYSE: XYZ".
- `allowed_company_stages` in the profile lists the stages allowed. The report validator
  rejects any other stage, and an unknown one: the agent has to look it up or drop the role.
- The system prompt adds the rule to the hard filters, and each pick in the email shows
  the stage and its source.

**Result.** 69 tests. No live run yet.

## 0.6.1–0.6.2 — Dec 1: when a job board refuses the server

**Problem.** The first dry run with 0.6.0 ran on GitHub Actions, and every Workday board
answered "429 Too Many Requests". The same requests worked from a laptop, and spacing
and retries didn't help, so Workday appears to refuse cloud servers outright.
SmartRecruiters and the other boards were fine.

**Change.**
- Throttled (429), gateway (5xx) and timed-out requests are retried with backoff,
  honouring `Retry-After`. That fixes one-off failures like a Lever timeout in the same run.
- Workday requests run one at a time, 1s apart, and paging stops once a page is past the
  freshness window.
- If Workday still refuses, the rest of Workday is skipped for that run, and the agent is
  told which boards to cover by search instead. A Workday posting is then confirmed by
  opening it on the company's site with `web_fetch` (`verify_posting` says so).
- The scout does not disguise itself to get past a block.

**Result.** 68 tests. Locally, Workday is still read directly (88 postings, 0 errors).
On GitHub a blocked Workday costs about 35 seconds instead of retrying all 11 boards.

## 0.6.0 — Dec 1: Workday, SmartRecruiters, and always the company's site

**Problem.** The agent could only read Greenhouse, Ashby and Lever. Many large companies
hire through Workday (`*.myworkdayjobs.com`) or SmartRecruiters
(`jobs.smartrecruiters.com`), so their roles were only found if search happened to
surface them, and were then checked by reading the page. Nothing in code stopped a
LinkedIn or TrueUp link from being recorded as the "verified" posting.

**Change.**
- `verify_posting`, `list_company_pm_titles` and the board sweep read Workday and
  SmartRecruiters' public job APIs: open or closed, posting date, location, remote flag,
  and pay from the description.
- Lever, Workday and SmartRecruiters are required search sources (`site:jobs.lever.co`,
  `site:myworkdayjobs.com`, `site:jobs.smartrecruiters.com`).
- **Always the company's site:** picks, also-seen roles and near misses with an
  aggregator link (LinkedIn, Indeed, TrueUp, Wellfound, Built In, Glassdoor, ...) are
  rejected, and `record_web_verification` refuses aggregator pages.
- Pay parsing reads two more formats: `$143,500.00 - $212,850.00` and
  `195,000 USD – 377,000 USD`.
- **Bugs found on the first live sweep:**
  - Workday shows multi-city roles as "3 Locations". The sweep now uses the primary
    location in the posting link.
  - A location pattern anchored on "United States" failed when the workplace type was
    appended to it. Location and workplace type are now matched separately.

**Result.** On the same day, 13 Workday and SmartRecruiters boards added 32 fresh Bay
Area or remote postings to the sweep, for 87 in all, with no board errors. The sweep's
candidate cap was raised from 60 to 100 so none get cut. 66 tests.

## 0.5.1 — Dec 1: quiet runs

**Problem.** A one-week trial of a second (noon) daily run meant two "no new roles today"
emails on quiet days.

**Change.**
- `--quiet-when-empty`: if no role clears the bar, send no email and open no issue. The
  report is still saved.
- A run that sends nothing no longer marks its roles as sent. Otherwise its "also seen" and
  near-miss roles would be hidden from the next email. The same fix applies to passive mode.
- A second run on the same day saves its report with a time suffix instead of overwriting.

**Result.** A test checks that a quiet run sends nothing and records nothing. 58 tests.

## 0.5.0 — Dec 1: passive mode

**Problem.** After you accept an offer, a job search shouldn't need a full restart the
next time. But daily emails at a "worth applying" bar are too much once you're happily
employed.

**Change.** `mode: passive` in the profile applies:
- a higher bar (88+ by default, at most 2 picks);
- runs only on chosen weekdays (default Monday), and other days exit before any Claude call;
- no near misses, and no email at all when nothing clears the bar;
- an optional higher pay floor, to beat the new offer.

The applied-roles list and the "sent" record carry over.

**Result.** Off days cost nothing. 57 tests.

## 0.4.1 — Dec 1: near misses found by code

**Problem.** 0.4.0's first run returned an empty near-miss section. The agent saw a role
$500 under the floor but only mentioned it in the summary, because a prompt instruction
is a request, not a rule.

**Change.**
- Every board-sweep posting's pay and posting date is checked up front with plain HTTP
  calls (free) and shown to the agent.
- Code lists the near-miss candidates. A report is rejected until each one is either
  listed as a near miss or dismissed with the other filter it fails ("NYC only", "PM II
  level").
- **Bug found:** when a company posts one role per country, the sweep kept only one link
  (Canada instead of the US) and judged the wrong pay range. It now keeps every link and
  prefers the US posting.

**Result.** 12 candidates found by code; the agent listed 1 and dismissed 11, each with a
reason. The role from the original problem was caught, then correctly excluded because
Gmail showed it had been applied to.

## 0.4.0 — Nov 30: near misses

**Problem.** A strong Senior PM role topped out at $199,500 against a $200,000 floor. It
was dropped without a trace.

**Change.** A "Near misses" section for roles that pass every filter except one and miss
it narrowly: pay within 5% of the floor, or posted up to 7 days past the window. They're
never on the shortlist, and code checks that each one misses only that one filter. The
sweep looks back the extra days.

**Result.** The section was empty on the first run (see 0.4.1).

## 0.3.0 — Nov 30: only roles worth applying to

**Problem.** The goal shifted from "find roles" to "a shortlist I'd actually apply to".
Two gaps showed up:
- Roles you'd applied to could come back once the 21-day repeat window passed.
- "Worth a shot" roles in the 70s padded the list.

**Change.**
- `applied.json`: roles you've applied to are excluded for good, matched on company +
  title so reposts are caught. Other roles at the same company are still shown, flagged
  "You applied to … here".
- Gmail: each run searches application emails read-only over IMAP, and Claude Haiku
  extracts the company and title. A mailbox failure is reported but never stops a run.
- `min_pick_score: 80`. If nothing qualifies, the email says so instead of padding.
- `job-scout mark-applied` for manual entries.
- **Bug found by new tests:** "Staff PM, Growth" was matching "Staff PM, Growth
  (Corporate Site)", two different roles. Title matching now allows at most one extra word.

**Result.** The first run picked up past application confirmations from the mailbox. The
shortlist went from 3 picks to 1 that cleared 80. 47 tests.

## 0.2.1 — Nov 28: enforce search coverage

**Problem.** With good leads from the sweep, the agent ran 9 of the 16 searches the
profile requires, and skipped two of the three title families and several required
sources.

**Change.** A report is rejected until the run has made the minimum number of searches,
at least 3 per title family, and at least one on every required source. Each query
counts only toward its most specific title family. A follow-up change counts only
distinct queries, after a run repeated 14 of its 36 searches.

**Result.** The next run met every rule on its first try: 23 distinct searches. It found
the best match so far (88, Apply).

## 0.2.0 — Nov 28: board sweep

**Problem.** The first live dry run made 47 searches and found **zero** roles posted in the
last 21 days. Search engines index new postings late and don't sort by date.

**Change.**
- Each run pulls every posting from ~100 target companies' public job boards (Greenhouse,
  Ashby, Lever), one request per company, and gives the agent the fresh PM roles as
  leads.
- Boards behind any role the agent verifies are remembered in `boards.json`, so the
  sweep grows on its own.
- The profile's `title_families` list names the role titles every run must search.
- A `job-scout sweep` command; repeated queries in the run log fixed.

**Result.** 0 → 8 roles passing the filters, and cost per run fell from about $0.75 to $0.30.

## Nov 27: CI

GitHub Actions runs the tests on every push, on Python 3.10 and 3.12.

## 0.1.0 — Nov 25: first version

Rebuilt a scheduled Claude prompt as a standalone agent:
- **Claude** (Sonnet 5.5) with web search and web fetch, for discovery and judgment.
- **ATS tools** that read Greenhouse, Ashby and Lever's public APIs for open status,
  original publish date and posted pay. The live-posting rule, freshness window and pay
  floor are checked in code, not by the model.
- **A report validator** that bounces back any pick not verified live in that run.
- **A "sent" ledger** matched on company + title, so reposts don't repeat.
- **Email and GitHub issue delivery**, running weekdays on GitHub Actions. Personal
  profile and history live in a private repo.

**Bug found before the first run:** non-streaming requests at 32K max tokens are refused
by the SDK; per-turn max tokens is now 16K.

26 tests, no live search yet.
