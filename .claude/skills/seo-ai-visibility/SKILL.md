---
name: seo-ai-visibility
description: Measure and improve Mars Men's visibility in AI assistant answers (ChatGPT, Perplexity, Gemini, Claude, Google AI Overviews) — the free replacement for the agency's Scrunch monitoring. Use when the user says "AI visibility", "GEO scan", "are we showing up in ChatGPT/AI", "Scrunch", "AI Overviews", or "brand mentions in AI".
---

# AI-visibility scan (Scrunch replacement)

Measures whether **Mars Men** is mentioned/cited when AI assistants answer the
category questions we care about, scores share-of-voice vs competitors, and finds
the gaps to close. Work from `mars-seo-bot/`.

## How to run

**Preferred (with API keys):** `python main.py ai-visibility`
Uses any of ANTHROPIC_API_KEY / PERPLEXITY_API_KEY / OPENAI_API_KEY that are set
(Perplexity & Claude-web actually search the live web). Writes the report + trend.

**Free / no-keys path (run it yourself with WebSearch):**
1. `python main.py ai-visibility` once — with no keys it writes
   `data/ai_visibility_manifest.json`, a list of `{prompt, keyword}` rows to check.
2. For EACH prompt in the manifest, use the **WebSearch** tool to answer the prompt
   the way an AI assistant would, then record per prompt:
   - `mentioned`: does Mars Men / mengotomars.com appear in the top results/answer?
   - `cited`: does the brand domain appear as a cited source?
   - `competitors_mentioned`: which of [TRT, Nugenix, Test Boost Max, Primal Viking,
     Bucked Up RUT, Menerals] appear?
   - `position`: rank of first brand mention among all brands (1 = first).
3. Write results back into the manifest's `result` field for each row, then run
   `python -c "from lib import ai_visibility, config; ..."` — or simpler, fill a
   results JSON and re-run the aggregator. (If unsure, just compute the aggregate
   yourself and write `reports/<date>_ai-visibility.json` matching the schema in
   `lib/ai_visibility.py: run()`.)

## Citability fixes
For our money pages (homepage + PDPs) run `score_citability(url)` (it's called by
`run()`). For any page scoring < 70, apply the agency's winning tactics:
- A **40–60 word direct-answer block** at the very top answering the target prompt.
- Question-style H2s mapped to the LLM prompts.
- Cite **named clinical studies** (see config `citable_studies`) with outbound links.
- Add a **medical-reviewer byline** + FAQ/Article/Product schema.
You can delegate this to the installed **geo-citability** skill.

## Output
Report: prompts present / monitored, SoV table vs competitors, per-cluster
breakdown, and the prioritized **GAP list**. The gap list feeds the keyword plan
(run `python main.py keywords` next — it auto-ingests gaps). Append a trend row so
the dashboard plots progress toward the `goal_prompt_presence_pct` target.
