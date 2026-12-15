# LLM Axis · Discord job alerts + daily briefing

Runs for free on GitHub Actions. You need no server.

| What | When | Where it goes |
|---|---|---|
| **AI job alerts**: new US AI roles from 40+ company career pages, Adzuna, USAJOBS, Remote OK and Hacker News "Who is hiring?" | every 10 minutes | `#ai-jobs` |
| **US job market news** (jobs reports, layoffs, hiring, H-1B/visa news) | daily, ~7:15 AM Eastern | `#us-job-market` |
| **AI news** | daily, ~7:15 AM Eastern | `#ai-news` |
| **Email digest** with both news sections + the day's newest AI jobs | daily, right after Discord | subscribers from your Google Form |

Every job alert also has a **🛂 Visa** line, for example:
- `✅ Visa sponsorship mentioned in posting · employer had 4,000 H-1B approvals in FY2025 (USCIS)`
- `❌ No visa sponsorship (stated in posting)`
- `🇺🇸 US citizens / clearance only` (also used for federal jobs, ITAR and security-clearance roles)
- `❔ Sponsorship not stated · employer had 312 H-1B approvals in FY2025 (USCIS) · E-Verify employer (needed for STEM OPT)`

Each job is posted once. When a company is added, its existing openings are recorded silently,
so the channel only gets roles that open after that point.

---

## Setup (about 30 minutes)

### 1. Create the repo
1. On GitHub, create a new **public** repository (e.g. `llmaxis-discord-feed`) and upload all these files, including the hidden `.github` folder.
   *Why public:* GitHub Actions minutes are free and unlimited on public repos. A private repo on the free plan
   would run out of minutes with checks every 10 minutes. The code holds no secrets, because those live in step 3.
   If you need it private, change `*/10` to `*/30` in `.github/workflows/jobs.yml`.
2. **Settings → Actions → General → Workflow permissions** → choose **Read and write permissions** → Save.
   This lets the runs save which jobs were already posted.

### 2. Discord webhooks (one per channel)
For each of the three channels: **Edit Channel → Integrations → Webhooks → New Webhook** → name it (e.g. "LLM Axis Jobs"),
add your logo → **Copy Webhook URL**.

### 3. Subscriber form
1. Create a Google Form with:
   - **Email** (short answer, Response validation → Text → Email)
   - **Daily email** (multiple choice: `Subscribe`, `Unsubscribe`)
2. **Responses → Link to Sheets**.
3. In that Sheet: **Extensions → Apps Script**, paste this, and change the token to a long random string:
   ```js
   const TOKEN = 'change-me-to-a-long-random-string';
   function doGet(e) {
     if (e.parameter.token !== TOKEN) return ContentService.createTextOutput('forbidden');
     const ss = SpreadsheetApp.getActiveSpreadsheet();
     const sh = ss.getSheetByName('Form Responses 1') || ss.getSheets()[0];
     const csv = sh.getDataRange().getDisplayValues()
       .map(r => r.map(v => '"' + String(v).replace(/"/g, '""') + '"').join(',')).join('\n');
     return ContentService.createTextOutput(csv).setMimeType(ContentService.MimeType.CSV);
   }
   ```
   **Deploy → New deployment → Web app**, Execute as: *Me*, Who has access: *Anyone* → Deploy → copy the URL.
   Your `SUBSCRIBERS_CSV_URL` is that URL + `?token=YOUR_TOKEN`. Without the token the list stays private.
4. Put the form's share link in `config.yaml` → `digest.subscribe_form_url`. It's posted under the daily digest
   in Discord and used as the unsubscribe link in every email. A learner who submits "Unsubscribe" stops getting emails.

### 4. Secrets
**Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Needed? | Value |
|---|---|---|
| `DISCORD_WEBHOOK_JOBS` | yes | webhook of `#ai-jobs` |
| `DISCORD_WEBHOOK_JOB_MARKET` | yes | webhook of `#us-job-market` |
| `DISCORD_WEBHOOK_AI_NEWS` | yes | webhook of `#ai-news` |
| `SUBSCRIBERS_CSV_URL` | for email | URL from step 3 |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` | for email | SMTP settings from your email tool (port 587, or 465 for SSL) |
| `EMAIL_FROM` | for email | e.g. `LLM Axis <updates@llmaxis.in>` |
| `EMAIL_REPLY_TO` | optional | where replies go |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | optional | free key from developer.adzuna.com |
| `USAJOBS_API_KEY`, `USAJOBS_EMAIL` | optional | free key from developer.usajobs.gov |
| `ANTHROPIC_API_KEY` | optional | lets Claude pick the best stories and add a one-line "why it matters" for job seekers. Without it you get a plain headline list |
| `EXTRA_SUBSCRIBERS` | optional | comma-separated emails that always get the digest (e.g. your team, for QA) |

If a source's key is missing, only that source is skipped. Everything else keeps running.

### 5. H-1B sponsor data (10 minutes, once a year)
The visa line reads what each posting says. When a posting says nothing, it shows how many H-1B approvals
the employer had, which tells learners on visas whether a company is likely to sponsor them.
1. Open the USCIS **H-1B Employer Data Hub** (search that name), select the latest fiscal year and download/export the data as CSV.
2. Put the file in the `data/` folder and run `python src/build_h1b_table.py data/YOUR_FILE.csv`
   (or ask me to run it if you send me the file).
3. Commit the updated `data/h1b_sponsors.json`. You can delete the CSV afterwards.

If a company's legal name differs from the name in `config.yaml` (Cursor → Anysphere), add `h1b_name:` to that company.
Until you do this step, alerts still show the posting-based visa info. They just won't show the H-1B count.

### 6. First run
In the **Actions** tab, run these by hand (**Run workflow**) in this order:
1. **Check sources** prints a table of every company, job API and news feed with OK/FAIL and how many US AI roles each has right now.
   Fix or delete any company that shows FAIL in `config.yaml` (see "Adding companies").
2. **AI job alerts.** The first run posts nothing on purpose: it records today's openings. New roles post from the next run on.
3. **Daily news digest** posts to both news channels and emails subscribers.

After that, everything runs on its own.

---

## Day-to-day changes (all in `config.yaml`)

**Adding companies.** Open the company's careers page and click any job. The link shows its job board and slug:
- `job-boards.greenhouse.io/`**`figma`**`/jobs/…` → under `greenhouse:` add `{slug: figma, name: Figma}`
- `jobs.lever.co/`**`palantir`**`/…` → under `lever:`
- `jobs.ashbyhq.com/`**`openai`**`/…` → under `ashby:`

Add `ai_company: true` for AI-first companies so that all their engineering, research and solutions roles post,
not only roles with "AI" in the title. Companies on Workday or their own systems (Google, Microsoft, Meta, NVIDIA, Amazon)
have no free public feed. Adzuna partly covers them.

**What counts as an AI job.** Edit `ai_title_keywords` / `exclude_title_keywords`.

**Visa filter.** By default every role is posted with its visa line. To stop posting roles that rule out
visa holders, set `visa.hide_statuses: [no, citizen]`.

**News sources.** Add any RSS feed URL under a section. To follow a topic through Google News, use:
`https://news.google.com/rss/search?q=YOUR+TOPIC+when:1d&hl=en-US&gl=US&ceid=US:en`

**Digest time.** Change the cron in `.github/workflows/news.yml` (it's in UTC).

## Good to know
- The visa line is read automatically from the posting text, so it can be wrong. Each alert says to confirm with the recruiter.
  "Must be authorized to work in the US" on its own is **not** treated as a no: it doesn't say whether sponsorship is available,
  so the alert shows ❔.
- "Instant" means within about 10–20 minutes of a role going live on the company's board. GitHub sometimes delays scheduled
  runs at busy times. LinkedIn and Indeed have no free feed, so roles that appear only there aren't covered.
- GitHub turns off scheduled workflows in a public repo after 60 days without activity. The bot's state commits normally count
  as activity, but if alerts ever stop, check the Actions tab and re-enable the workflows.
- If a busy day brings more than 20 new roles, the rest post on the next run, so the channel never gets flooded.
- To test locally without posting: `pip install -r requirements.txt`, then `python tests/test_offline.py`. To print payloads instead of posting, run with `DRY_RUN=1`.
