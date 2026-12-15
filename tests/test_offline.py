"""Offline test with fake API responses: python tests/test_offline.py"""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
for k in list(os.environ):
    if k.startswith(("DISCORD_", "SMTP_", "ANTHROPIC", "ADZUNA", "USAJOBS", "SUBSCRIBERS")):
        del os.environ[k]
os.environ["ADZUNA_APP_ID"] = os.environ["ADZUNA_APP_KEY"] = "x"
os.environ["USAJOBS_API_KEY"], os.environ["USAJOBS_EMAIL"] = "x", "a@b.co"

import common, jobs, news, emailer  # noqa: E402

now = datetime.now(timezone.utc)
iso = lambda **kw: (now - timedelta(**kw)).isoformat()

BOARD = {
    "gh": {"jobs": [
        {"id": 1, "title": "Research Engineer, Agents", "absolute_url": "https://x/1", "location": {"name": "San Francisco, CA"}, "first_published": iso(hours=3)},
        {"id": 2, "title": "Software Engineer, Infrastructure", "absolute_url": "https://x/2", "location": {"name": "London, UK"}, "first_published": iso(hours=3)},
        {"id": 3, "title": "Account Executive, AI Platform", "absolute_url": "https://x/3", "location": {"name": "New York, NY"}},
        {"id": 4, "title": "Office Manager", "absolute_url": "https://x/4", "location": {"name": "Seattle, WA"}},
    ]},
    "lever": [
        {"id": "a", "text": "Machine Learning Engineer", "hostedUrl": "https://l/a", "createdAt": 1765800000000,
         "categories": {"location": "Remote - US", "allLocations": ["Remote - US"]},
         "salaryRange": {"min": 180000, "max": 240000, "currency": "USD", "interval": "per-year-salary"}},
        {"id": "b", "text": "ML Engineer", "hostedUrl": "https://l/b", "categories": {"location": "Bengaluru, IN"}},
    ],
    "ashby": {"jobs": [
        {"id": "z1", "title": "Forward Deployed Engineer", "location": "New York", "jobUrl": "https://a/z1",
         "publishedAt": iso(hours=1), "isListed": True, "compensation": {"compensationTierSummary": "$200K – $260K"}},
        {"id": "z2", "title": "Applied AI Engineer", "location": "Remote", "isRemote": True, "jobUrl": "https://a/z2",
         "address": {"postalAddress": {"addressCountry": "Germany"}}},
    ]},
}
API = {
    "adzuna": {"results": [{"id": "9", "title": "<strong>Generative AI</strong> Developer", "company": {"display_name": "Acme"},
                            "location": {"display_name": "Austin, Travis County"}, "redirect_url": "https://az/9",
                            "created": iso(hours=2), "salary_min": 120000, "salary_max": 150000}]},
    "usajobs": {"SearchResult": {"SearchResultItems": [{"MatchedObjectId": "77", "MatchedObjectDescriptor": {
        "PositionTitle": "Data Scientist (AI)", "OrganizationName": "Department of Energy", "PositionLocationDisplay": "Washington, District of Columbia",
        "PositionURI": "https://usajobs/77", "PublicationStartDate": iso(hours=5),
        "PositionRemuneration": [{"MinimumRange": "117962", "MaximumRange": "153354", "RateIntervalCode": "PA"}]}}]}},
    "remoteok": [{"legal": "notice"}, {"id": "r1", "position": "Senior LLM Engineer", "company": "Remotely",
                                       "location": "Worldwide", "url": "https://rok/r1", "date": iso(hours=1)}],
    "hn_story": {"hits": [{"objectID": "500", "title": "Ask HN: Who is hiring? (December 2026)"}]},
    "hn_comments": {"hits": [
        {"objectID": "501", "parent_id": 500, "created_at": iso(hours=4),
         "comment_text": "Foo Labs | AI Engineer | San Francisco or REMOTE (US) | $170k-$210k<p>We build agents..."},
        {"objectID": "502", "parent_id": 500, "comment_text": "Bar GmbH | ML Engineer | Berlin | EU-only<p>..."},
        {"objectID": "503", "parent_id": 501, "comment_text": "reply, not a job"},
    ]},
}
extra_job = {"id": 99, "title": "Applied AI Engineer", "absolute_url": "https://x/99",
             "location": {"name": "Remote, United States"}, "first_published": iso(minutes=5)}


def fake_get_json(url, **kw):
    if "greenhouse" in url and url.endswith("/99"):
        return {"content": "&lt;p&gt;Candidates must be authorized to work in the US without the need for visa sponsorship.&lt;/p&gt;"}
    if "greenhouse" in url:
        return BOARD["gh"]
    if "lever" in url:
        return BOARD["lever"]
    if "ashbyhq" in url:
        return BOARD["ashby"]
    if "adzuna" in url:
        return API["adzuna"]
    if "usajobs" in url:
        return API["usajobs"]
    if "remoteok" in url:
        return API["remoteok"]
    if "algolia" in url:
        return API["hn_story"] if "author_whoishiring" in kw["params"]["tags"] else API["hn_comments"]
    raise AssertionError(url)


def run_jobs():
    buf = io.StringIO()
    with redirect_stdout(buf):
        jobs.main()
    return buf.getvalue()


with tempfile.TemporaryDirectory() as tmp:
    common.STATE_DIR = Path(tmp)
    jobs.get_json = fake_get_json
    cfg = common.load_config()
    # trim config to one company per board so the test is quick and readable
    for ats in ("greenhouse", "lever", "ashby"):
        cfg["jobs"]["companies"][ats] = cfg["jobs"]["companies"][ats][:1]
    jobs.load_config = lambda: cfg

    # 1st run: everything is seeded silently
    out1 = run_jobs()
    assert "new AI job" not in out1, out1
    seen = json.loads((Path(tmp) / "seen_jobs.json").read_text())
    print("seeded IDs:", sorted(seen))
    expect = {"gh:anthropic:1", "lv:palantir:a", "ab:openai:z1", "az:9", "usa:77", "rok:r1", "hn:501"}
    assert set(seen) == expect, set(seen) ^ expect

    # 2nd run: one new job appears at a seeded company -> posted once
    BOARD["gh"]["jobs"].append(extra_job)
    (Path(tmp) / "last_run.json").write_text("{}")
    out2 = run_jobs()
    assert out2.count('"title": "Applied AI Engineer"') == 1 and "1 new AI job in the US" in out2, out2
    assert "No visa sponsorship" in out2, out2
    print("\n2nd run posted:\n", out2)

    # 3rd run: nothing new -> nothing posted
    (Path(tmp) / "last_run.json").write_text("{}")
    out3 = run_jobs()
    assert "new AI job" not in out3
    print("3rd run: no duplicates ✔")

    # ── news digest + email ─────────────────────────────────
    rss = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>Google News</title>
<item><title>OpenAI ships new agent toolkit - Reuters</title><link>https://n/1</link><pubDate>{(now - timedelta(hours=2)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>
<item><title>US adds 150,000 jobs in November - CNBC</title><link>https://n/2</link><pubDate>{(now - timedelta(hours=5)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>
<item><title>Old story - AP</title><link>https://n/3</link><pubDate>{(now - timedelta(days=3)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>
</channel></rss>"""

    class R:
        def __init__(self, content): self.content = content.encode()
        def raise_for_status(self): pass

    csv_text = ("Timestamp,Email address,Daily email\n"
                "1/1/2026,a@x.com,Subscribe\n1/1/2026,b@x.com,Subscribe\n"
                "1/2/2026,a@x.com,Unsubscribe\n1/3/2026,not-an-email,Subscribe\n1/3/2026,C@X.com,\n")
    common.session.get = lambda url, **kw: R(csv_text if url == "csv" else rss)
    os.environ["SUBSCRIBERS_CSV_URL"] = "csv"
    subs = emailer.load_subscribers()
    print("\nsubscribers:", subs)
    assert subs == ["b@x.com", "c@x.com"]

    cfg["news"]["sections"]["ai_news"]["feeds"] = ["https://news.google.com/rss/x"]
    cfg["news"]["sections"]["job_market"]["feeds"] = ["https://news.google.com/rss/y"]
    news.load_config = lambda: cfg
    common.DRY_RUN = emailer.DRY_RUN = True
    common.save_state("recent_jobs.json", [])  # no-op in dry run; recent jobs come from the 2nd run
    buf = io.StringIO()
    with redirect_stdout(buf):
        news.main()
    out = buf.getvalue()
    assert "OpenAI ships new agent toolkit" in out and "Old story" not in out, out
    print("\nDiscord digest payloads:\n", out[:1500])
    html_preview = (common.ROOT / "out" / "email_preview.html").read_text()
    assert "Applied AI Engineer" in html_preview and "Reuters" in html_preview and "No visa sponsorship" in html_preview
    print("\nALL OFFLINE TESTS PASSED ✔")
