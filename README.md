# Mars Men SEO/GEO Bot

An in-house bot that replaces the SEO agency for **Mars Men** (mengotomars.com) —
technical SEO, AI visibility (GEO), keyword + content production, and reporting.
Runs as a Python CLI for the deterministic work, plus Claude Code **skills** and
**scheduled agents** for the judgment work (live AI checks, drafting, narrative).

## What it replaces (mapped to the agency's deliverables)

| Agency deliverable | This bot |
|---|---|
| Technical Audit + LLMs.txt, monthly Site Health Tracker | `main.py technical` → site-health score, CWV, AI-crawler access, llms.txt/agents.md validation, trend |
| Scrunch AI-prompt monitoring, AIO tracking | `main.py ai-visibility` + **seo-ai-visibility** skill → brand presence across ChatGPT/Perplexity/Gemini/Claude, share-of-voice, gap list |
| Keyword research + LLM-prompt strategy | `main.py keywords` → scored, gap-aware monthly content plan |
| 12 content pieces/mo | `main.py briefs` → GEO briefs (AIO blocks, cited studies, schema), drafted via **seo-content-draft** |
| On-page/meta optimization | brief title/meta/H1 specs + schema; **geo-schema** skill |
| 12–16 DR40+ links/mo | `main.py backlinks` → ledger, live-status monitoring, anchor strategy, quota + prospecting worklist; **seo-backlinks** skill drafts outreach (you send) |
| 2 LLM-citation acquisitions/mo (Reddit/paid placements) | `main.py citations` → citation worklist + compliant comment scaffolds + placement tracker; **seo-citation-acquisition** skill (you post) |
| Ahrefs KPIs (DR, ref domains, pages, keywords, AIOs) | `lib/ahrefs_free.py` free substitute (sitemap pages, ref-domains from the link ledger, GSC keyword counts, Open PageRank DR proxy); paid Ahrefs key used if set |
| Monthly performance report, QBR | `main.py report` / `main.py qbr` → GA4/GSC KPIs, MoM+YoY, wins/watch-outs |
| Reporting dashboard | `dashboard/index.html` (self-contained, auto-refreshed) |

## Commands
```
python main.py technical          # technical SEO + AI-crawler audit
python main.py ai-visibility      # AI brand-presence scan (Scrunch replacement)
python main.py keywords           # build the prioritized content plan
python main.py briefs [MONTH]     # generate GEO content briefs
python main.py backlinks [no-check]  # link ledger: live-status, anchor strategy, quota, prospects
python main.py citations [no-check]  # LLM-citation worklist + comment scaffolds + tracker
python main.py geo-audit [cached]    # on-demand GEO score + prioritized fixes + artifacts
python main.py onpage [refresh]   # per-page JSON-LD + title/meta/H1 rewrites
python main.py ranks [YYYY-MM]    # rank tracking + GSC KPIs from CSV exports (gsc/<month>/)
python main.py notion-sync        # build/push the Notion content-pipeline sync
python main.py report [YYYY-MM]   # monthly KPI report (GA4/GSC; GSC via CSV if no creds)
python main.py qbr [YYYY-Qn]      # quarterly business review
python main.py dashboard          # rebuild dashboard/data.json
python main.py all                # monthly run: technical+ai+keywords+briefs+backlinks+citations+dashboard
```

## Skills (Claude Code)
In `.claude/skills/` — auto-loaded when you open this repo in Claude Code:
- **seo-monthly-run** — the full monthly cycle (orchestrator)
- **seo-technical-audit** — audit + interpret + fix
- **seo-ai-visibility** — live AI-visibility scan (free WebSearch path) + citability fixes
- **seo-content-draft** — draft a publish-ready post from a brief
- **seo-geo-audit** — on-demand GEO score + fixes, enriched by the geo-* subagents
- **seo-publish** — push a blog-copy draft to Shopify as an unpublished draft
- **blog-copy** — two-stage SEO + direct-response blog writer (reference-fact grounded)
- **seo-backlinks** — re-check links, anchor strategy, prospect + draft outreach
- **seo-citation-acquisition** — Reddit/Quora/round-up seeding + compliant comment drafts
- **seo-report** — monthly report / QBR + Slack/Notion delivery

The bot also leans on the installed **geo-\*** skill suite (geo-audit, geo-technical,
geo-citability, geo-crawlers, geo-llmstxt, geo-schema, geo-content) for deep work.

## Scheduled agents
`scheduled/SCHEDULE.md` defines the recurring cadence (monthly run, weekly
AI-visibility, weekly technical alert, monthly report, quarterly QBR). Ask Claude
to "set up the SEO bot schedules" to create them.

## Architecture
```
config/        brand config, keyword universe, brand terms  (edit these, not code)
lib/           deterministic engines:
  config.py            shared config/paths
  technical_audit.py   crawl, CWV, robots/AI-crawler access, AI-discovery files
  ai_visibility.py     prompt monitor (Scrunch substitute) + citability scoring
  keyword_engine.py    opportunity scoring + monthly content plan
  content_briefs.py    GEO content briefs (AIO blocks, studies, schema)
  backlinks.py         link ledger, live-status monitor, anchor strategy, quota
  citations.py         LLM-citation worklist, comment scaffolds, placement tracker
  ahrefs_free.py       free Ahrefs-KPI substitute (sitemap/GSC/ledger/Open PageRank)
  geo_audit.py         composite GEO score + prioritized fixes + fix artifacts
  gsc_import.py        parse GSC CSV exports -> KPIs + rank tracking (no creds)
  onpage_fixer.py      per-page JSON-LD + compliant title/meta/H1 rewrites
  notion_sync.py       content-pipeline payload + optional Notion push
  reporting.py         GA4 + GSC pull, KPI rollup, MoM/YoY, QBR
  dashboard.py         aggregate reports -> dashboard/data.json
main.py        CLI orchestrator
dashboard/     self-contained HTML dashboard (Chart.js via CDN)
reports/       dated JSON + markdown outputs; reports/briefs, reports/drafts
data/          trend history (site health, AI visibility, metrics) + plans
scheduled/     schedule definitions
docs/          SETUP.md (creds), METHODOLOGY.md
```

## Setup
See [docs/SETUP.md](docs/SETUP.md). Works immediately with zero credentials
(keyword plan, briefs, dashboard, technical crawl); connect GA4/GSC for live
reporting and add AI API keys for automated AI-visibility scans.

## Guardrails
Compliance is enforced in config: "support" not "booster", no medical claims,
route severe symptoms to a clinician. The bot never fabricates metrics — an
unconnected source is reported as such with setup instructions.
