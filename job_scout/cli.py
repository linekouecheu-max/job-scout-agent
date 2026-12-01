"""Command line: ``job-scout run`` and ``job-scout verify <url>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from .config import load_profile


def _run(args: argparse.Namespace) -> int:
    from . import deliver, render
    import os

    from .agent import Scout
    from .applied import AppliedStore
    from .boards import BoardStore
    from .ledger import Ledger

    profile = load_profile(args.profile).effective()
    if args.model:
        profile.agent.model = args.model
    today = date.fromisoformat(args.date) if args.date else date.today()
    if not profile.runs_on(today) and not args.force:
        logging.info("Passive mode: %s isn't a run day (%s); nothing to do.",
                     today.strftime("%a"), ", ".join(profile.passive.run_days))
        return 0
    ledger = Ledger(Path(args.ledger) if args.ledger else None)
    boards = BoardStore(Path(args.boards) if args.boards else None)
    applied = AppliedStore(Path(args.applied) if args.applied else None)
    run_notes: list[str] = []

    if profile.applications.gmail and not args.no_gmail:
        # Never let a mailbox problem stop the scout: report it and carry on.
        try:
            import anthropic

            from .gmail import sync_from_gmail

            new = sync_from_gmail(
                applied, anthropic.Anthropic(),
                user=os.environ.get("IMAP_USER") or os.environ["SMTP_USER"],
                password=os.environ.get("IMAP_PASSWORD") or os.environ["SMTP_PASSWORD"],
                model=profile.applications.extractor_model,
                lookback_days=profile.applications.lookback_days, today=today,
            )
            applied.save()
            if new:
                run_notes.append("New applications found in Gmail: " + "; ".join(
                    f"{a.company} — {a.title or 'title not in email'}" for a in new) + ".")
            logging.info("Gmail: %d new applications, %d on record", len(new), len(applied.apps))
        except Exception as e:  # noqa: BLE001
            logging.warning("Gmail check failed: %s", e)
            run_notes.append(f"Gmail check failed ({type(e).__name__}); used the {len(applied.apps)} "
                             "applications already on record.")
    if applied.apps:
        run_notes.append(f"Excluding {sum(1 for a in applied.apps if a.title)} roles you've applied to.")

    result = Scout(profile, ledger, today=today, boards=boards, applied=applied).run()
    logging.info("usage: %s", json.dumps(result.usage))
    # Boards are learned even on dry runs and failed runs: they only widen future sweeps.
    boards.save()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    # A second run on the same day (e.g. a noon run) gets a UTC time suffix instead of overwriting.
    stem = today.isoformat()
    if (out_dir / f"{stem}.md").exists() or (out_dir / f"{stem}.run.json").exists():
        stem = f"{stem}-{datetime.now(timezone.utc):%H%M}utc"
    (out_dir / f"{stem}.run.json").write_text(json.dumps({
        "stop_reason": result.stop_reason,
        "usage": result.usage,
        "tool_calls": result.tool_calls,
        "verified": {k: v.to_dict() for k, v in result.verified.items()},
        "validation_notes": result.validation_notes,
        "sweep": {"boards": result.boards_swept, "errors": result.sweep_errors,
                  "hits": [h.__dict__ for h in result.sweep_hits]},
        "run_notes": run_notes,
        "report": result.report.model_dump() if result.report else None,
    }, indent=2, default=str))

    if result.report is None:
        logging.error("No report produced (stop_reason=%s).", result.stop_reason)
        return 1

    report = result.report
    md = render.to_markdown(report, profile, today, result.validation_notes, run_notes)
    (out_dir / f"{stem}.md").write_text(md)
    print(md)

    if args.dry_run:
        return 0
    subject = render.subject(report, profile, today)
    if not report.picks and (args.quiet_when_empty or not profile.should_deliver(0)):
        # Nothing cleared the bar: send nothing, and don't mark anything as sent, so this
        # run's also-seen and near-miss roles still reach the next email.
        logging.info("No role cleared %d; staying silent.", profile.search.min_pick_score)
        return 0
    if args.email:
        deliver.send_email(subject, md, render.to_html(report, profile, today, run_notes))
        logging.info("Email sent.")
    if args.issue:
        logging.info("Issue: %s", deliver.open_issue(subject, md))
    for x in [*report.picks, *report.also_seen, *report.near_misses]:
        ledger.add(x.company, x.title, x.ats_url, today, x.score)
    ledger.save()
    return 0


def _verify(args: argparse.Namespace) -> int:
    from .ats import AtsClient

    client = AtsClient(freshness_days=args.freshness_days, pay_floor=args.pay_floor, excerpt_chars=400)
    print(json.dumps(client.verify(args.url, args.board).to_dict(), indent=2))
    return 0


def _mark_applied(args: argparse.Namespace) -> int:
    from .applied import Application, AppliedStore

    store = AppliedStore(Path(args.applied))
    app = Application(args.company, args.title, args.on or date.today().isoformat(), "manual", args.url)
    print(("Recorded: " if store.add(app) else "Already recorded: ") + f"{app.company} — {app.title or '(company only)'}")
    store.save()
    return 0


def _sweep(args: argparse.Namespace) -> int:
    from .ats import AtsClient, Board
    from .boards import BoardStore

    p = load_profile(args.profile)
    sw = p.search.sweep
    boards = BoardStore(Path(args.boards) if args.boards else None).boards(
        [Board(b.name, b.ats, b.board) for b in p.search.target_boards])
    client = AtsClient(freshness_days=p.search.freshness_days, pay_floor=p.search.pay_floor_usd)
    hits, errors = client.sweep(boards, title_include=sw.title_include, title_exclude=sw.title_exclude,
                                location_include=sw.location_include)
    for h in hits:
        print(f"{h.days_since_posted if h.days_since_posted is not None else '?':>3}d  {h.company} — {h.title}"
              f"  | {h.location or ''}  | {h.url}")
    print(f"\n{len(hits)} fresh postings across {len(boards)} boards; {len(errors)} errors", file=sys.stderr)
    for e in errors:
        print(f"  error: {e}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="job-scout", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run the scout once.")
    r.add_argument("--profile", required=True, help="Path to your profile YAML.")
    r.add_argument("--ledger", help="JSON file of roles already sent (created if missing).")
    r.add_argument("--boards", help="JSON file of company boards the agent discovered (created if missing).")
    r.add_argument("--applied", help="JSON file of roles you've applied to (created if missing).")
    r.add_argument("--no-gmail", action="store_true", help="Skip the Gmail application check this run.")
    r.add_argument("--out", default="reports", help="Directory for the report and run log.")
    r.add_argument("--email", action="store_true", help="Send the report by email (SMTP_* env vars).")
    r.add_argument("--issue", action="store_true", help="Open a GitHub issue (GITHUB_TOKEN, ISSUE_REPO).")
    r.add_argument("--dry-run", action="store_true", help="Don't deliver or update the ledger.")
    r.add_argument("--model", help="Override the model in the profile.")
    r.add_argument("--date", help="Pretend today is YYYY-MM-DD (testing).")
    r.add_argument("--force", action="store_true", help="Run even on a passive-mode off day.")
    r.add_argument("--quiet-when-empty", action="store_true",
                   help="Send nothing (and mark nothing as sent) when no role clears the bar.")
    r.set_defaults(func=_run)

    v = sub.add_parser("verify", help="Check one posting URL against its ATS (no Claude call).")
    v.add_argument("url")
    v.add_argument("--board", help="Greenhouse board token for company-hosted ?gh_jid= URLs.")
    v.add_argument("--freshness-days", type=int, default=21)
    v.add_argument("--pay-floor", type=int, default=200_000)
    v.set_defaults(func=_verify)

    m = sub.add_parser("mark-applied", help="Record a role you applied to (never suggested again).")
    m.add_argument("--applied", required=True, help="Applied-roles JSON file.")
    m.add_argument("company")
    m.add_argument("title", nargs="?", help="Job title; omit to only flag the company.")
    m.add_argument("--on", help="Date applied, YYYY-MM-DD (default today).")
    m.add_argument("--url")
    m.set_defaults(func=_mark_applied)

    s = sub.add_parser("sweep", help="Sweep the profile's target boards for fresh PM postings (no Claude call).")
    s.add_argument("--profile", required=True)
    s.add_argument("--boards", help="Discovered-boards JSON to include.")
    s.set_defaults(func=_sweep)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
