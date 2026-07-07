#!/usr/bin/env python3
"""Mars Men SEO/GEO bot — orchestrator CLI.

This is the deterministic data layer. The judgment work (live AI brand-presence
checks, prose drafting, QA) is driven by the skills in skills/ run by a Claude
agent — but everything here runs standalone with `python main.py <command>`.

Commands:
  technical            Full technical-SEO + AI-crawler audit -> reports/
  ai-visibility        Scan LLM prompts for brand presence (Scrunch substitute)
  keywords             Build the prioritized keyword/content plan
  briefs [MONTH_IDX]   Generate GEO content briefs for a plan month (default 0)
  backlinks [no-check] Backlink ledger: live-status, anchor strategy, quota
  citations [no-check] LLM-citation acquisition: worklist + placement tracker
  geo-audit [cached]   On-demand GEO score + prioritized fixes + fix artifacts
  onpage [refresh]     Per-page JSON-LD + title/meta/H1 rewrites for pages that need them
  notion-sync          Build (and push, if configured) the Notion content-pipeline sync
  ranks [YYYY-MM]      Rank tracking + GSC KPIs from CSV exports (gsc/<month>/)
  report [YYYY-MM]     Monthly KPI report (GA4/GSC); default = last full month
  qbr [YYYY-Qn]        Quarterly business review rollup
  dashboard            Rebuild dashboard/data.json from the latest reports
  all                  technical + ai-visibility + keywords + briefs + backlinks
                       + citations + dashboard (the monthly "do everything the
                       agency did" run)

Examples:
  python main.py technical
  python main.py all
  python main.py report 2026-05
"""
from __future__ import annotations

import sys

from lib import config


def cmd_technical(args):
    from lib import technical_audit
    max_pages = int(args[0]) if args else 50
    r = technical_audit.run(max_pages=max_pages)
    print(f"\n✓ technical audit -> {r.get('_md_path')}")
    return r


def cmd_ai_visibility(args):
    from lib import ai_visibility
    r = ai_visibility.run()
    print(f"\n✓ ai-visibility -> {r.get('_md_path', 'reports/')}")
    return r


def cmd_keywords(args):
    from lib import keyword_engine
    r = keyword_engine.run()
    print("\n✓ keyword plan -> reports/ + data/keyword_plan.json")
    return r


def cmd_briefs(args):
    from lib import content_briefs
    month = int(args[0]) if args else 0
    r = content_briefs.build_month(month)
    print(f"\n✓ {len(r)} content briefs -> reports/briefs/")
    return r


def cmd_backlinks(args):
    from lib import backlinks
    check = not (args and args[0] in ("no-check", "nocheck", "--no-check"))
    r = backlinks.run(check=check)
    print(f"\n✓ backlinks -> {r.get('_md_path')}")
    return r


def cmd_citations(args):
    from lib import citations
    check = not (args and args[0] in ("no-check", "nocheck", "--no-check"))
    r = citations.run(check=check)
    print(f"\n✓ citations -> {r.get('_md_path')}")
    return r


def cmd_notion_sync(args):
    from lib import notion_sync
    r = notion_sync.run()
    print(f"\n✓ notion sync payload ({r['count']} items) -> {r['_payload_path']}")
    return r


def cmd_onpage(args):
    from lib import onpage_fixer
    refresh = bool(args and args[0] in ("refresh", "--refresh"))
    r = onpage_fixer.run(refresh=refresh)
    print(f"\n✓ on-page + schema fixes -> {r.get('_md_path')}")
    return r


def cmd_ranks(args):
    from lib import gsc_import
    month = args[0] if args else None
    r = gsc_import.run(month)
    print(f"\n✓ rank tracking -> {r.get('_md_path')}")
    return r


def cmd_geo_audit(args):
    from lib import geo_audit
    refresh = not (args and args[0] in ("cached", "--cached", "no-refresh"))
    r = geo_audit.run(refresh=refresh)
    print(f"\n✓ geo-audit -> {r.get('_md_path')}")
    return r


def cmd_report(args):
    from lib import reporting
    month = args[0] if args else None
    r = reporting.monthly_report(month)
    print("\n✓ monthly report -> reports/")
    return r


def cmd_qbr(args):
    from lib import reporting
    q = args[0] if args else None
    r = reporting.qbr(q)
    print("\n✓ QBR -> reports/")
    return r


def cmd_dashboard(args):
    from lib import dashboard
    p = dashboard.build()
    print(f"\n✓ dashboard data -> {p}")
    print("   open dashboard/index.html in a browser")
    return p


def cmd_all(args):
    """The monthly 'replace the agency' run (skips report/qbr which need creds
    + a closed month; run those explicitly)."""
    print("=== Mars Men SEO/GEO monthly run ===")
    for name, fn in [
        ("TECHNICAL AUDIT", cmd_technical),
        ("ON-PAGE + SCHEMA FIXES", cmd_onpage),
        ("AI VISIBILITY", cmd_ai_visibility),
        ("KEYWORD PLAN", cmd_keywords),
        ("CONTENT BRIEFS", cmd_briefs),
        ("BACKLINKS", cmd_backlinks),
        ("CITATIONS", cmd_citations),
        ("GEO AUDIT", cmd_geo_audit),
        ("RANK TRACKING", cmd_ranks),
        ("DASHBOARD", cmd_dashboard),
    ]:
        print(f"\n----- {name} -----")
        try:
            fn([])
        except Exception as e:  # one step failing shouldn't abort the run
            print(f"  ! {name} failed: {e}")
    print("\n=== run complete — see reports/ and dashboard/index.html ===")


COMMANDS = {
    "technical": cmd_technical,
    "ai-visibility": cmd_ai_visibility,
    "keywords": cmd_keywords,
    "briefs": cmd_briefs,
    "backlinks": cmd_backlinks,
    "citations": cmd_citations,
    "geo-audit": cmd_geo_audit,
    "onpage": cmd_onpage,
    "notion-sync": cmd_notion_sync,
    "ranks": cmd_ranks,
    "report": cmd_report,
    "qbr": cmd_qbr,
    "dashboard": cmd_dashboard,
    "all": cmd_all,
}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd not in COMMANDS:
        print(f"unknown command: {cmd}\n")
        print(__doc__)
        return 1
    print(f"Mars Men SEO bot — {cmd} — {config.now_iso()}")
    COMMANDS[cmd](rest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
