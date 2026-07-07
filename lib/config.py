"""Shared config + path helpers. Every module imports from here.

No third-party deps beyond PyYAML so the bot runs in a bare venv.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"

for _d in (DATA_DIR, REPORTS_DIR):
    _d.mkdir(exist_ok=True)


@lru_cache(maxsize=None)
def load(name: str = "mars-men") -> dict:
    """Load a YAML config from config/<name>.yaml."""
    path = CONFIG_DIR / f"{name}.yaml"
    with open(path) as f:
        return yaml.safe_load(f)


@lru_cache(maxsize=None)
def brand() -> dict:
    return load("mars-men")


@lru_cache(maxsize=None)
def keywords() -> list[dict]:
    return load("keywords").get("keywords", [])


def base_url() -> str:
    return brand()["brand"]["base_url"].rstrip("/")


def url(path: str) -> str:
    """Absolute URL from a site-relative path."""
    if path.startswith("http"):
        return path
    return base_url() + "/" + path.lstrip("/")


def env(key: str, cfg_path: str | None = None, default: str = "") -> str:
    """Resolve a secret: env var first, then config integrations.<cfg_path>."""
    if os.environ.get(key):
        return os.environ[key]
    if cfg_path:
        val = brand().get("integrations", {}).get(cfg_path, "")
        if val:
            return val
    return default


def all_llm_prompts() -> list[dict]:
    """Flatten every keyword's llm_prompts into monitorable rows."""
    rows = []
    for kw in keywords():
        for p in kw.get("llm_prompts", []):
            rows.append({
                "prompt": p,
                "keyword": kw["keyword"],
                "cluster": kw.get("cluster", ""),
                "intent": kw.get("intent", ""),
                "target_url": kw.get("target_url", ""),
            })
    return rows


def today() -> str:
    return date.today().isoformat()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def report_path(slug: str, ext: str = "json") -> Path:
    """Dated report path, e.g. reports/2026-06-25_technical-audit.json."""
    return REPORTS_DIR / f"{today()}_{slug}.{ext}"


def data_path(name: str) -> Path:
    return DATA_DIR / name
