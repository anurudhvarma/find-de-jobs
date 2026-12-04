# find-de-jobs: a Claude Code skill for applying early to legitimate jobs

A personal [Claude Code](https://claude.com/claude-code) skill that finds **freshly posted Data Engineering jobs** on LinkedIn and Naukri, screens out consultancy and spam postings, keeps a running tracker, and records **how early you applied** (your applicant band).

I built it to apply to new postings within hours, and to stop my CV from ending up with staffing agencies that re-share it and send fake job offers.

## What it does

| | |
|---|---|
| **Freshest first** | LinkedIn public job search sorted newest first, with time windows of 1h, 6h, 24h, 3d or 7d. Naukri is sorted by date with "company jobs only". |
| **Experience filter** | Keeps jobs whose required years fit your band (e.g. drops "8+ years" or "0–2 years"). Never filters on skills. |
| **Legitimacy screening** | Scores each posting from 0 to 100 and flags agency signals: staffing industry, "for our client", "Payroll: X", C2C, WhatsApp/Telegram, free-mail contacts, fees and walk-in drives. Allow and block lists. |
| **Repost detection** | Naukri job IDs start with the original posting date (`DDMMYY…`), so refreshed old jobs are flagged. On LinkedIn, 200+ applicants within a few hours is flagged as a likely repost. |
| **Tracker** | `jobs.csv` holds the full description, experience, applicants, salary and links. Your `status` and `notes` columns are never overwritten. |
| **Shortlist workbook** | `jobs_shortlist.xlsx` has a **LinkedIn** and a **Naukri** sheet, each with the top 15 jobs (max 2 per company), posting date and first-posted date, the poster name and profile when public, contact details published in the posting, and clickable links. |
| **Applicant band** | After **you** apply, it records where you stood: **0-10 / 10-50 / 50-100 / 100+**. `stats` prints a summary. |

## Layout

```
.claude/skills/find-de-jobs/
├── SKILL.md                      # the workflow Claude follows
├── config.example.json           # template: keywords, locations, experience band, filters, allow/blocklists
├── candidate_profile.example.md  # copy to candidate_profile.md (git-ignored)
└── scripts/
    ├── jobs.py                   # fetch | fill-details | ingest-naukri | rescore | mark-applied | stats | export
    ├── naukri_extract.js         # read-only snippet for Naukri search pages (run in a browser)
    └── naukri_detail.js          # read-only snippet for a Naukri job page
```

## Setup

```bash
pip install -r requirements.txt
cp .claude/skills/find-de-jobs/config.example.json .claude/skills/find-de-jobs/config.json
cp .claude/skills/find-de-jobs/candidate_profile.example.md .claude/skills/find-de-jobs/candidate_profile.md
# edit config.json: keywords, linkedin.locations, experience band, naukri.search_urls
# (config.json, candidate_profile.md, jobs.csv and the workbook are git-ignored, so your search stays private)
```

Open the folder in Claude Code and ask for things like *"find new data engineering jobs from the last 6 hours"*, *"I applied to <job>"* or *"where do I stand?"*.

### Run the script directly

```bash
python .claude/skills/find-de-jobs/scripts/jobs.py fetch --window 24h        # LinkedIn, newest first
python .claude/skills/find-de-jobs/scripts/jobs.py fill-details --limit 60   # fill details skipped due to rate limits
python .claude/skills/find-de-jobs/scripts/jobs.py fill-details --shortlist 15
python .claude/skills/find-de-jobs/scripts/jobs.py ingest-naukri naukri.txt  # export from naukri_extract.js
python .claude/skills/find-de-jobs/scripts/jobs.py rescore                   # re-apply config/blocklist
python .claude/skills/find-de-jobs/scripts/jobs.py mark-applied li_<id>      # after you've applied
python .claude/skills/find-de-jobs/scripts/jobs.py set-status to_apply li_<id> # mark picks / skips
python .claude/skills/find-de-jobs/scripts/jobs.py stats                     # applicant-band summary
python .claude/skills/find-de-jobs/scripts/jobs.py export --top 15           # LinkedIn + Naukri sheets
```

## Use it from other projects

`jobs.py` can run from any folder: its data always stays in this project. Link the skill as a **user-level skill** so every Claude Code session can use it, for example from an application agent:

```powershell
New-Item -ItemType Junction -Path "$env:USERPROFILE\.claude\skills\find-de-jobs" -Target "<this-repo>\.claude\skills\find-de-jobs"
```

Companion projects:
- **[job-application-agent](https://github.com/anurudhvarma/job-application-agent)** fills company-site application forms with a human review stop. Its `/job-pipeline` skill chains find-de-jobs → your pick → apply → applicant band.
- **[job-fit-scorer](https://github.com/anurudhvarma/job-fit-scorer)** scores CV-to-job fit (0–100).

## Ground rules (by design)

- **LinkedIn**: reads only public, logged-out job pages, with paced requests that back off on HTTP 429. No login, no applying, no automated messaging. LinkedIn's terms discourage automated access, so keep runs modest.
- **Naukri**: the search API requires a captcha, which is **never** bypassed. Naukri is read only through a normal browser session using read-only snippets.
- **Contacts**: only what the posting itself publishes (poster name and profile, emails or phones written in the description). No lookups or guessing of private contact details.
- **Applicant band**: recorded only after you have actually applied. Platforms round counts ("100+", "Over 200"), so some bands are bounds.

## Limitations

- LinkedIn hides external "apply on company site" links from logged-out pages.
- Big backfills can hit LinkedIn rate limits; `fill-details` completes them later.
- Naukri relative times are coarse; the exact refresh time and original date are read from page data and the job ID.
