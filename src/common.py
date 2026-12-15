"""Shared helpers: config, state files, HTTP, Discord webhooks."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
DRY_RUN = os.getenv("DRY_RUN", "").lower() in ("1", "true", "yes")
UA = "LLMAxis-DiscordFeed/1.0 (+https://llmaxis.in)"

session = requests.Session()
session.headers["User-Agent"] = UA


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ── state ────────────────────────────────────────────────────
def load_state(name: str, default):
    p = STATE_DIR / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log(f"[state] {name} is corrupt, starting fresh")
        return default


def save_state(name: str, data) -> None:
    if DRY_RUN:
        log(f"[dry-run] not saving state/{name}")
        return
    STATE_DIR.mkdir(exist_ok=True)
    tmp = STATE_DIR / (name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(STATE_DIR / name)


# ── http ─────────────────────────────────────────────────────
def get_json(url: str, **kw):
    r = session.get(url, timeout=kw.pop("timeout", 20), **kw)
    r.raise_for_status()
    return r.json()


# ── discord ──────────────────────────────────────────────────
def discord_post(webhook_url: str | None, payload: dict) -> bool:
    """Send one webhook message, honouring Discord's rate limits."""
    if DRY_RUN or not webhook_url:
        if not webhook_url and not DRY_RUN:
            log("[discord] webhook not set, printing instead")
        print(json.dumps(payload, indent=1, ensure_ascii=False))
        return True
    payload.setdefault("allowed_mentions", {"parse": []})  # never ping @everyone by accident
    for attempt in range(5):
        r = session.post(webhook_url, json=payload, timeout=20)
        if r.status_code == 429:
            wait = float(r.json().get("retry_after", 2))
            log(f"[discord] rate limited, waiting {wait:.1f}s")
            time.sleep(wait + 0.25)
            continue
        if r.status_code >= 400:
            log(f"[discord] error {r.status_code}: {r.text[:300]}")
            return False
        # stay well under the webhook limit (~5 requests / 2 s)
        remaining = r.headers.get("X-RateLimit-Remaining")
        time.sleep(1.2 if remaining in ("0", "1") else 0.4)
        return True
    return False


def trunc(s: str, n: int) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"
