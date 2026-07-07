"""Google Search Console CSV importer — real GSC numbers without live API creds.

You do not need a service account to get Search Console data into the bot: drop
the monthly CSV exports into gsc/<YYYY-MM>/ (queries.csv, pages.csv, chart.csv)
and this module parses them to produce the same GSC KPIs the live API path
produces, PLUS rank tracking (per-keyword position, page-1 counts). lib.reporting
and lib.ahrefs_free fall back to this automatically when no Google creds are set.

Export dir resolution: env GSC_EXPORT_DIR, else config integrations.gsc_export_dir,
else the repo's gsc/ folder.

CSV schema handled (standard GSC export):
  queries.csv : Top queries, Clicks, Impressions, CTR, Position
  pages.csv   : Top pages,   Clicks, Impressions, CTR, Position
  chart.csv   : Date,        Clicks, Impressions, CTR, Position   (optional)

Public API:
  export_dir() -> Path
  available_months() -> list[str]
  metrics(month) -> dict            # GSC KPI ids + _live/_source/_note
  rank_report(month) -> dict        # per-tracked-keyword positions + summary
  run(month=None) -> dict           # write rank-tracking report + history

CLI:  python -m lib.gsc_import [YYYY-MM]
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

from lib import config

GSC_KPI_IDS = ["impressions", "clicks", "nonbranded_impr", "nonbranded_clicks",
               "blog_impr", "blog_clicks", "organic_keywords_us", "kw_page1"]
RANK_HISTORY_FILE = "rank_history.json"


def export_dir() -> Path:
    d = config.env("GSC_EXPORT_DIR", "gsc_export_dir")
    return Path(d) if d else (config.ROOT / "gsc")


def available_months() -> list[str]:
    base = export_dir()
    if not base.exists():
        return []
    return sorted(p.name for p in base.iterdir()
                  if p.is_dir() and len(p.name) == 7 and p.name[4] == "-")


def _month_dir(month: str) -> Path | None:
    d = export_dir() / month
    return d if d.exists() else None


def _find_csv(month_dir: Path, *keywords: str) -> Path | None:
    """First CSV in the folder whose filename contains any keyword (case-insensitive)."""
    for p in sorted(month_dir.glob("*.csv")):
        name = p.name.lower()
        if any(k in name for k in keywords):
            return p
    return None


def _num(s: str) -> float:
    """Parse a GSC numeric cell (strip commas / % / whitespace)."""
    s = (s or "").strip().replace(",", "").replace("%", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _read_rows(path: Path) -> list[dict]:
    """Read a GSC CSV into normalized rows: {term, clicks, impressions, position}.

    First column is the term (query or page); columns 2-5 are Clicks, Impressions,
    CTR, Position. Robust to a leading BOM and header casing.
    """
    rows: list[dict] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return rows
        for r in reader:
            if len(r) < 5 or not r[0].strip():
                continue
            rows.append({
                "term": r[0].strip(),
                "clicks": _num(r[1]),
                "impressions": _num(r[2]),
                "position": _num(r[4]),
            })
    return rows


# ---------------------------------------------------------------------------
# KPIs (matches lib.reporting.gsc_metrics output shape)
# ---------------------------------------------------------------------------
def metrics(month: str) -> dict:
    """GSC KPIs for `month` from the CSV exports. Returns the reporting KPI ids
    plus _live/_source/_note. _live is False (with a note) when no export exists."""
    from lib import reporting  # for the shared brand-term regex

    out = {k: None for k in GSC_KPI_IDS}
    out.update({"_live": False, "_source": "gsc_csv", "_month": month, "_note": ""})

    md = _month_dir(month)
    if not md:
        out["_note"] = (f"no GSC export at gsc/{month}/ — drop queries.csv + pages.csv "
                        "there (see gsc/README.md)")
        return out

    q_path = _find_csv(md, "quer")
    p_path = _find_csv(md, "page")
    if not q_path:
        out["_note"] = f"gsc/{month}/ has no queries csv"
        return out

    brand_re = reporting._brand_regex()
    q_rows = _read_rows(q_path)

    impressions = sum(r["impressions"] for r in q_rows)
    clicks = sum(r["clicks"] for r in q_rows)
    nonbranded = [r for r in q_rows if not brand_re.search(r["term"])]
    nb_impr = sum(r["impressions"] for r in nonbranded)
    nb_clicks = sum(r["clicks"] for r in nonbranded)
    organic_keywords = len(q_rows)
    # Page-1 counts NON-BRANDED queries only (the agency's "keywords ranking page 1"
    # metric; counting all queries is dominated by ~hundreds of brand variants).
    kw_page1 = sum(1 for r in nonbranded if 0 < r["position"] <= 10.0)

    blog_impr = blog_clicks = 0.0
    if p_path:
        for r in _read_rows(p_path):
            if "/blogs/" in r["term"] or "/blog/" in r["term"]:
                blog_impr += r["impressions"]
                blog_clicks += r["clicks"]

    out.update({
        "impressions": int(impressions), "clicks": int(clicks),
        "nonbranded_impr": int(nb_impr), "nonbranded_clicks": int(nb_clicks),
        "blog_impr": int(blog_impr), "blog_clicks": int(blog_clicks),
        "organic_keywords_us": organic_keywords, "kw_page1": kw_page1,
        "_live": True,
        "_note": f"from gsc/{month}/ CSV ({organic_keywords} queries; page-1 is "
                 "non-branded; query count capped at GSC's 1000-row export)",
    })
    return out


# ---------------------------------------------------------------------------
# Rank tracking (per configured keyword)
# ---------------------------------------------------------------------------
def rank_report(month: str) -> dict:
    """Match the bot's tracked keywords against the GSC query export and report
    each one's position (best matching query), plus page-1 / top-3 counts."""
    md = _month_dir(month)
    result = {"month": month, "tracked": [], "found": 0, "page1": 0, "top3": 0,
              "_note": ""}
    if not md:
        result["_note"] = f"no GSC export at gsc/{month}/"
        return result
    q_path = _find_csv(md, "quer")
    if not q_path:
        result["_note"] = f"gsc/{month}/ has no queries csv"
        return result

    from lib import reporting
    brand_re = reporting._brand_regex()
    q_rows = _read_rows(q_path)
    by_term = {r["term"].lower(): r for r in q_rows}

    tracked = []
    for kw in config.keywords():
        k = kw["keyword"].lower()
        kw_is_branded = (kw.get("intent") == "branded") or bool(brand_re.search(k))
        row = by_term.get(k)
        if not row:
            # Contains-match. For a non-branded keyword, only match non-branded
            # queries so we don't attribute a branded SERP rank to it. Prefer the
            # highest-impression candidate.
            cands = [r for t, r in by_term.items()
                     if k in t and (kw_is_branded or not brand_re.search(t))]
            row = max(cands, key=lambda r: r["impressions"]) if cands else None
        tracked.append({
            "keyword": kw["keyword"],
            "intent": kw.get("intent"),
            "position": round(row["position"], 1) if row else None,
            "impressions": int(row["impressions"]) if row else 0,
            "clicks": int(row["clicks"]) if row else 0,
            "matched_query": row["term"] if row else None,
        })

    found = [t for t in tracked if t["position"] is not None]
    tracked.sort(key=lambda t: (t["position"] is None, t["position"] or 999))
    result.update({
        "tracked": tracked,
        "found": len(found),
        "page1": sum(1 for t in found if t["position"] <= 10),
        "top3": sum(1 for t in found if t["position"] <= 3),
        "_note": f"matched {len(found)}/{len(tracked)} tracked keywords in gsc/{month}/",
    })
    return result


def _append_rank_history(rr: dict) -> None:
    path = config.data_path(RANK_HISTORY_FILE)
    try:
        hist = json.loads(path.read_text()) if path.exists() else []
    except (OSError, ValueError):
        hist = []
    hist = [h for h in hist if h.get("month") != rr["month"]]
    hist.append({"month": rr["month"], "found": rr["found"],
                 "page1": rr["page1"], "top3": rr["top3"]})
    hist.sort(key=lambda h: h["month"])
    path.write_text(json.dumps(hist, indent=2))


def _md(rr: dict, kpis: dict) -> str:
    L = [f"# Rank Tracking (GSC) — {rr['month']}", ""]
    L.append(f"_Source: {kpis.get('_note','')}_")
    L.append("")
    L.append("| Metric | Value |")
    L.append("| --- | ---: |")
    L.append(f"| Tracked keywords found | {rr['found']} / {len(rr['tracked'])} |")
    L.append(f"| Ranking page 1 (pos ≤ 10) | {rr['page1']} |")
    L.append(f"| Top 3 (pos ≤ 3) | {rr['top3']} |")
    L.append(f"| Total GSC queries | {kpis.get('organic_keywords_us')} |")
    L.append(f"| Non-branded clicks | {kpis.get('nonbranded_clicks')} |")
    L.append("")
    L.append("| Keyword | Intent | Position | Impressions | Clicks | Matched query |")
    L.append("| --- | --- | ---: | ---: | ---: | --- |")
    for t in rr["tracked"]:
        pos = t["position"] if t["position"] is not None else "—"
        L.append(f"| {t['keyword']} | {t['intent']} | {pos} | {t['impressions']} "
                 f"| {t['clicks']} | {t['matched_query'] or '—'} |")
    return "\n".join(L)


def run(month: str | None = None) -> dict:
    """Build the rank-tracking report for `month` (default: latest available export)."""
    months = available_months()
    month = month or (months[-1] if months else config.today()[:7])
    kpis = metrics(month)
    rr = rank_report(month)

    json_path = config.report_path(f"rank-tracking-{month}", "json")
    md_path = config.report_path(f"rank-tracking-{month}", "md")
    json_path.write_text(json.dumps({"kpis": kpis, "ranks": rr}, indent=2))
    md_path.write_text(_md(rr, kpis))
    if rr.get("found"):
        _append_rank_history(rr)
    rr["_json_path"] = str(json_path)
    rr["_md_path"] = str(md_path)
    rr["_kpis"] = kpis
    return rr


def _main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    month = argv[0] if argv else None
    months = available_months()
    print(f"[gsc_import] export dir: {export_dir()}  months: {months or 'none'}")
    r = run(month)
    k = r["_kpis"]
    print(f"[gsc_import] {r['month']}: live={k['_live']} queries={k.get('organic_keywords_us')} "
          f"clicks={k.get('clicks')} nonbranded_clicks={k.get('nonbranded_clicks')} "
          f"kw_page1={k.get('kw_page1')}")
    print(f"[gsc_import] ranks: {r['found']}/{len(r['tracked'])} tracked found, "
          f"page1={r['page1']} top3={r['top3']}")
    print(f"[gsc_import] report: {r['_md_path']}")


if __name__ == "__main__":
    _main()
