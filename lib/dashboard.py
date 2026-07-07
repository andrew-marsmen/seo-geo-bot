"""Aggregate the latest reports into dashboard/data.json for index.html.

The dashboard is a self-contained HTML file (Chart.js via CDN) that reads
dashboard/data.json — so it renders anywhere, no server or API needed.
Re-run `python main.py dashboard` after any audit/report to refresh it.
"""
from __future__ import annotations

import json
from pathlib import Path

from lib import config

DASH_DIR = config.ROOT / "dashboard"
DASH_DIR.mkdir(exist_ok=True)


def _latest(slug: str) -> dict | None:
    """Most recent reports/<date>_<slug>.json by filename (dates sort)."""
    matches = sorted(config.REPORTS_DIR.glob(f"*_{slug}.json"))
    if not matches:
        return None
    try:
        return json.loads(matches[-1].read_text())
    except Exception:
        return None


def _latest_glob(pattern: str) -> dict | None:
    """Most recent report matching a glob pattern (dates in the name sort)."""
    matches = sorted(config.REPORTS_DIR.glob(pattern))
    if not matches:
        return None
    try:
        return json.loads(matches[-1].read_text())
    except Exception:
        return None


def _history(name: str) -> list | dict:
    p = config.data_path(name)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return []
    return []


def build() -> Path:
    """Collect everything the front-end needs into dashboard/data.json."""
    brand = config.brand()["brand"]
    data = {
        "generated_at": config.now_iso(),
        "brand": {"name": brand["name"], "domain": brand["domain"]},
        "targets": config.brand().get("targets", {}),
        "technical": _latest("technical-audit"),
        "ai_visibility": _latest("ai-visibility"),
        "keyword_plan": _latest("keyword-plan"),
        "backlinks": _latest("backlinks"),
        "citations": _latest("citations"),
        "geo_audit": _latest("geo-audit"),
        "ranks": _latest_glob("*_rank-tracking-*.json"),
        "rank_history": _history("rank_history.json"),
        "site_health_history": _history("site_health_history.json"),
        "ai_visibility_history": _history("ai_visibility_history.json"),
        "metrics_history": _history("metrics_history.json"),
    }
    out = DASH_DIR / "data.json"
    out.write_text(json.dumps(data, indent=2, default=str))
    return out


if __name__ == "__main__":
    print(build())
