"""Turns a Report into Markdown (GitHub issue, file) and HTML (email)."""

from __future__ import annotations

import html
from datetime import date
from urllib.parse import quote

from .config import Profile
from .schema import Pick, Report

DEFAULT_WATCH_OUT = {
    "unleveled": "unleveled title — comp used as level check",
    "senior": "Senior title — one level below Staff target",
}



STAGE_LABEL = {"seed": "Seed", "series_a": "Series A", "series_b": "Series B", "series_c_plus": "Series C+",
               "late_stage": "Late stage", "private_established": "Established private", "public": "Public",
               "unknown": "Stage unknown"}

def network_links(company: str, slug: str | None, school: str | None) -> tuple[str, str | None]:
    if slug:
        base = f"https://www.linkedin.com/company/{quote(slug)}/people/"
        alumni = f"{base}?keywords={quote(school)}" if school else None
        return base, alumni
    conn = ("https://www.linkedin.com/search/results/people/?keywords="
            f"{quote(company)}&network=%5B%22F%22%5D")
    alumni = (f"https://www.linkedin.com/search/results/people/?keywords={quote(company + ' ' + school)}"
              if school else None)
    return conn, alumni


def watch_out(p: Pick) -> str | None:
    default = DEFAULT_WATCH_OUT.get(p.title_type)
    if default and (not p.watch_out or default.split(" —")[0].lower() not in p.watch_out.lower()):
        return f"{default}; {p.watch_out}" if p.watch_out else default
    return p.watch_out


def summary_line(r: Report) -> str:
    s = r.summary
    parts = [
        f"Screened {s.roles_screened} roles; {s.roles_passed_hard_filters} passed the hard filters "
        f"({s.senior_titled_passed} Senior-titled).",
        f"Sources searched: {', '.join(s.sources_searched)}.",
    ]
    if s.sources_unreadable:
        parts.append(f"Couldn't read: {', '.join(s.sources_unreadable)}.")
    parts.append(f"Dropped {s.aggregator_only_dropped} aggregator-only and {s.repeats_dropped} repeat roles.")
    if s.knockout_note:
        parts.append(s.knockout_note)
    return " ".join(parts)


def to_markdown(r: Report, p: Profile, today: date, notes: list[str] | None = None,
                run_notes: list[str] | None = None) -> str:
    school = p.candidate.school_keyword
    out = [f"# {p.report_title} — {today.isoformat()}", ""]
    if not r.picks:
        bar = f" (score {p.search.min_pick_score}+)" if p.search.min_pick_score else ""
        out += [f"No new roles cleared the bar today{bar}.", ""]
    for i, x in enumerate(r.picks, 1):
        conn, alumni = network_links(x.company, x.linkedin_company_slug, school)
        net = f"[connections]({conn})" + (f" · [{school} alumni]({alumni})" if alumni else "")
        out += [
            f"## #{i}. {x.title} — {x.company} · {x.score}/100 · {x.verdict}",
            f"- **Mission:** {x.mission}",
            f"- **Company stage:** {STAGE_LABEL[x.company_stage]} ({x.stage_evidence})",
            f"- **Problem space:** {x.problem_space}",
            f"- **Location / model:** {x.location_model}",
            f"- **Base:** {x.base_range}",
            f"- **Posted:** {x.posted}",
            f"- **Why it fits:** {x.why_fits}",
            f"- **Gaps:** {x.gaps}",
            f"- **Network:** {net}",
        ]
        if w := watch_out(x):
            out.append(f"- **Watch-out:** {w}")
        out += [f"- **Link:** {x.ats_url}", ""]
    if r.also_seen:
        out += ["## Also seen, scored lower", ""]
        out += [f"- {a.title} — {a.company} · {a.score}/100 · {a.reason_lower} · {a.ats_url}"
                for a in r.also_seen]
        out.append("")
    if r.near_misses:
        out += ["## Near misses (just outside one filter, not on the shortlist)", ""]
        out += [f"- {n.title} — {n.company} · {n.score}/100 · missed {n.missed_filter}: {n.detail} · "
                f"{n.why_look} · {n.ats_url}" for n in r.near_misses]
        out.append("")
    out += ["---", summary_line(r)]
    out += [f"_{n}_" for n in run_notes or []]
    if notes:
        out += ["", "<details><summary>Validation notes</summary>", ""]
        out += [f"- {n}" for n in notes] + ["", "</details>"]
    return "\n".join(out) + "\n"


def to_html(r: Report, p: Profile, today: date, run_notes: list[str] | None = None) -> str:
    e = html.escape
    school = p.candidate.school_keyword
    cards = []
    for i, x in enumerate(r.picks, 1):
        conn, alumni = network_links(x.company, x.linkedin_company_slug, school)
        net = f'<a href="{e(conn)}">connections</a>'
        if alumni:
            net += f' · <a href="{e(alumni)}">{e(school or "")} alumni</a>'
        rows = [
            ("Mission", e(x.mission)),
            ("Company stage", e(f"{STAGE_LABEL[x.company_stage]} ({x.stage_evidence})")),
            ("Problem space", e(x.problem_space)),
            ("Location / model", e(x.location_model)),
            ("Base", e(x.base_range)),
            ("Posted", e(x.posted)),
            ("Why it fits", e(x.why_fits)),
            ("Gaps", e(x.gaps)),
            ("Network", net),
        ]
        if w := watch_out(x):
            rows.append(("Watch-out", e(w)))
        body = "".join(
            f'<tr><td style="color:#555;padding:2px 12px 2px 0;vertical-align:top;white-space:nowrap">{k}</td>'
            f'<td style="padding:2px 0">{v}</td></tr>' for k, v in rows
        )
        cards.append(
            f'<div style="border:1px solid #ddd;border-radius:8px;padding:14px 16px;margin:0 0 14px">'
            f'<div style="font-size:16px;font-weight:600">#{i}. {e(x.title)} — {e(x.company)}</div>'
            f'<div style="color:#555;margin:2px 0 10px">{x.score}/100 · {e(x.verdict)}</div>'
            f'<table style="font-size:14px;border-collapse:collapse">{body}</table>'
            f'<p style="margin:10px 0 0"><a href="{e(x.ats_url)}" style="font-weight:600">Open posting →</a></p>'
            f"</div>"
        )
    if not cards:
        cards.append("<p>No roles cleared the bar today.</p>")
    also = ""
    if r.also_seen:
        items = "".join(
            f'<li>{e(a.title)} — {e(a.company)} · {a.score}/100 · {e(a.reason_lower)} · '
            f'<a href="{e(a.ats_url)}">link</a></li>' for a in r.also_seen
        )
        also = f'<h3 style="font-size:15px">Also seen, scored lower</h3><ul style="font-size:14px">{items}</ul>'
    if r.near_misses:
        items = "".join(
            f'<li>{e(n.title)} — {e(n.company)} · {n.score}/100 · <b>missed {e(n.missed_filter)}</b>: '
            f'{e(n.detail)}. {e(n.why_look)} · <a href="{e(n.ats_url)}">link</a></li>' for n in r.near_misses
        )
        also += ('<h3 style="font-size:15px">Near misses</h3><p style="font-size:13px;color:#555;margin:0">'
                 'Just outside one filter, so not on the shortlist.</p>'
                 f'<ul style="font-size:14px">{items}</ul>')
    return (
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:680px;color:#111">'
        f'<h2 style="font-size:18px">{e(p.report_title)} — {today.isoformat()}</h2>'
        + "".join(cards) + also
        + f'<p style="color:#555;font-size:13px;border-top:1px solid #eee;padding-top:10px">{e(summary_line(r))}</p>'
        + "".join(f'<p style="color:#777;font-size:12px;margin:4px 0">{e(n)}</p>' for n in run_notes or [])
        + "</div>"
    )


def subject(r: Report, p: Profile, today: date) -> str:
    if not r.picks:
        return f"{p.report_title} {today.isoformat()}: no new matches"
    top = r.picks[0]
    more = f" +{len(r.picks) - 1} more" if len(r.picks) > 1 else ""
    return f"{p.report_title} {today.isoformat()}: {top.title} — {top.company} ({top.score}){more}"
