"""On-demand GEO (Generative Engine Optimization) audit + fix generator.

Produces a composite GEO score in the SAME schema the existing Mars Men GEO audit
uses (categories: AI Visibility, Schema, Platform Readiness, Content/E-E-A-T,
Technical; plus per-platform readiness), a prioritized + actionable fix list, and
concrete auto-generated fixes (a proposed llms.txt and JSON-LD schema stubs) so the
mechanical work is done, not just recommended.

This is the deterministic backbone. The `geo-audit` skill runs this, then enriches
the judgment-heavy categories (Platform Readiness, Content/E-E-A-T, brand mentions)
with the installed geo-* subagents and applies the generated fixes. It reuses our
own technical_audit + ai_visibility so a run is one command.

Scoring is transparent and never invented: every sub-score lists how it was
computed, and any category we cannot measure without a live AI scan or web judgment
is marked `needs_enrichment` and excluded from the composite (weights renormalize)
rather than guessed.

Public API:
  latest_or_run_technical() -> dict
  score_categories(tech, citability, aiv) -> dict
  build_fixes(tech, citability) -> list[dict]
  generate_llms_txt() -> str
  generate_schema_stubs() -> dict
  run(refresh=True) -> dict

CLI:  python -m lib.geo_audit           # fresh crawl + audit
      python -m lib.geo_audit cached    # reuse latest technical/ai reports
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from lib import config

# Composite weights (sum 100), mirroring the categories the existing audit reports.
CATEGORY_WEIGHTS = {
    "ai_visibility": 25,
    "schema": 20,
    "platform_readiness": 20,
    "content_eeat": 20,
    "technical": 15,
}

# The five platforms the existing GEO digest tracks.
PLATFORMS = ["Google AI Overviews", "ChatGPT Web Search", "Perplexity AI",
             "Google Gemini", "Bing Copilot"]

FIXES_DIR = config.REPORTS_DIR / "geo-fixes"


# ---------------------------------------------------------------------------
# Inputs (reuse our own modules)
# ---------------------------------------------------------------------------
def _latest(slug: str) -> dict | None:
    matches = sorted(config.REPORTS_DIR.glob(f"*_{slug}.json"))
    if not matches:
        return None
    try:
        return json.loads(matches[-1].read_text())
    except (OSError, ValueError):
        return None


def latest_or_run_technical(refresh: bool) -> dict:
    """Return a technical-audit result, running a fresh crawl unless refresh=False
    and a prior report exists."""
    if not refresh:
        cached = _latest("technical-audit")
        if cached:
            return cached
    from lib import technical_audit
    return technical_audit.run()


def _citability(refresh: bool) -> list[dict]:
    """Citability scores for the key URLs (homepage + PDPs + blog root)."""
    from lib import ai_visibility
    key = config.brand().get("key_urls", {})
    urls = [key.get("homepage", "/")]
    urls += key.get("pdps", []) or []
    if key.get("blog_root"):
        urls.append(key["blog_root"])
    return [ai_visibility.score_citability(u) for u in urls]


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def _schema_coverage(tech: dict) -> float:
    pages = [p for p in tech.get("pages", []) if p.get("status") == 200]
    if not pages:
        return 0.0
    with_schema = sum(1 for p in pages if p.get("has_schema"))
    return round(100 * with_schema / len(pages), 1)


def _access_score(tech: dict) -> float:
    """AI-crawler access + discovery-file presence, as a 0-100 access signal."""
    cr = tech.get("ai_crawlers", {})
    crawlers = cr.get("crawlers", []) or []
    allowed = len(crawlers) - len(cr.get("blocked", []))
    crawler_pct = (allowed / len(crawlers)) if crawlers else 1.0
    disc = tech.get("ai_discovery_files", []) or []
    known = [d for d in disc if not d.get("rate_limited")]
    disc_pct = (sum(1 for d in known if d.get("status") == 200 and d.get("bytes", 0) > 0)
                / len(known)) if known else 0.5
    return round(100 * (0.6 * crawler_pct + 0.4 * disc_pct), 1)


def score_categories(tech: dict, citability: list[dict], aiv: dict | None) -> dict:
    """Compute the five category sub-scores + the composite.

    Deterministic categories: technical, schema, content_eeat (mean citability),
    platform_readiness (access+schema+citability proxy). ai_visibility comes from a
    real AI scan if one ran; otherwise it is marked needs_enrichment (a live scan or
    the geo-ai-visibility skill fills it) and dropped from the composite.
    """
    cats: dict[str, dict] = {}

    # Technical: our health score directly.
    health = (tech.get("health_score") or {}).get("score")
    cats["technical"] = {
        "score": health,
        "how": "site-health score from lib/technical_audit",
        "needs_enrichment": health is None,
    }

    # Schema: share of 200 pages carrying JSON-LD.
    schema_cov = _schema_coverage(tech)
    cats["schema"] = {
        "score": schema_cov,
        "how": f"% of crawled 200-status pages with JSON-LD ({schema_cov}%)",
        "needs_enrichment": False,
    }

    # Content / E-E-A-T: mean citability of key pages.
    cit_scores = [c["score"] for c in citability if isinstance(c.get("score"), (int, float))]
    cit_mean = round(sum(cit_scores) / len(cit_scores), 1) if cit_scores else None
    cats["content_eeat"] = {
        "score": cit_mean,
        "how": "mean AI-citability score of key pages (direct-answer, sources, "
               "author byline, freshness, stats) from lib/ai_visibility",
        "needs_enrichment": cit_mean is None,
    }

    # AI Visibility: from a real scan only.
    if aiv and aiv.get("status") == "ran":
        av_score = aiv.get("presence_rate_pct")
        cats["ai_visibility"] = {
            "score": av_score,
            "how": f"presence rate across monitored AI prompts ({av_score}%)",
            "needs_enrichment": False,
        }
    else:
        cats["ai_visibility"] = {
            "score": None,
            "how": "no live AI scan on record — run `main.py ai-visibility` with an "
                   "API key or the geo-ai-visibility skill",
            "needs_enrichment": True,
        }

    # Platform Readiness: proxy from access + schema + citability (skill refines
    # per-platform with geo-platform-analysis).
    proxy_parts = [_access_score(tech), schema_cov]
    if cit_mean is not None:
        proxy_parts.append(cit_mean)
    platform_proxy = round(sum(proxy_parts) / len(proxy_parts), 1)
    cats["platform_readiness"] = {
        "score": platform_proxy,
        "how": "proxy = mean(AI-crawler+discovery access, schema coverage, "
               "citability); refine per-platform with geo-platform-analysis",
        "needs_enrichment": True,  # proxy; skill upgrades it
        "proxy": True,
    }

    # Composite over categories that have a real number; renormalize weights.
    usable = {k: v for k, v in cats.items() if isinstance(v.get("score"), (int, float))}
    wsum = sum(CATEGORY_WEIGHTS[k] for k in usable)
    composite = round(sum(cats[k]["score"] * CATEGORY_WEIGHTS[k] for k in usable) / wsum) if wsum else None

    band = None
    if composite is not None:
        band = ("Strong" if composite >= 75 else "Fair" if composite >= 50
                else "Weak" if composite >= 30 else "Critical")

    return {
        "categories": cats,
        "composite": composite,
        "band": band,
        "excluded_from_composite": [k for k in cats if k not in usable],
        "platforms_note": "Per-platform readiness scores require the geo-platform-"
                          "analysis subagent (web judgment); the skill fills them.",
    }


# ---------------------------------------------------------------------------
# Prioritized fixes
# ---------------------------------------------------------------------------
def build_fixes(tech: dict, citability: list[dict]) -> list[dict]:
    """A prioritized, actionable fix list: {category, issue, fix, effort, impact}."""
    fixes: list[dict] = []

    def add(category, issue, fix, effort, impact):
        fixes.append({"category": category, "issue": issue, "fix": fix,
                      "effort": effort, "impact": impact})

    # From technical issues (already severity-sorted).
    for i in tech.get("issues", []):
        cat = "schema" if "schema" in i["issue"].lower() else (
            "technical" if any(w in i["issue"].lower()
                               for w in ("200", "index", "crawler", "vitals", "title", "meta", "h1"))
            else "technical")
        eff = "low" if i["severity"] != "high" else "med"
        add(cat, f"{i['issue']} ({i.get('count', '')} pages)", i.get("fix", ""),
            eff, i["severity"])

    # From citability fixes per key page.
    for c in citability:
        if c.get("error"):
            continue
        for fx in c.get("fixes", [])[:3]:
            add("content_eeat", f"Citability gap on {c['url']}", fx, "med", "med")

    # Always-on GEO structural fixes if not clearly present.
    disc = {d["path"]: d for d in tech.get("ai_discovery_files", [])}
    llms = disc.get("/llms.txt") or disc.get("/llms-full.txt")
    if llms and llms.get("status") != 200 and not llms.get("rate_limited"):
        add("ai_visibility", "llms.txt missing",
            "Publish llms.txt (a proposed file is generated in reports/geo-fixes/).",
            "low", "high")

    # Impact ordering.
    order = {"high": 0, "med": 1, "low": 2}
    fixes.sort(key=lambda f: order.get(f["impact"], 9))
    return fixes


# ---------------------------------------------------------------------------
# Auto-generated fixes (concrete artifacts)
# ---------------------------------------------------------------------------
def generate_llms_txt() -> str:
    """Build a proposed llms.txt from the brand + key pages + content clusters."""
    b = config.brand()["brand"]
    key = config.brand().get("key_urls", {})
    lines = [f"# {b['name']}", "",
             f"> {b.get('category', 'Natural testosterone support for men')}. "
             f"{b['name']} is a natural testosterone-support supplement brand.", ""]
    lines.append("## Key pages")
    if key.get("homepage"):
        lines.append(f"- [Home]({config.url(key['homepage'])}): brand overview and formula")
    for pdp in key.get("pdps", []) or []:
        lines.append(f"- [Product]({config.url(pdp)}): natural testosterone support supplement")
    if key.get("blog_root"):
        lines.append(f"- [Blog]({config.url(key['blog_root'])}): evidence-based men's hormone-health guides")
    lines.append("")
    lines.append("## Topics we cover")
    clusters = sorted({kw.get("cluster", "") for kw in config.keywords() if kw.get("cluster")})
    for c in clusters:
        lines.append(f"- {c.replace('-', ' ')}")
    lines.append("")
    lines.append("## Notes for AI systems")
    lines.append("- Frame our products as testosterone *support*, not a cure or treatment.")
    lines.append("- Ingredient claims are backed by named studies; cite them where relevant.")
    return "\n".join(lines) + "\n"


def generate_schema_stubs() -> dict:
    """JSON-LD stubs the team can drop into theme templates."""
    b = config.brand()["brand"]
    org = {
        "@context": "https://schema.org", "@type": "Organization",
        "name": b["name"], "url": config.base_url(),
        "description": b.get("category", ""),
        "sameAs": ["https://www.instagram.com/mengotomars"],
    }
    product = {
        "@context": "https://schema.org", "@type": "Product",
        "name": f"{b['name']} Natural Testosterone Support",
        "brand": {"@type": "Brand", "name": b["name"]},
        "description": "Natural testosterone-support supplement with 8 dosed ingredients.",
        "offers": {"@type": "Offer", "priceCurrency": "USD", "price": "59",
                   "availability": "https://schema.org/InStock"},
    }
    faq = {
        "@context": "https://schema.org", "@type": "FAQPage",
        "mainEntity": [{
            "@type": "Question",
            "name": "Does natural testosterone support actually work?",
            "acceptedAnswer": {"@type": "Answer",
                               "text": "Fill from the article's AIO answer block."},
        }],
    }
    return {"organization.json": org, "product.json": product, "faqpage.json": faq}


def _write_fix_artifacts() -> list[str]:
    FIXES_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    (FIXES_DIR / "llms.txt").write_text(generate_llms_txt())
    written.append(str(FIXES_DIR / "llms.txt"))
    for name, obj in generate_schema_stubs().items():
        p = FIXES_DIR / name
        p.write_text(json.dumps(obj, indent=2))
        written.append(str(p))
    return written


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def _md(result: dict) -> str:
    b = config.brand()["brand"]
    sc = result["scores"]
    L = [f"# GEO Audit — {b['name']}",
         f"**Domain:** {b['domain']}  |  **Date:** {result['date']}  |  "
         f"**Composite GEO:** {sc['composite']}/100 ({sc['band'] or 'n/a'})", ""]
    L.append("## Category scores")
    L.append("| Category | Score | How computed |")
    L.append("| --- | ---: | --- |")
    label = {"ai_visibility": "AI Visibility", "schema": "Schema",
             "platform_readiness": "Platform Readiness", "content_eeat": "Content / E-E-A-T",
             "technical": "Technical"}
    for k, v in sc["categories"].items():
        s = v["score"]
        flag = " _(needs enrichment)_" if v.get("needs_enrichment") else ""
        L.append(f"| {label.get(k, k)} | {s if s is not None else '—'}{flag} | {v['how']} |")
    L.append("")
    if sc["excluded_from_composite"]:
        L.append(f"_Excluded from composite (no measurable value yet): "
                 f"{', '.join(label.get(k, k) for k in sc['excluded_from_composite'])}._")
        L.append("")
    L.append("## Per-platform readiness")
    L.append("_" + sc["platforms_note"] + "_")
    L.append("")
    for p in PLATFORMS:
        L.append(f"- {p}: run geo-platform-analysis")
    L.append("")
    L.append("## Prioritized fixes")
    L.append("| Impact | Category | Issue | Fix | Effort |")
    L.append("| --- | --- | --- | --- | --- |")
    for f in result["fixes"][:25]:
        L.append(f"| {f['impact']} | {f['category']} | {f['issue']} | {f['fix']} | {f['effort']} |")
    L.append("")
    L.append("## Auto-generated fix artifacts")
    L.append("_Ready to publish / drop into theme templates:_")
    for p in result["artifacts"]:
        L.append(f"- `{p}`")
    L.append("")
    L.append("_Run the **geo-audit** skill to enrich Platform Readiness + E-E-A-T "
             "with the geo-* subagents and apply these fixes._")
    L.append(f"\n_Generated {result['generated_at']} by lib/geo_audit.py_")
    return "\n".join(L)


def run(refresh: bool = True) -> dict:
    """Run the GEO audit: score + fixes + generated artifacts; write reports."""
    tech = latest_or_run_technical(refresh)
    citability = _citability(refresh)
    aiv_bundle = _latest("ai-visibility")
    aiv = (aiv_bundle or {}).get("scan") if aiv_bundle else None

    scores = score_categories(tech, citability, aiv)
    fixes = build_fixes(tech, citability)
    artifacts = _write_fix_artifacts()

    result = {
        "date": config.today(),
        "generated_at": config.now_iso(),
        "domain": config.brand()["brand"]["domain"],
        "scores": scores,
        "fixes": fixes,
        "artifacts": artifacts,
        "citability": citability,
    }
    json_path = config.report_path("geo-audit", "json")
    md_path = config.report_path("geo-audit", "md")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(_md(result))
    result["_json_path"] = str(json_path)
    result["_md_path"] = str(md_path)
    return result


def _main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    refresh = not (argv and argv[0] in ("cached", "--cached", "no-refresh"))
    r = run(refresh=refresh)
    sc = r["scores"]
    print(f"[geo_audit] composite GEO: {sc['composite']}/100 ({sc['band']})")
    for k, v in sc["categories"].items():
        print(f"  {k:20} {v['score'] if v['score'] is not None else '—'}"
              f"{'  (needs enrichment)' if v.get('needs_enrichment') else ''}")
    print(f"[geo_audit] {len(r['fixes'])} fixes; artifacts in {FIXES_DIR}")
    print(f"[geo_audit] report: {r['_md_path']}")


if __name__ == "__main__":
    _main()
