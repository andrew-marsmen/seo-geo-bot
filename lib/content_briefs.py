"""Content briefs — generate a complete, GEO-optimized brief per keyword.

A brief is the SPEC a writer or a Claude drafting agent fills in; this module
does NOT write prose (no LLM calls). It encodes the SEO agency's winning GEO
tactics deterministically:
  * a 40-60 word direct-answer / AI-Overview (AIO) block placed first,
  * question-style H2s mapped to the keyword's llm_prompts + People-Also-Ask,
  * named clinical-study citations (from brand.citable_studies),
  * JSON-LD schema recommendations,
  * a medical-reviewer byline (E-E-A-T),
  * internal links to money pages + sibling cluster articles,
  * compliance enforcement ("support" not "booster", no medical claims).

The downstream Claude drafting agent/skill consumes reports/briefs/<slug>.md and
writes the actual article; this module only produces the brief.

Public functions:
    studies_for(keyword, secondary)   -> list
    suggest_schema(intent, page_type) -> list
    internal_links(kw)                -> list
    build_brief(kw)                   -> dict
    build_month(month_index)          -> list
    run()                             -> list

CLI:  python -m lib.content_briefs
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from lib import config
from lib.keyword_engine import build_plan, compliance_check

BRIEFS_DIR = config.REPORTS_DIR / "briefs"

# Word-count targets by intent (agency norms).
_WORDCOUNT = {
    "informational": (1200, 1800),
    "commercial": (800, 1200),
    "comparison": (1000, 1500),
    "branded": (800, 1200),
}

# Medical-reviewer byline for E-E-A-T (generic; brand can override later).
_REVIEWER_BYLINE = "Medically reviewed by a licensed clinician (MD/DO) — Mars Men medical review board"

# Competitor names the comparison table can target.
def _competitors() -> list[str]:
    return config.brand().get("competitors", [])


# ---------------------------------------------------------------------------
# 1. Studies to cite
# ---------------------------------------------------------------------------
def studies_for(keyword: str, secondary: list[str] | None = None) -> list:
    """Match brand.citable_studies by ingredient name appearing in the keyword
    or any secondary term. Returns a list of
    {"ingredient", "refs": [...]} for every ingredient mentioned.
    """
    secondary = secondary or []
    haystack = " ".join([keyword] + list(secondary)).lower()
    out: list[dict] = []
    for study in config.brand().get("citable_studies", []):
        ingredient = study.get("ingredient", "").lower()
        if not ingredient:
            continue
        # whole-word-ish match on the ingredient name
        pattern = r"(?<![\w])" + re.escape(ingredient) + r"(?![\w])"
        if re.search(pattern, haystack):
            out.append({"ingredient": study["ingredient"], "refs": list(study.get("refs", []))})
    return out


# ---------------------------------------------------------------------------
# 2. Schema recommendations
# ---------------------------------------------------------------------------
def suggest_schema(intent: str, page_type: str) -> list:
    """Recommend JSON-LD @types for the page.

    informational -> Article + FAQPage
    commercial/comparison -> Product + Review
    (+ Organization sitewide always, + BreadcrumbList for nav).
    """
    intent = (intent or "").lower()
    types = ["Organization", "BreadcrumbList"]
    if intent == "informational":
        types += ["Article", "FAQPage"]
    elif intent in ("commercial", "comparison", "branded"):
        types += ["Product", "Review", "FAQPage"]
    else:
        types += ["Article"]
    # de-dup, stable order
    seen: set[str] = set()
    ordered: list[str] = []
    for t in types:
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    return ordered


# ---------------------------------------------------------------------------
# 3. Internal links
# ---------------------------------------------------------------------------
def internal_links(kw: dict) -> list:
    """Pick money pages from brand.key_urls + sibling cluster articles to link.

    Returns a list of {"label", "url", "type"} where type is
    money | sibling. Money pages: homepage + PDPs. Siblings: other keywords in
    the same cluster (links to their target_url if set, else a slug suggestion).
    """
    key_urls = config.brand().get("key_urls", {})
    links: list[dict] = []

    # Money pages.
    home = key_urls.get("homepage")
    if home:
        links.append({"label": "Mars Men homepage", "url": config.url(home), "type": "money"})
    for pdp in key_urls.get("pdps", []):
        label = pdp.rstrip("/").split("/")[-1].replace("-", " ").title()
        links.append({"label": f"Shop: {label}", "url": config.url(pdp), "type": "money"})

    # Sibling cluster articles.
    cluster = kw.get("cluster", "")
    this_kw = kw.get("keyword")
    for other in config.keywords():
        if other.get("cluster") != cluster or other.get("keyword") == this_kw:
            continue
        target = other.get("target_url")
        url = config.url(target) if target else f"{config.url(config.brand()['key_urls'].get('blog_root', '/'))}{_slugify(other['keyword'])}"
        links.append({
            "label": other["keyword"],
            "url": url,
            "type": "sibling",
        })
    # cap siblings to 4 to keep briefs focused
    money = [l for l in links if l["type"] == "money"]
    siblings = [l for l in links if l["type"] == "sibling"][:4]
    return money + siblings


# ---------------------------------------------------------------------------
# Brief building helpers
# ---------------------------------------------------------------------------
def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:70]


def _comparison_competitor(kw: dict) -> str | None:
    """For comparison intent, find the named competitor in the keyword."""
    kwl = kw["keyword"].lower()
    for comp in _competitors():
        # competitor strings can be verbose ("TRT (testosterone replacement therapy)")
        short = comp.split("(")[0].strip().lower()
        if short and short in kwl:
            return comp
    return None


def _title_options(kw: dict) -> list[str]:
    """Keyword-led title options, 50-60 chars target, compliance-aware."""
    keyword = kw["keyword"]
    title_kw = keyword[:1].upper() + keyword[1:]
    intent = (kw.get("intent") or "").lower()
    year = config.today()[:4]
    opts: list[str]
    if intent == "comparison":
        comp = _comparison_competitor(kw) or "the alternatives"
        opts = [
            f"Mars Men vs {comp.split('(')[0].strip()}: An Honest Comparison",
            f"{title_kw}: Which Testosterone Support Wins?",
            f"Compared: {title_kw} ({year})",
        ]
    elif intent in ("commercial", "branded"):
        opts = [
            f"{title_kw}: What Actually Works ({year})",
            f"Best {title_kw} for Men, Backed by Research",
            f"{title_kw} — A Science-Based Buyer's Guide",
        ]
    else:
        opts = [
            f"{title_kw}? What the Research Says",
            f"{title_kw}: A Clinician-Reviewed Guide",
            f"{title_kw} — Evidence, Causes & What Helps",
        ]
    # Apply preferred swaps for any banned terms slipping in.
    return [_apply_swaps(o) for o in opts]


def _apply_swaps(text: str) -> str:
    """Replace banned terms with preferred swaps (compliance auto-fix)."""
    swaps = config.brand()["brand"].get("compliance", {}).get("preferred_swaps", {})
    out = text
    # longer keys first so "testosterone booster" beats "booster"
    for term in sorted(swaps, key=len, reverse=True):
        out = re.sub(
            r"(?<![\w])" + re.escape(term) + r"(?![\w])",
            swaps[term],
            out,
            flags=re.IGNORECASE,
        )
    return out


def _meta_description(kw: dict, studies: list) -> str:
    """140-155 char meta description, compliance-swapped."""
    keyword = kw["keyword"]
    ingredient_hook = ""
    if studies:
        ingredient_hook = f" Backed by research on {studies[0]['ingredient']}."
    base = (
        f"{keyword[:1].upper() + keyword[1:]} explained: what the science shows, "
        f"how Mars Men supports healthy testosterone, and what to expect."
        f"{ingredient_hook}"
    )
    base = _apply_swaps(base)
    if len(base) > 155:
        base = base[:152].rstrip() + "..."
    return base


def _aio_block(kw: dict, studies: list) -> str:
    """The 40-60 word direct-answer / AI-Overview block (a TEMPLATE with
    placeholders for the writer). Directly answers the primary llm_prompt.
    """
    prompts = kw.get("llm_prompts", []) or []
    question = prompts[0] if prompts else kw["keyword"]
    study_cite = "{{CITE_STUDY}}"
    if studies:
        first = studies[0]
        ref = first["refs"][0] if first["refs"] else "a peer-reviewed study"
        study_cite = f"{first['ingredient']} ({ref})"
    # NOTE: this is instructional template text, not publishable copy, so we do
    # NOT run _apply_swaps on it — the word "booster" must survive verbatim so the
    # writer is told what to avoid. The writer's prose is what gets compliance-checked.
    template = (
        f"[AIO ANSWER — 40-60 words, lead the page with this. Answer \"{question}\" "
        f"directly in the first sentence, in plain language. Use Mars Men's "
        f"\"support\" framing (never \"booster\" and no medical claims), then cite "
        f"{study_cite}. Writer: fill the bracketed facts, keep it 40-60 words, "
        f"no outcome promises.]"
    )
    return template


def _h2_outline(kw: dict, comparison_comp: str | None) -> list[str]:
    """Question-style H2s mapped to llm_prompts + People-Also-Ask scaffolding."""
    h2s: list[str] = []
    for p in kw.get("llm_prompts", []) or []:
        h2s.append(p)  # llm_prompts are already question-shaped
    intent = (kw.get("intent") or "").lower()
    keyword = kw["keyword"]
    # People-Also-Ask style additions per intent.
    if intent == "comparison" and comparison_comp:
        short = comparison_comp.split("(")[0].strip()
        h2s += [
            f"How does Mars Men compare to {short} on ingredients?",
            f"Mars Men vs {short}: cost, safety, and who each is for",
            f"Is Mars Men a safe natural alternative to {short}?",
        ]
    elif intent in ("commercial", "branded"):
        h2s += [
            f"What should you look for in {keyword}?",
            "Which ingredients have real clinical evidence?",
            "How does Mars Men support healthy testosterone?",
            "How long until you notice results, and what to expect",
        ]
    else:  # informational
        h2s += [
            "What does the clinical evidence actually show?",
            "What lifestyle factors matter most?",
            "When should you see a clinician?",
            "How Mars Men supports healthy testosterone naturally",
        ]
    # de-dup preserving order
    seen: set[str] = set()
    out: list[str] = []
    for h in h2s:
        k = h.lower().strip()
        if k not in seen:
            seen.add(k)
            out.append(h)
    return out


def _comparison_table_spec(kw: dict, comp: str | None) -> dict | None:
    """Spec for a Mars Men vs <competitor> table (comparison intent only)."""
    if (kw.get("intent") or "").lower() != "comparison":
        return None
    competitor = comp or "Competitor"
    short = competitor.split("(")[0].strip()
    return {
        "title": f"Mars Men vs {short}",
        "columns": ["Attribute", "Mars Men", short],
        "rows": [
            "Approach (natural support vs. its category)",
            "Key ingredients",
            "Clinical evidence cited",
            "Prescription required?",
            "Typical monthly cost",
            "Side-effect profile",
            "Best for (who should choose it)",
        ],
        "note": (
            "Keep claims factual and sourced; frame Mars Men as 'support', never "
            "as a cure/treatment. Do not disparage prescription options — present "
            "trade-offs neutrally and route clinically low-T readers to a clinician."
        ),
    }


def _outbound_study_links(studies: list) -> list:
    """Outbound authority links the writer must add for each cited study."""
    out: list[dict] = []
    for s in studies:
        for ref in s["refs"]:
            out.append({
                "ingredient": s["ingredient"],
                "ref": ref,
                "note": f"Link {ref} to its PubMed/DOI page (authority/E-E-A-T signal).",
            })
    return out


# ---------------------------------------------------------------------------
# 4. Build one brief
# ---------------------------------------------------------------------------
def build_brief(kw: dict) -> dict:
    """Produce a full GEO-optimized content brief for a keyword dict.

    `kw` may be a raw keywords.yaml entry OR a planned item from
    keyword_plan.json (both carry keyword/intent/secondary/llm_prompts).
    """
    keyword = kw["keyword"]
    intent = (kw.get("intent") or "informational").lower()
    page_type = kw.get("page_type") or {
        "commercial": "Product", "comparison": "Comparison",
        "branded": "Product", "informational": "Blog",
    }.get(intent, "Blog")
    secondary = list(kw.get("secondary", []) or [])
    cluster = kw.get("cluster", "")

    studies = studies_for(keyword, secondary)
    comp = _comparison_competitor(kw)

    titles = _title_options(kw)
    meta = _meta_description(kw, studies)
    slug = _slugify(keyword)
    aio = _aio_block(kw, studies)
    h2s = _h2_outline(kw, comp)
    schema = suggest_schema(intent, page_type)
    links = internal_links(kw)
    outbound = _outbound_study_links(studies)
    wc_lo, wc_hi = _WORDCOUNT.get(intent, (1200, 1800))
    table = _comparison_table_spec(kw, comp)

    # Compliance: vet titles + meta, auto-suggesting swaps.
    title_checks = [{"title": t, **compliance_check(t)} for t in titles]
    meta_check = compliance_check(meta)

    compliance_rules = config.brand()["brand"].get("compliance", {}).get("rules", [])
    checklist = [
        'Use "support" / "may help" framing — never "booster" or "boost testosterone".',
        "No medical claims, cures, treatments, or guaranteed outcomes.",
        "Route clinically low-T / severe-symptom readers to a licensed clinician.",
        "Every efficacy statement is tied to a named, linked study.",
        "Include the medical-reviewer byline for E-E-A-T.",
        "AIO block is 40-60 words and leads the page.",
    ] + compliance_rules

    return {
        "keyword": keyword,
        "intent": intent,
        "cluster": cluster,
        "page_type": page_type,
        "slug": slug,
        "url_suggestion": f"{config.brand()['key_urls'].get('blog_root', '/')}{slug}"
        if intent in ("informational",) or kw.get("target_url") in (None, "", "NEW")
        else kw.get("target_url"),
        "title_options": titles,
        "title_compliance": title_checks,
        "meta_description": meta,
        "meta_compliance": meta_check,
        "aio_answer_block": aio,
        "h2_outline": h2s,
        "primary_llm_prompt": (kw.get("llm_prompts") or [""])[0],
        "secondary_keywords": secondary,
        "required_entities": secondary + ([s["ingredient"] for s in studies]),
        "studies_to_cite": studies,
        "schema": schema,
        "internal_links": links,
        "outbound_links": outbound,
        "word_count": {"min": wc_lo, "max": wc_hi},
        "reviewer_byline": _REVIEWER_BYLINE,
        "comparison_table": table,
        "compliance_checklist": checklist,
        "score": kw.get("score"),
        "is_gap": kw.get("is_gap", False),
    }


# ---------------------------------------------------------------------------
# Markdown rendering of a brief (writer/agent-facing)
# ---------------------------------------------------------------------------
def _brief_markdown(b: dict) -> str:
    L: list[str] = []
    L.append(f"# Content Brief — {b['keyword']}")
    L.append("")
    gap = " · **AI-VISIBILITY GAP** (competitor present, Mars Men absent)" if b["is_gap"] else ""
    score = f" · priority score {b['score']}" if b.get("score") is not None else ""
    L.append(f"_Intent: **{b['intent']}** · Cluster: {b['cluster']} · Page type: {b['page_type']}{score}{gap}_")
    L.append("")
    L.append(f"**Target URL:** `{b['url_suggestion']}`  ")
    L.append(f"**URL slug:** `{b['slug']}`  ")
    L.append(f"**Word count:** {b['word_count']['min']}–{b['word_count']['max']} words  ")
    L.append(f"**Byline (E-E-A-T):** {b['reviewer_byline']}")
    L.append("")

    # Titles
    L.append("## Title options (50–60 chars, keyword-led)")
    for tc in b["title_compliance"]:
        flag = "" if tc["ok"] else f"  ⚠️ compliance: {', '.join(v['term'] + '→' + v['suggestion'] for v in tc['violations'])}"
        L.append(f"- {tc['title']} ({len(tc['title'])} chars){flag}")
    L.append("")

    # Meta
    L.append("## Meta description (140–155 chars)")
    mflag = "" if b["meta_compliance"]["ok"] else f"  ⚠️ {b['meta_compliance']['violations']}"
    L.append(f"> {b['meta_description']} ({len(b['meta_description'])} chars){mflag}")
    L.append("")

    # AIO block
    L.append("## AIO answer block (place FIRST, 40–60 words)")
    L.append(f"> {b['aio_answer_block']}")
    L.append("")
    L.append(f"_Directly answers the primary LLM prompt:_ **{b['primary_llm_prompt']}**")
    L.append("")

    # H2 outline
    L.append("## H2 outline (question-style, mapped to LLM prompts + PAA)")
    for i, h in enumerate(b["h2_outline"], 1):
        L.append(f"{i}. ## {h}")
    L.append("")

    # Comparison table
    if b["comparison_table"]:
        t = b["comparison_table"]
        L.append(f"## Comparison table spec — {t['title']}")
        L.append("")
        L.append("| " + " | ".join(t["columns"]) + " |")
        L.append("|" + "|".join(["---"] * len(t["columns"])) + "|")
        for row in t["rows"]:
            L.append(f"| {row} | _fill_ | _fill_ |")
        L.append("")
        L.append(f"_{t['note']}_")
        L.append("")

    # Entities / secondary
    L.append("## Required entities & secondary keywords")
    if b["required_entities"]:
        for e in dict.fromkeys(b["required_entities"]):
            L.append(f"- {e}")
    else:
        L.append("- (none specified)")
    L.append("")

    # Studies
    L.append("## Clinical studies to cite (named)")
    if b["studies_to_cite"]:
        for s in b["studies_to_cite"]:
            L.append(f"- **{s['ingredient']}**: {', '.join(s['refs'])}")
    else:
        L.append("- No ingredient-matched studies. Cite general, peer-reviewed sources and link them.")
    L.append("")

    # Schema
    L.append("## Recommended schema (JSON-LD)")
    L.append("- " + ", ".join(b["schema"]))
    L.append("")

    # Links
    L.append("## Internal links (link to money pages + siblings)")
    for l in b["internal_links"]:
        L.append(f"- [{l['type']}] {l['label']} — {l['url']}")
    L.append("")
    if b["outbound_links"]:
        L.append("## Outbound study links (authority / E-E-A-T)")
        for o in b["outbound_links"]:
            L.append(f"- {o['ingredient']}: {o['ref']} — {o['note']}")
        L.append("")

    # Compliance
    L.append("## Compliance checklist")
    for c in b["compliance_checklist"]:
        L.append(f"- [ ] {c}")
    L.append("")
    L.append("---")
    L.append("_Brief generated by lib.content_briefs (deterministic). Prose drafting "
             "is performed by a Claude agent/skill that consumes this file._")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 5. Build a month of briefs
# ---------------------------------------------------------------------------
def _load_plan() -> dict:
    path = config.data_path("keyword_plan.json")
    if path.exists():
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    return build_plan()


def build_month(month_index: int = 0) -> list:
    """Build briefs for every planned item in `month_index`.

    Reads data/keyword_plan.json (or builds a plan if absent), writes each brief
    to reports/briefs/<slug>.md, a combined data/content_briefs_<month>.json, and
    reports/briefs/INDEX.md with the agency-style status tracker.

    Returns the list of brief dicts.
    """
    BRIEFS_DIR.mkdir(parents=True, exist_ok=True)
    plan = _load_plan()
    by_month = plan.get("by_month", {})
    items = by_month.get(str(month_index)) or [
        it for it in plan.get("items", []) if it.get("month_index") == month_index
    ]

    briefs: list[dict] = []
    written_paths: list[str] = []
    for item in items:
        brief = build_brief(item)
        md = _brief_markdown(brief)
        out_path = BRIEFS_DIR / f"{brief['slug']}.md"
        out_path.write_text(md)
        brief["_md_path"] = str(out_path)
        written_paths.append(str(out_path))
        briefs.append(brief)

    # Combined JSON for the month.
    combined = config.data_path(f"content_briefs_{month_index}.json")
    combined.write_text(json.dumps(
        {"month_index": month_index, "generated": config.today(), "briefs": briefs},
        indent=2,
    ))

    # INDEX.md content tracker.
    _write_index(month_index, briefs)

    return briefs


def _write_index(month_index: int, briefs: list) -> None:
    L: list[str] = []
    L.append(f"# Content Briefs — Month {month_index + 1} ({config.today()})")
    L.append("")
    L.append(f"{len(briefs)} briefs. Status mirrors the agency content tracker.")
    L.append("")
    L.append("| # | Keyword | Intent | Page Type | Score | Brief | Draft | QA | Published | File |")
    L.append("|--:|---------|--------|-----------|------:|:-----:|:-----:|:--:|:---------:|------|")
    for i, b in enumerate(briefs, 1):
        score = b.get("score", "—")
        gap = " 🔴" if b.get("is_gap") else ""
        L.append(
            f"| {i} | {b['keyword']}{gap} | {b['intent']} | {b['page_type']} | {score} "
            f"| ✓ | ☐ | ☐ | ☐ | [{b['slug']}.md]({b['slug']}.md) |"
        )
    L.append("")
    L.append("_Brief ✓ = spec ready · Draft ☐ = writer/agent in progress · "
             "QA ☐ = compliance + medical review · Published ☐ = live._")
    L.append("")
    (BRIEFS_DIR / "INDEX.md").write_text("\n".join(L))


# ---------------------------------------------------------------------------
# 6. run()
# ---------------------------------------------------------------------------
def run() -> list:
    """Build month 0's briefs (the default monthly content batch)."""
    return build_month(0)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    briefs = run()
    print(f"[content_briefs] built {len(briefs)} briefs -> {BRIEFS_DIR}")
    for b in briefs:
        flag = " [GAP]" if b.get("is_gap") else ""
        print(f"  - {b['slug']}.md  ({b['intent']}, score {b.get('score')}){flag}")
    print(f"[content_briefs] index: {BRIEFS_DIR / 'INDEX.md'}")
    print(f"[content_briefs] combined JSON: {config.data_path('content_briefs_0.json')}")


if __name__ == "__main__":
    _main()
