"""Monthly performance report + QBR rollup — replaces the SEO agency's reporting.

Pulls GA4 (Data API) + Google Search Console (Search Analytics API) for the exact
KPIs the agency tracked, computes MoM/YoY deltas, checks against targets, and writes
an exec-ready Markdown report plus a JSON sidecar. A small JSON history file
(``data/metrics_history.json``) accumulates month-over-month so the YoY engine just
works once you have 13 months of data.

Design principle: NEVER crash on missing credentials. With zero Google creds the
module still produces a full report skeleton (all KPIs null) with an
"ACTION REQUIRED" banner, so the artifact is useful on day one.

Allowed deps (all imported LAZILY inside functions):
  * google-analytics-data        — GA4 Data API
  * google-api-python-client     — Search Console API
  * google-auth                  — service-account credentials
  * pandas (optional)            — not required
  * pyyaml, requests             — already used elsewhere

Auth: a Google service account, supplied either as
  * GOOGLE_APPLICATION_CREDENTIALS — path to the JSON key file, OR
  * GOOGLE_SA_JSON                 — the JSON key inline (handy for CI / Cowork)

Public API:
  ga4_metrics(start, end) -> dict
  gsc_metrics(start, end) -> dict
  ahrefs_metrics() -> dict
  monthly_report(month=None) -> dict
  qbr(quarter=None) -> dict

CLI:  python -m lib.reporting [YYYY-MM]
"""
from __future__ import annotations

import calendar
import json
import re
from datetime import date

from lib import config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
HISTORY_FILE = "metrics_history.json"

GA4_SCOPES = ["https://www.googleapis.com/auth/analytics.readonly"]
GSC_SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]

ORGANIC_CHANNEL = "Organic Search"

# AI-assistant referrers — sessions whose source/medium/referrer matches these are
# counted as "LLM views". Kept broad on purpose; matched case-insensitively.
AI_REFERRER_HOSTS = [
    "chatgpt.com",
    "chat.openai.com",
    "openai.com",
    "perplexity.ai",
    "gemini.google.com",
    "bard.google.com",
    "claude.ai",
    "anthropic.com",
    "copilot.microsoft.com",
    "bing.com/chat",
    "you.com",
    "poe.com",
    "phind.com",
    "deepseek.com",
    "grok.com",
    "x.ai",
    "meta.ai",
]
AI_REFERRER_RE = re.compile(
    "|".join(re.escape(h) for h in AI_REFERRER_HOSTS), re.IGNORECASE
)

DEFAULT_BRAND_TERMS = ["mars men", "mengo to mars", "mengotomars", "marsmen"]

ACTION_BANNER = (
    "> **ACTION REQUIRED — set up Google service account.** "
    "GA4 / Search Console credentials are missing, so the Google-sourced numbers "
    "below are blank. See the *Setup* footer for the exact steps."
)


# ===========================================================================
# Credentials
# ===========================================================================
class CredsMissing(RuntimeError):
    """Raised when no usable Google service-account credentials are configured."""


_SETUP_HELP = """No Google service-account credentials found.

To pull GA4 + Search Console data, do this once:

  1. In Google Cloud Console, create (or pick) a project and a *service account*.
     Download its JSON key.
  2. Enable two APIs in that project:
       - "Google Analytics Data API"
       - "Google Search Console API"
  3. Share access with the service account's email (looks like
     name@project.iam.gserviceaccount.com):
       - GA4: Admin > Property Access Management > add the email as "Viewer".
       - GSC: Search Console > Settings > Users and permissions > add the email
         as a "Full" or "Restricted" user.
  4. Point this bot at the key, either:
       export GOOGLE_APPLICATION_CREDENTIALS=/abs/path/to/key.json
     OR (inline, e.g. for Cowork/CI):
       export GOOGLE_SA_JSON='{"type":"service_account", ...}'
  5. Set integrations.ga4_property_id (numeric) in config/mars-men.yaml.
     integrations.gsc_site_url is already set.
"""


def _google_creds(scopes: list[str]):
    """Load service-account credentials for ``scopes``.

    Resolution order:
      1. GOOGLE_SA_JSON   — inline JSON key
      2. GOOGLE_APPLICATION_CREDENTIALS — path to a JSON key file

    Raises ``CredsMissing`` (with a friendly setup guide) if neither is usable.
    google-auth is imported lazily so this module imports without it installed.
    """
    try:
        from google.oauth2 import service_account
    except ImportError as e:
        raise CredsMissing(
            "google-auth is not installed. Run:\n"
            "  pip install google-auth google-api-python-client google-analytics-data\n\n"
            + _SETUP_HELP
        ) from e

    inline = config.env("GOOGLE_SA_JSON")
    if inline:
        try:
            info = json.loads(inline)
        except json.JSONDecodeError as e:
            raise CredsMissing(
                "GOOGLE_SA_JSON is set but is not valid JSON.\n\n" + _SETUP_HELP
            ) from e
        return service_account.Credentials.from_service_account_info(
            info, scopes=scopes
        )

    path = config.env("GOOGLE_APPLICATION_CREDENTIALS")
    if path:
        try:
            return service_account.Credentials.from_service_account_file(
                path, scopes=scopes
            )
        except (OSError, ValueError) as e:
            raise CredsMissing(
                f"GOOGLE_APPLICATION_CREDENTIALS points at '{path}' but it could "
                f"not be loaded ({e}).\n\n" + _SETUP_HELP
            ) from e

    raise CredsMissing(_SETUP_HELP)


def google_available() -> bool:
    """True if some Google credential is configured (does not validate it)."""
    return bool(config.env("GOOGLE_SA_JSON") or config.env("GOOGLE_APPLICATION_CREDENTIALS"))


def _null_dict(kpi_ids: list[str], note: str) -> dict:
    """A result dict with every kpi id null plus a shared note."""
    out = {k: None for k in kpi_ids}
    out["_note"] = note
    out["_live"] = False
    return out


# ===========================================================================
# 1. GA4
# ===========================================================================
GA4_KPI_IDS = [
    "organic_users",
    "organic_sessions",
    "organic_new_users",
    "organic_revenue",
    "organic_conversions",
    "llm_views",
    "llm_engaged_sessions",
]


def ga4_metrics(start: str, end: str) -> dict:
    """Organic GA4 numbers for the [start, end] date range (YYYY-MM-DD, inclusive).

    Returns a dict keyed by the GA4 kpi ids in config plus ``_live`` / ``_note``.
    Degrades to all-null on missing creds / missing property id / API error.
    """
    prop = config.env("GA4_PROPERTY_ID", "ga4_property_id")
    if not prop:
        return _null_dict(
            GA4_KPI_IDS,
            "GA4 property id not set (integrations.ga4_property_id) — fill manually.",
        )

    try:
        creds = _google_creds(GA4_SCOPES)
    except CredsMissing as e:
        return _null_dict(GA4_KPI_IDS, f"GA4 skipped: {e.args[0].splitlines()[0]}")

    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.analytics.data_v1beta.types import (
            DateRange,
            Dimension,
            Filter,
            FilterExpression,
            Metric,
            RunReportRequest,
        )
    except ImportError:
        return _null_dict(
            GA4_KPI_IDS,
            "google-analytics-data not installed — pip install google-analytics-data.",
        )

    try:
        client = BetaAnalyticsDataClient(credentials=creds)
        date_range = DateRange(start_date=start, end_date=end)

        organic_filter = FilterExpression(
            filter=Filter(
                field_name="sessionDefaultChannelGroup",
                string_filter=Filter.StringFilter(value=ORGANIC_CHANNEL),
            )
        )

        # --- Core organic totals -------------------------------------------
        core_req = RunReportRequest(
            property=f"properties/{prop}",
            date_ranges=[date_range],
            metrics=[
                Metric(name="activeUsers"),
                Metric(name="sessions"),
                Metric(name="newUsers"),
                Metric(name="totalRevenue"),
                Metric(name="conversions"),
            ],
            dimension_filter=organic_filter,
        )
        core = client.run_report(core_req)
        if core.rows:
            v = core.rows[0].metric_values
            organic_users = float(v[0].value or 0)
            organic_sessions = float(v[1].value or 0)
            organic_new_users = float(v[2].value or 0)
            organic_revenue = float(v[3].value or 0)
            organic_conversions = float(v[4].value or 0)
        else:
            organic_users = organic_sessions = organic_new_users = 0.0
            organic_revenue = organic_conversions = 0.0

        # --- LLM views: organic sessions whose source/medium matches AI ----
        # Pull organic sessions broken out by source/medium, then sum the rows
        # whose source/medium matches the AI-referrer regex.
        llm_req = RunReportRequest(
            property=f"properties/{prop}",
            date_ranges=[date_range],
            dimensions=[Dimension(name="sessionSourceMedium")],
            metrics=[Metric(name="sessions"), Metric(name="engagedSessions")],
            dimension_filter=organic_filter,
            limit=100000,
        )
        llm = client.run_report(llm_req)
        llm_views = 0.0
        llm_engaged = 0.0
        for row in llm.rows:
            src = row.dimension_values[0].value or ""
            if AI_REFERRER_RE.search(src):
                llm_views += float(row.metric_values[0].value or 0)
                llm_engaged += float(row.metric_values[1].value or 0)

        return {
            "organic_users": _intish(organic_users),
            "organic_sessions": _intish(organic_sessions),
            "organic_new_users": _intish(organic_new_users),
            "organic_revenue": round(organic_revenue, 2),
            "organic_conversions": _intish(organic_conversions),
            "llm_views": _intish(llm_views),
            "llm_engaged_sessions": _intish(llm_engaged),
            "_live": True,
            "_note": "",
        }
    except Exception as e:  # noqa: BLE001 — never crash the report on an API hiccup
        return _null_dict(GA4_KPI_IDS, f"GA4 API error: {type(e).__name__}: {e}")


# ===========================================================================
# 2. GSC
# ===========================================================================
GSC_KPI_IDS = [
    "impressions",
    "clicks",
    "nonbranded_impr",
    "nonbranded_clicks",
    "blog_impr",
    "blog_clicks",
]


def _brand_terms() -> list[str]:
    """Brand terms for the non-branded split.

    Reads config/brand_terms.txt (one term per line, '#' comments allowed);
    falls back to a small built-in default set.
    """
    path = config.CONFIG_DIR / "brand_terms.txt"
    if path.exists():
        terms = []
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.append(line.lower())
        if terms:
            return terms
    return list(DEFAULT_BRAND_TERMS)


def _brand_regex() -> re.Pattern:
    # Word-boundary anchored so a ~500-term list can't over-match as substrings
    # (e.g. "mars" inside "smart"). Terms are alphanumeric/space so \b behaves.
    terms = sorted(_brand_terms(), key=len, reverse=True)  # longest-first
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b",
                      re.IGNORECASE)


def gsc_metrics(start: str, end: str) -> dict:
    """Search Console totals for [start, end] (inclusive) for integrations.gsc_site_url.

    Reports total impressions/clicks, the non-branded split (queries excluding
    brand terms), and /blogs/ page impressions/clicks. Degrades to all-null.
    """
    site = config.env("GSC_SITE_URL", "gsc_site_url")
    if not site:
        return _null_dict(GSC_KPI_IDS, "gsc_site_url not set — fill manually.")

    try:
        creds = _google_creds(GSC_SCOPES)
    except CredsMissing:
        # No live creds — fall back to a monthly CSV export if one was dropped.
        from lib import gsc_import
        month = f"{start[:7]}"
        csv_m = gsc_import.metrics(month)
        if csv_m.get("_live"):
            out = {k: csv_m.get(k) for k in GSC_KPI_IDS}
            out["_live"] = True
            out["_note"] = csv_m["_note"]
            return out
        return _null_dict(GSC_KPI_IDS,
                          "GSC skipped: no service-account creds and " + csv_m.get("_note", "no CSV export"))

    try:
        from googleapiclient.discovery import build
    except ImportError:
        return _null_dict(
            GSC_KPI_IDS,
            "google-api-python-client not installed — pip install google-api-python-client.",
        )

    try:
        service = build("searchconsole", "v1", credentials=creds, cache_discovery=False)

        def _run(dimensions, row_limit=25000):
            rows, start_row = [], 0
            while True:
                body = {
                    "startDate": start,
                    "endDate": end,
                    "dimensions": dimensions,
                    "rowLimit": row_limit,
                    "startRow": start_row,
                }
                resp = (
                    service.searchanalytics()
                    .query(siteUrl=site, body=body)
                    .execute()
                )
                batch = resp.get("rows", [])
                rows.extend(batch)
                if len(batch) < row_limit:
                    break
                start_row += row_limit
            return rows

        # --- Totals (no dimensions = single aggregate row) -----------------
        totals = _run([])
        if totals:
            impressions = totals[0].get("impressions", 0)
            clicks = totals[0].get("clicks", 0)
        else:
            impressions = clicks = 0

        # --- Non-branded split by query ------------------------------------
        brand_re = _brand_regex()
        q_rows = _run(["query"])
        nonbranded_impr = 0.0
        nonbranded_clicks = 0.0
        for r in q_rows:
            q = (r.get("keys") or [""])[0]
            if not brand_re.search(q):
                nonbranded_impr += r.get("impressions", 0)
                nonbranded_clicks += r.get("clicks", 0)

        # --- /blogs/ pages -------------------------------------------------
        p_rows = _run(["page"])
        blog_impr = 0.0
        blog_clicks = 0.0
        for r in p_rows:
            page = (r.get("keys") or [""])[0]
            if "/blogs/" in page:
                blog_impr += r.get("impressions", 0)
                blog_clicks += r.get("clicks", 0)

        return {
            "impressions": _intish(impressions),
            "clicks": _intish(clicks),
            "nonbranded_impr": _intish(nonbranded_impr),
            "nonbranded_clicks": _intish(nonbranded_clicks),
            "blog_impr": _intish(blog_impr),
            "blog_clicks": _intish(blog_clicks),
            "_live": True,
            "_note": "",
        }
    except Exception as e:  # noqa: BLE001
        return _null_dict(GSC_KPI_IDS, f"GSC API error: {type(e).__name__}: {e}")


# ===========================================================================
# 3. Ahrefs (optional paid path)
# ===========================================================================
AHREFS_KPI_IDS = [
    "domain_rating",
    "referring_domains",
    "organic_pages",
    "organic_keywords_us",
    "kw_page1",
    "aios",
]


def ahrefs_metrics() -> dict:
    """Ahrefs API v3 backlinks/domain metrics, if AHREFS_API_KEY is configured.

    Without a paid key, falls back to lib.ahrefs_free (sitemap page count, ref
    domains from our backlink ledger, GSC keyword counts, Open PageRank DR proxy).
    With a paid key it fetches domain_rating + referring_domains from Ahrefs, then
    backfills any still-null ids (organic_pages, keyword counts, aios) from the
    free substitute so the report is as complete as possible.
    """
    key = config.env("AHREFS_API_KEY", "ahrefs_api_key")
    if not key:
        from lib import ahrefs_free
        free = ahrefs_free.metrics()
        out = {k: free.get(k) for k in AHREFS_KPI_IDS}
        out["_live"] = free.get("_live", False)
        out["_note"] = "free substitute (lib/ahrefs_free.py) — no paid Ahrefs key"
        out["_provenance"] = free.get("_provenance", {})
        return out

    try:
        import requests
    except ImportError:
        return _null_dict(AHREFS_KPI_IDS, "requests not installed.")

    target = config.brand()["brand"]["domain"]
    out = _null_dict(AHREFS_KPI_IDS, "")
    out["_note"] = ""
    out["_live"] = True
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    today = config.today()

    try:
        # Domain Rating
        dr = requests.get(
            "https://api.ahrefs.com/v3/site-explorer/domain-rating",
            params={"target": target, "date": today},
            headers=headers,
            timeout=60,
        )
        if dr.ok:
            data = dr.json().get("domain_rating", {})
            out["domain_rating"] = data.get("domain_rating")

        # Referring domains (backlinks-stats)
        rd = requests.get(
            "https://api.ahrefs.com/v3/site-explorer/backlinks-stats",
            params={"target": target, "mode": "domain", "date": today},
            headers=headers,
            timeout=60,
        )
        if rd.ok:
            data = rd.json().get("metrics", {})
            out["referring_domains"] = data.get("live_refdomains")
    except Exception as e:  # noqa: BLE001
        out["_note"] = f"Ahrefs API error: {type(e).__name__}: {e}"

    # Backfill ids the paid path doesn't fetch (organic_pages, keyword counts,
    # aios) from the free substitute so the report is complete.
    try:
        from lib import ahrefs_free
        free = ahrefs_free.metrics()
        for kid in AHREFS_KPI_IDS:
            if out.get(kid) is None and free.get(kid) is not None:
                out[kid] = free[kid]
    except Exception:  # noqa: BLE001
        pass

    return out


# ===========================================================================
# Helpers — numbers, formatting, deltas
# ===========================================================================
def _intish(x):
    """Return an int if the float is whole, else the rounded float."""
    if x is None:
        return None
    f = float(x)
    return int(round(f)) if abs(f - round(f)) < 1e-9 else round(f, 2)


def _month_bounds(month: str) -> tuple[str, str]:
    """('YYYY-MM') -> ('YYYY-MM-01', 'YYYY-MM-<lastday>')."""
    y, m = (int(p) for p in month.split("-"))
    last = calendar.monthrange(y, m)[1]
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{last:02d}"


def _last_full_month() -> str:
    t = date.today()
    y, m = (t.year, t.month - 1) if t.month > 1 else (t.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def _prev_month(month: str) -> str:
    y, m = (int(p) for p in month.split("-"))
    y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return f"{y:04d}-{m:02d}"


def _yoy_month(month: str) -> str:
    y, m = (int(p) for p in month.split("-"))
    return f"{y - 1:04d}-{m:02d}"


def _pct_delta(curr, prior):
    """MoM/YoY percent change; None if not computable."""
    if curr is None or prior is None:
        return None
    try:
        curr, prior = float(curr), float(prior)
    except (TypeError, ValueError):
        return None
    if prior == 0:
        return None
    return round((curr - prior) / prior * 100, 1)


def _fmt_value(val, fmt: str | None) -> str:
    if val is None:
        return "—"
    if fmt == "usd":
        return f"${float(val):,.2f}"
    if isinstance(val, float):
        return f"{val:,.2f}"
    return f"{val:,}"


def _fmt_delta(pct) -> str:
    if pct is None:
        return "—"
    arrow = "▲" if pct > 0 else ("▼" if pct < 0 else "▬")
    return f"{arrow} {pct:+.1f}%"


# ===========================================================================
# History store (the YoY engine)
# ===========================================================================
def _load_history() -> dict:
    path = config.data_path(HISTORY_FILE)
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_history(hist: dict) -> None:
    path = config.data_path(HISTORY_FILE)
    path.write_text(json.dumps(hist, indent=2, sort_keys=True))


def _upsert_history(month: str, values: dict) -> dict:
    """Merge the month's kpi values into the history file; keep prior keys."""
    hist = _load_history()
    existing = hist.get(month, {})
    # Only store real kpi values (skip private/None? keep None so gaps are explicit)
    merged = dict(existing)
    for k, v in values.items():
        if k.startswith("_"):
            continue
        merged[k] = v
    hist[month] = merged
    _save_history(hist)
    return hist


# ===========================================================================
# KPI assembly
# ===========================================================================
def _all_kpi_specs() -> list[dict]:
    """Flatten config.kpis into [{id,label,format,source}] in report order."""
    kpis = config.brand().get("kpis", {})
    specs = []
    for group, source in (
        ("ga4", "GA4"),
        ("gsc", "GSC"),
        ("ahrefs", "Ahrefs"),
        ("ai_visibility", "AI Visibility"),
    ):
        for item in kpis.get(group, []):
            specs.append(
                {
                    "id": item["id"],
                    "label": item["label"],
                    "format": item.get("format"),
                    "source": source,
                }
            )
    return specs


def _collect_month(month: str) -> dict:
    """Pull all live sources for ``month`` and return a flat {kpi_id: value} dict
    plus a ``_sources`` map of {source: {live: bool, note: str}}."""
    start, end = _month_bounds(month)
    ga4 = ga4_metrics(start, end)
    gsc = gsc_metrics(start, end)
    ahrefs = ahrefs_metrics()

    values: dict = {}
    for d in (ga4, gsc, ahrefs):
        for k, v in d.items():
            if not k.startswith("_"):
                values[k] = v

    # Month-align the GSC-derived rank KPIs from the CSV export (ahrefs_free uses a
    # trailing-28-day window, so its values don't match a specific report month).
    # These win over ahrefs's window-based nulls.
    try:
        from lib import gsc_import
        csvm = gsc_import.metrics(month)
        if csvm.get("_live"):
            for k in ("organic_keywords_us", "kw_page1"):
                if csvm.get(k) is not None:
                    values[k] = csvm[k]
    except Exception:  # noqa: BLE001
        pass

    sources = {
        "GA4": {"live": ga4.get("_live", False), "note": ga4.get("_note", "")},
        "GSC": {"live": gsc.get("_live", False), "note": gsc.get("_note", "")},
        "Ahrefs": {"live": ahrefs.get("_live", False), "note": ahrefs.get("_note", "")},
    }
    return {"values": values, "_sources": sources}


# ===========================================================================
# 4. Monthly report
# ===========================================================================
def monthly_report(month: str | None = None) -> dict:
    """Build the monthly performance report for ``month`` (YYYY-MM).

    Pulls GA4 + GSC (+ Ahrefs), loads prior-month and YoY values from history,
    computes deltas, checks targets, writes JSON + Markdown to reports/, and
    upserts the month into data/metrics_history.json. Never raises on missing creds.
    """
    month = month or _last_full_month()
    specs = _all_kpi_specs()

    collected = _collect_month(month)
    values = collected["values"]
    sources = collected["_sources"]

    # Upsert THIS month before reading history so YoY/MoM read a consistent store.
    hist = _upsert_history(month, values)
    prior = hist.get(_prev_month(month), {})
    yoy = hist.get(_yoy_month(month), {})

    targets = config.brand().get("targets", {})

    rows = []
    for s in specs:
        kid = s["id"]
        curr = values.get(kid)
        rows.append(
            {
                "id": kid,
                "label": s["label"],
                "format": s["format"],
                "source": s["source"],
                "value": curr,
                "mom_pct": _pct_delta(curr, prior.get(kid)),
                "yoy_pct": _pct_delta(curr, yoy.get(kid)),
            }
        )

    wins = _key_wins(rows)
    watchouts = _watch_outs(rows, targets, values)

    google_live = sources["GA4"]["live"] or sources["GSC"]["live"]

    result = {
        "brand": config.brand()["brand"]["name"],
        "month": month,
        "generated": config.now_iso(),
        "prior_month": _prev_month(month),
        "yoy_month": _yoy_month(month),
        "google_creds_present": google_available(),
        "sources": sources,
        "rows": rows,
        "key_wins": wins,
        "watch_outs": watchouts,
        "targets": targets,
    }

    json_path = config.report_path(f"report-{month}", "json")
    md_path = config.report_path(f"report-{month}", "md")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(_render_monthly_md(result, show_banner=not google_live))

    result["_json_path"] = str(json_path)
    result["_md_path"] = str(md_path)
    return result


def _key_wins(rows: list[dict], limit: int = 4) -> list[str]:
    """Biggest positive movers (prefer YoY, fall back to MoM)."""
    scored = []
    for r in rows:
        if r["value"] is None:
            continue
        pct = r["yoy_pct"] if r["yoy_pct"] is not None else r["mom_pct"]
        basis = "YoY" if r["yoy_pct"] is not None else "MoM"
        if pct is not None and pct > 0:
            scored.append((pct, r, basis))
    scored.sort(key=lambda t: t[0], reverse=True)
    out = []
    for pct, r, basis in scored[:limit]:
        out.append(
            f"**{r['label']}** up {pct:+.1f}% {basis} to "
            f"{_fmt_value(r['value'], r['format'])}."
        )
    return out


def _watch_outs(rows: list[dict], targets: dict, values: dict, limit: int = 4) -> list[str]:
    """Biggest declines + missed targets."""
    out = []

    # Declines
    scored = []
    for r in rows:
        if r["value"] is None:
            continue
        pct = r["yoy_pct"] if r["yoy_pct"] is not None else r["mom_pct"]
        basis = "YoY" if r["yoy_pct"] is not None else "MoM"
        if pct is not None and pct < 0:
            scored.append((pct, r, basis))
    scored.sort(key=lambda t: t[0])
    for pct, r, basis in scored[:limit]:
        out.append(
            f"**{r['label']}** down {pct:+.1f}% {basis} to "
            f"{_fmt_value(r['value'], r['format'])}."
        )

    # Missed targets (map known target keys -> kpi ids)
    target_checks = [
        ("goal_kw_page1", "kw_page1", "Keywords Ranking Page 1"),
    ]
    for tkey, kid, label in target_checks:
        goal = targets.get(tkey)
        val = values.get(kid)
        if goal is not None and val is not None and val < goal:
            out.append(f"**{label}** at {val:,} vs target {goal:,} — short of goal.")

    # Prompt-presence target (ai_visibility)
    goal_pct = targets.get("goal_prompt_presence_pct")
    present = values.get("prompts_present")
    monitored = values.get("prompts_monitored")
    if goal_pct is not None and present is not None and monitored:
        pct = present / monitored * 100 if monitored else 0
        if pct < goal_pct:
            out.append(
                f"**AI prompt presence** at {pct:.1f}% ({present}/{monitored}) "
                f"vs target {goal_pct}%."
            )

    return out


def _render_monthly_md(result: dict, show_banner: bool) -> str:
    L = []
    L.append(f"# {result['brand']} — SEO/GEO Performance Report")
    L.append(f"### {result['month']}")
    L.append("")
    L.append(f"*Generated {result['generated']}*")
    L.append("")
    if show_banner:
        L.append(ACTION_BANNER)
        L.append("")

    # KPI table
    L.append("## KPI Summary")
    L.append("")
    L.append(
        f"Comparisons: MoM vs **{result['prior_month']}**, "
        f"YoY vs **{result['yoy_month']}**."
    )
    L.append("")
    L.append("| Metric | This month | MoM Δ | YoY Δ | Source |")
    L.append("|---|---:|---:|---:|---|")
    for r in result["rows"]:
        L.append(
            f"| {r['label']} "
            f"| {_fmt_value(r['value'], r['format'])} "
            f"| {_fmt_delta(r['mom_pct'])} "
            f"| {_fmt_delta(r['yoy_pct'])} "
            f"| {r['source']} |"
        )
    L.append("")

    # Key wins
    L.append("## Key wins")
    L.append("")
    if result["key_wins"]:
        for w in result["key_wins"]:
            L.append(f"- {w}")
    else:
        L.append("- No positive movers with comparison data yet "
                 "(history fills in as months accumulate).")
    L.append("")

    # Watch-outs
    L.append("## Watch-outs")
    L.append("")
    if result["watch_outs"]:
        for w in result["watch_outs"]:
            L.append(f"- {w}")
    else:
        L.append("- No declines or missed targets flagged this month.")
    L.append("")

    # Footer: source provenance
    L.append("## Data sources")
    L.append("")
    L.append("| Source | Status | Note |")
    L.append("|---|---|---|")
    for name, info in result["sources"].items():
        status = "🟢 live" if info["live"] else "⚪ manual"
        note = info["note"] or ""
        L.append(f"| {name} | {status} | {note} |")
    L.append("| AI Visibility | ⚪ manual | populate from lib/ai_visibility.py |")
    L.append("")

    if show_banner:
        L.append("## Setup")
        L.append("")
        L.append("```")
        L.append(_SETUP_HELP.rstrip())
        L.append("```")
        L.append("")

    return "\n".join(L)


# ===========================================================================
# 5. QBR
# ===========================================================================
def _quarter_months(quarter: str) -> list[str]:
    """('YYYY-Qn') -> the three 'YYYY-MM' months in that quarter."""
    y, q = quarter.upper().split("-Q")
    y, q = int(y), int(q)
    first = (q - 1) * 3 + 1
    return [f"{y:04d}-{m:02d}" for m in (first, first + 1, first + 2)]


def _current_quarter() -> str:
    """Last *completed* quarter relative to today."""
    t = date.today()
    q = (t.month - 1) // 3 + 1  # current quarter
    q -= 1
    y = t.year
    if q == 0:
        q, y = 4, y - 1
    return f"{y:04d}-Q{q}"


def qbr(quarter: str | None = None) -> dict:
    """Roll up the three months of ``quarter`` (YYYY-Qn) into a trend table +
    narrative. Reads from data/metrics_history.json (does not re-pull APIs unless
    a month is missing, in which case it is fetched). Writes report-Qx markdown.
    """
    quarter = quarter or _current_quarter()
    months = _quarter_months(quarter)
    specs = _all_kpi_specs()

    hist = _load_history()
    # Backfill any missing month by pulling it (also upserts to history).
    for m in months:
        if m not in hist:
            monthly_report(m)
    hist = _load_history()

    # Trend table: KPI x 3 months + quarter delta (last vs first available).
    rows = []
    for s in specs:
        kid = s["id"]
        series = [hist.get(m, {}).get(kid) for m in months]
        present = [v for v in series if v is not None]
        q_delta = None
        if len(present) >= 2:
            q_delta = _pct_delta(present[-1], present[0])
        rows.append(
            {
                "id": kid,
                "label": s["label"],
                "format": s["format"],
                "source": s["source"],
                "series": series,
                "q_delta": q_delta,
            }
        )

    narrative = _qbr_narrative(rows, quarter)

    result = {
        "brand": config.brand()["brand"]["name"],
        "quarter": quarter,
        "months": months,
        "generated": config.now_iso(),
        "rows": rows,
        "narrative": narrative,
    }

    md_path = config.report_path(f"report-{quarter}", "md")
    json_path = config.report_path(f"report-{quarter}", "json")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(_render_qbr_md(result))
    result["_md_path"] = str(md_path)
    result["_json_path"] = str(json_path)
    return result


def _qbr_narrative(rows: list[dict], quarter: str) -> list[str]:
    movers = [r for r in rows if r["q_delta"] is not None]
    ups = sorted((r for r in movers if r["q_delta"] > 0), key=lambda r: -r["q_delta"])
    downs = sorted((r for r in movers if r["q_delta"] < 0), key=lambda r: r["q_delta"])
    out = []
    if ups:
        top = ups[0]
        out.append(
            f"{quarter} headline: **{top['label']}** grew {top['q_delta']:+.1f}% "
            f"across the quarter."
        )
    if downs:
        bot = downs[0]
        out.append(
            f"Biggest drag: **{bot['label']}** fell {bot['q_delta']:+.1f}% — "
            f"prioritize next quarter."
        )
    if not movers:
        out.append(
            f"{quarter}: not enough monthly history yet to compute quarter trends. "
            f"Run monthly_report for each month first."
        )
    return out


def _render_qbr_md(result: dict) -> str:
    L = []
    L.append(f"# {result['brand']} — Quarterly Business Review")
    L.append(f"### {result['quarter']}")
    L.append("")
    L.append(f"*Generated {result['generated']}*")
    L.append("")
    L.append("## Narrative")
    L.append("")
    for n in result["narrative"]:
        L.append(f"- {n}")
    L.append("")

    m1, m2, m3 = result["months"]
    L.append("## Quarter trend")
    L.append("")
    L.append(f"| Metric | {m1} | {m2} | {m3} | Quarter Δ | Source |")
    L.append("|---|---:|---:|---:|---:|---|")
    for r in result["rows"]:
        s = r["series"]
        L.append(
            f"| {r['label']} "
            f"| {_fmt_value(s[0], r['format'])} "
            f"| {_fmt_value(s[1], r['format'])} "
            f"| {_fmt_value(s[2], r['format'])} "
            f"| {_fmt_delta(r['q_delta'])} "
            f"| {r['source']} |"
        )
    L.append("")
    return "\n".join(L)


# ===========================================================================
# CLI
# ===========================================================================
if __name__ == "__main__":
    import sys

    arg = sys.argv[1] if len(sys.argv) > 1 else None
    res = monthly_report(arg)
    print(f"Wrote {res['_md_path']}")
    print(f"Wrote {res['_json_path']}")
    live = [k for k, v in res["sources"].items() if v["live"]]
    if live:
        print(f"Live sources: {', '.join(live)}")
    else:
        print("No live Google sources — report skeleton written with ACTION REQUIRED banner.")
        print("Run with GOOGLE_APPLICATION_CREDENTIALS or GOOGLE_SA_JSON set to populate.")
