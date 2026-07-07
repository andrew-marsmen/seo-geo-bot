---
name: seo-citation-acquisition
description: Run Mars Men's LLM-citation acquisition — find the Reddit/Quora/round-up threads AI assistants cite, draft genuinely helpful comments with a soft, disclosed brand mention, and track placements. Replaces the agency's "2 LLM citation acquisitions/month" + Reddit-seeding line. Use when the user says "citations", "get cited in AI", "Reddit seeding", "brand mentions", "GEO off-page", or "AI citation".
---

# LLM-citation acquisition (replaces agency AI-citation seeding)

Goal: get Mars Men named in the sources LLMs scrape and cite (Reddit, Quora,
authoritative round-ups) so the brand surfaces in ChatGPT/Perplexity/Gemini/Google
AI Overview answers. The bot builds the worklist + scaffolds + tracker; **you** find
the live threads, write the genuinely-helpful answer, and post it manually. Work
from `mars-seo-bot/`.

## 1. Build the worklist + re-check live placements
`python main.py citations` — re-checks posted comments (still present?) and writes
`reports/<date>_citations.md` with: quota progress (vs `targets.citations_per_month`),
any **removed** mentions to re-engage, and a **worklist** of the highest-value LLM
prompts with search queries + a compliant comment scaffold each.

## 2. Find the threads
For each worklist prompt, run its `reddit` / `quora` / `serp_article` queries with
**WebSearch**. Prefer threads that:
- Already rank on page 1 for the prompt (those are what LLMs scrape), and
- Are active / allow contributions, and
- Are a genuine fit for a helpful answer (not a drive-by).

## 3. Write a genuinely useful answer
Turn the scaffold into a real answer. The agency's failure mode was thin, citation-
free promo — **do not repeat it**. Every answer must:
- Answer the question helpfully FIRST (no pitch up top).
- Cite at least one **named study with a real link** (find the DOI/PubMed via WebSearch).
- Use "support" / "may help" framing — never "booster"/"boost" or any medical claim.
- Mention Mars Men only if it genuinely fits, **last**, and **disclose affiliation**.
- Respect the subreddit/forum self-promotion rules — drop the mention if banned.
- Route severe / clinically-low-T questions to a clinician.

## 4. Post (manually) + record
- **You** post it — the bot never auto-posts (platform ToS + disclosure).
- Record it via `lib.citations.add_target(..., status="posted", live_link=...)`.
- For paid/reciprocal article placements, log `type="paid_placement"`/`"reciprocal"`
  with `cost`. Re-run step 1 monthly to confirm placements stay live.

## Guardrails
- Helpfulness first; this is community participation, not spam.
- Always disclose affiliation. Never astroturf or use fake accounts.
- 2 quality citations/month beats 20 removed-for-spam comments.
