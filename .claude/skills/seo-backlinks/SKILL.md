---
name: seo-backlinks
description: Run Mars Men's backlink program — re-check live link status, read the anchor-text strategy + quota, then research and qualify new DR40+ prospects and draft outreach. Replaces the agency's "12–16 DR40+ links/month" line. Use when the user says "backlinks", "link building", "anchor strategy", "find link prospects", "check our links", or "outreach".
---

# Backlink program (replaces agency link building)

The bot owns the ledger, live-status monitoring, anchor strategy, and quota; **you**
(with this skill) do the judgment: qualify prospects, run the searches, and draft
outreach. The bot never sends email or posts anything. Work from `mars-seo-bot/`.

## 1. Refresh status + read the state
`python main.py backlinks` — re-checks every tracked link (still live? dofollow or
nofollow?), then writes `reports/<date>_backlinks.md`. Read it and report:
- **Quota**: links acquired this month at DR≥target vs the monthly goal.
- **Anchor profile**: current mix vs the healthy target; the recommended *next*
  anchor types; any over-optimization warning (exact-match too high).
- **Lost links**: anything that flipped to `lost` — flag for reclaim first (cheaper
  than net-new).

## 2. Research + qualify prospects
Take the prospecting worklist in the report (guest posts, niche edits, competitor
gaps, digital PR, resource pages, unlinked mentions). For each angle:
- Run the listed search operators with **WebSearch** (or Ahrefs if a key is set).
- Qualify each candidate: DR≥`targets.min_link_dr`, topically relevant (men's
  health / testosterone / supplements), real traffic, not a link farm, allows the
  link type you want.
- Pick the anchor text from the **recommended next anchor types** — keep the live
  profile natural; do NOT pile on exact-match anchors.

## 3. Record + draft (do not send)
- Add qualified prospects to the ledger via `lib.backlinks.add_target(...)` with
  `status="pending"` (or import the agency's old tracker into `data/backlinks.json`).
- Draft personalized outreach for the user to review and send. Never auto-send.
- After a link goes live, set its `status="live"` (or just re-run step 1 — the
  monitor will confirm it and capture the live anchor + rel).

## Guardrails
- Quality over quota — one relevant DR50 editorial link beats ten directory links.
- Keep exact-match anchors under the ceiling; lead with branded + naked-URL.
- No PBNs, no paid links that violate Google guidelines (paid placements that are
  links must be `rel="sponsored"` — track them honestly).
