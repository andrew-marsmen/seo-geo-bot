"""Backlink engine — ledger, live-status monitoring, anchor strategy, quota.

Replaces the SEO agency's off-page line: the "12–16 DR40+ links/month" quota and
the Backlink Tracker tab (target URL, anchor text, source URL, DR, LIVE status).

What this module automates vs. what stays human:
  * AUTOMATED — the ledger (data/backlinks.json), monthly live-status re-checks
    (does the source page still link to us, dofollow or nofollow?), the anchor-text
    mix vs. a healthy natural profile (the agency's "Anchor Strategy"), quota
    progress vs. config targets, and a prospecting worklist (search operators +
    competitor/money-page angles).
  * HUMAN — the actual outreach, negotiation, payment and publishing. The bot tells
    you WHAT to chase and WHETHER what you built is still live; a person closes it.
    (The seo-backlinks skill drives the judgment + outreach drafting.)

No MCP. Just the ledger file + polite HTTP to verify live links. Degrades to an
empty-but-valid report when the ledger is empty.

Public API:
  load_ledger() -> list[dict]
  add_link(**fields) -> dict
  classify_anchor(anchor, target_url) -> str
  anchor_distribution(links) -> dict
  anchor_recommendation(dist) -> dict
  check_link_status(sess, record) -> dict        (mutates + returns the record)
  monitor(links=None) -> list[dict]
  quota_progress(links, month=None) -> dict
  prospecting_worklist() -> list[dict]
  run(check=True, month=None) -> dict

CLI:  python -m lib.backlinks            # re-check live status + write report
      python -m lib.backlinks no-check   # report from ledger without re-fetching
"""
from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from lib import config

USER_AGENT = "MarsMen-SEO-Bot/1.0 (+backlink-monitor; respectful)"
HTTP_TIMEOUT = 20
CHECK_WORKERS = 4

LEDGER_FILE = "backlinks.json"

# Valid status / type vocab (kept loose; validated on add).
STATUSES = ("live", "lost", "pending", "rejected")
LINK_TYPES = ("guest_post", "niche_edit", "digital_pr", "reciprocal",
              "resource", "directory", "haro", "other")

# Healthy anchor-text mix for a natural profile (shares sum to ~1.0). The
# agency's anchor strategy keeps exact-match LOW to avoid over-optimization
# penalties; brand + naked-url dominate a clean profile.
ANCHOR_TARGET = {
    "branded": 0.42,
    "naked_url": 0.18,
    "generic": 0.12,
    "partial_match": 0.18,
    "topical": 0.07,
    "exact_match": 0.03,
}
# Hard ceiling: exact-match share above this is an over-optimization risk.
EXACT_MATCH_CEILING = 0.12


# ---------------------------------------------------------------------------
# Ledger I/O
# ---------------------------------------------------------------------------
def _ledger_path():
    return config.data_path(LEDGER_FILE)


def load_ledger() -> list[dict]:
    """Read data/backlinks.json -> list of link records (empty list if absent)."""
    path = _ledger_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return []
    return data if isinstance(data, list) else data.get("links", [])


def save_ledger(links: list[dict]) -> None:
    _ledger_path().write_text(json.dumps(links, indent=2))


def _domain_of(url: str) -> str:
    netloc = urlparse(url if url.startswith("http") else "http://" + url).netloc
    return netloc.lower().lstrip("www.") if netloc.startswith("www.") else netloc.lower()


def add_link(target_url: str, anchor_text: str, source_url: str,
             dr: int | None = None, type: str = "other",
             status: str = "pending", rel: str = "unknown",
             date_acquired: str | None = None, cost: float = 0.0,
             notes: str = "") -> dict:
    """Append a link to the ledger (idempotent on source_url+target_url) and save.

    Returns the stored record. Re-adding the same source→target pair updates the
    existing row instead of duplicating it.
    """
    links = load_ledger()
    rec = {
        "target_url": target_url,
        "anchor_text": anchor_text,
        "source_url": source_url,
        "source_domain": _domain_of(source_url),
        "dr": dr,
        "type": type if type in LINK_TYPES else "other",
        "status": status if status in STATUSES else "pending",
        "rel": rel,
        "date_acquired": date_acquired or config.today(),
        "cost": cost,
        "notes": notes,
        "last_checked": None,
    }
    key = (source_url.rstrip("/"), target_url.rstrip("/"))
    for i, ex in enumerate(links):
        if (ex.get("source_url", "").rstrip("/"),
                ex.get("target_url", "").rstrip("/")) == key:
            links[i] = {**ex, **rec}
            save_ledger(links)
            return links[i]
    links.append(rec)
    save_ledger(links)
    return rec


# ---------------------------------------------------------------------------
# Anchor-text classification + strategy
# ---------------------------------------------------------------------------
_GENERIC_ANCHORS = {
    "click here", "here", "read more", "learn more", "this article", "this page",
    "website", "visit", "link", "source", "this study", "more", "read this",
    "see here", "official site", "homepage", "check it out",
}


def _money_keywords() -> list[str]:
    """Exact-match target phrases = commercial/branded keywords from the universe."""
    out: list[str] = []
    for kw in config.keywords():
        intent = (kw.get("intent") or "").lower()
        if intent in ("commercial", "branded"):
            out.append(kw["keyword"].lower())
    return out


def _brand_tokens() -> list[str]:
    b = config.brand()["brand"]
    toks = {b["name"].lower(), b["domain"].lower(), "mars men", "marsmen",
            "mengotomars", "mengo to mars"}
    return [t for t in toks if t]


def classify_anchor(anchor: str, target_url: str = "") -> str:
    """Classify an anchor into branded | naked_url | generic | exact_match |
    partial_match | topical.

    Order matters: brand first, then URL-shaped, then generic, then exact money
    keyword, then partial keyword overlap, else topical.
    """
    a = (anchor or "").strip().lower()
    if not a:
        return "generic"

    if any(tok in a for tok in _brand_tokens()):
        return "branded"

    # URL-shaped anchor (naked link).
    if a.startswith(("http://", "https://", "www.")) or re.search(
            r"\b[\w-]+\.(com|co|org|net|io|men)\b", a):
        return "naked_url"

    if a in _GENERIC_ANCHORS or (len(a.split()) <= 2 and a in _GENERIC_ANCHORS):
        return "generic"

    money = _money_keywords()
    if a in money:
        return "exact_match"

    # Partial: shares a meaningful multi-word slice with a money keyword.
    a_words = set(re.findall(r"[a-z0-9]+", a))
    for mk in money:
        mk_words = set(re.findall(r"[a-z0-9]+", mk))
        if mk_words and len(a_words & mk_words) >= max(2, len(mk_words) // 2):
            return "partial_match"

    return "topical"


def anchor_distribution(links: list[dict]) -> dict:
    """Anchor-type share across LIVE links (the profile search engines actually see)."""
    live = [l for l in links if l.get("status") == "live"]
    counts: dict[str, int] = {k: 0 for k in ANCHOR_TARGET}
    for l in live:
        t = classify_anchor(l.get("anchor_text", ""), l.get("target_url", ""))
        counts[t] = counts.get(t, 0) + 1
    total = sum(counts.values()) or 1
    return {
        "total_live": sum(counts.values()),
        "counts": counts,
        "shares": {k: round(v / total, 3) for k, v in counts.items()},
    }


def anchor_recommendation(dist: dict) -> dict:
    """Recommend the next anchor type(s) to keep the profile natural.

    Compares current shares to ANCHOR_TARGET, flags exact-match over-optimization,
    and recommends the most under-weighted type (never exact_match unless it is
    below its small target AND under the ceiling).
    """
    shares = dist.get("shares", {})
    total_live = dist.get("total_live", 0)
    deltas = {k: round(ANCHOR_TARGET[k] - shares.get(k, 0.0), 3) for k in ANCHOR_TARGET}

    over_optimized = shares.get("exact_match", 0.0) > EXACT_MATCH_CEILING

    # Candidates we are under-weight on, most-deficient first; exclude exact_match
    # from active pushing unless we're under its (small) target and under ceiling.
    candidates = sorted(
        (k for k in deltas if deltas[k] > 0),
        key=lambda k: deltas[k], reverse=True,
    )
    rec_order = [k for k in candidates
                 if k != "exact_match" or (not over_optimized and shares.get(k, 0) < ANCHOR_TARGET[k])]

    warnings: list[str] = []
    if over_optimized:
        warnings.append(
            f"Exact-match anchors are {shares.get('exact_match', 0) * 100:.0f}% of the "
            f"live profile (ceiling {EXACT_MATCH_CEILING * 100:.0f}%). Stop using "
            "exact-match anchors until brand/naked/topical anchors dilute it.")
    if total_live < 10:
        warnings.append(
            f"Only {total_live} live links — anchor ratios are noisy below ~10 links; "
            "favor branded + naked-URL anchors early.")

    return {
        "next_anchor_types": rec_order[:3] or ["branded"],
        "deltas": deltas,
        "over_optimized": over_optimized,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Live-status monitoring
# ---------------------------------------------------------------------------
def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
    return s


def check_link_status(sess: requests.Session, record: dict) -> dict:
    """Fetch a link's source page and verify it still links to our domain.

    Mutates + returns the record with refreshed status / rel / anchor_seen /
    last_checked. A non-200 source or a missing link flips status to "lost"
    (unless it was already rejected). Network errors leave status unchanged but
    note the error.
    """
    record["last_checked"] = config.today()
    our_domain = config.brand()["brand"]["domain"].lower()
    src = record.get("source_url", "")
    if not src:
        record["check_note"] = "no source_url"
        return record

    try:
        r = sess.get(src, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        record["check_note"] = f"fetch error: {type(exc).__name__}"
        return record  # unknown — don't flip a previously-live link on a hiccup

    if r.status_code != 200:
        if record.get("status") != "rejected":
            record["status"] = "lost"
        record["check_note"] = f"source HTTP {r.status_code}"
        return record

    try:
        soup = BeautifulSoup(r.text, "lxml")
    except Exception as exc:  # noqa: BLE001
        record["check_note"] = f"parse error: {exc}"
        return record

    found = None
    for a in soup.find_all("a", href=True):
        if our_domain in a["href"].lower():
            found = a
            break

    if found is None:
        if record.get("status") != "rejected":
            record["status"] = "lost"
        record["check_note"] = "link to our domain not found on source page"
        return record

    # Live. Capture the live anchor text + rel (dofollow vs nofollow).
    record["status"] = "live"
    record["anchor_seen"] = found.get_text(strip=True) or "(empty)"
    rel = " ".join(found.get("rel", []) or []).lower()
    record["rel"] = "nofollow" if "nofollow" in rel else (
        "sponsored" if "sponsored" in rel else "dofollow")
    record["check_note"] = "ok"
    return record


def monitor(links: list[dict] | None = None) -> list[dict]:
    """Re-check every non-rejected link concurrently. Saves + returns the ledger."""
    links = links if links is not None else load_ledger()
    sess = _session()
    to_check = [l for l in links if l.get("status") != "rejected"]
    with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as pool:
        futs = {pool.submit(check_link_status, sess, l): l for l in to_check}
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001
                futs[fut]["check_note"] = f"checker error: {exc}"
    save_ledger(links)
    return links


# ---------------------------------------------------------------------------
# Quota progress
# ---------------------------------------------------------------------------
def quota_progress(links: list[dict], month: str | None = None) -> dict:
    """Links acquired in `month` (YYYY-MM, default current) vs config targets,
    plus DR distribution and dofollow share."""
    month = month or config.today()[:7]
    targets = config.brand().get("targets", {})
    quota = targets.get("links_per_month", 14)
    min_dr = targets.get("min_link_dr", 40)

    live = [l for l in links if l.get("status") == "live"]
    this_month = [l for l in links
                  if (l.get("date_acquired") or "").startswith(month)
                  and l.get("status") in ("live", "pending")]
    this_month_at_dr = [l for l in this_month
                        if (l.get("dr") or 0) >= min_dr]

    drs = [l["dr"] for l in live if isinstance(l.get("dr"), (int, float))]
    dofollow = sum(1 for l in live if l.get("rel") == "dofollow")

    return {
        "month": month,
        "target_links": quota,
        "min_dr": min_dr,
        "acquired_this_month": len(this_month),
        "acquired_this_month_at_dr": len(this_month_at_dr),
        "quota_met": len(this_month_at_dr) >= quota,
        "total_live": len(live),
        "total_in_ledger": len(links),
        "dofollow_live": dofollow,
        "dofollow_share": round(dofollow / len(live), 3) if live else 0.0,
        "dr_avg": round(sum(drs) / len(drs), 1) if drs else None,
        "dr_min": min(drs) if drs else None,
        "dr_max": max(drs) if drs else None,
        "referring_domains_live": len({l.get("source_domain") for l in live if l.get("source_domain")}),
    }


# ---------------------------------------------------------------------------
# Prospecting worklist (deterministic; a human/skill executes it)
# ---------------------------------------------------------------------------
def prospecting_worklist() -> list[dict]:
    """Build a prospecting worklist: angles + ready-to-run search operators.

    Deterministic — derived from the brand, competitors, and money pages. The
    actual finding/qualifying/outreach is done by a person or the seo-backlinks
    skill (which can run these searches live). Each item: {angle, why, queries}.
    """
    b = config.brand()["brand"]
    name = b["name"]
    category = b.get("category", "men's health supplements")
    competitors = [c.split("(")[0].strip() for c in config.brand().get("competitors", [])]
    min_dr = config.brand().get("targets", {}).get("min_link_dr", 40)

    topics = ["testosterone", "tongkat ali", "shilajit", "men's hormone health",
              "low testosterone", "natural testosterone support"]

    work: list[dict] = []

    work.append({
        "angle": "Guest posts on men's-health / fitness blogs",
        "why": f"Topical DR{min_dr}+ guest posts are the agency's bread-and-butter; "
               "earns a contextual, controllable anchor.",
        "queries": [f'"{t}" "write for us"' for t in topics[:3]]
        + [f'"{t}" "guest post" intitle:"men\'s health"' for t in topics[:2]],
    })
    work.append({
        "angle": "Niche edits / link insertions in existing ranking articles",
        "why": "Pages already ranking for our topics pass the most relevant equity; "
               "cheaper + faster than a new guest post.",
        "queries": [f'"{t}" intitle:"best" -site:{b["domain"]}' for t in
                    ["testosterone supplement", "tongkat ali supplement", "shilajit"]],
    })
    work.append({
        "angle": "Competitor backlink gaps (replicate their links)",
        "why": "Domains linking to competitors but not to us are pre-qualified, "
               "topically relevant prospects.",
        "queries": [f'"{c}" testosterone -site:{c.lower().replace(" ", "")}.com'
                    for c in competitors[:4]],
    })
    work.append({
        "angle": "Digital PR / expert commentary (HARO-style)",
        "why": "Journalist requests on men's health → high-DR editorial links + "
               "brand-entity citations that also feed AI visibility.",
        "queries": ['"men\'s health" journalist request testosterone',
                    'help a reporter testosterone OR "hormone health"',
                    f'"{name}" founder expert quote men\'s health'],
    })
    work.append({
        "angle": "Resource / 'best supplements' list pages",
        "why": "Round-up and resource pages are explicitly built to link out; "
               "ask to be added.",
        "queries": [f'"{t}" intitle:"resources" OR inurl:resources' for t in
                    ["men's health", "testosterone"]]
        + ['"best testosterone supplements" intitle:"best" 2026'],
    })
    work.append({
        "angle": "Unlinked brand mentions → request a link",
        "why": "Sites already naming Mars Men are the easiest wins; turn the "
               "mention into a live link (and an AI-citation source).",
        "queries": [f'"{name}" -site:{b["domain"]}',
                    f'"mengotomars" OR "mars men supplement" -site:{b["domain"]}'],
    })
    return work


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def _md_table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def render_markdown(result: dict) -> str:
    q = result["quota"]
    dist = result["anchor_distribution"]
    rec = result["anchor_recommendation"]
    links = result["links"]
    b = config.brand()["brand"]

    L: list[str] = []
    L.append(f"# Backlink Report — {b['name']}")
    L.append(f"**Domain:** {b['domain']}  |  **Date:** {result['date']}  "
             f"|  **Live links:** {q['total_live']} / {q['total_in_ledger']} in ledger")
    L.append("")

    # Quota
    L.append(f"## Monthly quota — {q['month']}")
    status = "✅ met" if q["quota_met"] else "🔴 behind"
    L.append(_md_table(
        ["Metric", "Value"],
        [["Links acquired this month", q["acquired_this_month"]],
         [f"…at DR≥{q['min_dr']}", q["acquired_this_month_at_dr"]],
         ["Target / month", q["target_links"]],
         ["Quota status", status],
         ["Live referring domains", q["referring_domains_live"]],
         ["Avg DR (live)", q["dr_avg"]],
         ["DR range (live)", f"{q['dr_min']}–{q['dr_max']}" if q["dr_min"] is not None else "—"],
         ["Dofollow share (live)", f"{q['dofollow_share'] * 100:.0f}%"]]))
    L.append("")

    # Anchor strategy
    L.append("## Anchor-text profile (live links)")
    rows = []
    for k in ANCHOR_TARGET:
        rows.append([k, dist["counts"].get(k, 0),
                     f"{dist['shares'].get(k, 0) * 100:.0f}%",
                     f"{ANCHOR_TARGET[k] * 100:.0f}%",
                     f"{rec['deltas'].get(k, 0) * 100:+.0f}pp"])
    L.append(_md_table(["Anchor type", "#", "Current", "Target", "Gap"], rows))
    L.append("")
    L.append(f"**Recommended next anchors:** {', '.join(rec['next_anchor_types'])}")
    for w in rec["warnings"]:
        L.append(f"- ⚠️ {w}")
    L.append("")

    # Lost links (action needed)
    lost = [l for l in links if l.get("status") == "lost"]
    if lost:
        L.append(f"## ⚠️ Lost links ({len(lost)}) — reclaim or replace")
        L.append(_md_table(
            ["Source", "Target", "DR", "Note"],
            [[l.get("source_url"), l.get("target_url"), l.get("dr"),
              l.get("check_note", "")] for l in lost]))
        L.append("")

    # Prospecting
    L.append("## Prospecting worklist")
    L.append("_Run these (or invoke the **seo-backlinks** skill). Bot finds + drafts; "
             "you do outreach._")
    L.append("")
    for w in result["prospecting"]:
        L.append(f"### {w['angle']}")
        L.append(f"_{w['why']}_")
        for query in w["queries"]:
            L.append(f"- `{query}`")
        L.append("")

    # Full ledger
    L.append("## Full ledger")
    if links:
        L.append(_md_table(
            ["Source domain", "DR", "Anchor", "Type", "Status", "Rel", "Acquired", "Target"],
            [[l.get("source_domain"), l.get("dr"), l.get("anchor_text"),
              l.get("type"), l.get("status"), l.get("rel"),
              l.get("date_acquired"), l.get("target_url")] for l in links]))
    else:
        L.append("_Ledger is empty. Add links with `add_link(...)` or import the "
                 "agency's backlink tracker, then re-run._")
    L.append("")
    L.append(f"_Generated {result['generated_at']} by lib/backlinks.py_")
    return "\n".join(L)


def run(check: bool = True, month: str | None = None) -> dict:
    """Re-check live status (unless check=False), then write the backlink report.

    Writes reports/<date>_backlinks.{json,md}. Returns the result dict.
    """
    links = monitor() if check else load_ledger()

    dist = anchor_distribution(links)
    rec = anchor_recommendation(dist)
    quota = quota_progress(links, month=month)
    prospecting = prospecting_worklist()

    result = {
        "date": config.today(),
        "generated_at": config.now_iso(),
        "domain": config.brand()["brand"]["domain"],
        "checked_live": check,
        "links": links,
        "quota": quota,
        "anchor_distribution": dist,
        "anchor_recommendation": rec,
        "prospecting": prospecting,
    }

    json_path = config.report_path("backlinks", "json")
    md_path = config.report_path("backlinks", "md")
    json_path.write_text(json.dumps(result, indent=2))
    md_path.write_text(render_markdown(result))
    result["_json_path"] = str(json_path)
    result["_md_path"] = str(md_path)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main(argv: list[str] | None = None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    check = not (argv and argv[0] in ("no-check", "nocheck", "--no-check"))
    res = run(check=check)
    q = res["quota"]
    print(f"[backlinks] ledger={q['total_in_ledger']} live={q['total_live']} "
          f"refdomains={q['referring_domains_live']}")
    print(f"[backlinks] {q['month']}: {q['acquired_this_month_at_dr']}/"
          f"{q['target_links']} DR{q['min_dr']}+ links "
          f"({'met' if q['quota_met'] else 'behind'})")
    if res["anchor_recommendation"]["warnings"]:
        for w in res["anchor_recommendation"]["warnings"]:
            print(f"[backlinks] ⚠️ {w}")
    print(f"[backlinks] report: {res['_md_path']}")


if __name__ == "__main__":
    _main()
