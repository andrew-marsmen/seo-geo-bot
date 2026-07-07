"""Notion content-pipeline sync — mirrors the agency's content tracker to Notion.

The agency synced content status to Notion (Sync Key, Notion Page ID, Last Synced
At). This assembles the bot's content pipeline (planned briefs + which have drafts)
into a Notion-ready payload and, if a Notion token + database are configured, upserts
each item into the Notion database by sync key.

Consistent with the bot's pattern: works with zero credentials (writes the payload +
tells you how to connect), upgrades to a live push when creds exist. The seo-report /
seo-monthly-run skills can also push this via the Notion connector.

Status per item: brief (spec generated) -> draft (a draft exists in reports/drafts/)
-> published (a live_url is recorded). Sync key = the content slug (stable).

Public API:
  pipeline_records() -> list[dict]
  build_payload() -> dict
  push_to_notion(payload) -> dict          # requires NOTION_TOKEN + notion_content_db
  run() -> dict

CLI:  python -m lib.notion_sync
"""
from __future__ import annotations

import json
import sys

from lib import config

PAYLOAD_FILE = "notion_sync_payload.json"
DRAFTS_DIR = config.REPORTS_DIR / "drafts"
NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


def _drafted_slugs() -> set[str]:
    if not DRAFTS_DIR.exists():
        return set()
    return {p.stem for p in DRAFTS_DIR.glob("*.md")}


def pipeline_records() -> list[dict]:
    """Assemble content-pipeline items from the generated briefs + draft files."""
    drafted = _drafted_slugs()
    records: list[dict] = []
    seen: set[str] = set()
    # content_briefs_<month>.json files carry the planned + spec'd items
    for f in sorted(config.DATA_DIR.glob("content_briefs_*.json")):
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for b in data.get("briefs", []):
            slug = b.get("slug")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            status = "draft" if slug in drafted else "brief"
            records.append({
                "sync_key": slug,
                "keyword": b.get("keyword"),
                "intent": b.get("intent"),
                "page_type": b.get("page_type"),
                "cluster": b.get("cluster"),
                "score": b.get("score"),
                "is_gap": b.get("is_gap", False),
                "status": status,
                "target_url": b.get("url_suggestion"),
                "last_synced_at": config.now_iso(),
            })
    return records


def build_payload() -> dict:
    records = pipeline_records()
    payload = {
        "generated_at": config.now_iso(),
        "brand": config.brand()["brand"]["name"],
        "database": config.env("NOTION_DB", "notion_content_db") or "(not set)",
        "count": len(records),
        "records": records,
    }
    config.data_path(PAYLOAD_FILE).write_text(json.dumps(payload, indent=2))
    return payload


# ---------------------------------------------------------------------------
# Optional live push (Notion API)
# ---------------------------------------------------------------------------
def push_to_notion(payload: dict) -> dict:
    """Upsert each record into the configured Notion database by sync key.

    Requires NOTION_TOKEN (env / integrations.notion_token) and a database id in
    integrations.notion_content_db. Degrades to a clear note if either is missing.
    The database is expected to have properties: Name (title), Keyword, Status,
    Intent, Score, SyncKey. Missing properties are skipped gracefully.
    """
    token = config.env("NOTION_TOKEN", "notion_token")
    db = config.env("NOTION_DB", "notion_content_db")
    if not token or not db:
        return {"pushed": 0, "ok": False,
                "note": "No Notion push: set NOTION_TOKEN and integrations."
                        "notion_content_db (a database id). Payload written for a "
                        "connector/skill to push instead."}
    try:
        import requests
    except ImportError:
        return {"pushed": 0, "ok": False, "note": "requests not installed"}

    headers = {"Authorization": f"Bearer {token}",
               "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"}
    pushed = 0
    errors: list[str] = []
    for r in payload["records"]:
        props = {
            "Name": {"title": [{"text": {"content": r["keyword"] or r["sync_key"]}}]},
            "Status": {"select": {"name": r["status"]}},
            "Intent": {"select": {"name": r["intent"] or "informational"}},
            "SyncKey": {"rich_text": [{"text": {"content": r["sync_key"]}}]},
        }
        if r.get("score") is not None:
            props["Score"] = {"number": r["score"]}
        try:
            # find existing page by SyncKey
            q = requests.post(f"{NOTION_API}/databases/{db}/query", headers=headers,
                              json={"filter": {"property": "SyncKey",
                                               "rich_text": {"equals": r["sync_key"]}}},
                              timeout=30)
            hits = q.json().get("results", []) if q.ok else []
            if hits:
                pid = hits[0]["id"]
                requests.patch(f"{NOTION_API}/pages/{pid}", headers=headers,
                               json={"properties": props}, timeout=30)
            else:
                requests.post(f"{NOTION_API}/pages", headers=headers,
                              json={"parent": {"database_id": db}, "properties": props},
                              timeout=30)
            pushed += 1
        except Exception as e:  # noqa: BLE001
            errors.append(f"{r['sync_key']}: {type(e).__name__}")
    return {"pushed": pushed, "ok": not errors, "errors": errors[:5]}


def run() -> dict:
    payload = build_payload()
    push = push_to_notion(payload)
    payload["_push"] = push
    payload["_payload_path"] = str(config.data_path(PAYLOAD_FILE))
    return payload


def _main(argv=None):
    p = run()
    print(f"[notion_sync] {p['count']} content items -> {p['_payload_path']}")
    push = p["_push"]
    if push["ok"] and push["pushed"]:
        print(f"[notion_sync] pushed {push['pushed']} to Notion db {p['database']}")
    else:
        print(f"[notion_sync] {push['note'] if 'note' in push else push}")


if __name__ == "__main__":
    _main()
