"""AI-visibility monitor — a free substitute for Scrunch-style AI-prompt monitoring.

Measures whether Mars Men is mentioned / cited when AI assistants answer
category questions, computes share-of-voice vs competitors, finds the prompts
where a competitor wins and we are absent (the content gap list), and scores how
citable a brand page is for AI engines.

Pluggable, optional providers — each enabled only when its env key is present:

  * Anthropic  (ANTHROPIC_API_KEY)   — messages API + web_search tool
  * Perplexity (PERPLEXITY_API_KEY)  — sonar (native web search + citations)
  * OpenAI     (OPENAI_API_KEY)      — plain-answer provider (no native search)

With zero keys the module still runs: it emits the full prompt manifest with
status "needs_run" and writes data/ai_visibility_manifest.json so a Claude
agent/skill (with WebSearch) can fill in answers manually.

Allowed deps: requests, pyyaml, beautifulsoup4. Provider SDKs imported lazily.

Public API:
  available_providers() -> list[str]
  query_provider(provider, prompt) -> dict
  brand_presence(answer_text, citations) -> dict
  scan_prompts(providers=None, prompts=None) -> dict
  score_citability(url) -> dict
  run(urls=None, providers=None, prompts=None) -> dict

CLI:  python -m lib.ai_visibility
"""
from __future__ import annotations

import json
import re
import time
from typing import Iterable

import requests

from lib import config

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ANTHROPIC_MODEL = "claude-opus-4-8"
PERPLEXITY_MODEL = "sonar"
OPENAI_MODEL = "gpt-4o"

REQUEST_TIMEOUT = 60          # seconds per HTTP call
THROTTLE_SECONDS = 1.5        # polite sleep between provider calls
USER_AGENT = "mars-seo-bot/ai_visibility (+https://www.mengotomars.com)"

MANIFEST_FILE = "ai_visibility_manifest.json"
HISTORY_FILE = "ai_visibility_history.json"


# ---------------------------------------------------------------------------
# Provider availability
# ---------------------------------------------------------------------------
_PROVIDER_ENV = {
    "anthropic": ("ANTHROPIC_API_KEY", "anthropic_api_key"),
    "perplexity": ("PERPLEXITY_API_KEY", "perplexity_api_key"),
    "openai": ("OPENAI_API_KEY", "openai_api_key"),
}


def _provider_key(provider: str) -> str:
    env_key, cfg_path = _PROVIDER_ENV[provider]
    return config.env(env_key, cfg_path)


def available_providers() -> list[str]:
    """Return providers usable right now (env key present), in a stable order."""
    return [p for p in ("anthropic", "perplexity", "openai") if _provider_key(p)]


# ---------------------------------------------------------------------------
# URL / citation extraction helpers
# ---------------------------------------------------------------------------
_URL_RE = re.compile(r"https?://[^\s)\]\"'<>]+", re.IGNORECASE)


def _extract_urls(text: str) -> list[str]:
    if not text:
        return []
    return [u.rstrip(".,;)") for u in _URL_RE.findall(text)]


def _dedupe(seq: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for s in seq:
        if s and s not in seen:
            seen[s] = None
    return list(seen.keys())


# ---------------------------------------------------------------------------
# 1. query_provider
# ---------------------------------------------------------------------------
def query_provider(provider: str, prompt: str) -> dict:
    """Run a single prompt through one provider.

    Returns {provider, prompt, answer_text, citations:[urls], raw?}.
    On failure returns the same shape plus {error}.
    """
    base = {"provider": provider, "prompt": prompt, "answer_text": "", "citations": []}
    try:
        if provider == "anthropic":
            return {**base, **_query_anthropic(prompt)}
        if provider == "perplexity":
            return {**base, **_query_perplexity(prompt)}
        if provider == "openai":
            return {**base, **_query_openai(prompt)}
        return {**base, "error": f"unknown provider '{provider}'"}
    except Exception as exc:  # noqa: BLE001 — providers fail in many ways; degrade gracefully
        return {**base, "error": f"{type(exc).__name__}: {exc}"}


def _query_anthropic(prompt: str) -> dict:
    """Anthropic messages API with the web_search tool; fall back to plain message."""
    import anthropic  # lazy

    client = anthropic.Anthropic(api_key=_provider_key("anthropic"))

    def _collect(resp) -> dict:
        text_parts: list[str] = []
        citations: list[str] = []
        for block in getattr(resp, "content", []) or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                text_parts.append(getattr(block, "text", "") or "")
                # web_search results attach citations onto text blocks
                for cit in getattr(block, "citations", None) or []:
                    url = getattr(cit, "url", None)
                    if url:
                        citations.append(url)
            elif btype == "web_search_tool_result":
                for item in getattr(block, "content", None) or []:
                    url = getattr(item, "url", None)
                    if url:
                        citations.append(url)
        answer = "\n".join(p for p in text_parts if p).strip()
        citations += _extract_urls(answer)
        return {"answer_text": answer, "citations": _dedupe(citations)}

    # Try with the web_search tool first.
    try:
        resp = client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=1024,
            tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
            messages=[{"role": "user", "content": prompt}],
        )
        out = _collect(resp)
        out["raw"] = {"web_search": True, "stop_reason": getattr(resp, "stop_reason", None)}
        return out
    except Exception:  # web_search unsupported / errored — fall back to plain message
        resp = client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        out = _collect(resp)
        out["raw"] = {"web_search": False, "stop_reason": getattr(resp, "stop_reason", None)}
        return out


def _query_perplexity(prompt: str) -> dict:
    """Perplexity sonar — searches the web natively and returns citations."""
    key = _provider_key("perplexity")
    resp = requests.post(
        "https://api.perplexity.ai/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": PERPLEXITY_MODEL,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    answer = ""
    try:
        answer = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        answer = ""

    citations: list[str] = []
    # Perplexity returns citations in a few shapes across API versions.
    for url in data.get("citations", []) or []:
        if isinstance(url, str):
            citations.append(url)
    for item in data.get("search_results", []) or []:
        if isinstance(item, dict) and item.get("url"):
            citations.append(item["url"])
    citations += _extract_urls(answer)
    return {"answer_text": answer.strip(), "citations": _dedupe(citations), "raw": {"id": data.get("id")}}


def _query_openai(prompt: str) -> dict:
    """OpenAI plain-answer provider (no native web search)."""
    from openai import OpenAI  # lazy

    client = OpenAI(api_key=_provider_key("openai"))
    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1024,
    )
    answer = (resp.choices[0].message.content or "").strip()
    return {"answer_text": answer, "citations": _extract_urls(answer)}


# ---------------------------------------------------------------------------
# 2. brand_presence
# ---------------------------------------------------------------------------
def _brand_aliases() -> list[str]:
    b = config.brand()["brand"]
    name = b["name"]                       # "Mars Men"
    domain = b["domain"]                    # "mengotomars.com"
    aliases = {name.lower(), domain.lower(), "mengotomars", "mars men", "marsmen"}
    return [a for a in aliases if a]


def _competitor_list() -> list[str]:
    return list(config.brand().get("competitors", []) or [])


def _competitor_aliases(competitor: str) -> list[str]:
    """Searchable substrings for a competitor entry.

    Entries like 'TRT (testosterone replacement therapy)' get split into
    'trt' + the parenthetical so we match either form.
    """
    c = competitor.lower()
    aliases = {c}
    m = re.match(r"^(.*?)\s*\((.*)\)\s*$", c)
    if m:
        head, paren = m.group(1).strip(), m.group(2).strip()
        if head:
            aliases.add(head)
        if paren:
            aliases.add(paren)
    return [a for a in aliases if a]


def brand_presence(answer_text: str, citations: list[str] | None = None) -> dict:
    """Detect Mars Men presence in one answer.

    Returns:
      mentioned             brand name/domain appears in the answer text
      cited                 brand domain appears in the citations/urls
      position              1-based order of first brand mention among all brands
                            (Mars Men + competitors), or None if not mentioned
      competitors_mentioned list of competitor names mentioned in the answer
    """
    text = (answer_text or "").lower()
    cites = citations or []
    cites_blob = " ".join(cites).lower()

    brand_aliases = _brand_aliases()
    domain = config.brand()["brand"]["domain"].lower()

    mentioned = any(a in text for a in brand_aliases)
    cited = (domain in cites_blob) or any(
        "mengotomars" in (c or "").lower() for c in cites
    )

    # Find earliest character index of any brand mention to rank position.
    def _first_idx(aliases: list[str]) -> int | None:
        idxs = [text.find(a) for a in aliases if a in text]
        return min(idxs) if idxs else None

    brand_idx = _first_idx(brand_aliases)

    competitors_mentioned: list[str] = []
    competitor_idxs: list[int] = []
    for comp in _competitor_list():
        aliases = _competitor_aliases(comp)
        idx = _first_idx(aliases)
        if idx is not None:
            competitors_mentioned.append(comp)
            competitor_idxs.append(idx)

    position: int | None = None
    if brand_idx is not None:
        # Rank Mars Men's first mention against each competitor's first mention.
        earlier = sum(1 for ci in competitor_idxs if ci < brand_idx)
        position = earlier + 1

    return {
        "mentioned": mentioned,
        "cited": cited,
        "position": position,
        "competitors_mentioned": competitors_mentioned,
    }


# ---------------------------------------------------------------------------
# 3. scan_prompts
# ---------------------------------------------------------------------------
def scan_prompts(providers: list[str] | None = None, prompts: list[dict] | None = None) -> dict:
    """Run every monitored prompt across every available provider and aggregate.

    Mirrors the agency KPIs:
      * total # of prompts monitored
      * # of prompts brand present in

    Plus: cited count, share-of-voice vs competitors, per-cluster breakdown,
    and the GAP list (prompts where a competitor is present but Mars Men is not).
    """
    prompts = prompts if prompts is not None else config.all_llm_prompts()
    providers = providers if providers is not None else available_providers()

    brand_name = config.brand()["brand"]["name"]
    competitors = _competitor_list()

    result: dict = {
        "generated_at": config.now_iso(),
        "date": config.today(),
        "brand": brand_name,
        "providers_used": providers,
        "prompts_monitored": len(prompts),
        "prompts": [],
    }

    # ---- No providers: emit manifest + needs_run rows, do not crash. ----
    if not providers:
        manifest = _write_manifest(prompts)
        result["status"] = "needs_run"
        result["note"] = (
            "No AI provider API key found (ANTHROPIC_API_KEY / PERPLEXITY_API_KEY "
            "/ OPENAI_API_KEY). Set a key, or run this inside a Claude agent/skill "
            "with WebSearch and fill results into the manifest. "
            f"Manifest written to {manifest}."
        )
        result["manifest_path"] = str(manifest)
        for p in prompts:
            result["prompts"].append({
                "prompt": p["prompt"],
                "keyword": p["keyword"],
                "cluster": p["cluster"],
                "intent": p["intent"],
                "target_url": p["target_url"],
                "status": "needs_run",
                "providers": {},
            })
        # Zeroed aggregate so downstream report code never KeyErrors.
        result.update(_empty_aggregate(competitors))
        return result

    result["status"] = "ran"

    # ---- Run prompts across providers. ----
    present_count = 0
    cited_count = 0
    sov_mentions = {brand_name: 0}
    for c in competitors:
        sov_mentions[c] = 0
    cluster_stats: dict[str, dict] = {}
    gap_list: list[dict] = []

    for p in prompts:
        row = {
            "prompt": p["prompt"],
            "keyword": p["keyword"],
            "cluster": p["cluster"],
            "intent": p["intent"],
            "target_url": p["target_url"],
            "status": "ran",
            "providers": {},
        }
        any_mentioned = False
        any_cited = False
        best_position: int | None = None
        comps_here: set[str] = set()

        for prov in providers:
            ans = query_provider(prov, p["prompt"])
            if ans.get("error"):
                row["providers"][prov] = {"error": ans["error"]}
                time.sleep(THROTTLE_SECONDS)
                continue
            pres = brand_presence(ans["answer_text"], ans["citations"])
            row["providers"][prov] = {
                "mentioned": pres["mentioned"],
                "cited": pres["cited"],
                "position": pres["position"],
                "competitors_mentioned": pres["competitors_mentioned"],
                "n_citations": len(ans["citations"]),
            }
            any_mentioned = any_mentioned or pres["mentioned"]
            any_cited = any_cited or pres["cited"]
            if pres["position"] is not None:
                best_position = (
                    pres["position"] if best_position is None
                    else min(best_position, pres["position"])
                )
            comps_here.update(pres["competitors_mentioned"])
            time.sleep(THROTTLE_SECONDS)

        row["mentioned"] = any_mentioned
        row["cited"] = any_cited
        row["best_position"] = best_position
        row["competitors_mentioned"] = sorted(comps_here)

        if any_mentioned:
            present_count += 1
            sov_mentions[brand_name] += 1
        if any_cited:
            cited_count += 1
        for c in comps_here:
            sov_mentions[c] = sov_mentions.get(c, 0) + 1

        # Per-cluster.
        cl = p["cluster"] or "uncategorized"
        cs = cluster_stats.setdefault(cl, {"monitored": 0, "present": 0, "cited": 0})
        cs["monitored"] += 1
        if any_mentioned:
            cs["present"] += 1
        if any_cited:
            cs["cited"] += 1

        # GAP: a competitor wins and Mars Men is absent — top content target.
        if comps_here and not any_mentioned:
            gap_list.append({
                "prompt": p["prompt"],
                "keyword": p["keyword"],
                "cluster": cl,
                "intent": p["intent"],
                "target_url": p["target_url"],
                "competitors_present": sorted(comps_here),
            })

        result["prompts"].append(row)

    # ---- Share-of-voice. ----
    total_brand_mentions = sum(sov_mentions.values())
    sov = []
    for name, n in sorted(sov_mentions.items(), key=lambda kv: kv[1], reverse=True):
        pct = round(100 * n / total_brand_mentions, 1) if total_brand_mentions else 0.0
        sov.append({"brand": name, "mentions": n, "sov_pct": pct, "is_us": name == brand_name})

    monitored = len(prompts)
    result["prompts_present"] = present_count
    result["prompts_cited"] = cited_count
    result["presence_rate_pct"] = round(100 * present_count / monitored, 1) if monitored else 0.0
    result["citation_rate_pct"] = round(100 * cited_count / monitored, 1) if monitored else 0.0
    result["share_of_voice"] = sov
    result["sov_pct"] = next((s["sov_pct"] for s in sov if s["is_us"]), 0.0)
    result["clusters"] = [
        {
            "cluster": k,
            "monitored": v["monitored"],
            "present": v["present"],
            "cited": v["cited"],
            "presence_rate_pct": round(100 * v["present"] / v["monitored"], 1) if v["monitored"] else 0.0,
        }
        for k, v in sorted(cluster_stats.items())
    ]
    result["gap_list"] = gap_list
    return result


def _empty_aggregate(competitors: list[str]) -> dict:
    brand_name = config.brand()["brand"]["name"]
    sov = [{"brand": brand_name, "mentions": 0, "sov_pct": 0.0, "is_us": True}]
    for c in competitors:
        sov.append({"brand": c, "mentions": 0, "sov_pct": 0.0, "is_us": False})
    return {
        "prompts_present": 0,
        "prompts_cited": 0,
        "presence_rate_pct": 0.0,
        "citation_rate_pct": 0.0,
        "share_of_voice": sov,
        "sov_pct": 0.0,
        "clusters": [],
        "gap_list": [],
    }


def _write_manifest(prompts: list[dict]) -> str:
    """Agent-runnable manifest: every {prompt, keyword} for manual fill-in."""
    path = config.data_path(MANIFEST_FILE)
    payload = {
        "generated_at": config.now_iso(),
        "brand": config.brand()["brand"]["name"],
        "instructions": (
            "No AI API key is set. A Claude agent/skill with WebSearch can run "
            "each prompt below against the live web, then record whether Mars Men "
            "(mengotomars.com) is mentioned/cited and which competitors appear. "
            "Fill 'result' for each item, then re-run reporting."
        ),
        "competitors": _competitor_list(),
        "items": [
            {
                "prompt": p["prompt"],
                "keyword": p["keyword"],
                "cluster": p["cluster"],
                "intent": p["intent"],
                "target_url": p["target_url"],
                "result": {"mentioned": None, "cited": None, "competitors_mentioned": []},
            }
            for p in prompts
        ],
    }
    path.write_text(json.dumps(payload, indent=2))
    return str(path)


# ---------------------------------------------------------------------------
# 4. score_citability
# ---------------------------------------------------------------------------
def score_citability(url: str) -> dict:
    """Score 0-100 how citable a brand page is for AI engines.

    Components (each contributes to the total): direct-answer block near the top,
    question-style H2s, lists/tables, cited sources / outbound study links, schema
    (FAQ/Article/Product), author / medical-reviewer byline, freshness/date,
    statistic density. Returns score + per-component breakdown + concrete fixes.
    """
    abs_url = config.url(url)
    out: dict = {
        "url": abs_url,
        "score": 0,
        "components": {},
        "fixes": [],
    }

    try:
        resp = requests.get(abs_url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        html = resp.text
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    from bs4 import BeautifulSoup  # allowed dep, import here to keep top clean

    soup = BeautifulSoup(html, "html.parser")
    comp: dict[str, dict] = {}
    fixes: list[str] = []

    # ---- Direct-answer block (40-80 word paragraph near the top). ----
    paragraphs = soup.find_all("p")
    direct_answer = False
    for p in paragraphs[:8]:  # only consider the top of the page
        words = len((p.get_text() or "").split())
        if 40 <= words <= 80:
            direct_answer = True
            break
    comp["direct_answer_block"] = {"max": 20, "points": 20 if direct_answer else 0,
                                   "found": direct_answer}
    if not direct_answer:
        fixes.append("Add a 40-80 word direct-answer (AIO) paragraph high on the page "
                     "that answers the page's core question in the first sentence.")

    # ---- Question-style H2/H3 headings. ----
    headings = [h.get_text(strip=True) for h in soup.find_all(["h2", "h3"])]
    q_headings = [h for h in headings if h.endswith("?") or re.match(
        r"^(how|what|why|when|where|which|who|does|do|is|are|can)\b", h.lower())]
    has_q = len(q_headings) >= 1
    comp["question_headings"] = {"max": 12, "points": min(12, 4 * len(q_headings)),
                                 "count": len(q_headings)}
    if not has_q:
        fixes.append("Use question-style H2s that mirror real AI prompts "
                     "(e.g. 'Does shilajit increase testosterone?').")

    # ---- Lists / tables (scannable structure AI engines quote). ----
    n_lists = len(soup.find_all(["ul", "ol"]))
    n_tables = len(soup.find_all("table"))
    has_struct = (n_lists + n_tables) > 0
    comp["lists_tables"] = {"max": 12, "points": min(12, 4 * (n_lists + n_tables)),
                            "lists": n_lists, "tables": n_tables}
    if not has_struct:
        fixes.append("Add bulleted/numbered lists or a comparison table — "
                     "AI answers preferentially quote structured passages.")

    # ---- Cited sources / outbound study links. ----
    domain = config.brand()["brand"]["domain"].lower()
    outbound = 0
    for a in soup.find_all("a", href=True):
        href = a["href"].lower()
        if href.startswith("http") and domain not in href:
            outbound += 1
    study_links = 0
    study_hosts = ("ncbi.nlm.nih.gov", "pubmed", "doi.org", "nih.gov",
                   "sciencedirect", "nature.com", "thelancet", "jamanetwork")
    for a in soup.find_all("a", href=True):
        if any(h in a["href"].lower() for h in study_hosts):
            study_links += 1
    has_sources = outbound > 0 or study_links > 0
    comp["cited_sources"] = {"max": 14, "points": min(14, 7 * (1 if study_links else 0) + min(7, outbound)),
                             "outbound_links": outbound, "study_links": study_links}
    if study_links == 0:
        fixes.append("Cite named clinical studies with outbound links to PubMed/DOI "
                     "(e.g. Tambi 2012, Wankhede 2016) — AI engines reward verifiable sourcing.")

    # ---- Schema (FAQ / Article / Product JSON-LD or microdata). ----
    schema_types: list[str] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        for t in re.findall(r'"@type"\s*:\s*"([^"]+)"', raw):
            schema_types.append(t)
    wanted = {"FAQPage", "Article", "BlogPosting", "Product", "MedicalWebPage", "HowTo"}
    matched = sorted(set(schema_types) & wanted)
    has_schema = bool(matched)
    comp["schema"] = {"max": 12, "points": 12 if has_schema else 0,
                      "types": sorted(set(schema_types))}
    if not has_schema:
        fixes.append("Add JSON-LD schema (FAQPage / Article / Product) so AI engines "
                     "can parse Q&A pairs and entity facts directly.")

    # ---- Author / medical-reviewer byline. ----
    page_text = soup.get_text(" ", strip=True).lower()
    byline = any(k in page_text for k in
                 ("medically reviewed", "reviewed by", "written by", "author",
                  "md", "ph.d", "phd", "fact-checked", "fact checked"))
    has_person_schema = any(t == "Person" for t in schema_types)
    byline = byline or has_person_schema
    comp["author_byline"] = {"max": 10, "points": 10 if byline else 0, "found": byline}
    if not byline:
        fixes.append("Add a named author + medical-reviewer byline (E-E-A-T) — "
                     "AI engines weight trust signals when choosing what to cite.")

    # ---- Freshness / visible date. ----
    has_date = False
    if soup.find("time"):
        has_date = True
    if re.search(r"\b(20\d{2})\b", page_text) and re.search(
            r"(updated|published|reviewed)", page_text):
        has_date = True
    comp["freshness"] = {"max": 10, "points": 10 if has_date else 0, "found": has_date}
    if not has_date:
        fixes.append("Show a visible 'Last updated' date and add datePublished/"
                     "dateModified to schema — recency drives AI citation choices.")

    # ---- Statistic density (numbers/percentages AI loves to quote). ----
    stats = len(re.findall(r"\b\d+(\.\d+)?\s?%|\b\d{2,}\b", page_text))
    good_stats = stats >= 5
    comp["stat_density"] = {"max": 10, "points": 10 if good_stats else (5 if stats >= 2 else 0),
                            "count": stats}
    if not good_stats:
        fixes.append("Add concrete statistics (percentages, dosages, study Ns) — "
                     "quotable numbers materially raise citation likelihood.")

    total = sum(c["points"] for c in comp.values())
    out["score"] = min(100, total)
    out["components"] = comp
    out["fixes"] = fixes
    return out


# ---------------------------------------------------------------------------
# History + Markdown report
# ---------------------------------------------------------------------------
def _append_history(scan: dict) -> None:
    path = config.data_path(HISTORY_FILE)
    history = []
    if path.exists():
        try:
            history = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            history = []
    history.append({
        "date": scan.get("date", config.today()),
        "prompts_monitored": scan.get("prompts_monitored", 0),
        "prompts_present": scan.get("prompts_present", 0),
        "prompts_cited": scan.get("prompts_cited", 0),
        "sov_pct": scan.get("sov_pct", 0.0),
    })
    path.write_text(json.dumps(history, indent=2))


def _markdown_report(scan: dict, citability: list[dict] | None) -> str:
    b = scan.get("brand", "Mars Men")
    lines: list[str] = []
    lines.append(f"# AI Visibility — {b}")
    lines.append("")
    lines.append(f"_Generated {scan.get('generated_at', config.now_iso())}_")
    lines.append("")

    if scan.get("status") == "needs_run":
        lines.append("> **Status: needs run.** " + scan.get("note", ""))
        lines.append("")

    lines.append("## KPIs")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("| --- | --- |")
    lines.append(f"| Total # of prompts monitored | {scan.get('prompts_monitored', 0)} |")
    lines.append(f"| # of prompts brand present in | {scan.get('prompts_present', 0)} |")
    lines.append(f"| # of prompts cited | {scan.get('prompts_cited', 0)} |")
    lines.append(f"| Presence rate | {scan.get('presence_rate_pct', 0.0)}% |")
    lines.append(f"| Citation rate | {scan.get('citation_rate_pct', 0.0)}% |")
    lines.append(f"| Share of voice (us) | {scan.get('sov_pct', 0.0)}% |")
    lines.append(f"| Providers used | {', '.join(scan.get('providers_used', [])) or 'none'} |")
    lines.append("")

    sov = scan.get("share_of_voice", [])
    if sov:
        lines.append("## Share of Voice vs Competitors")
        lines.append("")
        lines.append("| Brand | Mentions | SoV % |")
        lines.append("| --- | ---: | ---: |")
        for s in sov:
            star = " (us)" if s.get("is_us") else ""
            lines.append(f"| {s['brand']}{star} | {s['mentions']} | {s['sov_pct']}% |")
        lines.append("")

    clusters = scan.get("clusters", [])
    if clusters:
        lines.append("## Per-Cluster Breakdown")
        lines.append("")
        lines.append("| Cluster | Monitored | Present | Cited | Presence % |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for c in clusters:
            lines.append(
                f"| {c['cluster']} | {c['monitored']} | {c['present']} | "
                f"{c['cited']} | {c['presence_rate_pct']}% |"
            )
        lines.append("")

    gaps = scan.get("gap_list", [])
    lines.append("## Prioritized GAP List")
    lines.append("")
    lines.append("_Prompts where a competitor is present but Mars Men is absent — "
                 "highest-priority content targets._")
    lines.append("")
    if gaps:
        lines.append("| Prompt | Cluster | Competitors present | Target URL |")
        lines.append("| --- | --- | --- | --- |")
        for g in gaps:
            comps = ", ".join(g["competitors_present"])
            tgt = g.get("target_url") or "_(needs page)_"
            lines.append(f"| {g['prompt']} | {g['cluster']} | {comps} | {tgt} |")
    else:
        lines.append("_No gaps recorded_ (no scan run yet, or no competitor-only prompts).")
    lines.append("")

    if citability:
        lines.append("## Page Citability Scores")
        lines.append("")
        lines.append("| URL | Score | Top fixes |")
        lines.append("| --- | ---: | --- |")
        for c in citability:
            if c.get("error"):
                lines.append(f"| {c['url']} | error | {c['error']} |")
                continue
            top = "; ".join(c.get("fixes", [])[:2]) or "—"
            lines.append(f"| {c['url']} | {c['score']}/100 | {top} |")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Top-level run()
# ---------------------------------------------------------------------------
def _default_citability_urls() -> list[str]:
    key_urls = config.brand().get("key_urls", {})
    urls: list[str] = []
    if key_urls.get("homepage"):
        urls.append(key_urls["homepage"])
    urls.extend(key_urls.get("pdps", []) or [])
    return urls


def run(urls: list[str] | None = None,
        providers: list[str] | None = None,
        prompts: list[dict] | None = None) -> dict:
    """Run a full AI-visibility pass: scan prompts + score page citability.

    Writes JSON + Markdown to reports/ and appends a trend row to
    data/ai_visibility_history.json. `urls` defaults to homepage + PDPs.
    """
    scan = scan_prompts(providers=providers, prompts=prompts)

    cit_urls = urls if urls is not None else _default_citability_urls()
    citability = [score_citability(u) for u in cit_urls]

    bundle = {
        "scan": scan,
        "citability": citability,
    }

    json_path = config.report_path("ai-visibility", "json")
    md_path = config.report_path("ai-visibility", "md")
    json_path.write_text(json.dumps(bundle, indent=2))
    md_path.write_text(_markdown_report(scan, citability))

    _append_history(scan)

    bundle["report_json"] = str(json_path)
    bundle["report_md"] = str(md_path)
    return bundle


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main() -> None:
    provs = available_providers()
    if provs:
        print(f"[ai_visibility] running scan with providers: {', '.join(provs)}")
    else:
        print("[ai_visibility] no provider API keys found — emitting manifest "
              "(set ANTHROPIC_API_KEY / PERPLEXITY_API_KEY / OPENAI_API_KEY, "
              "or run inside a Claude agent with WebSearch).")
    bundle = run()
    scan = bundle["scan"]
    print(f"[ai_visibility] status={scan.get('status')} "
          f"monitored={scan.get('prompts_monitored')} "
          f"present={scan.get('prompts_present')} "
          f"cited={scan.get('prompts_cited')} "
          f"sov={scan.get('sov_pct')}%")
    print(f"[ai_visibility] report JSON: {bundle['report_json']}")
    print(f"[ai_visibility] report MD:   {bundle['report_md']}")
    if scan.get("status") == "needs_run":
        print(f"[ai_visibility] manifest:    {scan.get('manifest_path')}")


if __name__ == "__main__":
    _main()
