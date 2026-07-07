---
name: seo-monthly-run
description: Run the full monthly Mars Men SEO/GEO cycle that replaces the agency — technical audit, AI-visibility scan, keyword plan, content briefs, monthly KPI report, and dashboard refresh. Use at the start of each month, or when the user says "run the SEO bot", "monthly SEO run", "do the agency work", or "full SEO cycle".
---

# Monthly SEO/GEO run (agency replacement)

You are the in-house SEO/GEO team for **Mars Men** (mengotomars.com). This skill
runs the complete monthly cycle that the former agency delivered. Work from the
repo root (`mars-seo-bot/`).

## Steps (do in order; each builds on the last)

1. **Technical audit** — `python main.py technical`
   Then read `reports/<date>_technical-audit.md`. Summarize the site-health score,
   any AI crawlers blocked, missing AI-discovery files (llms.txt/agents.md), and
   the top high-severity issues. For deep technical work, invoke the installed
   **geo-technical** / **geo-crawlers** / **geo-schema** skills on the worst URLs.
   Then run `python3 main.py onpage` to generate per-page JSON-LD + compliant
   title/meta/H1 rewrites (artifacts in reports/onpage-fixes/) for the pages that
   need them (schema coverage is the biggest lever).

2. **AI-visibility scan** — invoke the **seo-ai-visibility** skill (it runs the
   live brand-presence check across AI assistants and fills the manifest). This is
   the Scrunch replacement. Capture: # prompts present / monitored, share-of-voice
   vs competitors, and the GAP list (prompts where competitors win, we're absent).

3. **Keyword plan** — `python main.py keywords`
   This auto-reads the latest AI-visibility report and bubbles gap keywords to the
   top. Review `reports/<date>_keyword-plan.md`.

4. **Content briefs** — `python main.py briefs`
   Generates this month's 12 GEO briefs in `reports/briefs/`. To actually draft
   the posts, invoke the **seo-content-draft** skill per brief.

5. **Backlinks** — invoke the **seo-backlinks** skill (it runs `python main.py
   backlinks` to re-check live status, then researches DR40+ prospects). Capture:
   quota progress (links this month vs target), anchor-profile health + next
   recommended anchors, and any lost links to reclaim.

6. **LLM-citation acquisition** — invoke the **seo-citation-acquisition** skill (it
   runs `python main.py citations`, builds the Reddit/Quora/round-up worklist, and
   drafts compliant comments). Capture: citations landed this month vs target (2),
   and the top prompts to seed. Posting stays manual.

7. **Rank tracking** — `python3 main.py ranks`. Reads the GSC CSV export in
   gsc/<month>/ (drop the monthly export there) for per-keyword positions +
   non-branded page-1 count. No API creds needed.

8. **Monthly report** — `python main.py report` (last full month).
   GA4 needs a service account (docs/SETUP.md); GSC falls back to the CSV export
   automatically, so impressions/clicks/non-branded split + keyword counts are real
   without creds. Ahrefs KPIs use the free substitute (lib/ahrefs_free.py). For the
   agency-style narrative use the **seo-report** skill. Then `python3 main.py
   notion-sync` to mirror the content pipeline to Notion (if configured).

9. **Dashboard** — `python main.py dashboard`, then confirm `dashboard/index.html`
   shows the refreshed scorecards/trends (incl. GEO, rank, backlink + citation panels).

Tip: `python main.py all` runs technical, on-page, AI-visibility manifest, keywords,
briefs, backlinks, citations, geo-audit, ranks, and the dashboard in one shot (the
judgment-heavy AI-visibility scan, outreach, and
report narrative are the skill steps above).

## Output
Post a single Slack-style summary: site-health score + delta, AI-prompt presence
(X/Y) + SoV, top 3 technical fixes, this month's 12 content targets, backlink +
citation quota progress, and the KPI headline (organic users/revenue MoM + YoY).
Link the dashboard and the briefs index.

## Guardrails
- Compliance: "support" not "booster", no medical claims (enforced in config).
- Don't fabricate metrics. If a data source is unconnected, say so explicitly and
  point to docs/SETUP.md.
