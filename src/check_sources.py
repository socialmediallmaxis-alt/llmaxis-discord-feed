"""Health check: confirms every company slug, job API and news feed responds.

Run it from the "Check sources" workflow after editing config.yaml.
It posts nothing and changes no state.
"""
from __future__ import annotations

import os
import sys

import jobs as J
import news as N
from common import load_config, trunc


def main():
    cfg = load_config()
    jcfg = cfg["jobs"]
    title_ok = J.TitleFilter(jcfg)
    bad = 0
    print(f"{'SOURCE':40} {'STATUS':6} {'OPEN':>5} {'US AI':>6}")
    rows = []
    for ats, cos in (jcfg.get("companies") or {}).items():
        for co in cos or []:
            rows.append((f"{ats}:{co['slug']}", J.BOARD_FETCHERS[ats], co))
    for name, acfg in (jcfg.get("apis") or {}).items():
        if acfg and acfg.get("enabled"):
            rows.append((name, J.API_FETCHERS[name], acfg))
    for key, fn, arg in rows:
        try:
            got = fn(arg)
            match = [j for j in got if title_ok(j.title, j.ai_company)
                     and J.location_is_us(j.location, j.country, jcfg.get("accept_plain_remote", True))]
            print(f"{key:40} {'OK':6} {len(got):5} {len(match):6}")
        except Exception as e:
            bad += 1
            print(f"{key:40} {'FAIL':6}   {trunc(type(e).__name__ + ': ' + str(e), 90)}")

    print(f"\n{'NEWS FEED':72} {'STATUS':6} {'ITEMS':>5}")
    for sec in cfg["news"]["sections"].values():
        for url in sec["feeds"]:
            try:
                print(f"{trunc(url, 72):72} {'OK':6} {len(N.parse_feed(url)):5}")
            except Exception as e:
                bad += 1
                print(f"{trunc(url, 72):72} FAIL   {trunc(str(e), 60)}")

    print("\nSecrets:", ", ".join(f"{k}={'set' if os.getenv(k) else 'missing'}" for k in (
        "DISCORD_WEBHOOK_JOBS", "DISCORD_WEBHOOK_JOB_MARKET", "DISCORD_WEBHOOK_AI_NEWS",
        "SUBSCRIBERS_CSV_URL", "SMTP_HOST", "ANTHROPIC_API_KEY")))
    print(f"\n{bad} source(s) failed. A failing company slug: open that company's careers page, "
          "find the board link (greenhouse / lever / ashbyhq) and fix or remove the slug in config.yaml.")
    sys.exit(0)


if __name__ == "__main__":
    main()
