"""Test: post the roles a live alert would send right now.

Uses the same filters as the real alerts (role types, US only, posted in the
last max_age_minutes), adds the visa line and posts them (same cap as live alerts) to
DISCORD_WEBHOOK_JOBS. Changes no state, so real alerts are unaffected.
Run it from the "Test job alerts" workflow.
"""
import os
import sys

import jobs as J
from common import discord_post, load_config


def main():
    webhook = os.getenv("DISCORD_WEBHOOK_JOBS")
    if not webhook:
        sys.exit("DISCORD_WEBHOOK_JOBS secret is not set")
    cfg = load_config()
    jcfg = cfg["jobs"]
    count = int(jcfg.get("max_posts_per_run", 20))   # same cap as live alerts
    found, _ = J.collect(cfg, {})
    title_ok = J.TitleFilter(jcfg)
    plain_remote = jcfg.get("accept_plain_remote", True)
    matched = [j for j in found if title_ok(j.title, j.ai_company)
               and J.location_is_us(j.location, j.country, plain_remote)]
    max_age = int(jcfg.get("max_age_minutes", 30))
    cutoff = int(J.now_utc().timestamp()) - max_age * 60
    fresh = [j for j in matched if (J.to_unix(j.posted) or 0) >= cutoff]
    fresh.sort(key=lambda j: j.posted or "", reverse=True)
    picks = fresh[:count]
    J.add_visa_info(picks)
    if not picks:
        discord_post(webhook, {"content": f"🧪 **Test:** no FDE / Gen AI / Agentic AI roles in the US went live "
                                          f"in the last {max_age} minutes. Live alerts would post nothing right now."})
    else:
        discord_post(webhook, {"content": f"🧪 **Test:** these {len(picks)} role(s) went live in the last "
                                          f"{max_age} minutes. This is exactly what a live alert would post."})
        J.post_jobs(picks, webhook)
    print(f"{len(fresh)} of {len(matched)} matching roles went live in the last {max_age} minutes; posted {len(picks)}")


if __name__ == "__main__":
    main()
