"""Free substitutes for the Ahrefs KPIs the agency reported.

config/mars-men.yaml lists six Ahrefs metrics. A paid Ahrefs key (lib.reporting.
ahrefs_metrics) fills domain_rating + referring_domains; this module fills the
rest WITHOUT a paid key, from data we already have:

  * organic_pages        -> count of indexable URLs in the XML sitemap (the pages
                            that *can* rank). Free, exact, no API.
  * referring_domains    -> distinct live source domains in our own backlink
                            ledger (data/backlinks.json). Honest + labeled: it's
                            the links WE track, not a full web crawl.
  * organic_keywords_us  -> # of GSC queries with impressions in the window (the
                            keyword footprint Google actually shows us for).
  * kw_page1             -> # of GSC queries with avg position <= 10.
  * domain_rating        -> Open PageRank (free API, OPENPAGERANK_API_KEY) scaled
                            to a 0-100 DR-like proxy. Null without a key.
  * aios                 -> not freely measurable; left null (the ai_visibility /
                            geo skills cover AI-Overview presence qualitatively).

Every value carries provenance so the report never passes a proxy off as Ahrefs.
Reuses lib.reporting's Google service-account auth so GSC works with the same
creds the monthly report already uses. Degrades to nulls + notes on missing creds.

Public API:
  sitemap_page_count(max_urls=5000) -> dict
  refdomains_from_ledger() -> dict
  gsc_keyword_counts(start=None, end=None) -> dict
  domain_rating_openpagerank() -> dict
  metrics() -> dict          # {kpi_id: value, ...} + _provenance + _live
  run() -> dict              # metrics() + console-friendly

CLI:  python -m lib.ahrefs_free
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import requests

from lib import config

USER_AGENT = "MarsMen-SEO-Bot/1.0 (+ahrefs-free)"
HTTP_TIMEOUT = 30

# Same ids reporting.py expects so this is a drop-in fallback.
KPI_IDS = ["domain_rating", "referring_domains", "organic_pages",
           "organic_keywords_us", "kw_page1", "aios"]


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


# ---------------------------------------------------------------------------
# organic_pages — from the sitemap
# ---------------------------------------------------------------------------
def sitemap_page_count(max_urls: int = 5000) -> dict:
    """Count indexable URLs across the sitemap (recursing into a sitemap index).

    Returns {value, note}. value is None on fetch/parse failure.
    """
    sess = _session()

    def parse(url: str, depth: int = 0) -> list[str]:
        if depth > 3:
            return []
        try:
            r = sess.get(url, timeout=HTTP_TIMEOUT)
            if r.status_code != 200 or not r.content:
                return []
            root = ET.fromstring(r.content)
        except (requests.RequestException, ET.ParseError):
            return []
        tag = root.tag.split("}")[-1]
        locs = [el.text.strip() for el in root.iter()
                if el.tag.split("}")[-1] == "loc" and el.text]
        if tag == "sitemapindex":
            out: list[str] = []
            for child in locs:
                out.extend(parse(child, depth + 1))
                if len(out) >= max_urls:
                    break
            return out
        return locs

    urls = parse(config.url("/sitemap.xml"))
    if not urls:
        return {"value": None, "note": "sitemap.xml not found or empty"}
    # Deduplicate (sitemaps already exclude noindex pages).
    unique = sorted(set(u for u in urls if u))
    return {"value": len(unique), "note": f"distinct URLs in sitemap.xml"}


# ---------------------------------------------------------------------------
# referring_domains — from our backlink ledger
# ---------------------------------------------------------------------------
def refdomains_from_ledger() -> dict:
    """Distinct live referring domains from data/backlinks.json (our own ledger)."""
    try:
        from lib import backlinks
        links = backlinks.load_ledger()
    except Exception:  # noqa: BLE001
        links = []
    live = [l for l in links if l.get("status") == "live"]
    domains = {l.get("source_domain") for l in live if l.get("source_domain")}
    note = ("distinct domains in our backlink ledger (not a full web index — "
            "tracks links we built)")
    if not links:
        return {"value": 0, "note": "backlink ledger is empty — " + note}
    return {"value": len(domains), "note": note}


# ---------------------------------------------------------------------------
# organic_keywords_us + kw_page1 — from GSC
# ---------------------------------------------------------------------------
def _default_window() -> tuple[str, str]:
    """Trailing 28 days ending 3 days ago (GSC data lags ~2-3 days)."""
    end = date.today() - timedelta(days=3)
    start = end - timedelta(days=27)
    return start.isoformat(), end.isoformat()


def gsc_keyword_counts(start: str | None = None, end: str | None = None) -> dict:
    """Count GSC query keywords + page-1 keywords over [start, end].

    Reuses lib.reporting's Google auth. Returns
    {organic_keywords_us, kw_page1, _note, _live, _window}.
    """
    from lib import reporting

    start, end = (start, end) if start and end else _default_window()
    out = {"organic_keywords_us": None, "kw_page1": None,
           "_window": f"{start}..{end}", "_live": False, "_note": ""}

    site = config.env("GSC_SITE_URL", "gsc_site_url")
    if not site:
        out["_note"] = "gsc_site_url not set"
        return out
    try:
        creds = reporting._google_creds(reporting.GSC_SCOPES)
    except reporting.CredsMissing:
        # No live creds — fall back to a dropped CSV export for the window's month.
        from lib import gsc_import
        csv_m = gsc_import.metrics(start[:7])
        if csv_m.get("_live"):
            out.update({"organic_keywords_us": csv_m["organic_keywords_us"],
                        "kw_page1": csv_m["kw_page1"], "_live": True,
                        "_note": csv_m["_note"]})
        else:
            out["_note"] = "no GSC creds and " + csv_m.get("_note", "no CSV export")
        return out
    try:
        from googleapiclient.discovery import build
    except ImportError:
        out["_note"] = "google-api-python-client not installed"
        return out

    try:
        service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)
        rows, start_row, limit = [], 0, 25000
        while True:
            body = {"startDate": start, "endDate": end, "dimensions": ["query"],
                    "rowLimit": limit, "startRow": start_row}
            resp = service.searchanalytics().query(siteUrl=site, body=body).execute()
            batch = resp.get("rows", [])
            rows.extend(batch)
            if len(batch) < limit:
                break
            start_row += limit
        total = len(rows)
        page1 = sum(1 for r in rows if r.get("position", 999) <= 10.0)
        out.update({"organic_keywords_us": total, "kw_page1": page1,
                    "_live": True, "_note": f"{total} queries with impressions in window"})
    except Exception as e:  # noqa: BLE001
        out["_note"] = f"GSC API error: {type(e).__name__}: {e}"
    return out


# ---------------------------------------------------------------------------
# domain_rating — Open PageRank (free) proxy
# ---------------------------------------------------------------------------
def domain_rating_openpagerank() -> dict:
    """DR-like proxy via Open PageRank (free key: OPENPAGERANK_API_KEY).

    Open PageRank returns a 0-10 decimal; we scale x10 to a ~0-100 DR-like number.
    It is NOT Ahrefs DR — labeled as a proxy. Null without a key.
    """
    key = config.env("OPENPAGERANK_API_KEY", "openpagerank_api_key")
    domain = config.brand()["brand"]["domain"]
    if not key:
        return {"value": None, "note": "no OPENPAGERANK_API_KEY — DR proxy unavailable"}
    try:
        r = requests.get(
            "https://openpagerank.com/api/v1.0/getPageRank",
            params={"domains[]": domain},
            headers={"API-OPR": key}, timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        resp = (data.get("response") or [{}])[0]
        decimal = resp.get("page_rank_decimal")
        if decimal is None:
            return {"value": None, "note": "Open PageRank returned no rank"}
        return {"value": round(float(decimal) * 10, 1),
                "note": "Open PageRank proxy (0-100 scaled), NOT Ahrefs DR"}
    except Exception as e:  # noqa: BLE001
        return {"value": None, "note": f"Open PageRank error: {type(e).__name__}"}


# ---------------------------------------------------------------------------
# Assemble
# ---------------------------------------------------------------------------
def metrics() -> dict:
    """Best-effort free fill of the Ahrefs KPI ids, with provenance per metric."""
    pages = sitemap_page_count()
    refdoms = refdomains_from_ledger()
    gsc = gsc_keyword_counts()
    dr = domain_rating_openpagerank()

    values = {
        "domain_rating": dr["value"],
        "referring_domains": refdoms["value"],
        "organic_pages": pages["value"],
        "organic_keywords_us": gsc["organic_keywords_us"],
        "kw_page1": gsc["kw_page1"],
        "aios": None,
    }
    provenance = {
        "domain_rating": dr["note"],
        "referring_domains": refdoms["note"],
        "organic_pages": pages["note"],
        "organic_keywords_us": gsc["_note"],
        "kw_page1": gsc["_note"],
        "aios": "not freely measurable — see ai_visibility / geo for AI-Overview presence",
    }
    any_live = any(v is not None for v in values.values())
    out = dict(values)
    out["_provenance"] = provenance
    out["_live"] = any_live
    out["_source"] = "ahrefs_free"
    out["_note"] = "free substitute (no paid Ahrefs key); see _provenance per metric"
    return out


def run() -> dict:
    m = metrics()
    print("[ahrefs_free] free Ahrefs-substitute metrics:")
    for k in KPI_IDS:
        print(f"  {k:22} = {m.get(k)}   ({m['_provenance'][k]})")
    return m


if __name__ == "__main__":
    run()
