---
name: seo-report
description: Produce the monthly SEO performance report or quarterly QBR for Mars Men — GA4/GSC KPIs, branded/non-branded split, MoM + YoY deltas, AI-visibility progress, key wins and watch-outs — mirroring the agency's reporting. Use when the user says "monthly report", "SEO report", "QBR", "performance report", or "how did SEO do".
---

# Monthly report / QBR (replaces agency reporting)

## Monthly
1. `python main.py report [YYYY-MM]` (defaults to last full month). Pulls GA4 + GSC
   live if creds are set (docs/SETUP.md), else writes a skeleton — tell the user
   which sources were live vs manual.
2. Read `reports/<date>_report-<month>.md`. Enrich the narrative:
   - Lead with the headline (organic users + revenue, MoM and YoY).
   - Explain movers using context (e.g. branded vs non-branded — the non-branded
     split uses `config/brand_terms.txt`; a sudden non-branded drop is often a
     filter artifact, as the agency once found — sanity-check before alarming).
   - Pull AI-visibility progress from the latest `reports/*_ai-visibility.json`
     (prompts present/monitored, SoV) — this is a first-class KPI now.
   - State progress vs `targets` (links, content, kw page-1, prompt presence).
3. Refresh the dashboard: `python main.py dashboard`.

## Quarterly (QBR)
`python main.py qbr [YYYY-Qn]` — rolls 3 months into a trend table + narrative.
Frame it as strategy: what worked, what to double down on, next quarter's bets.

## Delivery
Offer to deliver the summary to **Slack** (Slack MCP) and/or **Notion** (Notion MCP).
Always include a link to the dashboard. Confirm the channel/page before sending —
posting to Slack/Notion is outward-facing.

## Don't
Fabricate numbers. If GA4/GSC aren't connected, the honest report is "sources not
yet connected — here's the setup" plus whatever Ahrefs/AI-visibility data exists.
