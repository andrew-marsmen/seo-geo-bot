"""Schema + on-page fixer — turn the technical crawl into concrete per-page fixes.

The technical audit finds pages with no JSON-LD, missing/off-length titles+meta,
and bad H1s (46 pages had zero schema — the single biggest score + AI-citability
lever). This module generates the actual fixes per page:

  * per-page JSON-LD (Organization+WebSite for the homepage, Product for PDPs,
    Article/BlogPosting + FAQPage for blog posts, WebPage otherwise), keyword-aware
    where a URL maps to a tracked keyword,
  * compliant title rewrites (30-60 chars) and meta descriptions (70-160 chars) for
    pages that need them ("support" not "booster", no em dashes, no medical claims),
  * an H1 note where a page has zero or multiple H1s.

Artifacts land in reports/onpage-fixes/: one <slug>.json of JSON-LD per page plus a
fixes.md table the team works through. Reuses the latest technical-audit crawl and
the compliance swaps from lib.content_briefs.

Public API:
  page_type(url) -> str
  keyword_for(url) -> dict | None
  schema_for(page, kw) -> list[dict]
  title_fix(page, kw) -> str | None
  meta_fix(page, kw) -> str | None
  build(pages=None) -> dict
  run(refresh=False) -> dict

CLI:  python -m lib.onpage_fixer            # use latest technical crawl
      python -m lib.onpage_fixer refresh    # re-crawl first
"""
from __future__ import annotations

import json
import re
import sys
from urllib.parse import urlparse

from lib import config
from lib.content_briefs import _apply_swaps  # compliance swaps (booster->support etc.)
from lib.keyword_engine import compliance_check

FIXES_DIR = config.REPORTS_DIR / "onpage-fixes"
TITLE_MIN, TITLE_MAX = 30, 60
META_MIN, META_MAX = 70, 160


# ---------------------------------------------------------------------------
# Page classification + keyword mapping
# ---------------------------------------------------------------------------
def page_type(url: str) -> str:
    path = urlparse(url).path.rstrip("/") or "/"
    if path == "/":
        return "homepage"
    if "/products/" in path:
        return "product"
    if "/blogs/" in path or "/blog/" in path:
        # a blog *article* has a slug after the blog handle; the blog root does not
        parts = [p for p in path.split("/") if p]
        return "article" if len(parts) >= 3 else "blog_root"
    if "/collections/" in path:
        return "collection"
    if "/pages/" in path:
        return "page"
    return "other"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:70]


def _kw_index() -> dict:
    """Map normalized target_url path -> keyword dict, plus slug -> keyword."""
    idx = {}
    for kw in config.keywords():
        t = kw.get("target_url")
        if t:
            idx[urlparse(config.url(t)).path.rstrip("/")] = kw
        idx.setdefault("slug:" + _slugify(kw["keyword"]), kw)
    return idx


def keyword_for(url: str, idx: dict | None = None) -> dict | None:
    idx = idx if idx is not None else _kw_index()
    path = urlparse(url).path.rstrip("/")
    if path in idx:
        return idx[path]
    # blog article: match the last path segment (slug) against keyword slugs
    slug = path.split("/")[-1]
    return idx.get("slug:" + slug)


# ---------------------------------------------------------------------------
# JSON-LD generation
# ---------------------------------------------------------------------------
def _faq_from_kw(kw: dict) -> dict | None:
    prompts = (kw or {}).get("llm_prompts") or []
    if not prompts:
        return None
    return {
        "@context": "https://schema.org", "@type": "FAQPage",
        "mainEntity": [{
            "@type": "Question", "name": p,
            "acceptedAnswer": {"@type": "Answer",
                               "text": "Fill from the article's 40-60 word AIO answer block."},
        } for p in prompts[:5]],
    }


def schema_for(page: dict, kw: dict | None) -> list[dict]:
    b = config.brand()["brand"]
    url = page.get("final_url") or page.get("url")
    ptype = page_type(url)
    # Never let a banned term (e.g. the live "booster" title) leak into schema.
    title = _apply_swaps(page.get("title") or b["name"])
    out: list[dict] = []

    if ptype == "homepage":
        out.append({"@context": "https://schema.org", "@type": "Organization",
                    "name": b["name"], "url": config.base_url(),
                    "description": b.get("category", "")})
        out.append({"@context": "https://schema.org", "@type": "WebSite",
                    "name": b["name"], "url": config.base_url()})
    elif ptype == "product":
        out.append({"@context": "https://schema.org", "@type": "Product",
                    "name": title, "url": url,
                    "brand": {"@type": "Brand", "name": b["name"]},
                    "description": "Natural testosterone-support supplement with 8 dosed ingredients.",
                    "offers": {"@type": "Offer", "priceCurrency": "USD", "price": "59",
                               "availability": "https://schema.org/InStock", "url": url}})
    elif ptype == "article":
        out.append({"@context": "https://schema.org", "@type": "BlogPosting",
                    "headline": title[:110], "url": url,
                    "author": {"@type": "Organization", "name": b["name"]},
                    "publisher": {"@type": "Organization", "name": b["name"]},
                    "description": page.get("meta_description") or ""})
        faq = _faq_from_kw(kw)
        if faq:
            out.append(faq)
    elif ptype in ("collection",):
        out.append({"@context": "https://schema.org", "@type": "CollectionPage",
                    "name": title, "url": url})
    else:
        out.append({"@context": "https://schema.org", "@type": "WebPage",
                    "name": title, "url": url})
    return out


# ---------------------------------------------------------------------------
# Title + meta rewrites (only when needed; compliant, no em dashes)
# ---------------------------------------------------------------------------
def _needs_title(page: dict) -> bool:
    """A title needs a rewrite if it is missing, off-length, OR uses a banned term
    (the live product title uses 'Booster', which must be fixed, not propagated)."""
    t = page.get("title")
    if not t:
        return True
    if not (TITLE_MIN <= len(t) <= TITLE_MAX):
        return True
    return not compliance_check(t)["ok"]


def _needs_meta(page: dict) -> bool:
    if not (META_MIN <= (page.get("meta_desc_len") or 0) <= META_MAX):
        return True
    return not compliance_check(page.get("meta_description") or "")["ok"]


def title_fix(page: dict, kw: dict | None) -> str | None:
    if not _needs_title(page):
        return None
    b = config.brand()["brand"]["name"]
    ptype = page_type(page.get("final_url") or page.get("url"))
    # Homepage + product get brand-led titles regardless of any keyword mapping.
    if ptype == "homepage":
        base = f"{b}: Natural Testosterone Support for Men"
    elif ptype == "product":
        base = f"{b} Natural Testosterone Support ({config.today()[:4]})"
    elif kw:
        k = kw["keyword"]
        base = f"{k[:1].upper() + k[1:]}: What the Research Shows"
    else:
        base = _apply_swaps((page.get("title") or b).strip()) or b
    base = _apply_swaps(base)
    if len(base) > TITLE_MAX:
        base = base[:TITLE_MAX].rstrip()
    # pad short titles with the brand for context
    if len(base) < TITLE_MIN and b.lower() not in base.lower():
        base = f"{base} | {b}"[:TITLE_MAX]
    return base


def meta_fix(page: dict, kw: dict | None) -> str | None:
    if not _needs_meta(page):
        return None
    b = config.brand()["brand"]["name"]
    ptype = page_type(page.get("final_url") or page.get("url"))
    if kw and ptype not in ("homepage", "product"):
        k = kw["keyword"]
        base = (f"{k[:1].upper() + k[1:]} explained: what the science shows and how "
                f"{b} supports healthy testosterone naturally. Evidence-based, no hype.")
    else:
        base = (f"{b} makes a natural testosterone-support supplement with 8 dosed, "
                f"research-backed ingredients. See how it supports healthy testosterone.")
    base = _apply_swaps(base)
    if len(base) > META_MAX:
        base = base[:META_MAX - 3].rstrip() + "..."
    return base


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def _latest_technical() -> dict | None:
    m = sorted(config.REPORTS_DIR.glob("*_technical-audit.json"))
    if not m:
        return None
    try:
        return json.loads(m[-1].read_text())
    except (OSError, ValueError):
        return None


_ASSET_RE = re.compile(r"\.(jpg|jpeg|png|gif|webp|svg|css|js|pdf|ico|woff2?|mp4|xml|txt|json)(\?|$)", re.I)


def _is_real_page(url: str, brand_host: str) -> bool:
    """Only same-host HTML pages — skip CDN/off-host URLs and asset files."""
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host != brand_host:
        return False
    if "/cdn/" in url or _ASSET_RE.search(url):
        return False
    return True


def build(pages: list[dict] | None = None) -> dict:
    if pages is None:
        tech = _latest_technical()
        pages = (tech or {}).get("pages", [])
    idx = _kw_index()
    brand_host = config.brand()["brand"]["domain"].lower()
    if brand_host.startswith("www."):
        brand_host = brand_host[4:]
    FIXES_DIR.mkdir(parents=True, exist_ok=True)

    scanned = 0
    fixes: list[dict] = []
    for p in pages:
        if p.get("status") != 200:
            continue
        url = p.get("final_url") or p.get("url")
        if not _is_real_page(url, brand_host):
            continue
        scanned += 1
        kw = keyword_for(url, idx)
        ptype = page_type(url)

        needs_schema = not p.get("has_schema")
        schema = schema_for(p, kw) if needs_schema else []
        tfix = title_fix(p, kw)
        mfix = meta_fix(p, kw)
        h1_note = None
        if p.get("h1_count") == 0:
            h1_note = "Add exactly one H1 with the primary topic."
        elif (p.get("h1_count") or 0) > 1:
            h1_note = f"Reduce to one H1 (found {p['h1_count']})."

        if not (needs_schema or tfix or mfix or h1_note):
            continue

        slug = _slugify(urlparse(url).path) or "home"
        if schema:
            (FIXES_DIR / f"{slug}.json").write_text(
                json.dumps(schema if len(schema) > 1 else schema[0], indent=2))

        # compliance sanity on generated copy
        tcheck = compliance_check(tfix or "")
        mcheck = compliance_check(mfix or "")

        fixes.append({
            "url": url, "type": ptype,
            "keyword": (kw or {}).get("keyword"),
            "schema_added": [s["@type"] for s in schema],
            "title_fix": tfix, "title_ok": tcheck["ok"],
            "meta_fix": mfix, "meta_ok": mcheck["ok"],
            "h1_note": h1_note,
            "schema_file": f"onpage-fixes/{slug}.json" if schema else None,
        })

    return {"date": config.today(), "generated_at": config.now_iso(),
            "pages_scanned": scanned,
            "pages_fixed": len(fixes), "fixes": fixes}


def _md(result: dict) -> str:
    L = [f"# On-Page + Schema Fixes — {config.brand()['brand']['name']}",
         f"**Date:** {result['date']}  |  **Pages needing fixes:** "
         f"{result['pages_fixed']} of {result['pages_scanned']} scanned", "",
         "Per-page JSON-LD is written to `reports/onpage-fixes/<slug>.json`. "
         "Drop each into the matching Shopify template; apply the title/meta rewrites.",
         "",
         "| URL | Type | Schema added | Title rewrite | Meta rewrite | H1 |",
         "| --- | --- | --- | --- | --- | --- |"]
    for f in result["fixes"]:
        L.append(f"| {f['url']} | {f['type']} | {', '.join(f['schema_added']) or '—'} "
                 f"| {f['title_fix'] or '—'} | {(f['meta_fix'] or '—')[:60]} "
                 f"| {f['h1_note'] or '—'} |")
    L.append(f"\n_Generated {result['generated_at']} by lib/onpage_fixer.py_")
    return "\n".join(L)


def run(refresh: bool = False) -> dict:
    if refresh:
        from lib import technical_audit
        technical_audit.run()
    result = build()
    json_path = config.report_path("onpage-fixes", "json")
    md_path = config.report_path("onpage-fixes", "md")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(_md(result))
    result["_json_path"] = str(json_path)
    result["_md_path"] = str(md_path)
    return result


def _main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    refresh = bool(argv and argv[0] in ("refresh", "--refresh"))
    r = run(refresh=refresh)
    print(f"[onpage_fixer] {r['pages_fixed']}/{r['pages_scanned']} pages need fixes")
    print(f"[onpage_fixer] JSON-LD + rewrites -> {FIXES_DIR}")
    print(f"[onpage_fixer] report: {r['_md_path']}")


if __name__ == "__main__":
    _main()
