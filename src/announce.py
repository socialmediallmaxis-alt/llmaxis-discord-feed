"""Post the text in announcement.md to the job-alerts channel once.

Run it from the "Post announcement" workflow. Edit announcement.md first.
"""
import os
import sys

from common import ROOT, discord_post

webhook = os.getenv("DISCORD_WEBHOOK_JOBS")
if not webhook:
    sys.exit("DISCORD_WEBHOOK_JOBS secret is not set")
text = (ROOT / "announcement.md").read_text(encoding="utf-8").strip()
if not text:
    sys.exit("announcement.md is empty")
if len(text) > 2000:
    sys.exit(f"announcement.md is {len(text)} characters; Discord allows 2000")
if not discord_post(webhook, {"content": text}):
    sys.exit("Discord refused the message (check the webhook)")
print("Announcement posted")
