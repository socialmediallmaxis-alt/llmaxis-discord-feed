"""Find new US AI jobs and post them to Discord.

Runs every ~10 minutes from GitHub Actions. Each job is posted once:
posted IDs are kept in state/seen_jobs.json, which the workflow commits back.
A source seen for the first time is "seeded" silently, so adding a company
never floods the channel with its existing openings.
"""
from __future__ import annotations

import html
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

import visa
from common import (DRY_RUN, discord_post, get_json, load_config, load_state,
                    log, now_utc, save_state, trunc)

# ── model ────────────────────────────────────────────────────
@dataclass
class Job:
    id: str
    title: str
    company: str
    location: str
    url: str
    source: str                 # human label, e.g. "Greenhouse", "Adzuna"
    source_key: str             # used for silent seeding, e.g. "greenhouse:anthropic"
    posted: str | None = None   # ISO-8601
    salary: str | None = None
    note: str | None = None
    ai_company: bool = False
    country: str | None = None
    extra: dict = field(default_factory=dict)
    description: str = ""       # plain text, used only to read visa info (never stored)
    visa: str | None = None     # one-line visa / sponsorship label
    visa_status: str | None = None
    h1b_name: str | None = None # name to look up in the USCIS H-1B table, if it differs


# ── filters ──────────────────────────────────────────────────
# IN, DE and CO are left out: ATS boards also use them for India, Germany and Colombia
US_STATE_CODES = ("AL AK AZ AR CA CT FL GA HI ID IL IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
                  "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
US_STATE_NAMES = ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
                  "delaware", "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
                  "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota",
                  "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
                  "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
                  "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
                  "utah", "vermont", "virginia", "west virginia", "wisconsin", "wyoming", "district of columbia"]
US_CITIES = ["san francisco", "new york", "nyc", "seattle", "boston", "austin", "los angeles", "chicago",
             "palo alto", "mountain view", "menlo park", "sunnyvale", "san jose", "santa clara", "redwood city",
             "bay area", "silicon valley", "washington, d", "denver", "boulder", "atlanta", "miami", "dallas",
             "houston", "redmond", "bellevue", "pittsburgh", "philadelphia", "san diego", "raleigh",
             "portland", "salt lake", "indianapolis", "wilmington", "fort collins", "colorado springs", "minneapolis", "detroit", "phoenix", "nashville", "columbus", "irvine"]
US_COUNTRY = {"US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA", "U.S.", "U.S.A."}
PLAIN_REMOTE = {"remote", "anywhere", "worldwide", "remote - anywhere", "remote, anywhere", "global",
                "remote - worldwide", "remote (worldwide)", "remote (anywhere)", "fully remote"}

_state_code_re = re.compile(r"(?:,|\(|\s-)\s*(" + "|".join(US_STATE_CODES) + r")\b")
_us_re = re.compile(r"\b(US|USA|U\.S\.A?\.?|United States)\b")
_state_name_re = re.compile(r"\b(" + "|".join(US_STATE_NAMES) + r")\b", re.I)


def location_is_us(loc: str, country: str | None = None, accept_plain_remote: bool = True) -> bool:
    if country and country.strip().upper() in US_COUNTRY:
        return True
    loc = (loc or "").strip()
    low = loc.lower()
    if _us_re.search(loc) or _state_code_re.search(loc) or _state_name_re.search(loc):
        return True
    if any(c in low for c in US_CITIES):
        return True
    if accept_plain_remote and not country and low in PLAIN_REMOTE:
        return True
    return False


class TitleFilter:
    def __init__(self, cfg: dict):
        c = lambda xs: [re.compile(x, re.I) for x in xs or []]
        self.include = c(cfg.get("ai_title_keywords"))
        self.exclude = c(cfg.get("exclude_title_keywords"))
        self.ai_co = c(cfg.get("ai_company_title_keywords"))
        self.weak = c(cfg.get("weak_title_keywords"))
        self.non_dev = c(cfg.get("non_developer_title_keywords"))
        self.ai_words = c(cfg.get("ai_context_keywords"))
        self.ai_context = re.compile(r"\bAI\b|\bLLMs?\b|\bML\b|machine learning", re.I)

    def __call__(self, title: str, ai_company: bool = False) -> bool:
        if any(p.search(title) for p in self.exclude):
            return False
        if any(p.search(title) for p in self.include):
            return True
        if any(p.search(title) for p in self.weak) and (ai_company or self.ai_context.search(title)):
            return True
        if any(p.search(title) for p in self.non_dev) and (ai_company or any(p.search(title) for p in self.ai_words)):
            return True
        return ai_company and any(p.search(title) for p in self.ai_co)


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def money(lo, hi, cur="USD", interval="year") -> str | None:
    def f(v):
        v = float(v)
        return f"${v/1000:,.0f}k" if v >= 1000 else f"${v:,.0f}"
    try:
        if lo and hi:
            s = f"{f(lo)} – {f(hi)}"
        elif lo or hi:
            s = f(lo or hi)
        else:
            return None
    except (TypeError, ValueError):
        return None
    if cur and cur.upper() != "USD":
        s = s.replace("$", "") + f" {cur.upper()}"
    if interval and "hour" in str(interval).lower():
        s += "/hr"
    return s


def ms_to_iso(ms) -> str | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


# ── sources: company career boards ───────────────────────────
def fetch_greenhouse(co: dict) -> list[Job]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{co['slug']}/jobs")
    out = []
    for j in data.get("jobs", []):
        out.append(Job(
            id=f"gh:{co['slug']}:{j['id']}", title=j.get("title", ""), company=co["name"],
            location=(j.get("location") or {}).get("name", ""), url=j.get("absolute_url", ""),
            source="Company careers page", source_key=f"greenhouse:{co['slug']}",
            posted=j.get("first_published") or j.get("updated_at"), ai_company=co.get("ai_company", False),
            h1b_name=co.get("h1b_name"), extra={"gh": (co["slug"], j["id"])}))
    return out


def fetch_lever(co: dict) -> list[Job]:
    data = get_json(f"https://api.lever.co/v0/postings/{co['slug']}?mode=json")
    out = []
    for j in data:
        cat = j.get("categories") or {}
        locs = cat.get("allLocations") or [cat.get("location", "")]
        sr = j.get("salaryRange") or {}
        out.append(Job(
            id=f"lv:{co['slug']}:{j['id']}", title=j.get("text", ""), company=co["name"],
            location="; ".join(l for l in locs if l), url=j.get("hostedUrl", ""),
            source="Company careers page", source_key=f"lever:{co['slug']}",
            posted=ms_to_iso(j.get("createdAt")), ai_company=co.get("ai_company", False),
            h1b_name=co.get("h1b_name"),
            description=" ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""]
                                 + [strip_tags(x.get("content", "")) for x in j.get("lists") or []]),
            country=j.get("country"),
            salary=money(sr.get("min"), sr.get("max"), sr.get("currency", "USD"), sr.get("interval"))))
    return out


def fetch_ashby(co: dict) -> list[Job]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{co['slug']}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        if j.get("isRemote") and not any("remote" in l.lower() for l in locs):
            locs.append("Remote")
        country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry"))
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        out.append(Job(
            id=f"ab:{co['slug']}:{j['id']}", title=j.get("title", ""), company=co["name"],
            location="; ".join(l for l in locs if l), url=j.get("jobUrl", ""),
            source="Company careers page", source_key=f"ashby:{co['slug']}",
            posted=j.get("publishedAt"), ai_company=co.get("ai_company", False),
            h1b_name=co.get("h1b_name"),
            description=j.get("descriptionPlain") or strip_tags(j.get("descriptionHtml", "")),
            # only trust the country field when the job lists a single location
            country=country if len([l for l in locs if l]) <= 1 else None,
            salary=comp))
    return out


# ── sources: free job APIs ───────────────────────────────────
def fetch_adzuna(cfg: dict) -> list[Job]:
    app_id, key = os.getenv("ADZUNA_APP_ID"), os.getenv("ADZUNA_APP_KEY")
    if not (app_id and key):
        raise RuntimeError("ADZUNA_APP_ID / ADZUNA_APP_KEY not set")
    out = []
    searches = list(cfg.get("searches") or []) + [{"what": q} for q in cfg.get("queries") or []]
    for search in searches:
        data = get_json("https://api.adzuna.com/v1/api/jobs/us/search/1", params={
            "app_id": app_id, "app_key": key, **search, "max_days_old": 1,
            "sort_by": "date", "results_per_page": 50, "content-type": "application/json"})
        for j in data.get("results", []):
            out.append(Job(
                id=f"az:{j['id']}", title=strip_tags(j.get("title", "")),
                company=(j.get("company") or {}).get("display_name", "Unknown company"),
                location=(j.get("location") or {}).get("display_name", ""), url=j.get("redirect_url", ""),
                source="Adzuna", source_key="adzuna", posted=j.get("created"), country="US",
                description=strip_tags(j.get("description", "")),
                salary=money(j.get("salary_min"), j.get("salary_max"))))
    return out


def fetch_usajobs(cfg: dict) -> list[Job]:
    key, email = os.getenv("USAJOBS_API_KEY"), os.getenv("USAJOBS_EMAIL")
    if not (key and email):
        raise RuntimeError("USAJOBS_API_KEY / USAJOBS_EMAIL not set")
    out = []
    for q in cfg.get("queries", []):
        data = get_json("https://data.usajobs.gov/api/search",
                        params={"Keyword": q, "DatePosted": 1, "ResultsPerPage": 100},
                        headers={"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key})
        for item in (data.get("SearchResult") or {}).get("SearchResultItems", []):
            d = item.get("MatchedObjectDescriptor") or {}
            rem = (d.get("PositionRemuneration") or [{}])[0]
            out.append(Job(
                id=f"usa:{item.get('MatchedObjectId')}", title=d.get("PositionTitle", ""),
                company=d.get("OrganizationName", "US Government"),
                location=d.get("PositionLocationDisplay", ""), url=d.get("PositionURI", ""),
                source="USAJOBS", source_key="usajobs", posted=d.get("PublicationStartDate"), country="US",
                salary=money(rem.get("MinimumRange"), rem.get("MaximumRange"),
                             interval="hour" if rem.get("RateIntervalCode") == "PH" else "year"),
                visa="🇺🇸 Federal job: US citizenship usually required", visa_status="citizen"))
    return out


def fetch_remoteok(cfg: dict) -> list[Job]:
    data = get_json("https://remoteok.com/api")
    out = []
    for j in data:
        if not isinstance(j, dict) or "id" not in j or "position" not in j:
            continue  # first element is RemoteOK's legal notice
        out.append(Job(
            id=f"rok:{j['id']}", title=j.get("position", ""), company=j.get("company", ""),
            location=j.get("location") or "Remote", url=j.get("url", ""),
            source="Remote OK", source_key="remoteok", posted=j.get("date"),
            description=strip_tags(j.get("description", "")),
            salary=money(j.get("salary_min"), j.get("salary_max"))))
    return out


HN_NON_US = re.compile(r"\b(EU|EMEA|APAC|LATAM|Europe|UK|India|Canada)[ -]only\b|\bonsite only\b(?!.*\b(US|USA)\b)", re.I)


def fetch_hn(cfg: dict) -> list[Job]:
    stories = get_json("https://hn.algolia.com/api/v1/search_by_date",
                       params={"tags": "story,author_whoishiring", "hitsPerPage": 10})
    story = next((h for h in stories.get("hits", []) if "who is hiring" in h.get("title", "").lower()), None)
    if not story:
        return []
    sid = int(story["objectID"])
    data = get_json("https://hn.algolia.com/api/v1/search_by_date",
                    params={"tags": f"comment,story_{sid}", "hitsPerPage": 1000})
    out = []
    for c in data.get("hits", []):
        if c.get("parent_id") != sid or not c.get("comment_text"):
            continue
        first = strip_tags(re.split(r"<p>", c["comment_text"], maxsplit=1)[0])
        if "|" not in first:
            continue
        company = first.split("|")[0].strip()
        loc_is_us = location_is_us(first, accept_plain_remote=False) or (
            re.search(r"\bremote\b", first, re.I) and not HN_NON_US.search(first))
        out.append(Job(
            id=f"hn:{c['objectID']}", title=trunc(first, 200), company=trunc(company, 80),
            location="See post" if not loc_is_us else ("Remote / US" if "remote" in first.lower() else "US"),
            url=f"https://news.ycombinator.com/item?id={c['objectID']}",
            source="Hacker News · Who is hiring?", source_key="hn", posted=c.get("created_at"),
            country="US" if loc_is_us else "XX", description=strip_tags(c["comment_text"]),
            extra={"hn": True}))
    return out


API_FETCHERS = {"adzuna": fetch_adzuna, "usajobs": fetch_usajobs,
                "remoteok": fetch_remoteok, "hn_whos_hiring": fetch_hn}
BOARD_FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


# ── discord formatting ───────────────────────────────────────
def to_unix(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = int(dt.timestamp())
    return ts if ts <= int(now_utc().timestamp()) + 3600 else None


def job_embed(j: Job) -> dict:
    fields = [{"name": "📍 Location", "value": trunc(j.location or "Not listed", 200), "inline": True}]
    if j.salary:
        fields.append({"name": "💰 Pay", "value": trunc(j.salary, 100), "inline": True})
    posted_unix = to_unix(j.posted)
    if posted_unix:
        # Discord shows this as "5 minutes ago" in each reader's own time, and keeps it up to date
        fields.append({"name": "🕒 Posted", "value": f"<t:{posted_unix}:R>", "inline": True})
    fields.append({"name": "🔎 Source", "value": j.source, "inline": True})
    if j.visa:
        fields.append({"name": "🛂 Visa", "value": trunc(j.visa, 1000), "inline": False})
    e = {"title": trunc(j.title, 256), "url": j.url, "color": 0x10B981,
         "author": {"name": trunc(j.company, 256)}, "fields": fields,
         "footer": {"text": j.note or "LLM Axis · AI job alerts · Visa info is read automatically, so confirm with the recruiter"}}
    if j.posted:
        e["timestamp"] = j.posted
    return e


def post_jobs(jobs: list[Job], webhook: str | None) -> list[Job]:
    posted = []
    for i in range(0, len(jobs), 10):  # Discord allows 10 embeds per message
        batch = jobs[i:i + 10]
        payload = {"embeds": [job_embed(j) for j in batch]}
        if i == 0:
            n = len(jobs)
            payload["content"] = f"🆕 **{n} new AI job{'s' if n != 1 else ''} in the US**"
        if discord_post(webhook, payload):
            posted.extend(batch)
        else:
            break
    return posted


# ── main ─────────────────────────────────────────────────────
def collect(cfg: dict, last_run: dict) -> tuple[list[Job], dict]:
    jcfg = cfg["jobs"]
    tasks = []
    for ats, companies in (jcfg.get("companies") or {}).items():
        for co in companies or []:
            tasks.append((f"{ats}:{co['slug']}", BOARD_FETCHERS[ats], co))
    now = now_utc()
    ran = {}
    for name, acfg in (jcfg.get("apis") or {}).items():
        if not acfg or not acfg.get("enabled"):
            continue
        last = last_run.get(name)
        every = timedelta(minutes=acfg.get("every_minutes", 60)) - timedelta(minutes=2)
        if last and now - datetime.fromisoformat(last) < every:
            continue
        tasks.append((name, API_FETCHERS[name], acfg))
        ran[name] = now.isoformat()

    jobs, errors = [], 0
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(fn, arg): key for key, fn, arg in tasks}
        for f in as_completed(futs):
            key = futs[f]
            try:
                got = f.result()
                jobs.extend(got)
                log(f"[ok]   {key}: {len(got)} open roles")
            except Exception as e:  # one broken source must never stop the rest
                errors += 1
                ran.pop(key, None)
                log(f"[fail] {key}: {type(e).__name__}: {trunc(str(e), 160)}")
    log(f"collected {len(jobs)} roles from {len(tasks) - errors}/{len(tasks)} sources")
    return jobs, ran


def fetch_description(j: Job) -> None:
    if j.description or "gh" not in j.extra:
        return
    slug, jid = j.extra["gh"]
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}")
    j.description = strip_tags(html.unescape(data.get("content", "")))


def add_visa_info(jobs: list[Job]) -> None:
    """Fill in j.visa for each job (fetches Greenhouse descriptions in parallel)."""
    todo = [j for j in jobs if not j.visa]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for j, f in [(j, pool.submit(fetch_description, j)) for j in todo]:
            try:
                f.result()
            except Exception as e:
                log(f"[visa] no description for {j.id}: {type(e).__name__}")
    for j in todo:
        info = visa.classify(j.description, j.company, j.h1b_name, hn=bool(j.extra.get("hn")))
        j.visa, j.visa_status = info.label, info.status


def main():
    cfg = load_config()
    jcfg = cfg["jobs"]
    seen: dict = load_state("seen_jobs.json", {})
    seeded: list = load_state("seeded_sources.json", [])
    last_run: dict = load_state("last_run.json", {})
    recent: list = load_state("recent_jobs.json", [])

    jobs, ran = collect(cfg, last_run)
    title_ok = TitleFilter(jcfg)
    plain_remote = jcfg.get("accept_plain_remote", True)

    matched, by_id = [], {}
    for j in jobs:
        if j.id in by_id:
            continue
        if title_ok(j.title, j.ai_company) and location_is_us(j.location, j.country, plain_remote):
            by_id[j.id] = j
            matched.append(j)
    log(f"{len(matched)} US AI roles match the filters")

    now = now_utc().isoformat()
    seeded_set = set(seeded)
    fresh, newly_seeded = [], set()
    for j in matched:
        if j.id in seen:
            continue
        if j.source_key not in seeded_set:
            seen[j.id] = now           # first time we see this source: remember, don't post
            newly_seeded.add(j.source_key)
            continue
        fresh.append(j)
    # sources that returned zero matches still count as seeded
    for j in jobs:
        if j.source_key not in seeded_set:
            newly_seeded.add(j.source_key)
    if newly_seeded:
        log(f"seeded {len(newly_seeded)} new source(s) silently: {', '.join(sorted(newly_seeded))}")

    # only alert on roles posted in the last max_age_minutes (default 30)
    max_age = jcfg.get("max_age_minutes", 30)
    if max_age:
        cutoff = int(now_utc().timestamp()) - int(max_age) * 60
        kept, too_old = [], 0
        for j in fresh:
            ts = to_unix(j.posted)
            if ts is not None and ts < cutoff:
                seen[j.id] = now       # older than the window: remember it, never post it
                too_old += 1
            else:
                kept.append(j)
        if too_old:
            log(f"skipped {too_old} new role(s) posted more than {max_age} minutes ago")
        fresh = kept

    # the same role listed once per city becomes one post with all its locations
    def key_of(company, title):
        return (visa.norm_company(company), re.sub(r"\W+", " ", title or "").strip().lower())
    key = lambda j: key_of(j.company, j.title)
    recent_keys = {key_of(r.get("company", ""), r.get("title", "")) for r in recent}
    grouped, dupes = {}, 0
    for j in fresh:
        k = key(j)
        if k in recent_keys:
            seen[j.id] = now            # same role already posted in the last 7 days
            dupes += 1
        elif k in grouped:
            first = grouped[k]
            locs = [l.strip() for l in (first.location + "; " + j.location).split(";") if l.strip()]
            first.location = "; ".join(dict.fromkeys(locs))
            seen[j.id] = now
            dupes += 1
        else:
            grouped[k] = j
    if dupes:
        log(f"merged {dupes} duplicate listing(s) of the same role")
    fresh = list(grouped.values())

    fresh.sort(key=lambda j: j.posted or "")
    cap = jcfg.get("max_posts_per_run", 20)
    hide = set((cfg.get("visa") or {}).get("hide_statuses") or [])
    to_post, skipped = [], 0
    for i in range(0, len(fresh), cap):
        chunk = [j for j in fresh[i:i + cap] if j not in to_post]
        add_visa_info(chunk)
        for j in chunk:
            if j.visa_status in hide:
                seen[j.id] = now     # filtered out on purpose; don't look at it again
                skipped += 1
            elif len(to_post) < cap:
                to_post.append(j)
        if len(to_post) >= cap:
            break
    if skipped:
        log(f"skipped {skipped} role(s) because of visa.hide_statuses")
    fresh = [j for j in fresh if j.id not in seen]
    if len(fresh) > len(to_post):
        log(f"{len(fresh) - len(to_post)} more new roles will post next run")

    posted = post_jobs(to_post, os.getenv("DISCORD_WEBHOOK_JOBS")) if to_post else []
    for j in posted:
        seen[j.id] = now
        d = asdict(j)
        d.pop("description", None)
        d.pop("extra", None)
        d["alerted_at"] = now
        recent.append(d)
    log(f"posted {len(posted)} new job(s)")

    # housekeeping
    cutoff_seen = (now_utc() - timedelta(days=90)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff_seen}
    cutoff_recent = (now_utc() - timedelta(days=7)).isoformat()
    recent = [r for r in recent if r.get("alerted_at", "") >= cutoff_recent]
    last_run.update(ran)

    save_state("seen_jobs.json", seen)
    save_state("seeded_sources.json", sorted(seeded_set | newly_seeded))
    save_state("last_run.json", last_run)
    save_state("recent_jobs.json", recent)


if __name__ == "__main__":
    main()
