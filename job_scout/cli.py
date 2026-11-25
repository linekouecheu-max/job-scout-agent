"""Command line: ``job-scout run`` and ``job-scout verify <url>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

from .config import load_profile


def _run(args: argparse.Namespace) -> int:
    from . import deliver, render
    from .agent import Scout
    from .ledger import Ledger

    profile = load_profile(args.profile)
    if args.model:
        profile.agent.model = args.model
    today = date.fromisoformat(args.date) if args.date else date.today()
    ledger = Ledger(Path(args.ledger) if args.ledger else None)

    result = Scout(profile, ledger, today=today).run()
    logging.info("usage: %s", json.dumps(result.usage))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{today.isoformat()}.run.json").write_text(json.dumps({
        "stop_reason": result.stop_reason,
        "usage": result.usage,
        "tool_calls": result.tool_calls,
        "verified": {k: v.to_dict() for k, v in result.verified.items()},
        "validation_notes": result.validation_notes,
        "report": result.report.model_dump() if result.report else None,
    }, indent=2, default=str))

    if result.report is None:
        logging.error("No report produced (stop_reason=%s).", result.stop_reason)
        return 1

    report = result.report
    md = render.to_markdown(report, profile, today, result.validation_notes)
    (out_dir / f"{today.isoformat()}.md").write_text(md)
    print(md)

    if args.dry_run:
        return 0
    subject = render.subject(report, profile, today)
    if args.email:
        deliver.send_email(subject, md, render.to_html(report, profile, today))
        logging.info("Email sent.")
    if args.issue:
        logging.info("Issue: %s", deliver.open_issue(subject, md))
    for x in report.picks + report.also_seen:
        ledger.add(x.company, x.title, x.ats_url, today, x.score)
    ledger.save()
    return 0


def _verify(args: argparse.Namespace) -> int:
    from .ats import AtsClient

    client = AtsClient(freshness_days=args.freshness_days, pay_floor=args.pay_floor, excerpt_chars=400)
    print(json.dumps(client.verify(args.url, args.board).to_dict(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="job-scout", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run the scout once.")
    r.add_argument("--profile", required=True, help="Path to your profile YAML.")
    r.add_argument("--ledger", help="JSON file of roles already sent (created if missing).")
    r.add_argument("--out", default="reports", help="Directory for the report and run log.")
    r.add_argument("--email", action="store_true", help="Send the report by email (SMTP_* env vars).")
    r.add_argument("--issue", action="store_true", help="Open a GitHub issue (GITHUB_TOKEN, ISSUE_REPO).")
    r.add_argument("--dry-run", action="store_true", help="Don't deliver or update the ledger.")
    r.add_argument("--model", help="Override the model in the profile.")
    r.add_argument("--date", help="Pretend today is YYYY-MM-DD (testing).")
    r.set_defaults(func=_run)

    v = sub.add_parser("verify", help="Check one posting URL against its ATS (no Claude call).")
    v.add_argument("url")
    v.add_argument("--board", help="Greenhouse board token for company-hosted ?gh_jid= URLs.")
    v.add_argument("--freshness-days", type=int, default=21)
    v.add_argument("--pay-floor", type=int, default=200_000)
    v.set_defaults(func=_verify)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
