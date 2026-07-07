---
name: seo-geo-audit
description: Run an on-demand GEO (Generative Engine Optimization) audit for Mars Men and suggest + apply fixes. Produces a composite GEO score (AI Visibility, Schema, Platform Readiness, Content/E-E-A-T, Technical) plus per-platform readiness, a prioritized fix list, and ready-to-ship artifacts (llms.txt, JSON-LD). Use when the user says "geo audit", "run a geo audit", "AI search audit", "how do we score for AI", "GEO score", or "audit our AI visibility".
---

# On-demand GEO audit + fixes

Replaces the broken monthly Taco/Notion GEO audit with an on-demand run that uses
the SAME scoring schema, so it is a drop-in. Work from `mars-seo-bot/` (`python3`).

## 1. Run the deterministic backbone
`python3 main.py geo-audit` (add `cached` to reuse the latest technical/AI reports
instead of re-crawling). This writes `reports/<date>_geo-audit.md` with:
- Composite GEO score + band, and the five category scores (AI Visibility, Schema,
  Platform Readiness, Content/E-E-A-T, Technical).
- A prioritized fix list (impact / category / issue / fix / effort).
- Generated fix artifacts in `reports/geo-fixes/`: a proposed `llms.txt` and
  `organization.json` / `product.json` / `faqpage.json` JSON-LD stubs.

Report the composite and category scores. Two categories come back marked
**needs enrichment** and are excluded from the composite until you fill them:
Platform Readiness (a proxy) and AI Visibility (needs a live scan).

## 2. Enrich the judgment categories (the geo-* suite)
Fill what the deterministic pass cannot measure, using the installed subagents:
- **AI Visibility**: invoke the **seo-ai-visibility** skill (or `geo-brand-mentions`)
  for real presence across ChatGPT/Perplexity/Gemini/AI Overviews.
- **Platform Readiness**: invoke **geo-platform-analysis** for the five platforms
  (Google AI Overviews, ChatGPT, Perplexity, Gemini, Bing Copilot).
- **Content / E-E-A-T**: invoke **geo-content** on the key pages for a deeper read
  than the deterministic citability score.
- **Schema**: invoke **geo-schema** to validate + extend the generated JSON-LD.
Fold their scores into the composite and note which are measured vs proxy.

## 3. Suggest + apply fixes
Walk the prioritized fix list. For the mechanical ones, apply them:
- **Schema**: the JSON-LD stubs are in `reports/geo-fixes/`. The audit found many
  pages with no schema (top score lever) — get these into the Shopify theme.
- **llms.txt**: the proposed file is in `reports/geo-fixes/llms.txt` — review, then
  publish at the site root.
- **On-page** (titles/meta/H1): use the technical-audit issue list; the seo-content /
  blog-copy skills produce compliant rewrites.
Anything requiring judgment or a human (Wikipedia entity, Reddit presence, COA
pages, press links) goes into "what needs Andrew" with effort + impact.

## 4. Output
Lead with the composite score and its delta vs the last audit if one exists. Then:
top 5 fixes by impact, the artifacts generated, and the human action list. Refresh
the dashboard (`python3 main.py dashboard`).

## Guardrails
Never invent scores. A category with no measurement is reported as "needs
enrichment", not guessed. Compliance: "support" not "booster", no medical claims.
