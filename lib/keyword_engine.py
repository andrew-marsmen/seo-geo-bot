"""Keyword engine — turn the keyword universe into a scored, prioritized content plan.

Replaces the SEO agency's "Keyword & Content Strategy" + "Master Keyword
Research" tabs. Everything here is DETERMINISTIC planning + scoring — there are
NO LLM calls. The actual prose drafting is delegated to a Claude agent/skill that
consumes the briefs produced by `lib.content_briefs`; this module only decides
*what* to write, *when*, and *why* (the priority math).

Public functions:
    compliance_check(text)        -> dict   (reused by content_briefs)
    score_opportunity(kw)         -> dict
    build_plan(months, per_month) -> dict
    gap_keywords()                -> list
    run()                         -> dict

CLI:  python -m lib.keyword_engine
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from lib import config

# ---------------------------------------------------------------------------
# Tunable scoring weights (sum of the *_W weights = 100, the max raw score).
# Documented in score_opportunity().
# ---------------------------------------------------------------------------
VOLUME_W = 30          # log-scaled search volume
COMPETITION_W = 22     # lower competition = quicker win
INTENT_W = 25          # commercial/comparison convert; informational feeds AIO
RANKING_W = 13         # already has a target_url / current_position = quick win
LLM_W = 10             # more llm_prompts = more AI answer surface to capture

# competition label -> 0..1 (1.0 == best / least competitive)
_COMPETITION_SCALE = {
    "very_low": 1.00,
    "low": 0.80,
    "medium": 0.55,
    "high": 0.30,
    "very_high": 0.12,
}

# intent -> 0..1. For a DTC brand commercial/comparison are worth most, but
# informational still earns AI-Overview / citation surface so it is far from 0.
_INTENT_SCALE = {
    "commercial": 1.00,
    "comparison": 0.90,
    "branded": 0.75,
    "informational": 0.65,
}

# intent -> the page type the writer should build.
_PAGE_TYPE = {
    "commercial": "Product",
    "comparison": "Comparison",
    "branded": "Product",
    "informational": "Blog",
}

# Reference volume that maps to a full volume score (log scale). Mars Men's
# universe tops out ~14k; anything at/above this gets the full VOLUME_W.
_VOLUME_REF = 14000


# ---------------------------------------------------------------------------
# 1. Compliance
# ---------------------------------------------------------------------------
def compliance_check(text: str) -> dict:
    """Flag banned compliance terms in `text` and suggest preferred swaps.

    Pulls banned_terms + preferred_swaps from brand.compliance. Matching is
    case-insensitive and whole-word-ish (word boundaries) so "booster" flags but
    "boostery" or a substring inside another word does not.

    Returns: {"ok": bool, "violations": [{"term", "suggestion"}]}
    Reused by lib.content_briefs to vet titles/meta/AIO blocks.
    """
    compliance = config.brand()["brand"].get("compliance", {})
    banned = compliance.get("banned_terms", [])
    swaps = {k.lower(): v for k, v in compliance.get("preferred_swaps", {}).items()}

    violations: list[dict] = []
    seen: set[str] = set()
    lowered = text or ""
    for term in banned:
        # \b doesn't sit well next to spaces in multi-word terms, so anchor on
        # non-word boundaries via a manual lookaround-free pattern.
        pattern = r"(?<![\w])" + re.escape(term) + r"(?![\w])"
        if re.search(pattern, lowered, flags=re.IGNORECASE):
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            suggestion = swaps.get(key, "support" if "boost" in key else "(rephrase / remove)")
            violations.append({"term": term, "suggestion": suggestion})

    return {"ok": not violations, "violations": violations}


# ---------------------------------------------------------------------------
# 2. Opportunity scoring
# ---------------------------------------------------------------------------
def score_opportunity(kw: dict) -> dict:
    """Priority score 0-100 for a keyword dict.

    FORMULA (each component normalized to 0..1, multiplied by its weight):

      volume_score      = log10(1 + volume) / log10(1 + VOLUME_REF)   * VOLUME_W (30)
                          log-scaled so a 14k term isn't 100x a 140 term.
      competition_score = _COMPETITION_SCALE[competition]             * COMPETITION_W (22)
                          very_low=1.0 ... very_high=0.12 (lower comp = quicker win).
      intent_score      = _INTENT_SCALE[intent]                       * INTENT_W (25)
                          commercial 1.0 > comparison 0.9 > branded 0.75 > informational 0.65.
      ranking_score     = 1.0 if target_url set OR current_position present else 0.4
                          (an existing/assigned page is a faster win than net-new) * RANKING_W (13)
      llm_score         = min(1, n_llm_prompts / 2)                   * LLM_W (10)
                          more AI prompts = more answer surface to capture.

      score = round(sum of the five components)   # 0..100

    Returns the input fields needed downstream plus `score` and a `breakdown`.
    """
    volume = float(kw.get("volume", 0) or 0)
    competition = (kw.get("competition") or "medium").lower()
    intent = (kw.get("intent") or "informational").lower()
    n_prompts = len(kw.get("llm_prompts", []) or [])
    has_page = bool(kw.get("target_url")) or kw.get("current_position") is not None

    volume_score = (math.log10(1 + volume) / math.log10(1 + _VOLUME_REF)) if volume > 0 else 0.0
    volume_score = min(1.0, volume_score) * VOLUME_W

    competition_score = _COMPETITION_SCALE.get(competition, 0.55) * COMPETITION_W
    intent_score = _INTENT_SCALE.get(intent, 0.65) * INTENT_W
    ranking_score = (1.0 if has_page else 0.4) * RANKING_W
    llm_score = min(1.0, n_prompts / 2.0) * LLM_W

    total = volume_score + competition_score + intent_score + ranking_score + llm_score

    return {
        "keyword": kw["keyword"],
        "score": round(total),
        "breakdown": {
            "volume": round(volume_score, 1),
            "competition": round(competition_score, 1),
            "intent": round(intent_score, 1),
            "ranking": round(ranking_score, 1),
            "llm": round(llm_score, 1),
        },
    }


# ---------------------------------------------------------------------------
# 3. Gap keywords (read latest ai-visibility report if present)
# ---------------------------------------------------------------------------
def gap_keywords() -> list:
    """Surface keywords whose llm_prompts have a competitor present but Mars Men
    absent (the content-gap list), read from the most recent
    reports/*_ai-visibility.json.

    Returns a de-duplicated list of keyword strings (the gap keywords), most
    recent report wins. If no ai-visibility report exists, returns [] gracefully.
    """
    reports = sorted(config.REPORTS_DIR.glob("*_ai-visibility.json"))
    if not reports:
        return []
    latest = reports[-1]
    try:
        data = json.loads(Path(latest).read_text())
    except (OSError, ValueError):
        return []

    # The ai_visibility report nests the gap list under "scan".
    scan = data.get("scan", data)
    gap_list = scan.get("gap_list", []) or []

    gaps: list[str] = []
    seen: set[str] = set()
    for g in gap_list:
        kw = g.get("keyword")
        if kw and kw not in seen:
            seen.add(kw)
            gaps.append(kw)
    return gaps


# ---------------------------------------------------------------------------
# 4. Build the plan
# ---------------------------------------------------------------------------
def _page_type(intent: str) -> str:
    return _PAGE_TYPE.get((intent or "").lower(), "Blog")


def _primary_prompt(kw: dict) -> str:
    prompts = kw.get("llm_prompts", []) or []
    return prompts[0] if prompts else ""


def build_plan(months: int = 6, per_month: int | None = None) -> dict:
    """Rank all keywords by score and assign them into `months` buckets.

    - `per_month` defaults to targets.content_pieces_per_month.
    - Keywords flagged by gap_keywords() get a score bonus so they bubble up.
    - Within the ranked list we balance clusters/intents across months using a
      round-robin draft: highest-scoring item of each intent flows out first so
      every month gets a mix of informational / commercial / comparison rather
      than (e.g.) all comparison pieces stacking into month 6.

    Returns:
      {
        "generated": <date>, "months": N, "per_month": M,
        "gap_keywords": [...],
        "items": [ {month_index, keyword, intent, cluster, volume, competition,
                    score, target_url|"NEW", page_type, llm_prompts}, ... ],
        "by_month": { "0": [...], ... }
      }
    """
    if per_month is None:
        per_month = config.brand().get("targets", {}).get("content_pieces_per_month", 12)

    gaps = set(gap_keywords())

    # Score every keyword.
    scored: list[dict] = []
    for kw in config.keywords():
        s = score_opportunity(kw)
        score = s["score"]
        is_gap = kw["keyword"] in gaps
        if is_gap:
            score = min(100, score + 15)  # bubble gaps to the top
        scored.append({
            "keyword": kw["keyword"],
            "intent": (kw.get("intent") or "informational").lower(),
            "cluster": kw.get("cluster", ""),
            "volume": int(kw.get("volume", 0) or 0),
            "competition": kw.get("competition", "medium"),
            "score": score,
            "is_gap": is_gap,
            "target_url": kw.get("target_url") or "NEW",
            "page_type": _page_type(kw.get("intent")),
            "llm_prompts": list(kw.get("llm_prompts", []) or []),
            "primary_llm_prompt": _primary_prompt(kw),
            "secondary": list(kw.get("secondary", []) or []),
            "current_position": kw.get("current_position"),
        })

    capacity = months * per_month
    # Sort by score desc, gaps first on ties, then volume desc for stability.
    scored.sort(key=lambda x: (x["score"], x["is_gap"], x["volume"]), reverse=True)
    selected = scored[:capacity]

    # ---- Cluster/intent-balanced round-robin draft into months. ----
    # Bucket the selected items by intent (each bucket already score-sorted),
    # then deal them out month by month, rotating intents so each month mixes.
    intent_order = ["commercial", "comparison", "informational", "branded"]
    buckets: dict[str, list[dict]] = {i: [] for i in intent_order}
    for item in selected:
        buckets.setdefault(item["intent"], []).append(item)

    by_month: dict[int, list[dict]] = {m: [] for m in range(months)}
    # Deal: iterate slots month-major; for each slot pick the highest-scoring
    # item from the intent we've used least *in that month* (cluster balance).
    flat_remaining = list(selected)  # preserves global score order
    # quick lookup so we can pop by identity
    for m in range(months):
        month_clusters: set[str] = set()
        month_intents: list[str] = []
        for _ in range(per_month):
            if not flat_remaining:
                break
            # Prefer an item whose cluster isn't yet in this month, then whose
            # intent is least represented this month — both while staying as
            # high-scoring as possible (flat_remaining is score-ordered).
            pick_idx = _best_pick(flat_remaining, month_clusters, month_intents)
            item = flat_remaining.pop(pick_idx)
            planned = {
                "month_index": m,
                "keyword": item["keyword"],
                "intent": item["intent"],
                "cluster": item["cluster"],
                "volume": item["volume"],
                "competition": item["competition"],
                "score": item["score"],
                "is_gap": item["is_gap"],
                "target_url": item["target_url"],
                "page_type": item["page_type"],
                "llm_prompts": item["llm_prompts"],
                "primary_llm_prompt": item["primary_llm_prompt"],
                "secondary": item["secondary"],
            }
            by_month[m].append(planned)
            month_clusters.add(item["cluster"])
            month_intents.append(item["intent"])

    items = [p for m in range(months) for p in by_month[m]]

    return {
        "generated": config.today(),
        "months": months,
        "per_month": per_month,
        "capacity": capacity,
        "total_keywords": len(scored),
        "gap_keywords": sorted(gaps),
        "items": items,
        "by_month": {str(m): by_month[m] for m in range(months)},
    }


def _best_pick(remaining: list[dict], month_clusters: set[str],
               month_intents: list[str]) -> int:
    """Index into `remaining` (score-ordered) of the item that best balances the
    current month: prefer a new cluster, then an under-used intent, while
    staying near the top of the score order (we scan a small window).
    """
    if not remaining:
        return 0
    # Look at a window near the top so we don't sacrifice much score for balance.
    window = remaining[: min(len(remaining), 8)]
    best_i = 0
    best_key = None
    for i, item in enumerate(window):
        new_cluster = 0 if item["cluster"] in month_clusters else 1
        intent_count = month_intents.count(item["intent"])
        # higher new_cluster better; lower intent_count better; higher score better
        key = (new_cluster, -intent_count, item["score"])
        if best_key is None or key > best_key:
            best_key = key
            best_i = i
    return best_i


# ---------------------------------------------------------------------------
# 5. run() — write JSON + markdown grid + persist data/keyword_plan.json
# ---------------------------------------------------------------------------
def _markdown_grid(plan: dict) -> str:
    lines: list[str] = []
    lines.append(f"# Mars Men — Keyword & Content Plan ({plan['generated']})")
    lines.append("")
    lines.append(
        f"{plan['months']}-month plan · {plan['per_month']} pieces/month · "
        f"{len(plan['items'])} of {plan['total_keywords']} keywords scheduled."
    )
    if plan["gap_keywords"]:
        lines.append("")
        lines.append(
            "**AI-visibility gap keywords (prioritized):** "
            + ", ".join(plan["gap_keywords"])
        )
    lines.append("")
    lines.append(
        "| Month | Keyword | Intent | Vol | Comp | Score | Target | Page Type | Primary LLM Prompt |"
    )
    lines.append(
        "|------:|---------|--------|----:|------|------:|--------|-----------|--------------------|"
    )
    for it in plan["items"]:
        gap_flag = " 🔴" if it.get("is_gap") else ""
        target = it["target_url"]
        prompt = it.get("primary_llm_prompt", "") or "—"
        lines.append(
            f"| M{it['month_index'] + 1} | {it['keyword']}{gap_flag} | {it['intent']} | "
            f"{it['volume']} | {it['competition']} | {it['score']} | {target} | "
            f"{it['page_type']} | {prompt} |"
        )
    lines.append("")
    lines.append("_🔴 = AI-visibility content gap (competitor present, Mars Men absent)._")
    lines.append("")
    return "\n".join(lines)


def run(months: int = 6, per_month: int | None = None) -> dict:
    """Build the plan and write all artifacts.

    Writes:
      reports/<date>_keyword-plan.json
      reports/<date>_keyword-plan.md   (the Month|Keyword|... grid)
      data/keyword_plan.json           (consumed by lib.content_briefs)
    """
    plan = build_plan(months=months, per_month=per_month)

    json_path = config.report_path("keyword-plan", "json")
    md_path = config.report_path("keyword-plan", "md")
    data_path = config.data_path("keyword_plan.json")

    payload = json.dumps(plan, indent=2)
    json_path.write_text(payload)
    md_path.write_text(_markdown_grid(plan))
    data_path.write_text(payload)

    plan["report_json"] = str(json_path)
    plan["report_md"] = str(md_path)
    plan["data_json"] = str(data_path)
    return plan


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    gaps = gap_keywords()
    if gaps:
        print(f"[keyword_engine] {len(gaps)} gap keyword(s) from latest ai-visibility report.")
    else:
        print("[keyword_engine] no ai-visibility report found — scoring on fundamentals only.")
    plan = run()
    print(
        f"[keyword_engine] planned {len(plan['items'])} pieces across "
        f"{plan['months']} months ({plan['per_month']}/mo)."
    )
    # Show top 5 by score.
    top = sorted(plan["items"], key=lambda x: x["score"], reverse=True)[:5]
    for t in top:
        print(f"  [{t['score']:>3}] M{t['month_index'] + 1} {t['intent']:<13} {t['keyword']}")
    print(f"[keyword_engine] report JSON: {plan['report_json']}")
    print(f"[keyword_engine] report MD:   {plan['report_md']}")
    print(f"[keyword_engine] data:        {plan['data_json']}")


if __name__ == "__main__":
    _main()
