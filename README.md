# Job Scout Agent

An AI agent that finds **2-3 fresh, live, well-matched job openings** for you every
morning and emails you a ranked shortlist. It's built on Claude (web search + web fetch),
and checks postings directly against public applicant-tracking-system (ATS) APIs.

It started as a scheduled prompt for a Staff Product Manager search in the SF Bay Area.
This repo is the same idea, rebuilt as a standalone agent anyone can fork and point at
their own search.

```
#1. Staff Product Manager, Payments — Acme · 91/100 · Apply
- Mission: Acme helps small businesses get paid.
- Problem space: Owns checkout conversion and failed-payment recovery across web and mobile.
- Location / model: San Francisco, hybrid 2 days
- Base: $226K–$283K
- Posted: 2026-11-21
- Why it fits: Led a failed-payment recovery 0→1 launch, which maps directly onto the dunning roadmap.
- Gaps: none significant
- Network: connections · alumni
- Link: https://job-boards.greenhouse.io/acme/jobs/1234567
```

## Why an agent, and what's deterministic

Job search is a mix of fuzzy and exact work. The fuzzy part (finding roles across a
dozen boards, judging seniority and domain fit, scoring against a resume) is where an LLM
earns its keep. The exact part (is the posting still open, when was it *first* published,
what's the posted base range) shouldn't be left to model judgment, so it's done in code:

| Step | Who does it |
|---|---|
| **Sweep target companies' job boards for postings from the last N days** | Code: Greenhouse / Ashby / Lever / Workday / SmartRecruiters public APIs, before Claude starts |
| Discover more roles across Greenhouse, Ashby, Lever, Workday, SmartRecruiters, TrueUp, LinkedIn, Indeed, Wellfound, Welcome to the Jungle... | Claude via the `web_search` server tool |
| Read careers pages, company mission, LinkedIn slug | Claude via `web_fetch` |
| **Live? First published? Base range?** | `verify_posting` → Greenhouse / Ashby / Lever / Workday / SmartRecruiters public APIs |
| **Is the company at an allowed stage?** (e.g. no seed or Series A) | Claude looks up the funding stage and cites it; the validator rejects stages your profile doesn't allow, or an unknown stage |
| **Is it on the company's own site?** | Validator: aggregator links (LinkedIn, Indeed, TrueUp, Built In...) are never accepted as proof a role is live |
| Does the company level its PMs? | `list_company_pm_titles` → same APIs |
| Score and write up each pick | Claude, against the rubric in your profile |
| **Reject picks that weren't verified open, are stale, underpaid, or already sent** | `submit_report` validator, which sends errors back to Claude to fix |
| **Reject reports from runs that skipped searching** (too few searches, a title family or required source missing) | Same validator, checked against the searches that actually ran |
| **Never re-suggest roles you've applied to** | Code: reads application emails from Gmail (read-only IMAP); Claude Haiku extracts company + title |
| Render, email, open issue, remember what was sent | Plain Python |

### Why a board sweep, not just search

Search engines are slow to index new job postings and don't sort by date, so a
search-only agent mostly finds roles that are weeks old. In the first live test, 47
searches turned up nothing posted inside a 21-day window, while sweeping ~100 company
boards directly found 50+ fresh PM postings in a few seconds, at no search cost.

So each run starts by pulling every posting from your `target_boards` and handing the
fresh, title- and location-matching ones to the agent as leads. Search still runs for
companies you haven't listed, and every board behind a role the agent verifies is
remembered in `boards.json`, so the sweep grows on its own.

Good sweep leads also tempt the agent to stop searching early (in testing it ran 9
of the 16 searches its profile requires). So search coverage is checked in code too:
a minimum number of searches, at least 3 per title family, and every required source.

So the "live-posting rule" isn't just in the prompt: a report that includes a role whose
ATS page wasn't confirmed open *in this run* gets bounced back to the agent.

```
job_scout/
  agent.py    tool-runner loop, custom tools, report validation
  ats.py      Greenhouse / Ashby / Lever / Workday / SmartRecruiters clients, pay & date normalisation
  prompts.py  system prompt (stable → prompt-cached) + per-run kickoff
  schema.py   the structured report (pydantic)
  ledger.py   "already sent" memory, matched on company + title
  applied.py  roles you've applied to; title matching
  gmail.py    read-only IMAP search + Haiku extraction of application emails
  boards.py   target boards + boards learned from verified roles
  render.py   Markdown + HTML email
  deliver.py  SMTP email, GitHub issue
  cli.py      job-scout run / job-scout verify
```

### Only roles worth applying to

The goal is a shortlist you'd actually apply to, so two rules sit on top of the scoring:

- **A score bar** (`min_pick_score`, e.g. 80). Lower-scoring roles that pass the hard
  filters are listed under "Also seen", never padded into the picks. An empty shortlist
  is a valid result.
- **Roles you've applied to never come back.** With `applications.gmail: true`, each run
  reads application emails ("Thanks for applying…", status updates, rejections) from your
  Gmail through IMAP, read-only (nothing is marked read or moved), and Claude Haiku
  extracts the company and title. Those roles are dropped for good, even when reposted
  under a new job ID. Other roles at the same company still show, flagged "You applied to
  … here". Record anything else with `job-scout mark-applied`.
- **Near misses get their own section.** A role that passes every filter except one and
  misses it narrowly (base range within 5% under the floor, or posted up to 7 days past
  the window) is listed under "Near misses" with exactly how much it missed by. It never
  joins the shortlist, and code checks that it really misses only that one filter.

### After you land the job: passive mode

A job search shouldn't need a full restart the next time. Set `mode: passive` and the
scout keeps running, with a higher bar: by default only roles scoring 88+, at most two,
checked on Mondays (other days exit before any Claude call), and no email at all when
nothing clears the bar. Optionally raise `pay_floor_usd` to beat your new offer. Your
applied-roles list and memory of what was sent carry over.

### How it improved

Every change is logged in [CHANGELOG.md](CHANGELOG.md) with the problem a real run
exposed, what changed, and what the next run measured. The short version: from 0
qualifying roles on the first live run to a verified shortlist in about a day, by moving
each fragile rule out of the prompt and into code.

## Quick start (local)

```bash
pip install -e ".[dev]"
export ANTHROPIC_API_KEY=...
cp profiles/example.yaml my-profile.local.yaml   # *.local.yaml is git-ignored; edit it
job-scout run --profile my-profile.local.yaml --ledger seen.json --dry-run
```

`--dry-run` prints the report and writes `reports/<date>.md` plus a run log, without
emailing or updating the ledger.

See what the board sweep finds today, without calling Claude:

```bash
job-scout sweep --profile my-profile.local.yaml
```

Record a role you applied to outside email:

```bash
job-scout mark-applied --applied applied.json "Acme" "Staff Product Manager, Growth"
```

Check a single posting without calling Claude:

```bash
job-scout verify https://job-boards.greenhouse.io/acme/jobs/1234567
```

## Your profile

Everything personal lives in one YAML file (see [`profiles/example.yaml`](profiles/example.yaml)):

- `candidate`: background, resume evidence to match against, known gaps, alumni keyword.
- `search`: pay floor, freshness window, repeat window, required sources and how to
  query each one, title families to cover, and `target_boards` for the sweep.
  **The numbers are enforced in code.**
- `policy`: hard filters, fit ranking, scoring rubric and watch-outs, in Markdown. This
  is the agent's judgment guide.
- `agent`: model, effort, tool-use caps.

### Keep your profile private

Your profile is effectively your resume plus your salary floor, and the ledger is your
job-search history. Don't commit them to a public repo. The recommended setup is a
**private "data" repo** that holds `profile.yaml`, `seen.json` and the workflow. It installs
this package from GitHub on each run.

## Deploy: weekday email via GitHub Actions

1. Create a **private** repo, e.g. `job-scout-data`.
2. Add `profile.yaml` (your filled-in profile) at its root.
3. Copy [`deploy/scout.yml`](deploy/scout.yml) to `.github/workflows/scout.yml` there,
   (if you forked this repo, change `linekouecheu-max` to your account).
4. Add repository secrets (Settings → Secrets and variables → Actions):
   - `ANTHROPIC_API_KEY`
   - `SMTP_USER`: your Gmail address
   - `SMTP_PASSWORD`: a Gmail [app password](https://myaccount.google.com/apppasswords) (needs 2-Step Verification)
   - `EMAIL_TO`: where to send the report
5. Run it once by hand: Actions → Job scout → Run workflow (tick *dry run* first).

Each run emails the report, opens an issue in the private repo (handy as a searchable
history), and commits the updated `seen.json`, any newly learned boards in `boards.json`,
the list of roles you've applied to in `applied.json`, and a JSON run log to `reports/`.
If you apply from a different Gmail account than the one that sends reports, add
`IMAP_USER` / `IMAP_PASSWORD` secrets for it (an app password, like `SMTP_PASSWORD`).
`GITHUB_TOKEN` is provided by Actions, so no personal access token is needed.

Other SMTP providers work too: set `SMTP_HOST` / `SMTP_PORT` in the workflow.

## Cost and tuning

- Default model: `claude-sonnet-5-5` at `effort: medium`. A run is roughly 20-45
  searches and 10-30 page fetches. Watch the `usage` line in the logs and the Anthropic
  Console for your real per-run cost.
- The system prompt is stable across runs and turns, so it's prompt-cached.
- Caps: `web_search_max_uses`, `web_fetch_max_uses`, `max_iterations` in the profile.
- Refusal fallback: requests opt into the API's server-side fallback
  (`fallbacks: "default"`), so a rare false-positive safety decline is retried on a
  fallback model instead of ending the run.

## Limits

- LinkedIn and Glassdoor block automated page loads; they're used through search
  snippets for discovery only. A role still has to be found and verified on the
  company's own site to be reported.
- Custom careers pages (not on one of the five supported ATSes) aren't covered by
  `verify_posting`. The agent opens them with `web_fetch` and records what it saw
  (`verification: web_fetch`).
- Workday lists posting dates as "Posted N Days Ago" in its search results; the exact
  date comes from each posting's detail page when it's verified.
- Workday refuses requests from some cloud servers, including GitHub Actions runners.
  When that happens the scout skips its Workday boards for the run and finds Workday roles
  through `site:myworkdayjobs.com` searches, confirming each on the company's page with
  `web_fetch`. Run it from your own machine to have Workday boards read directly.
- Network counts (your LinkedIn connections and alumni at each company) need your
  signed-in LinkedIn, so the report gives one-click links instead of numbers.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests cover URL parsing, pay and date normalisation for each ATS (with mocked HTTP),
report validation, the ledger and rendering. They make no API calls.

## License

MIT
