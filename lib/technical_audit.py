"""Technical-SEO + AI-crawler audit for the Mars Men SEO/GEO bot.

Replaces the SEO agency's monthly "Technical Audit + LLMs.txt" + "Site Health
Tracker" deliverables. Standalone, no MCP — just HTTP against the live site
plus Google PageSpeed Insights.

What it does (see run()):
  1. Crawl the sitemap (or fall back to homepage links), up to max_pages, and
     record per-page on-page SEO signals (status, indexability, title, meta,
     H1/H2, word count, JSON-LD, canonical, response time).
  2. Check robots.txt access for each configured AI crawler.
  3. Check the AI-discovery files (llms.txt, agents.md, etc.).
  4. Pull Core Web Vitals (field + lab) from PageSpeed Insights for the
     homepage + first PDP, mobile + desktop.
  5. Compute a 0-100 site-health score (weighting documented in
     compute_health_score()).
  6. Build a prioritized issue list with concrete fixes.

Outputs:
  - reports/<date>_technical-audit.json   (full machine-readable result)
  - reports/<date>_technical-audit.md     (human-readable summary)
  - data/site_health_history.json         (appended trend row)

CLI:  python -m lib.technical_audit  [max_pages]

Dependencies (pip):  requests  beautifulsoup4  lxml  pyyaml
(pyyaml comes via lib.config; lxml is BeautifulSoup's parser.)
"""
from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup

from lib import config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
USER_AGENT = "MarsMen-SEO-Bot/1.0 (+technical-audit; respectful crawler)"
HTTP_TIMEOUT = 20  # seconds per request
CRAWL_WORKERS = 3  # small concurrency to stay polite + avoid 429 throttling
PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

# On-page thresholds (mirror the agency's tracker rules).
TITLE_MIN, TITLE_MAX = 30, 60
META_MIN, META_MAX = 70, 160
THIN_CONTENT_WORDS = 300


def _session() -> requests.Session:
    """A requests session with our descriptive User-Agent."""
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*"})
    return s


# ---------------------------------------------------------------------------
# 1. CRAWL
# ---------------------------------------------------------------------------
def discover_urls(sess: requests.Session, max_pages: int) -> tuple[list[str], str]:
    """Collect up to max_pages URLs to audit.

    Strategy: fetch /sitemap.xml; if it is a sitemap index, recurse into child
    sitemaps. If no usable sitemap, fall back to crawling internal links off the
    homepage. Returns (urls, source) where source describes how we got them.
    """
    sitemap_url = config.url("/sitemap.xml")
    urls = _urls_from_sitemap(sess, sitemap_url, max_pages)
    if urls:
        return urls[:max_pages], "sitemap"

    # Fallback: scrape internal links from the homepage.
    home = config.base_url() + "/"
    found = _internal_links_from(sess, home, max_pages)
    if found:
        return found[:max_pages], "homepage-links"
    return [home], "homepage-only"


def _urls_from_sitemap(sess: requests.Session, sitemap_url: str, limit: int,
                       _depth: int = 0) -> list[str]:
    """Parse a sitemap (or sitemap index, recursively) into a list of page URLs."""
    if _depth > 3:
        return []
    try:
        r = sess.get(sitemap_url, timeout=HTTP_TIMEOUT)
        if r.status_code != 200 or not r.content:
            return []
        root = ET.fromstring(r.content)
    except (requests.RequestException, ET.ParseError):
        return []

    # Strip XML namespaces so we can match <loc> regardless of ns.
    tag = root.tag.split("}")[-1]
    locs = [el.text.strip() for el in root.iter()
            if el.tag.split("}")[-1] == "loc" and el.text]

    out: list[str] = []
    if tag == "sitemapindex":
        for child in locs:
            out.extend(_urls_from_sitemap(sess, child, limit, _depth + 1))
            if len(out) >= limit:
                break
    else:  # urlset
        out = locs
    return out[:limit]


def _internal_links_from(sess: requests.Session, page_url: str, limit: int) -> list[str]:
    """Fallback discovery: same-host links found on a single page."""
    try:
        r = sess.get(page_url, timeout=HTTP_TIMEOUT)
        soup = BeautifulSoup(r.text, "lxml")
    except (requests.RequestException, Exception):
        return []
    host = urlparse(config.base_url()).netloc
    seen: dict[str, None] = {page_url: None}
    for a in soup.find_all("a", href=True):
        absolute = urljoin(page_url, a["href"]).split("#")[0]
        if urlparse(absolute).netloc == host and absolute not in seen:
            seen[absolute] = None
        if len(seen) >= limit:
            break
    return list(seen.keys())


def audit_page(sess: requests.Session, page_url: str) -> dict:
    """Fetch one URL and extract on-page SEO signals.

    Never raises: network/parse errors are captured into the returned dict so a
    single bad URL cannot crash the crawl.
    """
    row: dict = {
        "url": page_url, "final_url": page_url, "status": None,
        "indexable": None, "indexability_notes": [], "title": None,
        "title_len": 0, "meta_description": None, "meta_desc_len": 0,
        "h1_count": 0, "h1_text": None, "h2_count": 0, "word_count": 0,
        "has_schema": False, "schema_types": [], "canonical": None,
        "response_ms": None, "error": None,
    }
    try:
        t0 = time.perf_counter()
        r = _get_with_retry(sess, page_url, retries=2, backoff=1.5)
        row["response_ms"] = round((time.perf_counter() - t0) * 1000)
        row["status"] = r.status_code
        row["final_url"] = r.url
    except requests.RequestException as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
        row["indexable"] = False
        return row

    if r.status_code != 200 or "html" not in r.headers.get("Content-Type", "").lower():
        row["indexable"] = r.status_code == 200
        return row

    try:
        soup = BeautifulSoup(r.text, "lxml")
    except Exception as exc:  # lxml can choke on malformed markup
        row["error"] = f"parse: {exc}"
        return row

    _extract_onpage(soup, r, row)
    return row


def _extract_onpage(soup: BeautifulSoup, resp: requests.Response, row: dict) -> None:
    """Populate `row` with title/meta/headings/schema/indexability from a page."""
    # Title
    if soup.title and soup.title.string:
        row["title"] = soup.title.string.strip()
        row["title_len"] = len(row["title"])

    # Meta description
    md = soup.find("meta", attrs={"name": "description"})
    if md and md.get("content"):
        row["meta_description"] = md["content"].strip()
        row["meta_desc_len"] = len(row["meta_description"])

    # Headings
    h1s = soup.find_all("h1")
    row["h1_count"] = len(h1s)
    if h1s:
        row["h1_text"] = h1s[0].get_text(strip=True)
    row["h2_count"] = len(soup.find_all("h2"))

    # Word count (visible body text only)
    for bad in soup(["script", "style", "noscript"]):
        bad.decompose()
    body = soup.body or soup
    row["word_count"] = len(body.get_text(" ", strip=True).split())

    # JSON-LD schema
    types: list[str] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        types.extend(_jsonld_types(tag.string or tag.get_text()))
    row["schema_types"] = sorted(set(types))
    row["has_schema"] = bool(types)

    # Canonical
    canon = soup.find("link", attrs={"rel": "canonical"})
    if canon and canon.get("href"):
        row["canonical"] = urljoin(row["final_url"], canon["href"])

    # Indexability
    row["indexable"] = _is_indexable(soup, resp, row)


def _jsonld_types(raw: str | None) -> list[str]:
    """Extract @type values from a JSON-LD blob (handles arrays + @graph)."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    out: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            t = node.get("@type")
            if isinstance(t, str):
                out.append(t)
            elif isinstance(t, list):
                out.extend(x for x in t if isinstance(x, str))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return out


def _is_indexable(soup: BeautifulSoup, resp: requests.Response, row: dict) -> bool:
    """Determine indexability from robots meta, X-Robots-Tag, and canonical.

    Records human-readable reasons in row["indexability_notes"].
    """
    notes = row["indexability_notes"]
    indexable = True

    robots_meta = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    if robots_meta and "noindex" in (robots_meta.get("content") or "").lower():
        indexable = False
        notes.append("noindex meta tag")

    xrobots = resp.headers.get("X-Robots-Tag", "").lower()
    if "noindex" in xrobots:
        indexable = False
        notes.append("noindex X-Robots-Tag header")

    canon = row.get("canonical")
    if canon and _norm(canon) != _norm(row["final_url"]):
        notes.append(f"canonical points elsewhere ({canon})")
        # Canonical mismatch is a soft de-index signal, not a hard block.

    return indexable


def _norm(u: str) -> str:
    """Normalize a URL for comparison (drop trailing slash, lowercase host)."""
    p = urlparse(u)
    return f"{p.scheme}://{p.netloc.lower()}{p.path.rstrip('/')}"


def crawl(sess: requests.Session, max_pages: int) -> tuple[list[dict], str]:
    """Discover + audit up to max_pages URLs concurrently. Returns (pages, source)."""
    urls, source = discover_urls(sess, max_pages)
    pages: list[dict] = []
    with ThreadPoolExecutor(max_workers=CRAWL_WORKERS) as pool:
        futures = {pool.submit(audit_page, sess, u): u for u in urls}
        for fut in as_completed(futures):
            try:
                pages.append(fut.result())
            except Exception as exc:  # defensive: audit_page shouldn't raise
                pages.append({"url": futures[fut], "error": str(exc),
                              "status": None, "indexable": False})
    pages.sort(key=lambda p: p["url"])
    return pages, source


# ---------------------------------------------------------------------------
# 2. AI-CRAWLER ACCESS (robots.txt)
# ---------------------------------------------------------------------------
def check_ai_crawlers(sess: requests.Session) -> dict:
    """Parse robots.txt and report Allowed/Disallowed/NotMentioned per AI crawler.

    Default policy when a UA is not mentioned (and no `*` disallow applies) is
    Allowed, matching real crawler behavior. Returns a dict with per-crawler
    verdicts plus a `blocked` list of flagged crawlers.
    """
    robots_url = config.url("/robots.txt")
    groups, fetched = _parse_robots(sess, robots_url)
    crawlers = config.brand().get("ai_crawlers", [])

    results: list[dict] = []
    blocked: list[str] = []
    for ua in crawlers:
        verdict, reason = _crawler_verdict(ua, groups)
        results.append({"crawler": ua, "verdict": verdict, "reason": reason})
        if verdict == "Disallowed":
            blocked.append(ua)

    return {
        "robots_url": robots_url,
        "robots_fetched": fetched,
        "crawlers": results,
        "blocked": blocked,
    }


def _parse_robots(sess: requests.Session, robots_url: str) -> tuple[dict, bool]:
    """Parse robots.txt into {ua_lower: [(rule, path), ...]}. Rule is allow/disallow."""
    try:
        r = sess.get(robots_url, timeout=HTTP_TIMEOUT)
        if r.status_code != 200:
            return {}, False
        text = r.text
    except requests.RequestException:
        return {}, False

    groups: dict[str, list[tuple[str, str]]] = {}
    current: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            ua = value.lower()
            current = [ua]
            groups.setdefault(ua, [])
        elif field in ("disallow", "allow") and current:
            for ua in current:
                groups.setdefault(ua, []).append((field, value))
    return groups, True


def _crawler_verdict(ua: str, groups: dict) -> tuple[str, str]:
    """Decide Allowed/Disallowed/NotMentioned for a UA given parsed robots groups.

    Matches the UA's own group if present, else falls back to `*`. A
    `Disallow: /` blocks the site; an empty `Disallow:` explicitly allows.
    """
    ua_l = ua.lower()
    rules = groups.get(ua_l)
    mentioned = rules is not None
    if rules is None:
        rules = groups.get("*")
    if rules is None:
        return "NotMentioned", "no matching robots group (default allow)"

    # Look for a root-blocking disallow.
    disallows = [v for (k, v) in rules if k == "disallow"]
    if any(v == "/" for v in disallows):
        return "Disallowed", "Disallow: /"
    if disallows and all(v == "" for v in disallows) and not mentioned:
        return ("NotMentioned" if not mentioned else "Allowed",
                "covered by * group (allowed)")
    if disallows == [""] or not disallows:
        return ("Allowed" if mentioned else "NotMentioned",
                "explicit empty Disallow (allowed)" if mentioned
                else "covered by * group")
    # Partial disallows (specific paths) — root still crawlable.
    return ("Allowed" if mentioned else "NotMentioned",
            f"partial disallows only: {disallows}")


# ---------------------------------------------------------------------------
# 3. AI-DISCOVERY FILES
# ---------------------------------------------------------------------------
def check_discovery_files(sess: requests.Session) -> list[dict]:
    """Fetch each configured AI-discovery file and report status + a 1-line note.

    Retries on 429 with backoff and classifies rate-limited/unknown results
    SEPARATELY from genuine 404s, so a throttled fetch is never reported as
    "missing" (a false negative that would wrongly tank the health score).
    """
    out: list[dict] = []
    for path in config.brand().get("ai_discovery_files", []):
        file_url = config.url(path)
        rec = {"path": path, "url": file_url, "status": None,
               "content_type": None, "bytes": 0, "note": "", "rate_limited": False}
        try:
            r = _get_with_retry(sess, file_url, retries=3, backoff=2.0)
            rec["status"] = r.status_code
            rec["content_type"] = r.headers.get("Content-Type", "")
            rec["bytes"] = len(r.content)
            # A 429 (or 5xx) means "couldn't determine", not "missing".
            rec["rate_limited"] = r.status_code == 429 or 500 <= r.status_code < 600
            rec["note"] = _discovery_note(rec)
        except requests.RequestException as exc:
            rec["note"] = f"fetch error: {type(exc).__name__}"
            rec["rate_limited"] = True  # network error -> unknown, not missing
        out.append(rec)
    return out


def _get_with_retry(sess: requests.Session, url: str, retries: int = 3,
                    backoff: float = 2.0) -> requests.Response:
    """GET with exponential backoff on HTTP 429. Honors Retry-After when sent."""
    r = sess.get(url, timeout=HTTP_TIMEOUT)
    attempt = 0
    while r.status_code == 429 and attempt < retries:
        wait = backoff * (2 ** attempt)
        ra = r.headers.get("Retry-After")
        if ra and ra.isdigit():
            wait = min(float(ra), 15.0)  # cap so a run can't stall indefinitely
        time.sleep(wait)
        r = sess.get(url, timeout=HTTP_TIMEOUT)
        attempt += 1
    return r


def _discovery_note(rec: dict) -> str:
    """1-line human note about a discovery-file fetch result."""
    if rec.get("rate_limited"):
        return (f"unknown — rate limited (HTTP {rec['status']}); "
                "re-run later, the file may well exist")
    if rec["status"] != 200:
        return f"missing (HTTP {rec['status']})"
    if rec["bytes"] == 0:
        return "present but empty (0 bytes)"
    ct = (rec["content_type"] or "").lower()
    served_text = "text" in ct or "xml" in ct or "json" in ct
    kind = "served as text" if served_text else f"served as {ct or 'unknown'}"
    return f"exists, {rec['bytes']} bytes, {kind}"


# ---------------------------------------------------------------------------
# 4. CORE WEB VITALS (PageSpeed Insights)
# ---------------------------------------------------------------------------
def fetch_cwv(sess: requests.Session) -> dict:
    """Pull CWV for homepage + first PDP, mobile + desktop, via PSI.

    Degrades gracefully: any failed call yields a record with nulls + a note.
    The PSI key is optional (free tier works keyless but is rate-limited).
    """
    api_key = config.env("PAGESPEED_API_KEY", "pagespeed_api_key")
    key_urls = config.brand().get("key_urls", {})
    targets: list[tuple[str, str]] = [("homepage", config.url(key_urls.get("homepage", "/")))]
    pdps = key_urls.get("pdps", [])
    if pdps:
        targets.append(("first_pdp", config.url(pdps[0])))

    results: list[dict] = []
    for label, page_url in targets:
        for strategy in ("mobile", "desktop"):
            results.append(_psi_one(sess, page_url, label, strategy, api_key))
    return {"has_api_key": bool(api_key), "results": results}


def _psi_one(sess: requests.Session, page_url: str, label: str,
             strategy: str, api_key: str) -> dict:
    """One PageSpeed Insights call -> normalized CWV record (never raises)."""
    rec = {
        "label": label, "url": page_url, "strategy": strategy,
        "performance_score": None, "lcp_ms": None, "inp_ms": None,
        "cls": None, "fcp_ms": None, "ttfb_ms": None,
        "cwv_assessment": None, "source": None, "note": None,
    }
    params = {"url": page_url, "strategy": strategy, "category": "performance"}
    if api_key:
        params["key"] = api_key
    try:
        r = sess.get(PSI_ENDPOINT, params=params, timeout=60)
        if r.status_code == 429:
            rec["note"] = "rate limited (HTTP 429) — add PAGESPEED_API_KEY"
            return rec
        if r.status_code != 200:
            rec["note"] = f"PSI HTTP {r.status_code}"
            return rec
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        rec["note"] = f"PSI error: {type(exc).__name__}"
        return rec

    _extract_psi(data, rec)
    return rec


def _extract_psi(data: dict, rec: dict) -> None:
    """Pull lab (Lighthouse) + field (CrUX) metrics out of a PSI response."""
    # Lab — Lighthouse audits.
    lh = data.get("lighthouseResult", {})
    cats = lh.get("categories", {}).get("performance", {})
    if cats.get("score") is not None:
        rec["performance_score"] = round(cats["score"] * 100)
        rec["source"] = "lab"
    audits = lh.get("audits", {})

    def lab_ms(key):
        v = audits.get(key, {}).get("numericValue")
        return round(v) if v is not None else None

    rec["lcp_ms"] = lab_ms("largest-contentful-paint")
    rec["fcp_ms"] = lab_ms("first-contentful-paint")
    rec["ttfb_ms"] = lab_ms("server-response-time")
    cls_v = audits.get("cumulative-layout-shift", {}).get("numericValue")
    if cls_v is not None:
        rec["cls"] = round(cls_v, 3)

    # Field — CrUX (preferred where present; INP replaces FID).
    field = data.get("loadingExperience", {})
    metrics = field.get("metrics", {})

    def field_ms(key):
        m = metrics.get(key)
        return m.get("percentile") if m else None

    if metrics:
        rec["source"] = "field+lab"
        f_lcp = field_ms("LARGEST_CONTENTFUL_PAINT_MS")
        f_inp = field_ms("INTERACTION_TO_NEXT_PAINT") or field_ms("EXPERIMENTAL_INTERACTION_TO_NEXT_PAINT")
        f_cls = field_ms("CUMULATIVE_LAYOUT_SHIFT_SCORE")
        f_fcp = field_ms("FIRST_CONTENTFUL_PAINT_MS")
        f_ttfb = field_ms("EXPERIMENTAL_TIME_TO_FIRST_BYTE")
        if f_lcp is not None:
            rec["lcp_ms"] = f_lcp
        if f_inp is not None:
            rec["inp_ms"] = f_inp
        if f_cls is not None:
            rec["cls"] = round(f_cls / 100.0, 3)  # CrUX CLS percentile is x100
        if f_fcp is not None:
            rec["fcp_ms"] = f_fcp
        if f_ttfb is not None:
            rec["ttfb_ms"] = f_ttfb

    # Overall CrUX "Core Web Vitals Assessment" pass/fail.
    overall = field.get("overall_category")
    if overall:
        rec["cwv_assessment"] = "pass" if overall == "FAST" else overall.lower()
    elif rec["performance_score"] is not None:
        # No field data — approximate from lab score.
        rec["cwv_assessment"] = "pass(lab)" if rec["performance_score"] >= 90 else "needs-work(lab)"


def _cwv_pass(cwv: dict, strategy: str) -> bool | None:
    """True/False/None: does CrUX rate the homepage CWV a pass for `strategy`?"""
    for rec in cwv.get("results", []):
        if rec["label"] == "homepage" and rec["strategy"] == strategy:
            a = rec.get("cwv_assessment")
            if a is None:
                return None
            return a.startswith("pass")
    return None


# ---------------------------------------------------------------------------
# 5. SITE HEALTH SCORE
# ---------------------------------------------------------------------------
def compute_health_score(pages: list[dict], crawlers: dict,
                         discovery: list[dict], cwv: dict) -> dict:
    """Compute a 0-100 site-health score from weighted component ratios.

    Weighting (sums to 100):
        20  % of pages returning 200 AND indexable
        15  % of pages with a unique title 30-60 chars long
        12  % of pages with a meta description 70-160 chars
        12  % of pages with exactly one H1
        12  % of pages with JSON-LD schema
        10  AI-discovery files present (share of configured files served 200)
        10  AI crawlers allowed (share not Disallowed)
         9  Core Web Vitals pass (homepage mobile + desktop, lab-fallback aware)

    Each component is a 0-1 ratio scaled by its weight; the score is the sum,
    rounded. Components with no data (e.g. CWV unavailable) contribute their
    full weight as 0 only if the ratio is genuinely 0 — CWV uses a neutral
    fallback so a missing PSI call doesn't unfairly tank the score.
    """
    total = len(pages) or 1

    ok = sum(1 for p in pages if p.get("status") == 200 and p.get("indexable"))
    pct_200_index = ok / total

    titles = [p["title"] for p in pages if p.get("title")]
    unique_titles = len(set(titles))
    good_titles = sum(1 for p in pages
                      if p.get("title") and TITLE_MIN <= p["title_len"] <= TITLE_MAX)
    # Penalize duplicates: count only good-length AND unique-enough titles.
    dup_factor = (unique_titles / len(titles)) if titles else 0
    pct_titles = (good_titles / total) * dup_factor

    pct_meta = sum(1 for p in pages
                   if META_MIN <= p.get("meta_desc_len", 0) <= META_MAX) / total
    pct_h1 = sum(1 for p in pages if p.get("h1_count") == 1) / total
    pct_schema = sum(1 for p in pages if p.get("has_schema")) / total

    # Exclude rate-limited/unknown files from the denominator so a throttled
    # crawl doesn't count them as "missing". If ALL were unknown, stay neutral.
    disc_known = [d for d in discovery if not d.get("rate_limited")]
    if disc_known:
        disc_ok = sum(1 for d in disc_known
                      if d.get("status") == 200 and d.get("bytes", 0) > 0)
        pct_discovery = disc_ok / len(disc_known)
    else:
        pct_discovery = 0.5  # neutral — couldn't determine any

    cr_total = len(crawlers.get("crawlers", [])) or 1
    cr_allowed = cr_total - len(crawlers.get("blocked", []))
    pct_crawlers = cr_allowed / cr_total

    # CWV: average homepage mobile+desktop pass. Neutral 0.5 when unknown.
    cwv_vals = []
    for strat in ("mobile", "desktop"):
        v = _cwv_pass(cwv, strat)
        cwv_vals.append(1.0 if v is True else 0.0 if v is False else 0.5)
    cwv_ratio = sum(cwv_vals) / len(cwv_vals)

    components = {
        "pages_200_indexable": (pct_200_index, 20),
        "titles_good": (pct_titles, 15),
        "meta_good": (pct_meta, 12),
        "single_h1": (pct_h1, 12),
        "has_schema": (pct_schema, 12),
        "ai_files_present": (pct_discovery, 10),
        "ai_crawlers_allowed": (pct_crawlers, 10),
        "cwv_pass": (cwv_ratio, 9),
    }
    breakdown = {k: round(ratio * weight, 1) for k, (ratio, weight) in components.items()}
    score = round(sum(breakdown.values()))
    return {
        "score": max(0, min(100, score)),
        "breakdown": breakdown,
        "ratios": {k: round(ratio, 3) for k, (ratio, _) in components.items()},
    }


# ---------------------------------------------------------------------------
# 6. ISSUES
# ---------------------------------------------------------------------------
def build_issues(pages: list[dict], crawlers: dict, discovery: list[dict],
                 cwv: dict) -> list[dict]:
    """Produce a prioritized issue list: {severity, issue, fix, urls, count}."""
    issues: list[dict] = []

    def add(severity, issue, fix, urls):
        urls = list(urls)
        if urls:
            issues.append({"severity": severity, "issue": issue, "fix": fix,
                           "count": len(urls), "urls": urls[:25]})

    # --- Page-level on-page issues ---
    add("high", "Pages not returning 200",
        "Fix server errors / broken redirects so the URL serves 200.",
        [p["url"] for p in pages if p.get("status") not in (200, None)])

    add("high", "Pages 200 but not indexable",
        "Remove noindex (meta or X-Robots-Tag) or fix canonical so the page can rank.",
        [p["url"] for p in pages if p.get("status") == 200 and not p.get("indexable")])

    add("high", "Missing <title>",
        "Add a unique, descriptive 30-60 char title tag.",
        [p["url"] for p in pages if p.get("status") == 200 and not p.get("title")])

    # Duplicate titles.
    seen: dict[str, list[str]] = {}
    for p in pages:
        if p.get("title"):
            seen.setdefault(p["title"], []).append(p.get("url", p.get("final_url", "?")))
    dup_urls = [u for urls in seen.values() if len(urls) > 1 for u in urls]
    add("med", "Duplicate <title> tags",
        "Make each page title unique to avoid keyword cannibalization.", dup_urls)

    add("med", "Title length outside 30-60 chars",
        "Rewrite titles to 30-60 chars for full SERP display.",
        [p["url"] for p in pages
         if p.get("title") and not (TITLE_MIN <= p["title_len"] <= TITLE_MAX)])

    add("med", "Missing or off-length meta description (70-160)",
        "Write a compelling 70-160 char meta description.",
        [p["url"] for p in pages
         if p.get("status") == 200 and not (META_MIN <= p.get("meta_desc_len", 0) <= META_MAX)])

    add("med", "Missing or multiple H1",
        "Use exactly one H1 per page describing the primary topic.",
        [p["url"] for p in pages if p.get("status") == 200 and p.get("h1_count") != 1])

    add("med", "Thin content (<300 words)",
        "Expand to 300+ words of unique, useful content for SEO + AI citability.",
        [p["url"] for p in pages
         if p.get("status") == 200 and 0 < p.get("word_count", 0) < THIN_CONTENT_WORDS])

    add("med", "Missing JSON-LD structured data",
        "Add JSON-LD (Product, Article, Organization, FAQ) to boost AI/rich results.",
        [p["url"] for p in pages if p.get("status") == 200 and not p.get("has_schema")])

    # --- AI crawler / discovery / CWV ---
    for ua in crawlers.get("blocked", []):
        add("high", f"AI crawler blocked: {ua}",
            f"Remove the Disallow rule for {ua} in robots.txt to allow AI visibility.",
            [crawlers.get("robots_url", config.url("/robots.txt"))])

    for d in discovery:
        if d["path"] in ("/llms.txt", "/llms-full.txt") and d.get("status") != 200:
            add("med", f"Missing AI-discovery file: {d['path']}",
                f"Publish {d['path']} so AI systems can understand the site.",
                [d["url"]])
        elif d.get("status") != 200:
            add("low", f"AI-discovery file not served 200: {d['path']}",
                f"Ensure {d['path']} is published and returns 200.", [d["url"]])

    # CWV failures (homepage/PDP).
    for rec in cwv.get("results", []):
        a = rec.get("cwv_assessment")
        if a and not a.startswith("pass"):
            add("high" if rec["label"] == "homepage" else "med",
                f"Core Web Vitals not passing: {rec['label']} ({rec['strategy']})",
                "Improve LCP/INP/CLS — optimize images, reduce JS, stabilize layout.",
                [rec.get("url", "")])

    order = {"high": 0, "med": 1, "low": 2}
    issues.sort(key=lambda i: (order.get(i["severity"], 9), -i["count"]))
    return issues


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def _update_history(result: dict) -> None:
    """Append/update today's trend row in data/site_health_history.json."""
    path = config.data_path("site_health_history.json")
    try:
        history = json.loads(path.read_text()) if path.exists() else []
    except (json.JSONDecodeError, OSError):
        history = []

    cwv = result["core_web_vitals"]
    pages = result["pages"]
    row = {
        "date": result["date"],
        "health_score": result["health_score"]["score"],
        "pages_200": sum(1 for p in pages if p.get("status") == 200),
        "pages_indexable": sum(1 for p in pages if p.get("indexable")),
        "cwv_pass_mobile": _cwv_pass(cwv, "mobile"),
        "cwv_pass_desktop": _cwv_pass(cwv, "desktop"),
        "ai_files_ok": sum(1 for d in result["ai_discovery_files"]
                           if d.get("status") == 200 and d.get("bytes", 0) > 0),
        "ai_crawlers_blocked": len(result["ai_crawlers"]["blocked"]),
    }
    # Replace any existing row for today (idempotent re-runs).
    history = [h for h in history if h.get("date") != row["date"]]
    history.append(row)
    history.sort(key=lambda h: h["date"])
    path.write_text(json.dumps(history, indent=2))


def _md_table(headers: list[str], rows: list[list]) -> str:
    """Render a GitHub-flavored markdown table."""
    out = ["| " + " | ".join(headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def render_markdown(result: dict) -> str:
    """Build the human-readable markdown summary from the result dict."""
    b = config.brand()["brand"]
    hs = result["health_score"]
    parts: list[str] = []

    parts.append(f"# Technical SEO + AI-Crawler Audit — {b['name']}")
    parts.append(f"**Domain:** {b['domain']}  |  **Date:** {result['date']}  "
                 f"|  **Pages crawled:** {len(result['pages'])} "
                 f"(via {result['crawl_source']})")
    parts.append("")
    parts.append(f"## Site Health Score: {hs['score']}/100")
    parts.append(_md_table(["Component", "Points"],
                           [[k, v] for k, v in hs["breakdown"].items()]))
    parts.append("")

    # CWV table
    parts.append("## Core Web Vitals")
    cwv_rows = []
    for rec in result["core_web_vitals"]["results"]:
        cwv_rows.append([
            f"{rec['label']} / {rec['strategy']}",
            rec.get("performance_score", "—"),
            rec.get("lcp_ms", "—"), rec.get("inp_ms", "—"),
            rec.get("cls", "—"), rec.get("fcp_ms", "—"), rec.get("ttfb_ms", "—"),
            rec.get("cwv_assessment") or rec.get("note") or "—",
        ])
    parts.append(_md_table(
        ["Page / Strategy", "Perf", "LCP ms", "INP ms", "CLS", "FCP ms", "TTFB ms", "Assessment"],
        cwv_rows))
    parts.append("_INP replaces FID as the responsiveness Core Web Vital._")
    parts.append("")

    # AI crawlers
    parts.append("## AI Crawler Access (robots.txt)")
    parts.append(_md_table(["Crawler", "Verdict", "Reason"],
                           [[c["crawler"], c["verdict"], c["reason"]]
                            for c in result["ai_crawlers"]["crawlers"]]))
    if result["ai_crawlers"]["blocked"]:
        parts.append(f"**Blocked:** {', '.join(result['ai_crawlers']['blocked'])}")
    parts.append("")

    # Discovery files
    parts.append("## AI-Discovery Files")
    parts.append(_md_table(["File", "Status", "Content-Type", "Bytes", "Note"],
                           [[d["path"], d.get("status"), d.get("content_type") or "—",
                             d.get("bytes"), d.get("note")]
                            for d in result["ai_discovery_files"]]))
    parts.append("")

    # Issues
    parts.append("## Top Issues")
    if result["issues"]:
        parts.append(_md_table(["Severity", "Issue", "#", "Fix"],
                               [[i["severity"].upper(), i["issue"], i["count"], i["fix"]]
                                for i in result["issues"]]))
    else:
        parts.append("_No issues detected._")
    parts.append("")

    # Per-page
    parts.append("## Per-Page Detail")
    page_rows = []
    for p in result["pages"]:
        page_rows.append([
            p["url"], p.get("status"), p.get("title_len"),
            p.get("word_count"), "yes" if p.get("has_schema") else "no",
        ])
    parts.append(_md_table(["URL", "Status", "Title len", "Words", "Schema?"], page_rows))
    parts.append("")
    parts.append(f"_Generated {result['generated_at']} by lib/technical_audit.py_")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def run(max_pages: int = 50) -> dict:
    """Run the full technical audit and write JSON + markdown reports.

    Returns the result dict. Network failures are handled per-step / per-URL so
    a single failure does not abort the whole run.
    """
    sess = _session()

    pages, crawl_source = crawl(sess, max_pages)
    crawlers = check_ai_crawlers(sess)
    discovery = check_discovery_files(sess)
    cwv = fetch_cwv(sess)
    health = compute_health_score(pages, crawlers, discovery, cwv)
    issues = build_issues(pages, crawlers, discovery, cwv)

    result = {
        "date": config.today(),
        "generated_at": config.now_iso(),
        "domain": config.brand()["brand"]["domain"],
        "base_url": config.base_url(),
        "max_pages": max_pages,
        "crawl_source": crawl_source,
        "pages": pages,
        "ai_crawlers": crawlers,
        "ai_discovery_files": discovery,
        "core_web_vitals": cwv,
        "health_score": health,
        "issues": issues,
    }

    # Write outputs.
    json_path = config.report_path("technical-audit", "json")
    md_path = config.report_path("technical-audit", "md")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(render_markdown(result))
    _update_history(result)

    result["_json_path"] = str(json_path)
    result["_md_path"] = str(md_path)
    return result


def _console_summary(result: dict) -> None:
    """Print a concise console summary for the CLI."""
    hs = result["health_score"]
    print(f"\n=== Technical Audit — {result['domain']} ({result['date']}) ===")
    print(f"Site Health Score : {hs['score']}/100")
    print(f"Pages crawled     : {len(result['pages'])} (via {result['crawl_source']})")
    print(f"  200 & indexable : "
          f"{sum(1 for p in result['pages'] if p.get('status') == 200 and p.get('indexable'))}")
    blocked = result["ai_crawlers"]["blocked"]
    print(f"AI crawlers blocked: {len(blocked)}" + (f" ({', '.join(blocked)})" if blocked else ""))
    ai_ok = sum(1 for d in result["ai_discovery_files"]
                if d.get("status") == 200 and d.get("bytes", 0) > 0)
    print(f"AI-discovery files : {ai_ok}/{len(result['ai_discovery_files'])} present")
    print(f"CWV (home) mobile  : {_cwv_pass(result['core_web_vitals'], 'mobile')}")
    print(f"CWV (home) desktop : {_cwv_pass(result['core_web_vitals'], 'desktop')}")
    highs = [i for i in result["issues"] if i["severity"] == "high"]
    print(f"\nTop issues ({len(result['issues'])} total, {len(highs)} high):")
    for i in result["issues"][:8]:
        print(f"  [{i['severity'].upper():4}] {i['issue']} ({i['count']})")
    print(f"\nJSON : {result['_json_path']}")
    print(f"MD   : {result['_md_path']}")


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint: python -m lib.technical_audit [max_pages]."""
    argv = argv if argv is not None else sys.argv[1:]
    max_pages = 50
    if argv:
        try:
            max_pages = int(argv[0])
        except ValueError:
            print(f"Invalid max_pages '{argv[0]}', using 50.")
    result = run(max_pages=max_pages)
    _console_summary(result)


if __name__ == "__main__":
    main()
