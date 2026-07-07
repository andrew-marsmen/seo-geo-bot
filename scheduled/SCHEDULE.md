# Scheduled agents — Mars Men SEO/GEO bot

The bot replaces the agency's recurring cadence. Each entry below is a scheduled
**Claude Code agent** that runs a skill on a cron and posts results to Slack/Notion.

These are **not auto-created** — review, then ask Claude to "set up the SEO
schedules" (it will use the schedule skill / scheduled-tasks MCP), or create them
yourself. Cron is in the machine's local timezone.

| # | Name | Cadence | Cron | What runs | Replaces |
|---|------|---------|------|-----------|----------|
| 1 | `seo-monthly-run` | Monthly, 1st @ 07:00 | `0 7 1 * *` | invoke **seo-monthly-run** skill → post summary to Slack | the whole monthly retainer |
| 2 | `seo-ai-visibility-weekly` | Weekly, Mon @ 08:00 | `0 8 * * 1` | invoke **seo-ai-visibility** skill → trend + gap list | Scrunch monitoring |
| 3 | `seo-technical-weekly` | Weekly, Wed @ 08:00 | `0 8 * * 3` | invoke **seo-technical-audit** skill; alert only if health score drops > 5 pts or an AI crawler gets blocked | Site Health Tracker |
| 4 | `seo-offpage-weekly` | Weekly, Fri @ 08:00 | `0 8 * * 5` | `python main.py backlinks` + `python main.py citations`; alert on any **lost** links or **removed** citations | link/citation live-status monitoring |
| 5 | `seo-monthly-report` | Monthly, 3rd @ 09:00 | `0 9 3 * *` | invoke **seo-report** skill (prior full month) → Slack + Notion | monthly performance report |
| 6 | `seo-qbr` | Quarterly, 1st of Jan/Apr/Jul/Oct @ 09:00 | `0 9 1 1,4,7,10 *` | invoke **seo-report** skill (QBR mode) | QBR |

## Prompt each scheduled agent should run

> Working in `mars-seo-bot/`, invoke the **<skill-name>** skill. Follow it end to
> end. When done, post the summary to Slack channel `#<channel>` (and Notion for
> the monthly report/QBR). Include the dashboard link. Do not publish content or
> send external messages beyond the agreed channel without confirmation.

## To create them
Ask: **"set up the SEO bot schedules from scheduled/SCHEDULE.md"** — Claude will
create each via the schedule skill. Or adapt `scheduled/tasks.json` for your runner.
