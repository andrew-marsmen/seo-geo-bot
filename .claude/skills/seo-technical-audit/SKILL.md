---
name: seo-technical-audit
description: Run a technical SEO + AI-crawler audit of mengotomars.com — crawl, status/indexability, titles/meta/H1, schema, Core Web Vitals, robots.txt AI-crawler access, and llms.txt/agents.md validation, with a 0-100 site-health score. Use when the user says "technical audit", "site health", "crawl the site", "core web vitals", "is the site healthy", or "check AI crawler access".
---

# Technical SEO + AI-crawler audit

Replaces the agency's "Technical Audit + LLMs.txt" + monthly Site Health Tracker.

## Run
`python main.py technical` (optionally `python main.py technical 100` for more pages).
Reads `reports/<date>_technical-audit.md` and `.json`. Appends a trend row to
`data/site_health_history.json` (powers the dashboard's site-health chart).

## Interpret + act
Report the **site-health score** and its drivers. Prioritize fixes by severity:
- **AI crawlers blocked** in robots.txt (GPTBot, ClaudeBot, PerplexityBot,
  Google-Extended, etc.) — highest priority for AI visibility; recommend exact
  robots.txt edits.
- **Missing AI-discovery files** — llms.txt / llms-full.txt / agents.md /
  sitemap_agentic_discovery.xml. Generate them via the **geo-llmstxt** skill.
- **Core Web Vitals** failures (LCP / INP / CLS) — name the failing page + metric.
- On-page: missing/duplicate titles, thin content (<300 words), missing JSON-LD.

For schema work delegate to **geo-schema**; for crawler/access depth to
**geo-crawlers**; for a full composite GEO score to **geo-audit**.

## Note
PageSpeed runs keyless (rate-limited) unless `PAGESPEED_API_KEY` is set. A 429 just
nulls the CWV cells — re-run later or add a key.
