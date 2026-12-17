"""Daily digest: AI news + US job market news -> Discord, then email subscribers.

Runs once a day from GitHub Actions. Stories already sent on a previous day
are skipped (state/seen_news.json), so the digest never repeats itself.
"""
from __future__ import annotations

import calendar
import html
import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import feedparser

import emailer
import common
from common import (discord_post, load_config, load_state, log, now_utc,
                    save_state, session, trunc)

ET = ZoneInfo("America/New_York")


def norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower())[:90]


def first_sentences(text: str, limit: int) -> str:
    """Up to `limit` characters, cut at a sentence end where possible."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > 60 else trunc(text, limit)


def parse_feed(url: str) -> list[dict]:
    r = session.get(url, timeout=20)
    r.raise_for_status()
    feed = feedparser.parse(r.content)
    feed_title = re.sub(r"\s*[-|:].*$", "", feed.feed.get("title", "")).strip() or url.split("/")[2]
    items = []
    for e in feed.entries:
        t = e.get("published_parsed") or e.get("updated_parsed")
        if not t or not e.get("title") or not e.get("link"):
            continue
        title, source = e.title.strip(), feed_title
        src = e.get("source") or {}
        if "news.google.com" in url:
            # Google News titles look like "Headline - Publisher"
            if " - " in title:
                title, source = title.rsplit(" - ", 1)
            source = src.get("title", source)
        summary = ""
        if "news.google.com" not in url:   # Google News summaries only repeat the headline
            summary = html.unescape(re.sub(r"<[^>]+>", " ", e.get("summary", "")))
            summary = re.sub(r"\s+", " ", summary).strip()
            summary = re.sub(r"\s*(The post .*|Read more.*|Continue reading.*)$", "", summary)
            if norm(summary).startswith(norm(title)[:40]):
                summary = ""
        items.append({"title": title.strip(), "link": e.link, "source": source.strip(),
                      "summary": first_sentences(summary, 190),
                      "published": datetime.fromtimestamp(calendar.timegm(t), timezone.utc).isoformat()})
    return items


def gather(section: dict, ncfg: dict, seen: dict, used: set) -> list[dict]:
    cutoff = (now_utc() - timedelta(hours=ncfg.get("lookback_hours", 26))).isoformat()
    items, keys = [], used  # shared across sections, so one story never shows up twice
    for url in section["feeds"]:
        try:
            got = parse_feed(url)
            log(f"[ok]   {url[:70]}: {len(got)} items")
        except Exception as e:
            log(f"[fail] {url[:70]}: {type(e).__name__}: {trunc(str(e), 120)}")
            continue
        for it in got:
            k = norm(it["title"])
            if it["published"] < cutoff or k in seen or k in keys:
                continue
            keys.add(k)
            items.append(it)
    items.sort(key=lambda x: x["published"], reverse=True)
    per_source, picked = {}, []
    for it in items:
        n = per_source.get(it["source"], 0)
        if n < ncfg.get("max_per_source", 2):
            per_source[it["source"]] = n + 1
            picked.append(it)
    return picked[:25]   # candidates; trimmed further below


def curate_with_claude(candidates: dict[str, list[dict]], model: str, limit: int) -> dict | None:
    """Optional: let Claude pick the most useful stories and add a one-line takeaway."""
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key or not any(candidates.values()):
        return None
    listing = {sec: [{"i": i, "title": it["title"], "source": it["source"]} for i, it in enumerate(items)]
               for sec, items in candidates.items()}
    prompt = (
        "You curate a daily briefing for working professionals in the USA who are learning to build AI "
        "agents and looking for AI jobs. Many are immigrants or career-switchers.\n"
        f"For each section below, choose up to {limit} stories that matter most to them: real news, no "
        "duplicates, no clickbait or listicles. For each, write one plain sentence (max 22 words) on why it "
        "matters to an AI job seeker. Work only from the headline; do not invent facts or numbers.\n"
        'Reply with JSON only, shaped like {"ai_news": [{"i": 0, "why": "..."}], "job_market": [...]}.\n\n'
        + json.dumps(listing, ensure_ascii=False))
    try:
        r = session.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": model, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        text = "".join(b.get("text", "") for b in r.json().get("content", []))
        picks = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except Exception as e:
        log(f"[claude] curation skipped: {type(e).__name__}: {trunc(str(e), 160)}")
        return None
    out = {}
    for sec, items in candidates.items():
        chosen = []
        for p in picks.get(sec, []):
            try:
                it = dict(items[int(p["i"])])
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            it["why"] = trunc(str(p.get("why", "")), 200)
            if it not in chosen:
                chosen.append(it)
        # if Claude skipped a whole section, fall back to the newest headlines
        out[sec] = chosen[:limit] or items[:limit]
    return out


def section_embed(title: str, color: int, items: list[dict], date_label: str, form_url: str | None) -> dict:
    lines = []
    for it in items:
        line = f"**[{trunc(it['title'], 180)}]({it['link']})**\n"
        about = it.get("why") or it.get("summary")
        line += (f"{about}\n" if about else "") + f"*{it['source']}*"
        lines.append(line)
    desc = "\n\n".join(lines) or "_No major stories in the last 24 hours._"
    e = {"title": f"{title} · {date_label}", "description": trunc(desc, 4000), "color": color,
         "footer": {"text": "LLM Axis · Daily briefing"}, "timestamp": now_utc().isoformat()}
    if form_url and "REPLACE_ME" not in form_url:
        e["fields"] = [{"name": "📩 Get this in your inbox every morning",
                        "value": f"[Subscribe to the daily email]({form_url})"}]
    return e


def main():
    cfg = load_config()
    ncfg, dcfg = cfg["news"], cfg.get("digest", {})
    limit = ncfg.get("max_items_per_section", 6)
    # NEWS_TEST=1: post a marked preview, save nothing, send no email
    test = os.getenv("NEWS_TEST", "").lower() in ("1", "true", "yes")
    only = [x.strip() for x in os.getenv("NEWS_SECTIONS", "").split(",") if x.strip()]
    sections = {k: v for k, v in ncfg["sections"].items() if not only or k in only}
    seen: dict = load_state("seen_news.json", {})

    used: set = set()
    candidates = {name: gather(sec, ncfg, seen, used) for name, sec in sections.items()}
    final = curate_with_claude(candidates, ncfg.get("ai_summary_model", "claude-haiku-5-5"), limit)
    if final is None:
        final = {k: v[:limit] for k, v in candidates.items()}

    date_label = datetime.now(ET).strftime("%a, %b %-d")
    form_url = dcfg.get("subscribe_form_url")
    for name, sec in sections.items():
        title = ("🧪 Test: " if test else "") + sec["title"]
        embed = section_embed(title, sec.get("color", 0x5865F2), final.get(name, []), date_label, form_url)
        hook = os.getenv(sec["webhook_env"])
        if not hook and not common.DRY_RUN:
            log(f"[{name}] {sec['webhook_env']} is not set, skipping this section")
            continue
        ok = discord_post(hook, {"embeds": [embed]})
        log(f"[{name}] {'posted' if ok else 'FAILED'}: {len(final.get(name, []))} stories")
    if test:
        log("test mode: nothing saved, no email sent")
        return

    now = now_utc().isoformat()
    for items in final.values():
        for it in items:
            seen[norm(it["title"])] = now
    week_ago = (now_utc() - timedelta(days=7)).isoformat()
    save_state("seen_news.json", {k: v for k, v in seen.items() if v >= week_ago})

    recent_jobs = load_state("recent_jobs.json", [])
    day_ago = (now_utc() - timedelta(hours=24)).isoformat()
    jobs = [j for j in recent_jobs if j.get("alerted_at", "") >= day_ago]
    jobs.sort(key=lambda j: j.get("alerted_at", ""), reverse=True)

    emailer.send_digest(cfg, ncfg["sections"], final, jobs[: dcfg.get("include_jobs_in_email", 8)],
                        total_jobs=len(jobs), date_label=date_label)


if __name__ == "__main__":
    main()
