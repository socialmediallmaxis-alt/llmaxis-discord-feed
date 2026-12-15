"""Test: post a few current US AI jobs to Discord to check the format.

Picks the newest matching roles, one per company, adds the visa line and
posts them to DISCORD_WEBHOOK_JOBS. Changes no state, so real alerts are
unaffected. Run it from the "Test job alerts" workflow.
"""
import os
import sys

import jobs as J
from common import discord_post, load_config


def main():
    webhook = os.getenv("DISCORD_WEBHOOK_JOBS")
    if not webhook:
        sys.exit("DISCORD_WEBHOOK_JOBS secret is not set")
    count = max(1, min(10, int(os.getenv("COUNT") or 5)))
    cfg = load_config()
    jcfg = cfg["jobs"]
    found, _ = J.collect(cfg, {})
    title_ok = J.TitleFilter(jcfg)
    plain_remote = jcfg.get("accept_plain_remote", True)
    matched = [j for j in found if title_ok(j.title, j.ai_company)
               and J.location_is_us(j.location, j.country, plain_remote)]
    matched.sort(key=lambda j: j.posted or "", reverse=True)

    picks, companies = [], set()
    for j in matched:          # one per company, so the sample shows variety
        if j.company in companies:
            continue
        companies.add(j.company)
        picks.append(j)
        if len(picks) >= count:
            break
    J.add_visa_info(picks)
    discord_post(webhook, {"content": f"🧪 **Test post:** {len(picks)} sample AI jobs, to check the format. "
                                      "Real alerts will only show newly opened roles."})
    J.post_jobs(picks, webhook)
    print(f"posted {len(picks)} sample jobs out of {len(matched)} matching roles")


if __name__ == "__main__":
    main()
