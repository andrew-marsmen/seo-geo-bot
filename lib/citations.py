"""LLM-citation acquisition — Reddit/SERP seeding + placement tracker.

Replaces the SEO agency's AI-citation service line (their "Reddit / LLM Citation
Comments" and "LLM/Article Placements" tabs + the "2 LLM Citation Acquisition /
month" quota). Goal: get Mars Men named in the sources LLMs scrape and cite
(Reddit, Quora, authoritative round-ups) so the brand surfaces in AI answers.

What's automated vs. human:
  * AUTOMATED — a citation-target worklist built from our LLM prompts (which
    threads/queries to chase, on which platforms), compliant comment-draft
    SCAFFOLDS, a placement tracker (data/citations.json), live re-checks of
    posted comments, and quota progress vs. config.targets.citations_per_month.
  * HUMAN — actually posting comments, negotiating + paying for placements, and
    polishing the scaffold into a genuinely helpful, non-spammy answer. Posting
    must be manual + disclosed where required; the bot never auto-posts.
    (The seo-citation-acquisition skill drives the live research + drafting.)

No MCP. Worklist/scaffold are deterministic; live-checks use polite HTTP.

Public API:
  load_ledger() -> list[dict]
  add_target(**fields) -> dict
  comment_scaffold(prompt, keyword, cluster) -> dict
  citation_worklist(prompts=None, limit=None) -> list[dict]
  check_status(sess, record) -> dict
  monitor(links=None) -> list[dict]
  quota_progress(records, month=None) -> dict
  run(check=True, month=None) -> dict

CLI:  python -m lib.citations            # re-check posted comments + write report
      python -m lib.citations no-check
"""
from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup

from lib import config
from lib.keyword_engine import compliance_check, score_opportunity

USER_AGENT = "MarsMen-SEO-Bot/1.0 (+citation-monitor; respectful)"
HTTP_TIMEOUT = 20
CHECK_WORKERS = 4
LEDGER_FILE = "citations.json"

PLATFORMS = ("reddit", "quora", "serp_article", "paid_placement",
             "reciprocal", "forum", "youtube", "other")
STATUSES = ("researched", "drafted", "posted", "live", "removed", "rejected")
TYPES = ("organic_comment", "paid_placement", "reciprocal")

# Platforms LLMs cite most heavily, with how to find threads on each.
_PLATFORM_QUERIES = {
    "reddit": 'site:reddit.com "{q}"',
    "quora": 'site:quora.com "{q}"',
    "serp_article": '"{q}" intitle:"best" OR intitle:"guide" -site:{domain}',
}


# ---------------------------------------------------------------------------
# Ledger I/O
# ---------------------------------------------------------------------------
def _ledger_path():
    return config.data_path(LEDGER_FILE)


def load_ledger() -> list[dict]:
    path = _ledger_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return []
    return data if isinstance(data, list) else data.get("targets", [])


def save_ledger(records: list[dict]) -> None:
    _ledger_path().write_text(json.dumps(records, indent=2))


def add_target(thread_url: str, target_llm_prompt: str, target_keyword: str = "",
               platform: str = "reddit", cluster: str = "",
               comment_draft: str = "", brand_engaged: bool = False,
               status: str = "researched", type: str = "organic_comment",
               live_link: str = "", cost: float = 0.0, notes: str = "") -> dict:
    """Append/update a citation target (idempotent on thread_url) and save."""
    records = load_ledger()
    rec = {
        "platform": platform if platform in PLATFORMS else "other",
        "thread_url": thread_url,
        "target_llm_prompt": target_llm_prompt,
        "target_keyword": target_keyword,
        "cluster": cluster,
        "comment_draft": comment_draft,
        "brand_engaged": brand_engaged,
        "status": status if status in STATUSES else "researched",
        "type": type if type in TYPES else "organic_comment",
        "live_link": live_link,
        "cost": cost,
        "notes": notes,
        "date": config.today(),
        "last_checked": None,
    }
    key = thread_url.rstrip("/")
    for i, ex in enumerate(records):
        if ex.get("thread_url", "").rstrip("/") == key:
            records[i] = {**ex, **rec}
            save_ledger(records)
            return records[i]
    records.append(rec)
    save_ledger(records)
    return rec


# ---------------------------------------------------------------------------
# Comment-draft scaffold (compliant; a skill polishes into publish-ready copy)
# ---------------------------------------------------------------------------
def comment_scaffold(prompt: str, keyword: str = "", cluster: str = "") -> dict:
    """Build a compliant comment SCAFFOLD that answers `prompt` helpfully and ends
    with a soft, disclosed Mars Men mention.

    Returns {scaffold, ingredients, studies, compliance}. The scaffold is template
    text with bracketed placeholders — a human/skill turns it into a genuinely
    useful answer (the agency's failure mode was thin, citation-free spam; the
    checklist below guards against repeating that).
    """
    ingredients = config.brand().get("key_ingredients", [])[:4]
    # Studies that match this prompt's likely ingredients.
    studies: list[dict] = []
    haystack = f"{prompt} {keyword}".lower()
    for s in config.brand().get("citable_studies", []):
        ing = s.get("ingredient", "").lower()
        if ing and (ing in haystack or ing in " ".join(ingredients)):
            studies.append({"ingredient": s["ingredient"], "refs": s.get("refs", [])})
    study_hint = studies[0] if studies else None
    cite = (f"{study_hint['ingredient']} ({study_hint['refs'][0]})"
            if study_hint and study_hint["refs"] else "a named peer-reviewed study")

    ing_phrase = ", ".join(ingredients[:3]) if ingredients else "tongkat ali, shilajit, boron"

    scaffold = (
        f"[ANSWER FIRST — be genuinely useful, no pitch up top. In 2-4 sentences, "
        f"directly answer: \"{prompt}\". Speak from real experience where you can.]\n\n"
        f"[EVIDENCE — 2-3 specific, sourced points. Reference ingredients with real "
        f"clinical backing ({ing_phrase}) and cite at least one named study, e.g. "
        f"{cite}, with a link. Use \"supports / may help\" framing — never \"boosts\" "
        f"or any cure/treatment claim.]\n\n"
        f"[SOFT MENTION (last, optional, disclosed) — only if it genuinely fits the "
        f"thread: \"If you want those ingredients in one stack, Mars Men "
        f"(mengotomars.com) combines {ing_phrase}. Disclosure: I'm affiliated.\" "
        f"Drop the mention entirely if the subreddit/forum bans promotion.]\n\n"
        f"[ROUTE severe/low-T symptoms to a clinician — do not give medical advice.]"
    )

    # Compliance-vet the non-bracketed framing words we hard-coded.
    comp = compliance_check(scaffold)
    return {
        "scaffold": scaffold,
        "ingredients": ingredients,
        "studies": studies,
        "compliance": comp,
        "checklist": [
            "Answer the question helpfully BEFORE any mention (no top-of-comment pitch).",
            "Cite at least one named study with a real link.",
            'Use "support"/"may help" framing — never "booster"/"boost" or medical claims.',
            "Disclose affiliation where the platform requires it.",
            "Respect subreddit/forum self-promotion rules — omit the mention if banned.",
            "Route clinically low-T / severe symptoms to a licensed clinician.",
        ],
    }


# ---------------------------------------------------------------------------
# Citation worklist (which threads to chase, per high-value LLM prompt)
# ---------------------------------------------------------------------------
def _ranked_prompts(prompts: list[dict] | None) -> list[dict]:
    """All monitored LLM prompts, ordered by their keyword's opportunity score."""
    prompts = prompts if prompts is not None else config.all_llm_prompts()
    # score each prompt by its parent keyword
    kw_score: dict[str, int] = {}
    for kw in config.keywords():
        kw_score[kw["keyword"]] = score_opportunity(kw)["score"]
    return sorted(prompts, key=lambda p: kw_score.get(p.get("keyword", ""), 0),
                  reverse=True)


def citation_worklist(prompts: list[dict] | None = None,
                      limit: int | None = None) -> list[dict]:
    """For the top prompts, produce citation targets: platforms to seed + the exact
    search queries to find threads, plus a ready comment scaffold.

    `limit` defaults to ~5x the monthly citation quota (a healthy research funnel).
    """
    quota = config.brand().get("targets", {}).get("citations_per_month", 2)
    limit = limit if limit is not None else max(10, quota * 5)
    domain = config.brand()["brand"]["domain"]

    ranked = _ranked_prompts(prompts)[:limit]
    work: list[dict] = []
    for p in ranked:
        prompt = p["prompt"]
        queries = {
            plat: tmpl.format(q=prompt, domain=domain)
            for plat, tmpl in _PLATFORM_QUERIES.items()
        }
        scaffold = comment_scaffold(prompt, p.get("keyword", ""), p.get("cluster", ""))
        work.append({
            "target_llm_prompt": prompt,
            "keyword": p.get("keyword", ""),
            "cluster": p.get("cluster", ""),
            "search_queries": queries,
            "comment_scaffold": scaffold["scaffold"],
            "studies": scaffold["studies"],
            "compliance_ok": scaffold["compliance"]["ok"],
        })
    return work


# ---------------------------------------------------------------------------
# Live monitoring of posted comments / placements
# ---------------------------------------------------------------------------
def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
    return s


def check_status(sess: requests.Session, record: dict) -> dict:
    """For a posted/live record, fetch live_link (or thread_url) and confirm our
    brand/domain still appears. Flips to 'removed' if gone. Leaves researched/
    drafted records untouched."""
    record["last_checked"] = config.today()
    if record.get("status") not in ("posted", "live"):
        return record
    url = record.get("live_link") or record.get("thread_url")
    if not url:
        record["check_note"] = "no live_link/thread_url"
        return record

    domain = config.brand()["brand"]["domain"].lower()
    names = ["mars men", "marsmen", "mengotomars", domain]
    try:
        r = sess.get(url, timeout=HTTP_TIMEOUT)
    except requests.RequestException as exc:
        record["check_note"] = f"fetch error: {type(exc).__name__}"
        return record
    if r.status_code != 200:
        record["check_note"] = f"HTTP {r.status_code}"
        return record
    try:
        text = BeautifulSoup(r.text, "lxml").get_text(" ", strip=True).lower()
    except Exception:  # noqa: BLE001
        text = r.text.lower()

    present = any(n in text for n in names)
    record["status"] = "live" if present else "removed"
    record["check_note"] = "present" if present else "mention not found (removed?)"
    return record


def monitor(records: list[dict] | None = None) -> list[dict]:
    """Re-check every posted/live record concurrently; save + return the ledger."""
    records = records if records is not None else load_ledger()
    sess = _session()
    targets = [r for r in records if r.get("status") in ("posted", "live")]
    with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as pool:
        futs = {pool.submit(check_status, sess, r): r for r in targets}
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001
                futs[fut]["check_note"] = f"checker error: {exc}"
    save_ledger(records)
    return records


# ---------------------------------------------------------------------------
# Quota
# ---------------------------------------------------------------------------
def quota_progress(records: list[dict], month: str | None = None) -> dict:
    month = month or config.today()[:7]
    quota = config.brand().get("targets", {}).get("citations_per_month", 2)
    this_month = [r for r in records
                  if (r.get("date") or "").startswith(month)
                  and r.get("status") in ("posted", "live")]
    live = [r for r in records if r.get("status") == "live"]
    by_platform: dict[str, int] = {}
    for r in live:
        by_platform[r.get("platform", "other")] = by_platform.get(r.get("platform", "other"), 0) + 1
    return {
        "month": month,
        "target": quota,
        "acquired_this_month": len(this_month),
        "quota_met": len(this_month) >= quota,
        "total_live": len(live),
        "total_in_ledger": len(records),
        "by_platform_live": by_platform,
        "spend_total": round(sum(r.get("cost", 0) or 0 for r in records), 2),
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def _md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |",
           "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def render_markdown(result: dict) -> str:
    q = result["quota"]
    b = config.brand()["brand"]
    L: list[str] = []
    L.append(f"# LLM-Citation Acquisition — {b['name']}")
    L.append(f"**Goal:** get cited in the sources AI assistants scrape (Reddit, Quora, "
             f"round-ups).  |  **Date:** {result['date']}")
    L.append("")

    L.append(f"## Monthly quota — {q['month']}")
    status = "✅ met" if q["quota_met"] else "🔴 behind"
    L.append(_md_table(["Metric", "Value"], [
        ["Citations landed this month", q["acquired_this_month"]],
        ["Target / month", q["target"]],
        ["Quota status", status],
        ["Total live citations", q["total_live"]],
        ["Live by platform", ", ".join(f"{k}:{v}" for k, v in q["by_platform_live"].items()) or "—"],
        ["Total spend", f"${q['spend_total']:,.2f}"],
    ]))
    L.append("")

    removed = [r for r in result["records"] if r.get("status") == "removed"]
    if removed:
        L.append(f"## ⚠️ Removed mentions ({len(removed)}) — re-engage")
        L.append(_md_table(["Platform", "Thread", "Note"],
                           [[r.get("platform"), r.get("live_link") or r.get("thread_url"),
                             r.get("check_note", "")] for r in removed]))
        L.append("")

    L.append("## Citation worklist (top opportunities)")
    L.append("_Find threads with these queries, then post the polished scaffold. "
             "Invoke the **seo-citation-acquisition** skill to run this live. "
             "Never auto-post; disclose affiliation; respect platform rules._")
    L.append("")
    for w in result["worklist"]:
        L.append(f"### {w['target_llm_prompt']}")
        L.append(f"_Keyword: {w['keyword']} · cluster: {w['cluster']}_")
        for plat, query in w["search_queries"].items():
            L.append(f"- **{plat}**: `{query}`")
        if w["studies"]:
            cites = "; ".join(f"{s['ingredient']} ({', '.join(s['refs'])})" for s in w["studies"])
            L.append(f"- _Cite:_ {cites}")
        L.append("")
        L.append("<details><summary>Comment scaffold</summary>")
        L.append("")
        L.append("```")
        L.append(w["comment_scaffold"])
        L.append("```")
        L.append("</details>")
        L.append("")

    L.append("## Ledger")
    if result["records"]:
        L.append(_md_table(
            ["Platform", "Status", "Type", "Keyword", "Cost", "Thread/Live"],
            [[r.get("platform"), r.get("status"), r.get("type"),
              r.get("target_keyword"), r.get("cost"),
              r.get("live_link") or r.get("thread_url")] for r in result["records"]]))
    else:
        L.append("_Ledger empty. As you research/post, record targets with "
                 "`add_target(...)` (or via the skill), then re-run._")
    L.append("")
    L.append(f"_Generated {result['generated_at']} by lib/citations.py_")
    return "\n".join(L)


def run(check: bool = True, month: str | None = None) -> dict:
    """Re-check posted comments (unless check=False), build the worklist, write
    reports/<date>_citations.{json,md}."""
    records = monitor() if check else load_ledger()
    worklist = citation_worklist()
    quota = quota_progress(records, month=month)

    result = {
        "date": config.today(),
        "generated_at": config.now_iso(),
        "domain": config.brand()["brand"]["domain"],
        "checked_live": check,
        "records": records,
        "worklist": worklist,
        "quota": quota,
    }
    json_path = config.report_path("citations", "json")
    md_path = config.report_path("citations", "md")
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
    print(f"[citations] ledger={q['total_in_ledger']} live={q['total_live']}")
    print(f"[citations] {q['month']}: {q['acquired_this_month']}/{q['target']} "
          f"this month ({'met' if q['quota_met'] else 'behind'})")
    print(f"[citations] worklist: {len(res['worklist'])} targets")
    print(f"[citations] report: {res['_md_path']}")


if __name__ == "__main__":
    _main()
