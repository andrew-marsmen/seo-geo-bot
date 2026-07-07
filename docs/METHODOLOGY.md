# Methodology

How each number is produced, so the output is defensible (and replaceable).

## Site-health score (technical_audit.py)
0–100 weighted blend: status+indexability (20), unique titles 30–60 chars w/
duplicate penalty (15), meta descriptions 70–160 chars (12), exactly one H1 (12),
JSON-LD present (12), AI-discovery files present (10), AI crawlers allowed (10),
Core Web Vitals pass (9; neutral 0.5 when PSI is unavailable so a failed call
doesn't tank the score). Trend stored in `data/site_health_history.json`.

## Core Web Vitals
Google PageSpeed Insights v5 (CrUX field data + Lighthouse lab) for homepage +
first PDP × mobile/desktop. Reports LCP, **INP** (replaces FID), CLS, FCP, TTFB,
perf score, and the CrUX "Core Web Vitals Assessment" pass/fail.

## AI-crawler access
Parse `robots.txt` and evaluate each configured AI user-agent (GPTBot, ClaudeBot,
PerplexityBot, Google-Extended, etc.). Default-allow when unmentioned; any
disallow on an AI UA is flagged high-severity.

## AI visibility (ai_visibility.py — Scrunch substitute)
For each LLM prompt (from `keywords.yaml`), query AI assistants (Claude w/ web
search, Perplexity sonar, OpenAI) — or, with no keys, a Claude agent answers via
the WebSearch tool. Per prompt we record: brand **mentioned** (name/domain in the
answer), **cited** (domain in citations), competitor mentions, and brand
**position** among brands. Aggregate = "# prompts present in" / "total monitored"
(the agency's Scrunch KPIs) + share-of-voice + the **gap list** (competitor present,
brand absent). Trend in `data/ai_visibility_history.json`.

## Citability score
Per page, 0–100 across: top-of-page 40–80 word direct-answer block, question H2s,
lists/tables, cited study links, schema, author/medical-reviewer byline, freshness,
stat density. Mirrors the agency's "Recommended Actions to rank for LLM Prompt".

## Keyword opportunity score (keyword_engine.py)
0–100: log-scaled volume (30) + competition, very-low best (22) + intent weight,
commercial > comparison > branded > informational for a DTC brand (25) +
quick-win if already ranking/has target URL (13) + LLM-prompt surface (10).
Gap keywords from the latest AI-visibility report get +15 and bubble to month 1.

## Branded vs non-branded (reporting.py)
GSC queries matching `config/brand_terms.txt` (regex) are "branded"; the remainder
is non-branded. A sudden non-branded swing is usually a brand-regex artifact —
sanity-check the regex before treating it as a real trend (the agency once
misreported a "-75%" drop that was an over-broad filter).

## KPIs (reporting.py)
GA4 Data API (organic channel group) for users/sessions/new users/revenue/
conversions, plus LLM views/engaged sessions via an AI-referrer regex. GSC Search
Analytics for impressions/clicks (+ non-branded + /blog splits). Ahrefs API (if
keyed) for DR/referring domains/keywords. MoM + YoY from `data/metrics_history.json`.

## Compliance
`keyword_engine.compliance_check()` enforces the banned-term list and "support"
swaps on titles/meta and drafts. Applied to every brief and required in drafting.
